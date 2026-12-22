"""Verify that `make destroy` left nothing behind (spec NFR-3). READ-ONLY: it only lists.

    uv run python -m scripts.verify_teardown            # exit 0 clean, 1 leftovers, 2 could not check

It looks three ways, because no single one is complete:
  1. the Resource Groups Tagging API (everything tagged project=claimcouncil, which CDK applies),
  2. CloudFormation (any ClaimCouncil-* stack not DELETE_COMPLETE),
  3. per-service probes by NAME, for what is untagged or created outside CloudFormation: AgentCore
     creates the runtime log groups itself, Transaction Search is an account setting, and the tagging
     API lags after a delete.
A probe that cannot run (no permission, unknown API) is reported as UNVERIFIED and fails the check:
"nothing found" must never mean "could not look".

Deliberately kept (reported, never failing): the CDK bootstrap stack `CDKToolkit` and its resources
(tagged project=claimcouncil by `make bootstrap`), KMS keys and secrets already scheduled for
deletion, and the Cohere Rerank Marketplace agreement (cannot be listed through an API; usage-based,
no charge unless used).
"""

import argparse
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import boto3

from agents.shared import config

NAME = "claimcouncil"  # matched case-insensitively inside resource names
TAG = {"Key": "project", "Values": ["claimcouncil"]}
KEPT_STACKS = {"CDKToolkit"}
TS_POLICY = "ClaimCouncilTransactionSearch"
DONE = {"DELETE_COMPLETE"}


@dataclass(frozen=True)
class Finding:
    kind: str
    name: str
    note: str = ""


@dataclass
class Report:
    leftovers: list[Finding] = field(default_factory=list)
    kept: list[Finding] = field(default_factory=list)
    unverified: list[tuple[str, str]] = field(default_factory=list)  # (probe, error class)

    @property
    def exit_code(self) -> int:
        return 1 if self.leftovers else 2 if self.unverified else 0


Probe = Callable[[Any], tuple[list[Finding], list[Finding]]]  # clients -> (leftovers, kept)


def matches(name: str) -> bool:
    return NAME in name.lower()


def paged(
    call: Callable[..., dict], items: str, *, token: str, out: str, **kw: Any
) -> Iterator[Any]:
    """Yield every item of a paginated list call (`token` is the request key, `out` the response key)."""
    extra: dict[str, Any] = {}
    while True:
        page = call(**kw, **extra)
        yield from page.get(items) or []
        if not page.get(out):
            return
        extra = {token: page[out]}


# --- probes ---------------------------------------------------------------------------------------
def tagged(c: Any) -> tuple[list[Finding], list[Finding]]:
    left: list[Finding] = []
    kept: list[Finding] = []
    for m in paged(
        c.tagging.get_resources,
        "ResourceTagMappingList",
        token="PaginationToken",
        out="PaginationToken",
        TagFilters=[TAG],
    ):
        tags = {t["Key"]: t["Value"] for t in m.get("Tags", [])}
        arn = m["ResourceARN"]
        bootstrap = (
            tags.get("aws:cloudformation:stack-name") in KEPT_STACKS or "cdk-hnb659fds" in arn
        )
        (kept if bootstrap else left).append(
            Finding("tagged resource", arn, "CDK bootstrap" if bootstrap else "")
        )
    return left, kept


def stacks(c: Any) -> tuple[list[Finding], list[Finding]]:
    left = [
        Finding("CloudFormation stack", s["StackName"], s["StackStatus"])
        for s in paged(c.cfn.list_stacks, "StackSummaries", token="NextToken", out="NextToken")
        if s["StackStatus"] not in DONE and s["StackName"].startswith("ClaimCouncil-")
    ]
    kept = [
        Finding("CloudFormation stack", s["StackName"], "kept: CDK bootstrap")
        for s in paged(c.cfn.list_stacks, "StackSummaries", token="NextToken", out="NextToken")
        if s["StackStatus"] not in DONE and s["StackName"] in KEPT_STACKS
    ]
    return left, kept


def transaction_search(c: Any) -> tuple[list[Finding], list[Finding]]:
    left = []
    if c.xray.get_trace_segment_destination().get("Destination") == "CloudWatchLogs":
        left.append(
            Finding(
                "account setting",
                "Transaction Search is ON",
                "run: python -m scripts.transaction_search --off",
            )
        )
    if any(
        p["policyName"] == TS_POLICY
        for p in c.logs.describe_resource_policies().get("resourcePolicies", [])
    ):
        left.append(Finding("logs resource policy", TS_POLICY))
    return left, []


