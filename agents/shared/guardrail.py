"""Bedrock Guardrails seam (ADR 0005). Agents depend on the `Guardrail` protocol; production calls
the explicit `ApplyGuardrail` API, tests use `FakeGuardrail`, so no unit test needs AWS.

Why `ApplyGuardrail` and not the guardrail option of the Converse call: a block there comes back as
a stop reason that our structured-output retry would simply retry around, and it cannot carry the
grounding source or the Automated Reasoning claim. Here a block is an exception that nothing
retries.

Fail closed, always: a BLOCKED assessment, an unknown intervention, a missing configuration and any
API error all raise `GuardrailIntervened`, whose `code` is a short safe label (never user text).
Callers turn that into an ESCALATE. Masking (ANONYMIZED) is not a failure: it is how PII in a
claimant's narrative is handled, and the masked text is what the models see.
"""

import logging
import os
from dataclasses import dataclass, field
from typing import Any, Protocol

from agents.shared import config, telemetry

MAX_RESPONSE_CHARS = (
    5000  # ApplyGuardrail grounding limits (docs): response 5k, query 1k, source 100k
)
MAX_QUERY_CHARS = 1000
MAX_SOURCE_CHARS = 100_000
WITHHELD = "[withheld by guardrail]"

# Automated Reasoning findings, worst first (docs). Only the first two stop a claim from proceeding.
AR_SEVERITY = (
    "translationAmbiguous",
    "tooComplex",
    "impossible",
    "invalid",
    "satisfiable",
    "valid",
    "noTranslations",
)
AR_BLOCKING = {"invalid", "impossible"}


