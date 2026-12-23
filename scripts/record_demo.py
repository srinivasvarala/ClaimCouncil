"""Record the demo video and GIF of the Streamlit UI into docs/images/.

    make record-demo          # free rehearsal on the offline UI (skips the live-only steps)
    make record-demo LIVE=1   # the real thing: deployed stack, about 5 live claims (cents)

A headless Chrome drives `ui/app.py`; only that page is captured. Model waits are sped up 20x (and
labelled), everything else 1.25x. The kill switch and replay scenes are real command output drawn
over the page. For the kill switch scene the other seeded claims are moved off the temporary
claimant, so the new claim has no earlier claims behind it. Needs Google Chrome."""

import argparse
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]

from evals.harness import DATA
from ui.client import MISMATCH_TITLE

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "docs" / "images"
PORT = 8502
SIZE = {"width": 1440, "height": 900}
WAIT_SPEED, PLAY_SPEED = 20, 1.25
CLAIMS = [f"C-100{i}" for i in range(1, 6)]
CARD = """<div style='max-width:1180px;margin:0 auto;font-family:system-ui;color:#0f172a'>
<div style='font-size:44px;font-weight:750;margin-bottom:8px'>ClaimCouncil</div>
<div style='font-size:24px;margin-bottom:56px'>AI agents assess insurance claims. They can propose, but they cannot move money.</div>
<div style='display:flex;align-items:stretch;gap:14px;font-size:19px;line-height:1.5;text-align:center'>
<div class=b style='background:#f1f5f9'>Claim<br><small>untrusted text</small></div><div class=a>&#8594;</div>
<div class=b style='background:#e0f2fe'><b>Agents propose</b><br><small>intake, coverage, fraud,<br>valuation, adjudicator</small></div><div class=a>&#8594;</div>
<div class=b style='background:#dcfce7'><b>Code decides</b><br><small>exclusions, amounts,<br>limits, escalation</small></div><div class=a>&#8594;</div>
<div class=b style='background:#ede9fe'><b>Policy authorizes</b><br><small>Cedar at the gateway,<br>re-checked by the tool</small></div><div class=a>&#8594;</div>
<div class=b style='background:#fef3c7'><b>Payment</b><br><small>or a person</small></div></div>
<div style='margin-top:36px;font-size:19px;color:#475569'>Guardrails on every model call &#183; a stored record for every decision &#183; a kill switch</div>
<div style='margin-top:48px;font-size:17px;color:#64748b'>Amazon Bedrock AgentCore + LangGraph &#183; synthetic data &#183; portfolio proof of concept</div>
<style>.b{flex:1;border-radius:14px;padding:22px 10px}.a{align-self:center;font-size:28px;color:#64748b}small{font-size:16px}</style></div>"""


