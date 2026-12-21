"""The CLI over the real request path (Cedar, tool Lambdas on moto) with scripted models."""

import io

from ui.backends import OfflineBackend
from ui.cli import execute, repl, run_demo
from ui.session import Session

SENTINEL = "SENTINEL-NARRATIVE-the-pipe-burst-and-ruined-the-kitchen"


def run(world, lines):
    out = io.StringIO()
    s = Session(OfflineBackend())
    repl(s, lines, out)
    return s, out.getvalue()


def test_demo_runs_all_five_scenarios_with_the_refusals(world):
    out = io.StringIO()
    assert run_demo(Session(OfflineBackend()), out) == 0
    text = out.getvalue()
    assert text.count("PASS") == 5 and "FAIL" not in text and "NOT REFUSED" not in text
    assert text.count("refused (good)") == 6  # claimant and adjuster, on the 3 paused scenarios


def test_only_a_senior_adjuster_resumes_and_nothing_is_paid_before(world):
    _s, text = run(
        world,
        [
            "file suspicious_theft",
            "resume C-1003 approve",  # as claimant
            "role adjuster",
            "resume C-1003 approve",
            "role senior",
            "resume C-1003 approve looks fine",
        ],
    )
    lines = [ln for ln in text.splitlines() if "REFUSED" in ln]
    assert len(lines) == 2 and all("not allowed" in ln for ln in lines)
    assert "outcome=PAID paid=$2,990" in text
    assert "outcome=None paid=-" in text.split("REFUSED")[0]  # not paid while pending


def test_reject_pays_nothing(world):
    _s, text = run(world, ["file suspicious_theft", "role senior", "resume C-1003 reject"])
    assert "outcome=REJECTED paid=-" in text


def test_trace_letter_feedback_and_pending(world):
    _s, text = run(
        world,
        ["file burst_pipe_covered", "trace", "letter", "feedback C-1001 down slow", "pending"],
    )
    assert "intake" in text and "pay_or_close" in text
    assert "recorded" in text and "(none)" in text


def test_feedback_on_another_claimants_thread_is_refused_and_bad_input_is_handled(world):
    _s, text = run(
        world,
        [
            "feedback nope up",  # unknown thread
            "feedback C-1001 sideways",  # usage
            "file no-such-claim",
            "role janitor",
            "bogus",
            "fnol /no/such/file.json",
        ],
    )
    assert "not_found" in text or "No such claim thread" in text
    assert "usage: feedback" in text and "unknown command" in text
    assert "bad arguments" in text


def test_the_claim_description_is_never_printed(world, tmp_path):
    from evals.harness import scenario_claim

    base = scenario_claim("wrong_math_limit")
    path = tmp_path / "fnol.json"
    path.write_text(
        f'{{"policy_id": "{base.policy_id}", "loss_type": "{base.loss_type}", "property_type": "{base.property_type}", "loss_date": "2026-11-20", '
        f'"claimed_amount": 300000, "description": "{SENTINEL}"}}'
    )
    s, text = run(world, [f"fnol {path}", "trace", "letter"])
    assert SENTINEL not in text and "status=" in text
    assert SENTINEL not in str(s.history)


def test_an_invalid_fnol_is_reported_by_field_without_sending(world, tmp_path):
    path = tmp_path / "bad.json"
    path.write_text('{"policy_id": "x", "loss_type": "meteor", "claimed_amount": 0}')
    s, text = run(world, [f"fnol {path}"])
    assert "invalid FNOL" in text and s.history == []


def test_execute_quits(world):
    s = Session(OfflineBackend())
    assert execute(s, "quit", io.StringIO()) is False