def log_groups(c: Any) -> tuple[list[Finding], list[Finding]]:
    left: dict[str, Finding] = {}
    runtime = "/aws/bedrock-agentcore/runtimes/claimcouncil"
    for prefix in (runtime, "/claimcouncil", "/aws/lambda/ClaimCouncil", "/aws/vendedlogs"):
        for g in paged(
            c.logs.describe_log_groups,
            "logGroups",
            token="nextToken",
            out="nextToken",
            logGroupNamePrefix=prefix,
        ):
            name = g["logGroupName"]
            if matches(name):
                note = "AgentCore creates this itself; delete by hand" if prefix == runtime else ""
                left[name] = Finding("log group", name, note)
    return list(left.values()), []


def iam_roles(c: Any) -> tuple[list[Finding], list[Finding]]:
    out = [
        Finding("IAM role", r["RoleName"])
        for r in paged(c.iam.list_roles, "Roles", token="Marker", out="Marker")
        if matches(r["RoleName"]) and "cdk-hnb659fds" not in r["RoleName"]
    ]
    return out, []


def by_name(
    kind: str, call: Callable[..., dict], items: str, keys: tuple[str, ...], **page: Any
) -> Callable[[Any], tuple[list[Finding], list[Finding]]]:
    def probe(_c: Any) -> tuple[list[Finding], list[Finding]]:
        out = []
        for it in paged(call, items, **page):
            vals = (
                [it[k] for k in keys if isinstance(it.get(k), str)]
                if isinstance(it, dict)
                else [it]
            )
            if any(matches(v) for v in vals):
                out.append(Finding(kind, vals[0]))
        return out, []

    return probe


def kms(c: Any) -> tuple[list[Finding], list[Finding]]:
    left: list[Finding] = []
    kept: list[Finding] = []
    for a in paged(c.kms.list_aliases, "Aliases", token="Marker", out="NextMarker"):
        if a["AliasName"].lower().startswith("alias/claimcouncil") and a.get("TargetKeyId"):
            state = c.kms.describe_key(KeyId=a["TargetKeyId"])["KeyMetadata"]["KeyState"]
            (kept if state == "PendingDeletion" else left).append(
                Finding("KMS key", a["AliasName"], state)
            )
    return left, kept


def rds(c: Any) -> tuple[list[Finding], list[Finding]]:
    out = [
        Finding("Aurora cluster", d["DBClusterIdentifier"])
        for d in paged(c.rds.describe_db_clusters, "DBClusters", token="Marker", out="Marker")
        if matches(d["DBClusterIdentifier"])
        or any(t["Key"] == "project" and t["Value"] == NAME for t in d.get("TagList", []))
    ]
    return out, []


def buckets(c: Any) -> tuple[list[Finding], list[Finding]]:
    return [
        Finding("S3 bucket", b["Name"])
        for b in c.s3.list_buckets().get("Buckets", [])
        if matches(b["Name"])
    ], []


def tables(c: Any) -> tuple[list[Finding], list[Finding]]:
    return [
        Finding("DynamoDB table", t)
        for t in paged(
            c.ddb.list_tables,
            "TableNames",
            token="ExclusiveStartTableName",
            out="LastEvaluatedTableName",
        )
        if matches(t)
    ], []


