# System card: ClaimCouncil

## What it is for
A proof of concept that adjudicates **synthetic** homeowners (HO-3) claims: it proposes approve,
partial, deny or escalate, computes a payout with code, and pays small clean claims when allowed to.
**Not for real claims, real people or real money.**

## Who decides what
| Question | Decided by |
|---|---|
| Is the loss in the policy period; is the cause excluded; what do sublimits and limits allow | Code, from the claim and policy |
| Is a cause that is not excluded covered | Coverage model, from retrieved clauses (a human if it says "excluded" or is unsure) |
| Fraud score | Rules set a floor; the model may only raise it, by at most 0.30 |
| Payout | Code |
| Outcome | Code (`rules.py`); the Adjudicator model only proposes |
| Does the account match the cause on the form | Intake model; a mismatch can only send the claim to a person (ADR 0011) |
| Payment | Payment tool, under Cedar and the autonomy setting; a senior adjuster above the limits |

## Models
Listed with prices in `config/models.yaml` (Claude Haiku 4.5 for workers, Claude Sonnet 4.6 for the
adjudicator and the eval judge, Titan Text Embeddings v2 for retrieval), called through Amazon
Bedrock. None is trained or fine-tuned here. Each decision record names the model ids and the hashes
of the files holding the prompts and rules.

## Data
Seeded synthetic policies, claims and policy wording. No real personal data.

## Evaluation and its limits
See `docs/evaluation.md`. 40 golden claims whose labels come from code written by the same author as
the rules, so agreement shows consistency more than correctness; there is no independently labelled
holdout. One judge model. Live results are one run per case. The counterfactual check covers four
names and four states and is not a fairness audit; its live mode has not been run.

## Human oversight
A senior adjuster approves or rejects escalated claims. Autonomy is set per cause of loss
(`shadow`, `recommend`, `auto`) with a kill switch (`scripts/autonomy.py`, ADR 0010). There is no
reviewer work queue, second approver or appeal path.

## Known failure modes
- A mislabelled cause of loss is caught only if Intake or Coverage notices it; neither has been
  measured on this.
- The output guardrail has flagged ordinary fraud discussion as misconduct, sending benign claims to
  a human.
- Claimant-declared values drive payout and fraud score; no evidence is read.
