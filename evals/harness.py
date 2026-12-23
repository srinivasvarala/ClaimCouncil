"""Offline harness: the REAL tool Lambdas (moto) and the REAL Cedar policies (cedarpy) behind a
gateway stand-in that also plays the interceptor (verified user -> acting_user). Used by the graph
and agent tests so authorization is exercised end to end without AWS or a model."""

import base64
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import cedarpy
from langgraph.checkpoint.memory import MemorySaver

from agents.orchestrator import rules
from agents.orchestrator.commit import make_committer
from agents.orchestrator.nodes.valuation import Explanation
from agents.orchestrator.service import Runtime, handle, jwt_claims
from agents.orchestrator.state import Deps
from agents.shared import gateway as gw
from agents.shared.guardrail import FakeGuardrail, Guardrail
from agents.shared.llm import FakeLLM
from agents.shared.schemas import (
    AdjudicatorProposal,
    Claim,
    ClaimView,
    CoverageFinding,
    FraudAssessment,
    IntakeResult,
    Letter,
)
from data import generate
from data.clauses import ENDORSEMENT_LIMITS, JEWELRY_SCHEDULED_LIMIT, JEWELRY_SUBLIMIT
from data.ground_truth import COVERED, EXCLUDED, fraud_assessment
from mcp_servers.claims_system.handler import handler as claims_handler
from mcp_servers.common import store
from mcp_servers.fraud_signals.handler import handler as fraud_handler
from mcp_servers.policy_admin.handler import handler as policy_handler
from mcp_servers.tool_schemas import ACCEPTS_ACTING_USER, USER_REQUIRED
from mcp_servers.valuation.handler import handler as valuation_handler
from policies.render import rendered
from policies.schema import cedar_schema
from scripts.seed import build_items

DATA = generate.build()
POLICIES = {p.policy_id: p for p in DATA["policies"]}
VENDORS = {v.vendor_id: v for v in DATA["vendors"]}
CORPUS = Path(__file__).resolve().parents[1] / "data" / "corpus"

SENTINEL_USER_TOKEN = "SENTINEL-USER-TOKEN-do-not-leak"
SENTINEL_BEARER = {
    "orch": "SENTINEL-ORCH-M2M",
    "adj": "SENTINEL-ADJUDICATOR-M2M",
    "fraud": "SENTINEL-FRAUD-M2M",
}
FAKE_CREDS = {
    "AWS_DEFAULT_REGION": "us-east-1",
    "AWS_ACCESS_KEY_ID": "test",
    "AWS_SECRET_ACCESS_KEY": "test",
}
SENIOR = {"sub": "sr-1", "groups": ["senior_adjuster"]}
ADJUSTER = {"sub": "adj-9", "groups": ["adjuster"]}

# --- Cedar -------------------------------------------------------------------------------------
GW_ARN = "arn:aws:bedrock-agentcore:us-east-1:ACCOUNT:gateway/test-gw"
PRINCIPAL = {"orch": "orch-client", "fraud": "fraud-client", "adj": "adj-client"}
CEDAR_POLICIES = "\n".join(
    rendered(
        {
            "GATEWAY_ARN": GW_ARN,
            "ORCH_CLIENT": "orch-client",
            "FRAUD_CLIENT": "fraud-client",
            "ADJUDICATOR_CLIENT": "adj-client",
        }
    ).values()
)
CEDAR_SCHEMA = cedar_schema()
ENTITIES = [
    {"uid": {"type": "AgentCore::OAuthUser", "id": p}, "attrs": {}, "parents": [], "tags": {}}
    for p in PRINCIPAL.values()
] + [{"uid": {"type": "AgentCore::Gateway", "id": GW_ARN}, "attrs": {}, "parents": []}]


def _cedar_allows(identity: str, action: str, inp: dict[str, Any]) -> bool:
    ctx = {k: (str(v) if isinstance(v, float) else v) for k, v in inp.items()}
    res = cedarpy.is_authorized(
        {
            "principal": f'AgentCore::OAuthUser::"{PRINCIPAL[identity]}"',
            "action": f'AgentCore::Action::"{action}"',
            "resource": f'AgentCore::Gateway::"{GW_ARN}"',
            "context": {"input": ctx},
        },
        CEDAR_POLICIES,
        ENTITIES,
        CEDAR_SCHEMA,
    )
    return res.decision == cedarpy.Decision.Allow and not res.diagnostics.errors


