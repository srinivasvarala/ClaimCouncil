"""Guards for the public repo: no AWS account IDs, access keys or private keys in tracked-able files."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATTERNS = {
    "aws access key": re.compile(r"\b(AKIA|ASIA)[0-9A-Z]{16}\b"),
    "private key": re.compile(r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "account-numbered arn": re.compile(r"arn:aws[a-z-]*:[a-z0-9-]*:[a-z0-9-]*:\d{12}:"),
}


def _candidate_files() -> list[Path]:
    """Files git would commit: tracked plus untracked-but-not-ignored."""
    out = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split("\n")
    return [
        ROOT / f
        for f in out
        if f and (ROOT / f).is_file() and (ROOT / f).stat().st_size < 2_000_000
    ]


def test_no_secrets_or_arns_in_committable_files():
    hits = []
    for path in _candidate_files():
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            continue
        for name, rx in PATTERNS.items():
            if rx.search(text):
                hits.append(f"{path.relative_to(ROOT)}: {name}")
    assert not hits, hits


def test_context_file_is_ignored():
    r = subprocess.run(
        ["git", "check-ignore", "cdk.context.json"], cwd=ROOT, capture_output=True, check=False
    )
    assert r.returncode == 0
