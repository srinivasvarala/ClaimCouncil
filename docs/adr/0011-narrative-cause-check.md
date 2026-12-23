# ADR 0011: A story that contradicts the form goes to a person

Status: built, deployed and measured live once (2026-12-23).

## Live result
On `evals/datasets/hard_narratives.jsonl`, Intake alone read a different cause from the form on 13 of
15 cases that needed a person and on 1 of 9 honest controls. The Coverage model caught the mislabelled
cases too, so the check is a second line rather than the only one. One self-contradicting story (H-14)
passed both and was approved. One run per case, cases written by the author.

## Context
The golden claims are settled entirely by structured fields: with every model removed, the rules get
40 of 40 decisions and payouts right. The one thing code cannot check is whether the claimant's own
account agrees with the cause of loss on the form. A flood filed as a burst pipe rested on the
Coverage model alone. Intake already read a cause from the narrative, but it was only audited.

## Decision
- A payable claim whose narrative describes a different cause than the form is `ESCALATE`
  (`narrative_cause_mismatch`), with the computed payout kept for the reviewer.
- A payable claim whose narrative produced no reading (invalid model output) is also `ESCALATE`
  (`narrative_not_checked`). The step used to fail open.
- Intake may answer `unclear`, which changes nothing, so it is not forced to guess.
- The intake prompt no longer shows the form's cause, so the reading is independent of it.
- The check can only remove a claim from automatic payment. It never changes a `DENY` or an amount.
- The reason code is hidden from claimants, like the other anti-abuse reasons.
- The review card (staff only) now carries the account, both causes, the Coverage model's reasoning,
  the cited clause text and the fraud signals.

## Limits
- The live measurement is one run on 24 author-written cases; it says nothing about rates in practice.
  `evals/datasets/hard_narratives.jsonl`; `make bakeoff ARGS="--dataset hard"` measures it (paid).
- A narrative written to agree with a false form passes. So does a manipulated Intake model.
- A denial stays a denial when the story suggests a covered cause.
- A reviewer who approves pays the amount computed for the cause on the form.
- Replaying an older record under these rules can differ: its reading was made with the form shown.