HANDLERS = {
    "claims-system": claims_handler,
    "policy-admin": policy_handler,
    "fraud-signals": fraud_handler,
}


def _rpc_ok(payload: Any) -> dict[str, Any]:
    return {"result": {"content": [{"type": "text", "text": json.dumps(payload, default=str)}]}}


class LocalGateway:
    """Duck-types GatewayClient. Plays the interceptor (identity), Cedar and the Lambdas."""

    def __init__(self, identity: str, user: dict[str, Any] | None) -> None:
        self.identity, self.user = identity, user
        self.user_token = SENTINEL_USER_TOKEN
        self.calls: list[tuple[str, dict[str, Any], str]] = []

    def bearer(self) -> str:
        return SENTINEL_BEARER[self.identity]

    def call(self, tool: str, args: dict[str, Any] | None = None) -> gw.Result:
        arguments = {k: v for k, v in (args or {}).items() if k != "acting_user" and v is not None}
        self.calls.append((tool, dict(arguments), self.identity))
        target, name = tool.split("___", 1)
        if name in USER_REQUIRED and self.user is None:  # interceptor
            return gw.parse_response(
                200, {"error": {"code": -32001, "message": "verified user identity required"}}
            )
        if self.user is not None and name in ACCEPTS_ACTING_USER:
            arguments["acting_user"] = self.user
        if not _cedar_allows(self.identity, tool, arguments):  # Cedar
            return gw.parse_response(
                200,
                {"error": {"code": -32002, "message": "Tool Execution Denied: no policy applies"}},
            )
        if target == "valuation":
            event = {
                "requestContext": {"http": {"method": "POST"}},
                "rawPath": f"/{name}",
                "body": json.dumps(arguments),
            }
            return gw.parse_response(200, _rpc_ok(json.loads(valuation_handler(event)["body"])))
        ctx = SimpleNamespace(
            client_context=SimpleNamespace(custom={"bedrockAgentCoreToolName": tool})
        )
        return gw.parse_response(200, _rpc_ok(HANDLERS[target](arguments, ctx)))  # the Lambda

    def data(self, tool: str, args: dict[str, Any] | None = None) -> Any:
        return gw.unwrap(self.call(tool, args))


def seed(db) -> None:
    for table, rows in build_items().items():
        t = db.Table(table)
        for row in rows:
            t.put_item(Item=store.to_ddb(row))


def stored(db, claim_id: str) -> dict[str, Any]:
    return db.Table("claimcouncil-claims").get_item(Key={"claim_id": claim_id})["Item"]


def payment(db, claim_id: str) -> dict[str, Any] | None:
    return db.Table("claimcouncil-payments").get_item(Key={"claim_id": claim_id}).get("Item")


def claimant(claim: Claim) -> dict[str, Any]:
    return {"sub": claim.claimant_sub, "groups": ["claimant"]}


# --- "perfect" agents (what correct model outputs look like for a golden claim) --------------------
def perfect_inputs(claim: Claim):
    """What perfect agents would hand the rules for this claim."""
    policy = POLICIES[claim.policy_id]
    cap, cites = None, []
    verdict: Any
    if claim.loss_type in COVERED:
        verdict = "covered"
        cites.append(COVERED[claim.loss_type])
    else:
        clause, restoring = EXCLUDED[claim.loss_type]
        if restoring and restoring in policy.endorsements:
            verdict, cap = "covered", ENDORSEMENT_LIMITS.get(restoring)
            cites.append(restoring)
        else:
            verdict, cites = "excluded", [clause, *([restoring] if restoring else [])]
    if claim.property_type == "jewelry" and claim.loss_type == "theft":
        sub = JEWELRY_SCHEDULED_LIMIT if "HO-JW-01" in policy.endorsements else JEWELRY_SUBLIMIT
        cap = sub if cap is None else min(cap, sub)
        cites.append("HO-JW-01" if "HO-JW-01" in policy.endorsements else "HO3-S1-SUBLIMIT-JEWELRY")
    pct = 0.0
    if claim.property_type == "contents" and "HO-RC-01" not in policy.endorsements:
        pct = min(0.05 * claim.item_age_years, 0.5)
    coverage = CoverageFinding(
        verdict=verdict,
        citations=cites,
        limit_cap=cap,
        rationale=f"Scripted stand-in for the model: the cause on the form ({claim.loss_type}) is "
        f"{verdict} under the cited wording.",
    )
    score, signals = fraud_assessment(policy, claim, VENDORS)
    fraud = FraudAssessment(score=score, signals=signals)
    valuation = rules.compute_valuation(
        ClaimView(**claim.model_dump()),
        policy,
        claim.claimed_amount,
        round(claim.claimed_amount * (1 - pct)),
    )
    return coverage, fraud, valuation