class GuardrailIntervened(Exception):
    """The guardrail refused (or could not check) some content. `code` is safe to log and audit."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class GuardrailUnavailable(GuardrailIntervened):
    """The check could not run (not configured, API error). Treated exactly like a block."""


@dataclass(frozen=True)
class Screened:
    text: str
    masked: bool = False  # PII was replaced by placeholders


@dataclass(frozen=True)
class ArVerdict:
    finding: str  # one of AR_SEVERITY

    @property
    def blocking(self) -> bool:
        return self.finding in AR_BLOCKING

    @property
    def verified(self) -> bool:
        return self.finding == "valid"


class Guardrail(Protocol):
    def screen_input(self, text: str) -> Screened: ...

    def screen_output(
        self, text: str, *, grounding_source: str | None = None, query: str | None = None
    ) -> Screened: ...

    def verify_decision(self, query: str, statement: str) -> ArVerdict: ...


# --- response parsing (pure, unit-tested on recorded-shape dicts) --------------------------------
def _walk(assessment: dict[str, Any]) -> tuple[list[str], bool]:
    """(codes of BLOCKED detections, whether anything was ANONYMIZED) for one assessment."""
    blocked: list[str] = []
    anonymized = False
    for t in assessment.get("topicPolicy", {}).get("topics", []):
        if t.get("action") == "BLOCKED":
            blocked.append(f"topic:{t.get('name', '?')}")
    for f in assessment.get("contentPolicy", {}).get("filters", []):
        if f.get("action") == "BLOCKED":
            kind = str(f.get("type", "?"))
            blocked.append("prompt_attack" if kind == "PROMPT_ATTACK" else f"content:{kind}")
    for f in assessment.get("contextualGroundingPolicy", {}).get("filters", []):
        if f.get("action") == "BLOCKED":
            blocked.append(f"grounding:{str(f.get('type', '?')).lower()}")
    for w in assessment.get("wordPolicy", {}).get("customWords", []):
        if w.get("action") == "BLOCKED":
            blocked.append("word")
    sens = assessment.get("sensitiveInformationPolicy", {})
    for p in [*sens.get("piiEntities", []), *sens.get("regexes", [])]:
        if p.get("action") == "BLOCKED":
            blocked.append(f"pii:{str(p.get('type') or p.get('name') or '?').lower()}")
        elif p.get("action") == "ANONYMIZED":
            anonymized = True
    return blocked, anonymized


def _only_grounding(response: dict[str, Any]) -> bool:
    """True when the only blocked detections in a response are contextual-grounding filters."""
    seen = False
    for a in response.get("assessments", []):
        for f in a.get("contextualGroundingPolicy", {}).get("filters", []):
            seen = seen or f.get("action") == "BLOCKED"
    return seen


def interpret(response: dict[str, Any], original: str) -> Screened:
    """Turn an ApplyGuardrail response into text, or raise. Unknown shapes fail closed."""
    if response.get("action") != "GUARDRAIL_INTERVENED":
        return Screened(original)
    blocked: list[str] = []
    anonymized = False
    for a in response.get("assessments", []):
        b, m = _walk(a)
        blocked += b
        anonymized = anonymized or m
    for a in response.get("assessments", []):
        for f in a.get("contextualGroundingPolicy", {}).get("filters", []):
            if f.get("action") == "BLOCKED":  # scores only, never text (tuning aid, 3-day log)
                logging.getLogger("bedrock_agentcore.app").warning(
                    "grounding below threshold: %s score=%s threshold=%s",
                    f.get("type"),
                    f.get("score"),
                    f.get("threshold"),
                )
    # Contextual grounding is ADVISORY (ADR 0005): live, a legitimate flood rationale scored 0.09-0.28
    # against a 0.6 threshold, because a coverage rationale applies clauses to claim facts and is
    # never a paraphrase of them. Money is protected by rules.decide, citation validation (cited
    # clauses must have been retrieved) and Automated Reasoning; grounding only logs.
    blocked = [b for b in blocked if not b.startswith("grounding:")]
    if blocked:
        raise GuardrailIntervened(min(set(blocked)))
    if not anonymized and _only_grounding(response):
        return Screened(original)
    if not anonymized:
        raise GuardrailIntervened("unrecognized_intervention")
    outputs = response.get("outputs") or []
    text = "\n".join(o.get("text", "") for o in outputs if isinstance(o, dict))
    if not text:
        raise GuardrailIntervened("masked_text_missing")
    return Screened(text, masked=True)


def ar_finding(response: dict[str, Any]) -> str:
    """Worst Automated Reasoning finding in a response ('noTranslations' if there is none)."""
    seen: set[str] = set()
    for a in response.get("assessments", []):
        for f in a.get("automatedReasoningPolicy", {}).get("findings", []):
            seen |= {k for k in f if k in AR_SEVERITY}
    return next((k for k in AR_SEVERITY if k in seen), "noTranslations")


# --- production ----------------------------------------------------------------------------------
class BedrockGuardrail:
    def __init__(
        self, guardrail_id: str | None = None, version: str | None = None, client: Any = None
    ) -> None:
        self.guardrail_id = guardrail_id or os.environ.get("GUARDRAIL_ID", "")
        self.version = version or os.environ.get("GUARDRAIL_VERSION", "")
        if not self.guardrail_id or not self.version or self.version == "DRAFT":
            raise GuardrailUnavailable("not_configured")
        if client is None:
            import boto3

            client = boto3.client("bedrock-runtime", region_name=config.region())
        self._client = client

    def _apply(self, source: str, content: list[dict[str, Any]]) -> dict[str, Any]:
        with telemetry.span("guardrail.apply", {"guardrail.source": source}):
            out = self._apply_api(source, content)
            telemetry.set_attrs(**{"guardrail.action": str(out.get("action", ""))[:40]})
            return out

    def _apply_api(self, source: str, content: list[dict[str, Any]]) -> dict[str, Any]:
        try:
            return dict(
                self._client.apply_guardrail(
                    guardrailIdentifier=self.guardrail_id,
                    guardrailVersion=self.version,
                    source=source,
                    content=content,
                )
            )
        except Exception as exc:  # no answer is not "all clear"
            kind = "Error"
            try:  # diagnostics must never stop the fail-closed path from raising
                resp = getattr(exc, "response", None)
                err = resp.get("Error") if isinstance(resp, dict) else None
                err = err if isinstance(err, dict) else {}
                kind = str(err.get("Code") or type(exc).__name__)[:40]
                # Container log only (3-day retention), via the SDK logger so it is captured. The
                # message is logged only for permission errors: a ValidationException can quote
                # the request, which may hold claimant text.
                if kind == "AccessDeniedException":
                    logging.getLogger("bedrock_agentcore.app").warning(
                        "apply_guardrail denied: %s", str(err.get("Message", ""))[:300]
                    )
            except Exception:  # noqa: BLE001, S110
                pass
            raise GuardrailUnavailable(f"api_error:{kind}") from exc

    def screen_input(self, text: str) -> Screened:
        return interpret(self._apply("INPUT", [{"text": {"text": text}}]), text)

    def screen_output(
        self, text: str, *, grounding_source: str | None = None, query: str | None = None
    ) -> Screened:
        if len(text) > MAX_RESPONSE_CHARS:
            if grounding_source or query:
                raise GuardrailUnavailable("too_long")  # grounding limits the response to 5k
            parts = [
                text[i : i + MAX_RESPONSE_CHARS] for i in range(0, len(text), MAX_RESPONSE_CHARS)
            ]
            for part in parts:  # every chunk is screened; any block raises
                self.screen_output(part)
            return Screened(text)
        blocks: list[dict[str, Any]] = [{"text": {"text": text}}]
        if grounding_source and query:
            blocks = [
                {
                    "text": {
                        "text": grounding_source[:MAX_SOURCE_CHARS],
                        "qualifiers": ["grounding_source"],
                    }
                },
                {"text": {"text": query[:MAX_QUERY_CHARS], "qualifiers": ["query"]}},
                {"text": {"text": text, "qualifiers": ["guard_content"]}},
            ]
        return interpret(self._apply("OUTPUT", blocks), text)

    def verify_decision(self, query: str, statement: str) -> ArVerdict:
        """Automated Reasoning runs on OUTPUT and needs one claim block (guard_content) plus the
        question (query). It only reports findings; the caller decides what to do (ADR 0005)."""
        # The guardrail's contextual-grounding policy insists on a grounding source whenever a query
        # and a claim are present (live ValidationException). Our statement is built by code from
        # validated numbers, so it is its own source: that check passes trivially and costs little.
        blocks = [
            {"text": {"text": statement[:MAX_SOURCE_CHARS], "qualifiers": ["grounding_source"]}},
            {"text": {"text": query[:MAX_QUERY_CHARS], "qualifiers": ["query"]}},
            {"text": {"text": statement[:MAX_RESPONSE_CHARS], "qualifiers": ["guard_content"]}},
        ]
        response = self._apply("OUTPUT", blocks)
        # Grounding is meaningless on our own sentence (it is its own source): ignore its verdict.
        response = {
            **response,
            "assessments": [
                {k: v for k, v in a.items() if k != "contextualGroundingPolicy"}
                for a in response.get("assessments", [])
            ],
        }
        try:
            interpret(response, statement)  # a content block on our own statement is a failure
        except GuardrailIntervened as exc:
            # AR is detect-only: an intervention that carries only AR findings is advisory.
            if exc.code != "unrecognized_intervention" or ar_finding(response) == "noTranslations":
                raise
        return ArVerdict(ar_finding(response))


# --- tests ---------------------------------------------------------------------------------------
@dataclass
class FakeGuardrail:
    """Scripted guardrail. `block_input` / `block_output` are substrings that trigger a block;
    `mask` maps a substring to its placeholder (PII masking); `ar` is the finding returned for
    every decision check (or a callable statement -> finding); `down` makes every call fail."""

    block_input: dict[str, str] = field(default_factory=dict)  # substring -> code
    block_output: dict[str, str] = field(default_factory=dict)
    mask: dict[str, str] = field(default_factory=dict)
    ar: Any = "valid"
    down: bool = False
    calls: list[tuple[str, str]] = field(default_factory=list)  # (kind, text)

    def _check(self, kind: str, text: str, blocks: dict[str, str]) -> Screened:
        self.calls.append((kind, text))
        if self.down:
            raise GuardrailUnavailable("api_error")
        for needle, code in blocks.items():
            if needle.lower() in text.lower():
                raise GuardrailIntervened(code)
        masked = text
        for needle, placeholder in self.mask.items():
            masked = masked.replace(needle, placeholder)
        return Screened(masked, masked=masked != text)

    def screen_input(self, text: str) -> Screened:
        return self._check("input", text, self.block_input)

    def screen_output(
        self, text: str, *, grounding_source: str | None = None, query: str | None = None
    ) -> Screened:
        kind = "output_grounded" if grounding_source is not None else "output"
        out = self._check(kind, text, self.block_output)
        if out.masked:  # output masking is not configured in production (output PII blocks)
            raise GuardrailIntervened("output_masked")
        return out

    def verify_decision(self, query: str, statement: str) -> ArVerdict:
        self.calls.append(("ar", statement))
        if self.down:
            raise GuardrailUnavailable("api_error")
        finding = self.ar(statement) if callable(self.ar) else self.ar
        return ArVerdict(finding)
