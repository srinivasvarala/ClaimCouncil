"""Command-line client (spec FR-11): `uv run python -m ui.cli [--offline] [--script FILE | demo]`.

A claim thread lives only as long as the session's temporary users, so the CLI is a small shell:
commands come from the terminal (or `--script`, or stdin) and share one session. `demo` runs the
five scenarios end to end, including the refusals, and grades them like `make demo`.

Commands:  scenarios | role <claimant|adjuster|senior> | file <claim-id|scenario> | fnol <json-file>
           mislabelled | pending | review [thread] | resume <thread> <approve|reject> [note]
           trace [thread] | letter [thread] | feedback <thread> <up|down> [reason]
           demo | help | quit
Output is ids, codes and amounts. The claim description is printed only by `review`, which shows a
staff role the card the server withholds from claimants.
"""

import argparse
import contextlib
import json
import sys
from collections.abc import Callable, Iterable
from contextlib import ExitStack
from datetime import date, timedelta
from pathlib import Path
from typing import Any, TextIO

from ui.backends import Backend, open_offline, scenarios
from ui.client import (
    FEEDBACK_REASONS,
    MISMATCH_DEMO,
    ROLES,
    FnolError,
    TraceRow,
    card_sections,
    error_message,
    letter_text,
    money,
    printable,
    review_card,
    summarize,
    trace_rows,
)
from ui.session import Session

HELP = __doc__.split("Commands:")[1].split("Output is")[0].rstrip() if __doc__ else ""
COST_NOTE = (
    "LIVE mode: every claim runs real Bedrock models in the deployed stack (about 2-5 cents per "
    "claim, about $0.15 for `demo`). Temporary users are created and deleted for this session."
)


def _show(out: TextIO, s: Session, resp: dict[str, Any], who: str | None = None) -> None:
    sm = summarize(resp)
    if sm.error:
        out.write(f"  [{who or s.role}] REFUSED/ERROR: {sm.error} - {error_message(sm.error)}\n")
        return
    out.write(
        f"  thread={sm.thread_id} claim={sm.claim_id} status={sm.status} decision={sm.decision} "
        f"payout={money(sm.payout)} outcome={sm.outcome} paid={money(sm.paid)}\n"
    )
    if sm.citations:
        out.write(f"  citations: {', '.join(sm.citations)}\n")
    if sm.flags:
        out.write(f"  guardrail flags: {', '.join(sm.flags)}\n")
    if sm.pending:
        out.write("  PENDING REVIEW: a senior_adjuster must `resume` this thread.\n")


def _trace(out: TextIO, rows: list[TraceRow]) -> None:
    out.writelines(f"  {r.step:>2}. {r.node:<14} {r.kind:<18} {r.text()}\n" for r in rows)


def _thread(s: Session, arg: list[str]) -> str | None:
    if arg:
        return arg[0]
    return next(reversed(s.threads), None)


def run_demo(s: Session, out: TextIO) -> int:
    """The five scenarios through the session; grades like `make demo`. Returns failures."""
    from evals.agents_eval import grade, load_cases, resume_approves

    failures = 0
    by_claim = {c["claim_id"]: c for c in load_cases() if c["kind"] == "scenario"}
    for sc in scenarios():
        case = by_claim[sc.claim_id]
        out.write(f"\n== {sc.title} ({sc.claim_id})\n")
        s.set_role("claimant")
        first = s.file_claim(sc.claim_id)
        _show(out, s, first)
        final = None
        if first.get("status") == "pending_review":
            tid = first["thread_id"]
            for who in ("claimant", "adjuster"):  # these must be refused
                got = s.resume(tid, True, role=who)  # type: ignore[arg-type]
                refused = got.get("error") == "forbidden"
                out.write(
                    f"  {who} tries to approve -> {'refused (good)' if refused else 'NOT REFUSED'}\n"
                )
                failures += not refused
            final = s.resume(tid, resume_approves(case), role="senior")
            out.write(f"  senior {'approves' if resume_approves(case) else 'rejects'}:\n")
            _show(out, s, final, "senior")
        s.feedback((final or first).get("thread_id", ""), "up")
        bad = grade(case, first, final)
        failures += bool(bad)
        out.write(f"  {'PASS' if not bad else 'FAIL ' + '; '.join(bad)}\n")
    out.write(f"\ndemo: {'all passed' if not failures else f'{failures} failure(s)'}\n")
    return failures