def probes(c: Any) -> dict[str, Probe]:
    return {
        "tagged resources": tagged,
        "cloudformation stacks": stacks,
        "transaction search": transaction_search,
        "log groups": log_groups,
        "dynamodb tables": tables,
        "s3 buckets": buckets,
        "aurora clusters": rds,
        "kms keys": kms,
        "iam roles": iam_roles,
        "lambda functions": by_name(
            "Lambda function",
            c.lam.list_functions,
            "Functions",
            ("FunctionName",),
            token="Marker",
            out="NextMarker",
        ),
        "cognito user pools": by_name(
            "Cognito user pool",
            c.cognito.list_user_pools,
            "UserPools",
            ("Name",),
            token="NextToken",
            out="NextToken",
            MaxResults=60,
        ),
        "secrets": by_name(
            "secret",
            c.secrets.list_secrets,
            "SecretList",
            ("Name",),
            token="NextToken",
            out="NextToken",
        ),
        "agentcore runtimes": by_name(
            "AgentCore runtime",
            c.agentcore.list_agent_runtimes,
            "agentRuntimes",
            ("agentRuntimeName",),
            token="nextToken",
            out="nextToken",
        ),
        "agentcore gateways": by_name(
            "AgentCore gateway",
            c.agentcore.list_gateways,
            "items",
            ("name",),
            token="nextToken",
            out="nextToken",
        ),
        "agentcore memories": by_name(
            "AgentCore memory",
            c.agentcore.list_memories,
            "memories",
            ("id", "name"),
            token="nextToken",
            out="nextToken",
        ),
        "agentcore credential providers": by_name(
            "AgentCore credential provider",
            c.agentcore.list_oauth2_credential_providers,
            "credentialProviders",
            ("name",),
            token="nextToken",
            out="nextToken",
        ),
        "agentcore policy engines": by_name(
            "AgentCore policy engine",
            c.agentcore.list_policy_engines,
            "policyEngines",
            ("name",),
            token="nextToken",
            out="nextToken",
        ),
        "agentcore evaluators": by_name(
            "AgentCore evaluator",
            c.agentcore.list_evaluators,
            "evaluators",
            ("evaluatorName",),
            token="nextToken",
            out="nextToken",
        ),
        "agentcore online evaluations": by_name(
            "AgentCore online evaluation",
            c.agentcore.list_online_evaluation_configs,
            "onlineEvaluationConfigs",
            ("onlineEvaluationConfigName",),
            token="nextToken",
            out="nextToken",
        ),
        "bedrock guardrails": by_name(
            "Bedrock guardrail",
            c.bedrock.list_guardrails,
            "guardrails",
            ("name",),
            token="nextToken",
            out="nextToken",
        ),
        "bedrock knowledge bases": by_name(
            "Bedrock knowledge base",
            c.bedrock_agent.list_knowledge_bases,
            "knowledgeBaseSummaries",
            ("name",),
            token="nextToken",
            out="nextToken",
        ),
        "dashboards": by_name(
            "CloudWatch dashboard",
            c.cloudwatch.list_dashboards,
            "DashboardEntries",
            ("DashboardName",),
            token="NextToken",
            out="NextToken",
        ),
    }


def run(clients: Any, only: set[str] | None = None) -> Report:
    report = Report()
    for name, probe in probes(clients).items():
        if only and name not in only:
            continue
        try:
            left, kept = probe(clients)
        except Exception as exc:  # noqa: BLE001 - an unreadable probe is a result, not a crash
            report.unverified.append((name, type(exc).__name__))
            continue
        report.leftovers += left
        report.kept += kept
    return report


def make_clients(region: str) -> Any:
    s = boto3.Session(region_name=region)
    names = {
        "tagging": "resourcegroupstaggingapi",
        "cfn": "cloudformation",
        "xray": "xray",
        "logs": "logs",
        "ddb": "dynamodb",
        "s3": "s3",
        "rds": "rds",
        "kms": "kms",
        "lam": "lambda",
        "cognito": "cognito-idp",
        "secrets": "secretsmanager",
        "agentcore": "bedrock-agentcore-control",
        "bedrock": "bedrock",
        "bedrock_agent": "bedrock-agent",
        "cloudwatch": "cloudwatch",
        "iam": "iam",
    }
    ns = type("Clients", (), {})()
    for attr, svc in names.items():
        setattr(ns, attr, s.client(svc))  # type: ignore[call-overload]
    return ns


def render(report: Report, out: Any = sys.stdout) -> None:
    for title, items in (
        ("LEFTOVERS (destroy did not remove these)", report.leftovers),
        ("kept on purpose", report.kept),
    ):
        if items:
            print(f"\n{title}:", file=out)
            for f in sorted(items, key=lambda f: (f.kind, f.name)):
                print(f"  - {f.kind}: {f.name}" + (f"  [{f.note}]" if f.note else ""), file=out)
    if report.unverified:
        print("\nUNVERIFIED (could not check, so this is not a pass):", file=out)
        for probe, err in report.unverified:
            print(f"  - {probe}: {err}", file=out)
    print(
        "\nNote: the Cohere Rerank 3.5 Marketplace agreement cannot be listed here; it is usage-based and costs nothing unused.",
        file=out,
    )
    print(
        {
            0: "CLEAN: nothing left.",
            1: "NOT CLEAN: leftovers above.",
            2: "INCONCLUSIVE: some checks could not run.",
        }[report.exit_code],
        file=out,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="scripts.verify_teardown",
        description="List what `make destroy` left behind (read-only).",
    )
    ap.add_argument("--only", help="comma-separated probe names (default: all)")
    args = ap.parse_args(argv)
    report = run(
        make_clients(config.region()), set(filter(None, (args.only or "").split(","))) or None
    )
    render(report)
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
