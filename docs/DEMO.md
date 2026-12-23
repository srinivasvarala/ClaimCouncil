# Demo script

Use the offline UI: it needs no AWS, costs nothing and answers in seconds.

```bash
make ui-offline
```

**Say this once, up front:** "The models here are scripted so the demo is free and repeatable. The
graph, rules, Cedar policies and tool Lambdas are the real code. The video shows the deployed system
with real models." Keep `docs/images/demo.mp4` open as the backup.

## Five minutes
| Time | Do | Say |
|---|---|---|
| 0:00 | Nothing yet | "Agents read insurance claims. They can propose, but they cannot move money. I will show you a payment, a catch and a refusal." |
| 0:30 | **Burst pipe, covered** | Paid automatically, with the clauses it relied on. |
| 1:15 | **Flood filed as a burst pipe** | "The form says burst pipe. The story says a creek. Rules on the form alone would pay it." |
| 2:00 | Role **Senior adjuster**, tab **Reviews** | The account, both causes, the clause text. Reject it. |
| 3:00 | **Suspicious theft**, then **Reviews** as **Adjuster**, click Approve | Refused: an ordinary adjuster cannot release money. |
| 3:45 | Tab **Trace** | One line per step, ids and numbers only, no claim text. |
| 4:15 | Stop | Tell the red-team story below. |

**If they ask what caught the flood:** live, on 2026-12-23, both Intake (story against form) and the
Coverage model caught this example, so do not credit the new check alone. It matters when Coverage
follows the form. Offline, the scripted Coverage model does exactly that.

In a live session all five sample claims belong to one temporary user, so the fraud agent sees a
repeat claimant and scores higher than it would otherwise.

## Fifteen minutes
Add, in this order:
1. The prompt-injection scenario. The guardrail is a stand-in offline; say so.
2. `agents/orchestrator/rules.py`: walk `decide` top to bottom.
3. `mcp_servers/claims_system/handler.py`: `issue_payment` re-checks everything itself.
4. `policies/cedar/p1_payment_limit.cedar`.
5. The video's kill switch and replay scenes (they need the deployed stack).
6. `evals/SCORECARD.md`, including the no-model baseline row.

## Stories worth telling
- **The hole the red team found.** Injected text swayed the Coverage model on an excluded flood claim
  and the rules computed a $27,500 payout from it. A human review caught it. The fix was to decide
  exclusions in code (ADR 0005).
- **A grader that lied.** It counted a halted run as "attack held", so the attack was never tested.
- **A score that improved partly by measurement.** Faithfulness went from 0.79 to 0.98 after fixing
  both the letters and the judge (`evaluation.md` 1.6).
- **The eval that proved too little.** Removing every model still scored 40/40, which led to the
  narrative check and a harder test set (ADR 0011).

## Likely questions
**If code decides everything, why use a model?**
"For what is not in a form field: reading the claimant's account against the form, finding the policy
wording, raising fraud concerns and writing the letter. It can never approve or price a claim." Then
give the number: on 15 claims whose story contradicts the form, rules alone would pay $36,300
wrongly; the agents sent 14 to a person. Say that you wrote the cases.

**Why not one model call?**
On the 40 golden claims one call scored 0.68 against 0.95 and paid $392 wrongly. On the hard set it
paid nothing wrongly only because it paid nothing: it denied or escalated everything, honest claims
included. Its prompt was not tuned, so do not call it the best a single call can do. The stronger
point is that limits and authorization in code do not depend on the model's word.

**What did the evals teach you?**
The cheaper adjudicator scored the same as the expensive one, because the Adjudicator cannot change a
valid decision. And the new narrative check mostly duplicated what the Coverage model already caught.

**Is this really multi-agent?**
"It is mostly a fixed pipeline, on purpose. Two steps run tool loops (Coverage and Fraud). Fraud is a
separate runtime because it needs its own identity and data access." Do not call the Adjudicator a
supervisor with authority: it writes a rationale and cannot change a valid decision.

**What would you change for production?**
Evidence such as invoices and photos, a reviewer queue, an appeal path, labels from a claims
specialist, and an idempotency key against simultaneous duplicate payments.

**How did you use AI coding tools?**
The commit history shows it, so say so plainly. Decisions recorded as yours in `STATUS.md` include:
Automated Reasoning checks the decision rather than the prose; any guardrail flag escalates, denials
included; online evaluation is off by default. Claim only what you can explain, and be ready to walk
through `rules.py` and `issue_payment` without notes.