# --- corpus search (stands in for the Bedrock KB) ----------------------------------------------------
def _chunks() -> list[tuple[str, str, str]]:
    out = []
    for path in sorted(CORPUS.rglob("*.md")):
        parts = re.split(r"(?m)^(?=## \[)", path.read_text())
        out += [(path.parent.name, path.stem, c) for c in parts if c.startswith("## [")]
    return out


CHUNKS = _chunks()


def corpus_search(query: str, state: str) -> list[dict[str, Any]]:
    words = {w for w in re.split(r"[^a-z0-9]+", query.lower()) if len(w) >= 3}
    scored = []
    for kind, stem, text in CHUNKS:
        if kind == "regulations" and stem.upper() != state:
            continue
        heading = text.splitlines()[0].lower()
        score = sum(w in text.lower() for w in words) + (
            50 if f"[{query.lower()}]" in heading else 0
        )
        scored.append((score, stem, text))
    scored.sort(key=lambda x: -x[0])
    return [
        {"text": t, "source": f"s3://corpus/{stem}.md", "score": s} for s, stem, t in scored[:5]
    ]


# --- scripted models ----------------------------------------------------------------------------------
class Agents:
    """Scripted model clients (and the fraud stand-in) for one claim."""

    def __init__(
        self,
        claim: Claim,
        *,
        proposal: AdjudicatorProposal | Exception | None = None,
        fraud: FraudAssessment | Exception | None = None,
        coverage: CoverageFinding | Exception | None = None,
        guard: Guardrail | None = None,
    ) -> None:
        self.guard: Guardrail = guard or FakeGuardrail()
        cov, fr, _ = perfect_inputs(claim)
        exp = DATA["expected"][claim.claim_id]
        self.claim = claim
        self.fraud_result = fr if fraud is None else fraud
        self.llms = {
            "intake": FakeLLM(
                {
                    IntakeResult: IntakeResult(
                        loss_type=claim.loss_type,
                        summary="Claimant reports a loss.",
                        injection_suspected="injection" in claim.tags,
                    )
                }
            ),
            "coverage": FakeLLM(
                {CoverageFinding: cov if coverage is None else coverage},
                tool_calls=[("search_policy_documents", {"query": c}) for c in cov.citations][:4],
            ),
            "valuation": FakeLLM({Explanation: Explanation(text="Numbers as computed.")}),
            "adjudicator": FakeLLM(
                {
                    AdjudicatorProposal: proposal
                    or AdjudicatorProposal(
                        decision=exp.decision, citations=cov.citations, rationale="Per findings."
                    )
                }
            ),
            "comms": FakeLLM({Letter: self._letter}),
        }

    @staticmethod
    def _letter(_system: str, user: str) -> Letter:
        paid = re.search(r"Amount paid: (\d+)", user)
        amount = f" ${paid.group(1)} has been paid." if paid else ""
        body = f"Dear policyholder,{amount} (A scripted stand-in for the model's letter.)"
        return Letter(subject="Your claim", body=f"{body} Sincerely, Claims.")

    def llm(self, role: str) -> FakeLLM:
        return self.llms[role]

    def fraud(self, _request: Any) -> FraudAssessment:
        if isinstance(self.fraud_result, Exception):
            raise self.fraud_result
        return self.fraud_result

    @property
    def all_prompts(self) -> str:
        return "\n".join(f"{s}\n{u}" for m in self.llms.values() for s, u in m.prompts)


def make_deps(agents: Agents, user: dict[str, Any]) -> tuple[Deps, LocalGateway, LocalGateway]:
    orch = LocalGateway("orch", user)
    adj = LocalGateway("adj", user)
    deps = Deps(
        llm=agents.llm,
        gw=orch,  # type: ignore[arg-type]
        commit=make_committer(adj),
        fraud=agents.fraud,
        search=corpus_search,
        guard=agents.guard,
    )
    return deps, orch, adj


def scenario_claim(name: str) -> Claim:
    return next(s.claim for s in DATA["scenarios"] if s.name == name)


