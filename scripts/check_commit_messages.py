#!/usr/bin/env python3
"""Commit subjects read ``area: what changed in plain words``.

The area is lowercase words with at least one letter (``usage``, ``menu
bar``, ``palette, buddy``); a colon and one space follow, then the change.
Git's own subjects: merges are skipped, ``Revert "…"`` is accepted as Git
writes it, and ``fixup!``, ``squash!`` and ``amend!`` fail, because they are
meant to be squashed before the branch lands.

Which commits: ``--range``, else ``JRBAR_COMMIT_RANGE`` (CI sets it to the
pushed or pull-request commits), else the commits since the branch left
``main`` or ``origin/main``. A range whose base Git cannot find (a force
push) falls back to ``origin/main``. With no range and no main, a local run
says so and passes; under CI (``CI`` set) it fails, because a skipped check
would read as a passed one.

    scripts/check_commit_messages.py                  this branch's commits
    scripts/check_commit_messages.py --range A..B     an explicit range
    scripts/check_commit_messages.py --subject "..."  one subject
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUBJECT = re.compile(r"^(?=[^:]*[a-z])[a-z0-9](?:[a-z0-9 ,./_+&'-]{0,38}[a-z0-9])?: (?=\S)(?=.*[A-Za-z0-9])")
GIT_REVERT = re.compile(r'^Revert ".+"$')
SQUASH_LATER = re.compile(r"^(?:fixup|squash|amend)! ")


def subject_problem(subject: str) -> str | None:
    """Why a subject breaks the format, or None when it is fine."""
    if SQUASH_LATER.match(subject):
        return "a fixup!/squash!/amend! commit; squash it before the branch lands"
    if GIT_REVERT.match(subject) or SUBJECT.match(subject):
        return None
    return "expected 'area: what changed', with a lowercase area"


def _git(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *arguments], cwd=root, capture_output=True, text=True, check=False)


def _commit(root: Path, revision: str) -> bool:
    return bool(revision) and _git(root, "rev-parse", "--verify", "--quiet", f"{revision}^{{commit}}").returncode == 0


def _since_main(root: Path, head: str = "HEAD") -> str | None:
    for base in ("main", "origin/main"):
        found = _git(root, "merge-base", head, base)
        if found.returncode == 0 and found.stdout.strip():
            return f"{found.stdout.strip()}..{head}"
    return None


def resolve_range(root: Path, given: str | None) -> tuple[str | None, str]:
    """The range to check and a sentence about where it came from; the range
    is None when there is nothing to compare with."""
    if given:
        base, dots, head = given.partition("..")
        if not dots or not _commit(root, head):
            raise SystemExit(f"commit subjects: cannot resolve the range {given!r}")
        if _commit(root, base):
            return given, f"range {given}"
        fallback = _since_main(root, head)
        if fallback is None:
            raise SystemExit(f"commit subjects: the base of {given!r} is missing and there is no main to fall back on")
        return fallback, f"base of {given} missing; since main"
    found = _since_main(root)
    return found, "since main"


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
        checked, source = [("subject", options.subject)], "one subject"
    else:
        revision_range, source = resolve_range(
            options.root, options.revision_range or os.environ.get("JRBAR_COMMIT_RANGE", "").strip() or None
        )
        if revision_range is None:
            if os.environ.get("CI"):
                print("commit subjects: no range and no main in CI; fetch the history (fetch-depth: 0) "
                      "or set JRBAR_COMMIT_RANGE", file=sys.stderr)
                return 1
            print("commit subjects: no main to compare with; skipped (a local check only here)")
            return 0
        checked = subjects(options.root, revision_range)
    bad = [(sha, subject, problem) for sha, subject in checked if (problem := subject_problem(subject))]
    for sha, subject, problem in bad:
        print(f"{sha}: {subject!r}: {problem}", file=sys.stderr)
    if bad:
        return 1
    print(f"commit subjects: {len(checked)} checked ({source})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
