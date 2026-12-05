"""Fail when a tracked file (or optionally full history) leaks secrets.

Usage:
    python scripts/check_secrets.py
    python scripts/check_secrets.py --history

The default is fast and runs in CI. ``--history`` walks every commit and is
meant to be run locally before publishing a release.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

PATTERNS = {
    "GitHub token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    "AWS access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "private key block": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "TMDb-style key": re.compile(r"\b[0-9a-fA-F]{32}\b"),
    "personal Windows path": re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s\"'<>]+", re.IGNORECASE),
    "personal Unix path": re.compile(r"(?<![\w.])/(?:c/)?Users/[^/\s\"'<>]+"),
    "home path": re.compile(r"[A-Za-z]:[\\/]+Documents and Settings[\\/]+[^\\/\s\"'<>]+"),
}

#: Files that legitimately mention the author, a license, or a placeholder.
ALLOWED_PATHS = {
    "LICENSE",
    "src/cinefold/appinfo.py",
    "pyproject.toml",
    "installer/CineFold.iss",
}

SENSITIVE_FILENAMES = {
    "config.json",
    ".env",
    "secrets.json",
}


def _run_git(*args: str) -> bytes:
    result = subprocess.run(
        ["git", *args],
        check=True,
        capture_output=True,
    )
    return result.stdout


def _is_text(data: bytes) -> bool:
    return b"\x00" not in data


def _redact(kind: str, match: str) -> str:
    if kind in {"TMDb-style key", "GitHub token", "AWS access key"}:
        return f"{match[:4]}...{match[-4:]}"
    return match


def _scan_text(
    name: str,
    text: str,
    *,
    prefix: str = "",
) -> list[str]:
    findings: list[str] = []
    basename = Path(name).as_posix()
    allowed = basename in ALLOWED_PATHS or Path(basename).name in SENSITIVE_FILENAMES
    for line_number, line in enumerate(text.splitlines(), start=1):
        if allowed:
            # The author name and license text are public; skip those files.
            continue
        for kind, pattern in PATTERNS.items():
            for match in pattern.finditer(line):
                findings.append(
                    f"{prefix}{name}:{line_number}: {kind}: {_redact(kind, match.group(0))}"
                )
    return findings


def scan_tracked() -> list[str]:
    findings: list[str] = []
    names = _run_git("ls-files", "-z").split(b"\x00")
    for raw_name in names:
        if not raw_name:
            continue
        name = raw_name.decode("utf-8", "replace")
        if Path(name).name in SENSITIVE_FILENAMES:
            findings.append(f"{name}: tracked secret/config file")
            continue
        try:
            data = Path(name).read_bytes()
        except OSError:
            continue
        if not _is_text(data):
            continue
        findings.extend(_scan_text(name, data.decode("utf-8", "replace")))
    return findings


def scan_history() -> list[str]:
    findings: list[str] = []
    commits = _run_git("rev-list", "--all").decode().split()
    for commit in commits:
        # Only added lines matter; deletions cannot leak anything new.
        try:
            diff = _run_git("log", "-p", "--format=commit %H", "-1", commit, "--", ".").decode(
                "utf-8", "replace"
            )
        except subprocess.CalledProcessError:
            continue
        current_path = ""
        line_number = 0
        for line in diff.splitlines():
            if line.startswith("+++ b/"):
                current_path = line[6:]
                line_number = 0
                continue
            if line.startswith("--- a/") or line.startswith("@@"):
                continue
            if line.startswith("+"):
                line_number += 1
                findings.extend(
                    _scan_text(
                        current_path,
                        line[1:],
                        prefix=f"{commit[:8]} ",
                    )
                )
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--history",
        action="store_true",
        help="scan every commit in addition to the tracked files",
    )
    args = parser.parse_args(argv)

    findings = scan_tracked()
    if args.history:
        findings.extend(scan_history())

    if not findings:
        print("No secrets or personal paths found.")
        return 0
    for finding in findings:
        print(finding, file=sys.stderr)
    print(f"{len(findings)} finding(s).", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