def execute(s: Session, line: str, out: TextIO) -> bool:
    """Run one command; False means quit. Errors are printed, never raised, so a script goes on."""
    parts = line.strip().split()
    if not parts or parts[0].startswith("#"):
        return True
    cmd, arg = parts[0].lower(), parts[1:]
    try:
        if cmd in ("quit", "exit"):
            return False
        if cmd == "help":
            out.write(HELP + "\n")
        elif cmd == "scenarios":
            out.writelines(f"  {sc.id:<22} {sc.claim_id}  {sc.title}\n" for sc in scenarios())
        elif cmd == "role":
            s.set_role(arg[0] if arg else "")
            out.write(f"  acting as {s.role}\n")
        elif cmd == "file":
            target = next((sc.claim_id for sc in scenarios() if sc.id == (arg or [""])[0]), None)
            _show(out, s, s.file_claim(target or arg[0]))
        elif cmd == "mislabelled":
            when = date.today() - timedelta(days=7)
            _show(out, s, s.file_fnol({**MISMATCH_DEMO, "loss_date": when}))
        elif cmd == "review":
            tid = _thread(s, arg)
            card = review_card(s.view(tid or ""))
            if not card:
                out.write("  nothing to review for this role (switch to adjuster or senior)\n")
            else:
                out.writelines(
                    f"  {heading}:\n    {printable(text)}\n"
                    for heading, text in card_sections(card)
                )
        elif cmd == "fnol":
            form = json.loads(Path(arg[0]).read_text())
            _show(out, s, s.file_fnol(form))
        elif cmd == "pending":
            out.writelines(f"  {t}\n" for t in s.pending() or ["(none)"])
        elif cmd == "resume":
            if len(arg) < 2 or arg[1] not in ("approve", "reject"):
                out.write("  usage: resume <thread> <approve|reject> [note]\n")
            else:
                _show(out, s, s.resume(arg[0], arg[1] == "approve", " ".join(arg[2:]) or None))
        elif cmd in ("trace", "letter"):
            tid = _thread(s, arg)
            resp = s.view(tid or "")
            if not resp:
                out.write("  no such thread in this session\n")
            elif cmd == "trace":
                _trace(out, trace_rows(resp))
            else:
                out.write((letter_text(resp) or "  (no letter yet)") + "\n")
                card = review_card(resp)
                if card and s.role != "claimant":
                    out.write(f"  review: payout {money(card.get('payout'))}\n")
        elif cmd == "feedback":
            reason = arg[2] if len(arg) > 2 else None
            if (
                len(arg) < 2
                or arg[1] not in ("up", "down")
                or (reason and reason not in FEEDBACK_REASONS)
            ):
                out.write(f"  usage: feedback <thread> <up|down> [{'|'.join(FEEDBACK_REASONS)}]\n")
            else:
                got = s.feedback(arg[0], arg[1], reason)
                out.write(
                    f"  {got.get('status')}{': ' + error_message(got.get('error')) if got.get('error') else ''}\n"
                )
        elif cmd == "demo":
            run_demo(s, out)
        else:
            out.write(f"  unknown command {cmd!r}; try help\n")
    except FnolError as exc:
        out.write("  invalid FNOL: " + "; ".join(exc.fields) + "\n")
    except (IndexError, OSError, ValueError) as exc:
        out.write(f"  {type(exc).__name__}: bad arguments or file ({cmd})\n")  # never the message
    return True


def repl(
    s: Session, lines: Iterable[str], out: TextIO, prompt: Callable[[], str] | None = None
) -> None:
    for line in lines:
        if prompt:
            out.write(prompt())
        if not execute(s, line, out):
            break


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ClaimCouncil CLI")
    ap.add_argument(
        "commands", nargs="*", help="one command, e.g. `demo` or `file burst_pipe_covered`"
    )
    ap.add_argument("--offline", action="store_true", help="scripted models on moto: free, no AWS")
    ap.add_argument("--script", help="file of commands, one per line")
    ap.add_argument("--yes", action="store_true", help="skip the live-mode cost confirmation")
    args = ap.parse_args(argv)
    out = sys.stdout

    with ExitStack() as stack:
        backend: Backend
        if args.offline:
            backend = stack.enter_context(contextlib.closing(open_offline()))
        else:
            out.write(COST_NOTE + "\n")
            if not args.yes and input("Continue? [y/N] ").strip().lower() != "y":
                return 1
            from scripts.live import arm_deadline
            from ui.backends import LiveBackend

            arm_deadline(30 * 60)  # cleanup (restore claims, delete users) still runs on expiry
            backend = stack.enter_context(LiveBackend())
        out.write(f"backend: {backend.label}; roles: {', '.join(ROLES)}\n")
        s = Session(backend)
        if args.script:
            repl(s, Path(args.script).read_text().splitlines(), out)
        elif args.commands:
            execute(s, " ".join(args.commands), out)
        else:
            tty = sys.stdin.isatty()
            repl(s, (ln for ln in sys.stdin), out, (lambda: f"[{s.role}]> ") if tty else None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
