# ADR 0007: UI sign-in and feedback on the trace

Status: built; the CLI and the `feedback` action verified live (2026-12-21, session 10); the Streamlit
app was clicked through live once on 2026-12-22 (session 13).

## Context
Spec FR-11 asks for a CLI and a Streamlit UI that file claims, show the live trace, run human
approvals as a senior adjuster (and show everyone else refused) and capture thumbs up/down that is
"stored on the trace" (spec 4.9). The intent doc says a simple Streamlit app is enough, and the
project rule is no always-on compute.

## Decisions (owner chose each)
1. **Sign-in: temporary Cognito users with the password flow**, as `scripts/demo.py` does. A session
   creates one user per role (claimant, adjuster, senior adjuster) with random passwords that live in
   memory only, points the five seeded scenario claims at the temporary claimant, and on exit
   restores the claims, deletes the claims it created and deletes the users. Hosted login (PKCE) was
   rejected for now: the real login page adds redirect and state handling for little portfolio value,
   and a role switcher is what shows the refusal behaviour. The Cognito UI client already allows
   hosted login at `http://localhost:8501/` if it is wanted later. Cost: it needs the owner's AWS
   admin credentials, so it is a local demo tool and not a user-facing login.
2. **Feedback: a new Runtime action `feedback`** that emits a `claim.feedback` span (claim id, session
   id, `up`/`down`, a reason code, the caller's role) under the request root, in the same runtime log
   group as the claim's other spans, plus two dashboard widgets. No new AWS resource and no free
   text: the reason is a fixed enum and the request model is `extra="forbid"`. The caller must be able
   to read the claim (the gateway's `get_claim` decides), so a claimant cannot vote on another
   claimant's claim. Rejected: a local log line (not on the trace or in CloudWatch) and a DynamoDB
   table (a new resource, not on the trace).
3. **Runs locally against the deployed stack.** `make ui` (Streamlit, localhost:8501, asks before it
   starts live), `make ui-offline` (scripted models on moto, free), `make cli ARGS=...`. The `ui`
   dependency group is local only; the agent images export only the `agents` group.
4. **Logic is plain functions** (`ui/client.py`, `ui/session.py`, `ui/backends.py`), shared by the CLI
   and the app and unit-tested; `ui/app.py` only renders. The offline backend runs the real request
   path (`handle`, Cedar, the tool Lambdas on moto) with scripted models.

## Safety properties (tested)
- The only calls the UI makes are `adjudicate`, `resume` and `feedback`. It never calls the gateway,
  a tool or `issue_payment`; an approval goes only through `resume`, which the Runtime limits to
  senior adjusters and Cedar checks again. A claimant or ordinary adjuster is refused (`forbidden`)
  and nothing is paid.
- Claim text is sent once, as `fnol.description` (spotlighted server-side by intake), and is never
  printed, logged or stored by the client. The trace view takes the response audit trail through
  `safe_attrs`, so long strings cannot render. The reviewer note is stored with the approval and
  never displayed.
- Feedback never changes a claim or a payment.

## Known limits
- The scripted offline models ignore claim text, so an offline FNOL runs as the seeded claim that
  shares its policy.
- The session's temporary users exist only while it runs; if the process is killed hard, run
  `make seed APPLY=1` and delete users named `demo-ui-*@example.invalid`.
- Redaction is by group: staff (adjuster, senior adjuster, siu) see fraud scores and the review card.
  That is a deliberate policy, not a leak, but a staff token is the only thing separating the two views.

## Live verification (session 10)
`ui.cli demo` against the deployed stack passed 5/5, with the claimant and the adjuster refused on all three paused claims and the senior adjuster's decisions the only path to money. Five `claim.feedback` spans appeared in the runtime log group with the expected attributes, and the temporary users were gone afterwards. Side effect: each CLI call uses its own runtime session, so one claim produces several sessions, which dilutes online evaluation (`evaluation.md` 2.4b).

## History: a leak found by the first live run, fixed the same day
The first live run showed the Runtime returned the review card (fraud score, adjudicator rationale),
the fraud numbers in the audit trail and the fraud reason codes to whoever filed the claim; the UI
only hid them client-side. `redact_for` now removes them for anyone who is not staff, and a
read-only `status` action lets staff fetch the full view of a thread they may read. The UI keeps
the claimant's and the staff views apart, so switching roles cannot mix them. Deployed, and checked
live: the claimant's trace had a blank fraud row, the adjuster's showed the score.