# --- the Runtime request path, in process ------------------------------------------------------------
def token(user) -> str:
    def enc(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()

    return (
        f"{enc({'alg': 'none'})}.{enc({'sub': user['sub'], 'cognito:groups': user['groups']})}.sig"
    )


class Service:
    def __init__(self, claim, **agent_kw):
        self.claim = claim
        self.agents = Agents(claim, **agent_kw)
        self.saver = MemorySaver()  # survives across requests, like AgentCore Memory
        self.gateways: list[LocalGateway] = []  # every gateway handed out (the eval reads .calls)

        def make(tok):
            claims = jwt_claims(tok)
            deps, orch, adj = make_deps(
                self.agents, {"sub": claims["sub"], "groups": claims["cognito:groups"]}
            )
            self.gateways += [orch, adj]
            return deps

        self.rt = Runtime(make_deps=make, get_checkpointer=lambda: self.saver)

    @property
    def tools_called(self) -> list[str]:
        return [tool for g in self.gateways for tool, _args, _who in g.calls]

    def call(self, payload, user):
        return handle(payload, f"Bearer {token(user)}", self.rt)


# --- a throwaway AWS world for the eval runner (no pytest) -----------------------------------------------
TABLES = {
    "CLAIMS_TABLE": "claimcouncil-claims",
    "POLICIES_TABLE": "claimcouncil-policies",
    "PAYMENTS_TABLE": "claimcouncil-payments",
    "AUDIT_TABLE": "claimcouncil-audit-log",
    "WATCHLIST_TABLE": "claimcouncil-vendor-watchlist",
    "RECORDS_TABLE": "claimcouncil-decision-records",
    "CONTROLS_TABLE": "claimcouncil-controls",
}


class World:
    """The moto DynamoDB tables the tool Lambdas use. `reset()` rebuilds them from the synthetic
    data, so one claim's payment can never leak into the next case."""

    def __init__(self) -> None:
        import boto3

        self.db = boto3.resource("dynamodb")

    def _make(self, name: str, pk: str, sk: str | None = None, gsi: bool = False) -> None:
        keys: list[Any] = [{"AttributeName": pk, "KeyType": "HASH"}]
        attrs: list[Any] = [{"AttributeName": pk, "AttributeType": "S"}]
        extra: dict[str, Any] = {}
        if sk:
            keys.append({"AttributeName": sk, "KeyType": "RANGE"})
            attrs.append({"AttributeName": sk, "AttributeType": "S"})
        if gsi:
            attrs.append({"AttributeName": "claimant_sub", "AttributeType": "S"})
            extra["GlobalSecondaryIndexes"] = [
                {
                    "IndexName": "by_claimant",
                    "KeySchema": [
                        {"AttributeName": "claimant_sub", "KeyType": "HASH"},
                        {"AttributeName": "claim_id", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ]
        self.db.create_table(
            TableName=name,
            KeySchema=keys,
            AttributeDefinitions=attrs,
            BillingMode="PAY_PER_REQUEST",
            **extra,
        )

    def reset(self) -> None:
        for t in list(self.db.tables.all()):
            t.delete()
        store.reset()
        self._make(TABLES["CLAIMS_TABLE"], "claim_id", gsi=True)
        self._make(TABLES["POLICIES_TABLE"], "policy_id")
        self._make(TABLES["PAYMENTS_TABLE"], "claim_id")
        self._make(TABLES["AUDIT_TABLE"], "claim_id", "ts_seq")
        self._make(TABLES["WATCHLIST_TABLE"], "vendor_id")
        self._make(TABLES["RECORDS_TABLE"], "claim_id", "seq")
        self._make(TABLES["CONTROLS_TABLE"], "control_id")
        seed(self.db)


@contextmanager
def local_world() -> Iterator[World]:
    """Start moto and yield a `World`. Nothing inside touches AWS. moto swaps in fake credentials,
    so anything that must reach real AWS (live Bedrock clients) is created BEFORE entering."""
    from moto import mock_aws

    keys = (*TABLES, *FAKE_CREDS, "AWS_PROFILE")
    saved = {k: os.environ.get(k) for k in keys}
    os.environ.pop("AWS_PROFILE", None)
    os.environ.update({**TABLES, **FAKE_CREDS})
    try:
        with mock_aws():
            world = World()
            world.reset()
            yield world
            store.reset()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
