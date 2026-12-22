"""The CI workflow keeps the gate promised in spec section 9 (criterion 6) and stays free to run."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CI = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())


def _runs() -> str:
    return "\n".join(s.get("run", "") for j in CI["jobs"].values() for s in j["steps"])


def test_the_gate_runs_every_check_the_spec_names():
    runs = _runs()
    for needle in (
        "ruff check",
        "ruff format --check",
        "mypy",
        "bandit",
        "pip-audit",
        "pytest",
        "evals.run",
        "cdk synth",
        "gitleaks",
    ):
        assert needle in runs, needle


def test_ci_runs_on_main_and_pull_requests_with_read_only_permissions_and_no_aws():
    on = CI.get("on") or CI[True]  # YAML 1.1 reads a bare `on` as True
    assert "pull_request" in on and on["push"]["branches"] == ["main"]
    assert CI["permissions"] == {"contents": "read"}
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert "aws-actions" not in text and "AWS_ACCESS_KEY_ID" not in text and "secrets." not in text


def test_the_secret_scan_reads_the_whole_history():
    scan = CI["jobs"]["secrets"]["steps"][0]
    assert scan["with"]["fetch-depth"] == 0


def test_the_precommit_hooks_match_the_ci_tools():
    cfg = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    hooks = {h["id"] for r in cfg["repos"] for h in r["hooks"]}
    assert {"gitleaks", "ruff", "ruff-format"} <= hooks


def test_the_only_accepted_advisory_is_the_documented_pillow_one_on_the_audit_step():
    steps = [s for j in CI["jobs"].values() for s in j["steps"] if "run" in s]
    ignores = [
        (s["run"].strip(), s["run"].count("--ignore-vuln"))
        for s in steps
        if "--ignore-vuln" in s["run"]
    ]
    assert ignores == [("uv run pip-audit --ignore-vuln GHSA-rr9w-vmjp-9cg9", 1)]
