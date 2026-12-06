#!/usr/bin/env python3
"""Commit subjects on this branch read ``area: what changed in plain words``.

The area is lowercase words (``usage``, ``menu bar``, ``tests``); a colon and
one space follow, then the change. Merge commits are skipped. The branch's
commits are the ones since it left ``main`` (or ``origin/main``); with
neither ref present, as in a shallow CI checkout, there is nothing to compare
and the check passes.

    scripts/check_commit_messages.py                  this branch's commits
    scripts/check_commit_messages.py --range A..B     an explicit range
    scripts/check_commit_messages.py --subject "..."  one subject
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUBJECT = re.compile(r"^[a-z0-9][a-z0-9 ,./_+&'-]{0,39}: \S")


def subject_problem(subject: str) -> str | None:
    """Why a subject breaks the format, or None when it is fine."""
    if SUBJECT.match(subject) is None:
        return "expected 'area: what changed', with a lowercase area"
    return None


def _git(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *arguments], cwd=root, capture_output=True, text=True, check=False)


def branch_range(root: Path) -> str | None:
    for base in ("main", "origin/main"):
        found = _git(root, "merge-base", "HEAD", base)
        if found.returncode == 0 and found.stdout.strip():
            return f"{found.stdout.strip()}..HEAD"
    return None


def subjects(root: Path, revision_range: str) -> list[tuple[str, str]]:
    listed = _git(root, "log", "--no-merges", "--format=%h%x00%s", revision_range)
    if listed.returncode != 0:
        raise SystemExit(f"git log {revision_range} failed: {listed.stderr.strip()}")
    return [tuple(line.split("\0", 1)) for line in listed.stdout.splitlines() if line]  # type: ignore[misc]


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--range", dest="revision_range")
    parser.add_argument("--subject")
    options = parser.parse_args(arguments)
    if options.subject is not None:
        checked = [("subject", options.subject)]
    else:
        revision_range = options.revision_range or branch_range(options.root)
        if revision_range is None:
            print("commit subjects: no main to compare with; skipped")
            return 0
        checked = subjects(options.root, revision_range)
    bad = [(sha, subject, problem) for sha, subject in checked if (problem := subject_problem(subject))]
    for sha, subject, problem in bad:
        print(f"{sha}: {subject!r}: {problem}", file=sys.stderr)
    if bad:
        return 1
    print(f"commit subjects: {len(checked)} checked")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
