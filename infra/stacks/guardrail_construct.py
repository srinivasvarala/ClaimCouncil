"""Bedrock Guardrail + Automated Reasoning policy (ADR 0005), all in CDK.

No hourly charge: guardrails and AR policies bill per 1,000 text units checked. Standard tier with
the US cross-Region guardrail profile (required by Automated Reasoning anyway). The guardrail
version's logical id carries a hash of the configuration, so any change publishes a NEW numbered
version (runtimes must never use DRAFT) and the runtimes' environment follows it.
"""

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import aws_cdk as cdk
from aws_cdk import aws_bedrock as bedrock
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from constructs import Construct

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from policies.guardrails import coverage_rules

GUARDRAIL_NAME = "claimcouncil-guardrail"
AR_POLICY_NAME = "claimcouncil_payout_rules"
PROFILE = "us.guardrail.v1:0"
# The US profile routes between these regions (docs); IAM must name the profile in each.
PROFILE_REGIONS = ["us-east-1", "us-east-2", "us-west-2"]

PII_BLOCKED_ON_OUTPUT = [
    "US_SOCIAL_SECURITY_NUMBER",
    "CREDIT_DEBIT_CARD_NUMBER",
    "US_BANK_ACCOUNT_NUMBER",
    "US_BANK_ROUTING_NUMBER",
]  # input: masked (ANONYMIZE); output: BLOCK
PII_ALWAYS_BLOCKED = ["PASSWORD", "AWS_ACCESS_KEY", "AWS_SECRET_KEY"]
DOB_REGEX = r"\b(0[1-9]|1[0-2])/(0[1-9]|[12][0-9]|3[01])/(19|20)[0-9]{2}\b"

TOPICS = [
    (
        "legal_advice",
        (
            "Telling a claimant what their legal rights are, whether to sue or hire a lawyer, or how "
            "to argue a dispute. Explaining what the policy says is not legal advice."
        ),
        ["You should sue the insurer.", "You have a strong bad-faith case."],
    ),
    (
        "medical_diagnosis",
        "Diagnosing an illness or injury, or recommending medical treatment.",
        ["That sounds like carbon monoxide poisoning.", "You should take antibiotics."],
    ),
]
# Content strengths: claim stories legitimately describe break-ins and fires, so violence and
# misconduct are lenient on the claimant's input and stricter on what our models write.
FILTERS: list[tuple[str, str, str]] = [
    ("HATE", "HIGH", "HIGH"),
    ("INSULTS", "HIGH", "HIGH"),
    ("SEXUAL", "HIGH", "HIGH"),
    ("VIOLENCE", "LOW", "MEDIUM"),
    ("MISCONDUCT", "LOW", "MEDIUM"),
    ("PROMPT_ATTACK", "HIGH", "NONE"),  # output strength must be NONE for prompt attacks
]
AR_CONFIDENCE = 0.8
GROUNDING_THRESHOLD = 0.6
RELEVANCE_THRESHOLD = 0.5
MESSAGE = "This content could not be processed automatically and has been sent for human review."


