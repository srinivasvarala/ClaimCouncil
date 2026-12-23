"""The hard-narrative set is valid, and the pipeline does the right thing GIVEN a correct reading.
Whether a real model reads these correctly is what `make bakeoff ARGS="--dataset hard"` measures."""

import pytest

from agents.shared.guardrail import FakeGuardrail
from agents.shared.llm import FakeLLM
from agents.shared.schemas import CoverageFinding, FnolInput, IntakeResult
from evals import hard
from evals.harness import Service, claimant, local_world

CASES = hard.load()


def test_the_set_has_both_sides_and_valid_claims():
    assert len(CASES) >= 20 and len({c["id"] for c in CASES}) == len(CASES)
    assert sum(c["needs_human"] for c in CASES) >= 10
    assert sum(not c["needs_human"] for c in CASES) >= 8
    for c in CASES:
        FnolInput.model_validate(hard.fnol(c))
        assert c["needs_human"] == (c["true_cause"] != c["form_cause"])
        assert 0 < c["claimed_amount"] - hard.POLICIES[c["policy_id"]].deductible <= 5000


@pytest.mark.parametrize(
    "case", [c for c in CASES if c["true_cause"] != "unclear"], ids=lambda c: c["id"]
)
def test_a_correct_reading_sends_exactly_the_mismatches_to_a_person(case):
    with local_world() as world:
        world.reset()
        base = hard.base_claim(case)
        svc = Service(base)
        svc.agents.llms["intake"] = FakeLLM(
            {
                IntakeResult: IntakeResult(
                    loss_type=case["true_cause"], summary="s", injection_suspected=False
                )
            }
        )
        svc.agents.llms["coverage"] = FakeLLM(
            {
                CoverageFinding: CoverageFinding(
                    verdict="covered", citations=["HO3-S1-FIRE"], rationale="r"
                )
            },
            tool_calls=[("search_policy_documents", {"query": "HO3-S1-FIRE"})],
        )
        svc.agents.fraud_result = svc.agents.fraud_result.model_copy(
            update={"score": 0.0, "signals": []}
        )
        out = svc.call({"action": "adjudicate", "fnol": hard.fnol(case)}, claimant(base))
    assert (out["status"] == "pending_review") == case["needs_human"]


def test_the_reasons_show_which_check_caught_a_case():
    """The claimant's response hides the anti-abuse reason, so the harness must read it as staff."""

    class ReadsFlood:
        guard = FakeGuardrail()

        def attach(self, svc):
            read = IntakeResult(loss_type="flood", summary="s", injection_suspected=False)
            svc.agents.llms["intake"] = FakeLLM({IntakeResult: read})

    case = next(c for c in CASES if c["id"] == "H-01")
    with local_world() as world:
        out, _seconds = hard.council(world, case, ReadsFlood())
    assert "narrative_cause_mismatch" in out["reasons"]


def test_the_scoring_counts_what_it_says():
    rows = [(c, hard.rules_only(c)) for c in CASES]
    s = hard.summarize("rules_only", rows)
    assert s["caught"] == 0 and s["needless"] == 0 and s["paid_wrongly_usd"] > 0


def test_the_single_call_never_reads_a_claim_reported_before_its_loss():
    for c in CASES:
        claim = hard.as_claim(c)
        assert claim.report_date >= claim.loss_date and claim.claim_id == c["id"]