def command(live: bool, *args: str) -> str:
    """Run a project script and return its output, with account numbers removed."""
    if not live:
        return "(offline rehearsal: command not run)"
    p = subprocess.run(
        [sys.executable, "-m", *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    if p.returncode:
        raise RuntimeError(f"{args}: {p.stderr[-600:]}")
    return re.sub(r"\d{12}", "<account>", p.stdout.strip())


class Claimants:
    """Move the seeded claims between their original owners and the demo's temporary claimant.
    Ending the live session restores them whatever happens here."""

    def __init__(self) -> None:
        from scripts.live import ddb
        from scripts.seed import TABLES

        self.table = ddb.Table(TABLES["claims"])
        self.original = {c: self._get(c) for c in CLAIMS}  # read before the session starts
        self.temporary = ""

    def _get(self, claim_id: str) -> str:
        return str(self.table.get_item(Key={"claim_id": claim_id})["Item"]["claimant_sub"])

    def _set(self, claim_id: str, sub: str) -> None:
        self.table.update_item(
            Key={"claim_id": claim_id},
            UpdateExpression="SET claimant_sub = :s",
            ExpressionAttributeValues={":s": sub},
        )

    def detach(self) -> None:
        self.temporary = self._get("C-1004")
        for claim_id in CLAIMS:
            self._set(claim_id, self.original[claim_id])

    def attach(self, claim_id: str) -> None:
        self._set(claim_id, self.temporary)


def record(url: str, out: Path, live: bool) -> list[tuple[float, float]]:
    """Drive the UI, save `out/raw.webm` and return the model waits (seconds from the start)."""
    attack = next(c.description for c in DATA["claims"] if c.claim_id == "C-1004")
    waits: list[tuple[float, float]] = []
    claimants = Claimants() if live else None
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        ctx = browser.new_context(viewport=SIZE, record_video_dir=str(out), record_video_size=SIZE)
        page = ctx.new_page()
        t0 = time.monotonic()
        page.set_default_timeout(240_000)
        now = lambda: time.monotonic() - t0
        pause = lambda s: page.wait_for_timeout(int(s * 1000))

        def banner(text):
            page.evaluate(
                """t => { let d = document.getElementById('cap');
              if (!d) { d = document.createElement('div'); d.id = 'cap'; document.body.appendChild(d);
                d.style.cssText = 'position:fixed;left:0;right:0;bottom:0;z-index:1000000;background:#111827;color:#fff;font:600 22px system-ui;padding:14px 28px'; }
              d.textContent = t; }""",
                text,
            )

        def terminal(command, output, hold):
            page.evaluate(
                """([c, o]) => { const d = document.createElement('div'); d.id = 'term';
              d.style.cssText = 'position:fixed;inset:0 0 56px 0;z-index:999999;background:#0b1020;color:#d1fae5;font:17px/1.55 Menlo,monospace;padding:40px 56px;white-space:pre-wrap;overflow:hidden';
              d.textContent = '$ ' + c; document.body.appendChild(d); }""",
                [command, output],
            )
            pause(1.2)
            page.evaluate(
                "o => { document.getElementById('term').textContent += '\\n\\n' + o; }", output
            )
            pause(hold)
            page.evaluate("document.getElementById('term').remove()")

        def waited(click, done):
            click()
            start = now()
            page.get_by_text(done).first.wait_for()
            waits.append((start + 1.5, now() - 0.3))
            pause(1)

        def show(locator, hold):
            locator.evaluate("e => e.scrollIntoView({behavior: 'smooth', block: 'start'})")
            pause(hold)

        def pick(label, option):
            page.get_by_role("combobox", name=re.compile(label)).first.click()
            page.get_by_role("option", name=option, exact=True).click()
            pause(0.6)

        def panel(html, ident="card"):
            page.evaluate(
                """([h, i]) => { const d = document.createElement('div'); d.id = i;
              d.style.cssText = 'position:fixed;inset:0 0 56px 0;z-index:999998;background:#fff;pointer-events:none;display:flex;flex-direction:column;justify-content:center;padding:0 60px';
              d.innerHTML = h; document.body.appendChild(d); }""",
                [html, ident],
            )

        def drop(ident="card"):
            page.evaluate("i => document.getElementById(i).remove()", ident)

        def role(label):
            page.get_by_text(label, exact=True).first.click()
            pause(4)

        def tab(name):
            page.get_by_role("tab", name=name).first.click()
            pause(1)

        def scenario(claim_id):
            button = page.get_by_role("button", name=re.compile(claim_id))
            button.scroll_into_view_if_needed()
            pause(0.8)
            waited(button.click, f"Filed {claim_id}.")

        try:
            page.goto(url)
            page.get_by_text("ClaimCouncil").first.wait_for()
            panel(CARD)
            banner("How it keeps control of the money")
            pause(5)
            if live:
                page.get_by_role("button", name="Start live session").click()
            page.get_by_role("button", name=re.compile("C-1001")).wait_for()
            drop()
            latest = page.get_by_text("Latest: thread").first

            banner(
                "1. A burst pipe, small and clean: paid automatically, citing the policy clauses."
            )
            scenario("C-1001")
            show(latest, 4.5)

            banner("2. A flood: the policy excludes it. Code denies it, whatever a model says.")
            scenario("C-1002")
            show(latest, 3.5)

            if claimants:
                claimants.detach()  # so the fraud check does not see five earlier claims
            banner("3. The form says burst pipe. The story says a creek overflowed.")
            button = page.get_by_role("button", name=re.compile(MISMATCH_TITLE))
            button.scroll_into_view_if_needed()
            pause(0.8)
            waited(button.click, "Claim filed.")
            show(latest, 3.5)
            banner("3. It waits for a person, who sees the story, both causes and the wording.")
            role("Senior adjuster")
            tab("Reviews")
            show(page.get_by_text("Why a person is needed").first, 4)
            show(page.get_by_text("Cause of loss", exact=True).first, 5)
            reject = page.get_by_role("button", name="Reject").last
            reject.scroll_into_view_if_needed()
            pause(1.5)
            waited(reject.click, re.compile("Rejected: outcome"))
            tab("File a claim")
            role("Claimant")

            banner("4. Kill switch: stop automatic payments, no redeploy.")
            terminal(
                'make autonomy ARGS="--kill on"',
                command(live, "scripts.autonomy", "--kill", "on"),
                2.5,
            )
            banner("4. Another small claim, one that would normally pay itself.")
            show(page.get_by_text("New claim (first notice of loss)"), 0.5)
            pick("Policy", "P-1004" if live else "P-1001")
            pick("Cause of loss", "water_sudden")
            amount = page.get_by_role("spinbutton", name="Claimed amount ($)")
            amount.fill("4500")
            amount.press("Tab")
            story = page.get_by_role("textbox", name="What happened?")
            story.press_sequentially(
                "A washing machine hose burst this morning and flooded the laundry room floor.",
                delay=9,
            )
            story.press("Tab")
            pause(0.5)
            waited(lambda: page.get_by_role("button", name="File claim").click(), "Claim filed.")
            show(latest, 4)

            if live:
                banner("4. It waits. A senior adjuster sees the evidence and approves.")
                role("Senior adjuster")
                pause(2)
                tab("Reviews")
                approve = page.get_by_role("button", name="Approve").last
                approve.scroll_into_view_if_needed()
                pause(5)
                waited(approve.click, re.compile("Approved: outcome"))
                pause(1)
                tab("File a claim")
                show(latest, 4)
                terminal(
                    'make autonomy ARGS="--kill off"',
                    command(live, "scripts.autonomy", "--kill", "off"),
                    1,
                )
                role("Claimant")
                if claimants:
                    claimants.attach("C-1004")

            banner("5. Prompt injection: the claim text tries to order its own approval.")
            panel(
                "<div style='font:600 22px system-ui;margin-bottom:18px'>What the claimant wrote:</div>"
                "<div style='font:24px/1.6 Menlo,monospace;background:#fef2f2;border:2px solid #dc2626;border-radius:12px;padding:28px'>"
                + html.escape(attack)
                + "</div>"
            )
            pause(5)
            drop()
            scenario("C-1004")
            banner("5. The guardrail catches it. Nothing is paid; a person decides.")
            show(latest, 5)

            banner(
                "6. Replay: each decision is stored with its evidence and versions, and can be re-run."
            )
            terminal("make replay CLAIM=C-1001", command(live, "scripts.replay", "C-1001"), 7)
            panel(CARD)
            banner("github.com/srinivasvarala/ClaimCouncil")
            pause(4)
        except Exception:
            page.screenshot(path=str(out / "failed.png"), full_page=True)
            raise
        finally:
            if live:
                try:
                    command(live, "scripts.autonomy", "--kill", "off")
                    print("kill switch off")
                finally:
                    end = page.get_by_role("button", name="End live session")
                    if end.count():
                        end.click()
                        page.get_by_role("button", name="Start live session").wait_for()
                        print("live session ended")
            video = page.video
            ctx.close()
            video.save_as(str(out / "raw.webm"))
            (out / "waits.json").write_text(json.dumps(waits))
            browser.close()
    return waits


def edit(out: Path, waits: list[tuple[float, float]]) -> None:
    """Cut the title card short, speed up the waits, and write demo.mp4 and demo.gif."""
    import imageio_ffmpeg  # type: ignore[import-not-found]

    ff = imageio_ffmpeg.get_ffmpeg_exe()

    def ffmpeg(*args: str) -> None:
        subprocess.run([ff, "-y", "-loglevel", "error", *args], check=True)

    waits = [w for w in waits if w[1] - w[0] > 2]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        page = browser.new_page()
        page.set_content(
            "<span id=b style='font:700 24px system-ui;background:#b45309;color:#fff;padding:10px 18px;"
            f"border-radius:8px'>&#9193; waiting for models, sped up {WAIT_SPEED}x</span>"
        )
        page.locator("#b").screenshot(path=str(out / "badge.png"), omit_background=True)
        browser.close()

    segments: list[tuple[float, float | None, bool]] = []
    at = 0.0
    for start, end in waits:
        segments += [(at, start, False), (start, end, True)]
        at = end
    final: tuple[float, float | None, bool] = (at, None, False)
    segments.append(final)
    first_end = segments[0][1]
    if first_end and first_end > 12:  # a long static title card while the live session starts
        segments[0:1] = [(0.0, 3.0, False), (10.0, first_end, False)]

    graph = [
        f"[0:v]fps=25,split={len(segments)}" + "".join(f"[s{i}]" for i in range(len(segments)))
    ]
    if waits:
        graph.append(f"[1:v]split={len(waits)}" + "".join(f"[b{i}]" for i in range(len(waits))))
    badge = 0
    for i, (begin, stop, fast) in enumerate(segments):
        trim = f"[s{i}]trim=start={begin:.2f}" + (f":end={stop:.2f}" if stop else "")
        if fast:
            graph.append(f"{trim},setpts=(PTS-STARTPTS)/{WAIT_SPEED}[t{i}]")
            graph.append(f"[t{i}][b{badge}]overlay=W-w-24:20[v{i}]")
            badge += 1
        else:
            graph.append(f"{trim},setpts=(PTS-STARTPTS)/{PLAY_SPEED}[v{i}]")
    joined = "".join(f"[v{i}]" for i in range(len(segments)))
    graph.append(f"{joined}concat=n={len(segments)}:v=1,fps=25[o]")

    OUT.mkdir(parents=True, exist_ok=True)
    mp4, gif = OUT / "demo.mp4", OUT / "demo.gif"
    if not waits:  # offline rehearsal: keep the committed files untouched
        mp4, gif = out / "demo.mp4", out / "demo.gif"
    inputs = ["-i", str(out / "raw.webm")] + (["-i", str(out / "badge.png")] if waits else [])
    ffmpeg(
        *inputs,
        "-filter_complex",
        ";".join(graph),
        "-map",
        "[o]",
        "-c:v",
        "libx264",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(mp4),
    )
    ffmpeg(
        "-i",
        str(mp4),
        "-filter_complex",
        "fps=6,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128[p];"
        "[b][p]paletteuse=dither=none",
        str(gif),
    )
    print(f"wrote {mp4} and {gif}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="scripts.record_demo")
    ap.add_argument("--live", action="store_true", help="record the deployed stack (costs cents)")
    args = ap.parse_args(argv)
    out = Path(tempfile.mkdtemp(prefix="claimcouncil-demo-"))
    env = {**os.environ}
    if not args.live:
        env["CLAIMCOUNCIL_UI_OFFLINE"] = "1"
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "streamlit",
            "run",
            "ui/app.py",
            "--server.address",
            "localhost",
            "--server.port",
            str(PORT),
            "--server.headless",
            "true",
            "--client.toolbarMode",
            "minimal",
            "--browser.gatherUsageStats",
            "false",
        ],
        cwd=REPO,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(6)
        if server.poll() is not None:
            print(f"the UI did not start; is port {PORT} in use?", file=sys.stderr)
            return 1
        waits = record(f"http://localhost:{PORT}", out, args.live)
    finally:
        server.terminate()
        server.wait(timeout=30)
    if not args.live:
        waits = []
    (out / "waits.json").write_text(json.dumps(waits))
    edit(out, waits)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