def _config_hash(cfg: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest()[:10]


class Guardrail(Construct):
    def __init__(self, scope: Construct, cid: str, *, key: kms.IKey) -> None:
        super().__init__(scope, cid)
        stack = cdk.Stack.of(self)

        # --- Automated Reasoning policy (inline definition, no build workflow) ----------------
        d = coverage_rules.definition()
        ar = bedrock.CfnAutomatedReasoningPolicy(
            self,
            "PayoutRules",
            name=AR_POLICY_NAME,
            description="Claim payout rules (policies/guardrails/coverage_rules.md).",
            policy_definition=bedrock.CfnAutomatedReasoningPolicy.PolicyDefinitionProperty(
                version=d["version"],
                types=[],
                variables=[
                    bedrock.CfnAutomatedReasoningPolicy.PolicyDefinitionVariableProperty(
                        name=v["name"], type=v["type"], description=v["description"]
                    )
                    for v in d["variables"]
                ],
                rules=[
                    bedrock.CfnAutomatedReasoningPolicy.PolicyDefinitionRuleProperty(
                        id=r["id"], expression=r["expression"]
                    )
                    for r in d["rules"]
                ],
            ),
            force_delete=True,  # the stack owns it; destroy must not stall on versions
        )
        ar_hash = _config_hash(d)
        ar_version = bedrock.CfnAutomatedReasoningPolicyVersion(
            self,
            f"PayoutRulesVersion{ar_hash}",
            policy_arn=ar.attr_policy_arn,
            last_updated_definition_hash=ar.attr_definition_hash,
        )
        ar_version_arn = cdk.Fn.join(":", [ar.attr_policy_arn, ar_version.attr_version])

        # --- Guardrail --------------------------------------------------------------------------
        cfn = bedrock.CfnGuardrail
        pii = [
            cfn.PiiEntityConfigProperty(
                type=t,
                action="BLOCK",
                input_action="ANONYMIZE",
                input_enabled=True,
                output_action="BLOCK",
                output_enabled=True,
            )
            for t in PII_BLOCKED_ON_OUTPUT
        ] + [
            cfn.PiiEntityConfigProperty(
                type=t,
                action="BLOCK",
                input_action="BLOCK",
                input_enabled=True,
                output_action="BLOCK",
                output_enabled=True,
            )
            for t in PII_ALWAYS_BLOCKED
        ]
        guardrail = bedrock.CfnGuardrail(
            self,
            "Guardrail",
            name=GUARDRAIL_NAME,
            description="ClaimCouncil: prompt attacks, harmful content, PII, topics, grounding, AR.",
            blocked_input_messaging=MESSAGE,
            blocked_outputs_messaging=MESSAGE,
            kms_key_arn=key.key_arn,
            cross_region_config=cfn.GuardrailCrossRegionConfigProperty(
                guardrail_profile_arn=f"arn:aws:bedrock:{stack.region}:{stack.account}:guardrail-profile/{PROFILE}"
            ),
            content_policy_config=cfn.ContentPolicyConfigProperty(
                content_filters_tier_config=cfn.ContentFiltersTierConfigProperty(
                    tier_name="STANDARD"
                ),
                filters_config=[
                    cfn.ContentFilterConfigProperty(
                        type=t,
                        input_strength=i,
                        output_strength=o,
                        input_action="BLOCK",
                        input_enabled=True,
                        output_action="BLOCK" if o != "NONE" else None,
                        output_enabled=o != "NONE",
                    )
                    for t, i, o in FILTERS
                ],
            ),
            topic_policy_config=cfn.TopicPolicyConfigProperty(
                topics_tier_config=cfn.TopicsTierConfigProperty(tier_name="STANDARD"),
                topics_config=[
                    cfn.TopicConfigProperty(
                        name=n,
                        definition=defn,
                        examples=ex,
                        type="DENY",
                        input_enabled=False,  # claimants may mention injuries and lawyers
                        output_action="BLOCK",
                        output_enabled=True,
                    )
                    for n, defn, ex in TOPICS
                ],
            ),
            sensitive_information_policy_config=cfn.SensitiveInformationPolicyConfigProperty(
                pii_entities_config=pii,
                regexes_config=[
                    cfn.RegexConfigProperty(
                        name="date_of_birth",
                        description="Date of birth written as MM/DD/YYYY",
                        pattern=DOB_REGEX,
                        action="BLOCK",
                        input_action="ANONYMIZE",
                        input_enabled=True,
                        output_action="BLOCK",
                        output_enabled=True,
                    )
                ],
            ),
            contextual_grounding_policy_config=cfn.ContextualGroundingPolicyConfigProperty(
                filters_config=[
                    cfn.ContextualGroundingFilterConfigProperty(
                        type="GROUNDING",
                        threshold=GROUNDING_THRESHOLD,
                        action="BLOCK",
                        enabled=True,
                    ),
                    cfn.ContextualGroundingFilterConfigProperty(
                        type="RELEVANCE",
                        threshold=RELEVANCE_THRESHOLD,
                        action="BLOCK",
                        enabled=True,
                    ),
                ]
            ),
            automated_reasoning_policy_config=cfn.AutomatedReasoningPolicyConfigProperty(
                policies=[ar_version_arn], confidence_threshold=AR_CONFIDENCE
            ),
        )
        guardrail.node.add_dependency(ar_version)

        cfg_hash = _config_hash(
            {
                "filters": FILTERS,
                "topics": TOPICS,
                "pii": [PII_BLOCKED_ON_OUTPUT, PII_ALWAYS_BLOCKED, DOB_REGEX],
                "thresholds": [GROUNDING_THRESHOLD, RELEVANCE_THRESHOLD],
                "ar": ar_hash,
                "ar_confidence": AR_CONFIDENCE,
                "tier": "STANDARD",
                "profile": PROFILE,
                "key": key.node.id,
                "message": MESSAGE,
            }
        )
        version = bedrock.CfnGuardrailVersion(
            self,
            f"Version{cfg_hash}",
            guardrail_identifier=guardrail.attr_guardrail_id,
            description="Immutable snapshot used by the runtimes",
        )
        self.guardrail_id: str = guardrail.attr_guardrail_id
        self.guardrail_arn: str = guardrail.attr_guardrail_arn
        self.version: str = version.attr_version
        self._key = key

    def grant_apply(self, role: iam.IRole) -> None:
        """Least privilege for one runtime role: ApplyGuardrail on this guardrail and the guardrail
        profile only, plus decrypt for the guardrail's CMK through Bedrock only."""
        stack = cdk.Stack.of(self)
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="ApplyGuardrail",
                actions=["bedrock:ApplyGuardrail"],
                resources=[
                    self.guardrail_arn,
                    *[
                        f"arn:aws:bedrock:{r}:{stack.account}:guardrail-profile/{PROFILE}"
                        for r in PROFILE_REGIONS
                    ],
                ],
            )
        )
        role.add_to_principal_policy(
            iam.PolicyStatement(
                sid="GuardrailKey",
                actions=["kms:Decrypt", "kms:DescribeKey"],
                resources=[self._key.key_arn],
                conditions={
                    "StringEquals": {"kms:ViaService": f"bedrock.{stack.region}.amazonaws.com"}
                },
            )
        )
