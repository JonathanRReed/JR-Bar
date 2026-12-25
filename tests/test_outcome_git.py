"""Commit evidence from real repositories in a temporary folder."""

from __future__ import annotations

import errno
import os
import shutil
import subprocess

import pytest

from jrbar import outcome_git
from jrbar.outcome_git import commit_evidence

START = 1_797_000_000
pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")


class Repository:
    def __init__(self, folder, remote=None):
        self.folder = folder
        self.at = START
        if remote is None:
            folder.mkdir()
            self.git("init", "-q", "-b", "main")
            self.commit("first")

    def git(self, *args, folder=None):
        when = f"@{self.at} +0000"
        # A commit otherwise starts background upkeep, which writes in .git later.
        done = subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "-c", "maintenance.auto=false", *args], cwd=folder or self.folder, check=True, capture_output=True, text=True,
            env={"PATH": os.environ["PATH"], "HOME": str(self.folder), "GIT_CONFIG_NOSYSTEM": "1",
                 "GIT_AUTHOR_NAME": "Synthetic", "GIT_AUTHOR_EMAIL": "synthetic@example.invalid",
                 "GIT_COMMITTER_NAME": "Synthetic", "GIT_COMMITTER_EMAIL": "synthetic@example.invalid",
                 "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})
        return done.stdout.strip()

    def commit(self, name, *args, folder=None):
        self.at += 100
        ((folder or self.folder) / name).write_text(name + str(self.at))
        self.git("add", name, folder=folder)
        self.git("commit", "-q", "-m", name, *args, folder=folder)

    def evidence(self, folder=None, start=START + 101, end=None):
        found = commit_evidence(str(folder or self.folder), start + 1, self.at if end is None else end)
        return found["status"], found["commits"], found["on_main"], found["main"]


@pytest.fixture
def repository(tmp_path, monkeypatch):
    monkeypatch.setattr(outcome_git, "GIT_PATHS", (*outcome_git.GIT_PATHS, shutil.which("git")))
    return Repository(tmp_path / "project")


def test_commits_made_during_the_session_are_counted_and_the_rest_are_not(repository):
    assert repository.evidence(end=START + 5000) == ("ready", 0, None, None)
    for name in ("one", "two", "three"):
        repository.commit(name)
    assert repository.evidence() == ("ready", 3, 3, "main")
    assert repository.evidence(end=START + 250) == ("ready", 1, 1, "main")
    subfolder = repository.folder / "sub"
    subfolder.mkdir()
    assert repository.evidence(subfolder) == ("ready", 3, 3, "main")


def test_a_worktree_counts_its_own_commits_until_and_after_they_land(repository, tmp_path):
    tree = tmp_path / "tree"
    repository.git("worktree", "add", "-q", "-b", "work", str(tree))
    repository.commit("one", folder=tree)
    repository.commit("two", folder=tree)
    assert repository.evidence(tree) == ("ready", 2, 0, "main")
    assert repository.evidence() == ("ready", 0, None, None), "another checkout's commits are not this folder's"
    repository.commit("elsewhere")
    repository.git("cherry-pick", "work~1")
    assert repository.evidence(tree) == ("ready", 2, 1, "main")
    repository.git("cherry-pick", "work")
    assert repository.evidence(tree) == ("ready", 2, 2, "main"), "a rebased copy is still the same work"


def test_an_amended_commit_is_one_and_a_pull_is_none(repository, tmp_path):
    repository.commit("one")
    repository.commit("two", "--amend")
    assert repository.evidence() == ("ready", 1, 1, "main")
    clone = tmp_path / "clone"
    repository.git("clone", "-q", str(repository.folder), str(clone))
    repository.commit("three")
    repository.git("pull", "-q", "--ff-only", folder=clone)
    assert repository.evidence(clone) == ("ready", 0, None, None)


def test_a_merge_finished_by_hand_is_not_a_new_commit(repository):
    repository.git("checkout", "-q", "-b", "side")
    repository.commit("theirs")
    repository.git("checkout", "-q", "main")
    repository.commit("ours")
    start = repository.at + 1
    repository.at += 100
    repository.git("merge", "-q", "--no-commit", "side")
    repository.git("commit", "-q", "-m", "merged")
    assert repository.git("reflog", "-1", "--format=%gs").startswith("commit (merge)")
    assert repository.evidence(start=start) == ("ready", 0, None, None)


def test_a_main_branch_with_another_name_comes_from_origin(repository, tmp_path):
    repository.git("branch", "-m", "trunk")
    repository.commit("one")
    assert repository.evidence() == ("ready", 1, None, None)
    clone = tmp_path / "clone"
    repository.git("clone", "-q", str(repository.folder), str(clone))
    repository.commit("two", folder=clone)
    assert repository.evidence(clone) == ("ready", 1, 1, "trunk")


def test_what_cannot_be_known_says_so(repository, tmp_path, monkeypatch):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert repository.evidence(tmp_path / "gone")[0] == "no_folder"
    assert commit_evidence(None, START, START + 1)["status"] == "no_folder"
    assert repository.evidence(plain)[0] == "no_repository"
    assert commit_evidence(str(repository.folder), None, START + 1)["status"] == "unknown"
    monkeypatch.setattr(outcome_git, "GIT_PATHS", ())
    assert repository.evidence()[0] == "unknown"


@pytest.mark.skipif(os.geteuid() == 0, reason="root may read everything")
def test_refused_access_is_not_called_a_missing_folder_or_repository(repository, tmp_path):
    tree = tmp_path / "tree"
    repository.git("worktree", "add", "-q", "-b", "work", str(tree))
    inside = repository.folder / "inside"
    inside.mkdir()
    refused = ("no_access", None, None, None)
    for closed, asked in (
        (repository.folder, (repository.folder, inside, tree)),
        (repository.folder / ".git", (repository.folder, inside, tree)),
        (repository.folder / ".git" / "HEAD", (repository.folder, inside)),
        (tree / ".git", (tree,)),
    ):
        mode = closed.stat().st_mode
        closed.chmod(0)
        try:
            assert [repository.evidence(folder) for folder in asked] == [refused] * len(asked), closed.name
        finally:
            closed.chmod(mode)
    assert repository.evidence(tree)[0] == "ready"


def test_what_macos_refuses_reads_as_no_access(repository, monkeypatch):
    def refuse(_folder):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(outcome_git.os, "scandir", refuse)
    assert repository.evidence()[0] == "no_access"


def test_a_slow_git_is_stopped(repository, tmp_path, monkeypatch):
    slow = tmp_path / "git"
    slow.write_text("#!/bin/sh\nexec /bin/sleep 30\n")
    slow.chmod(0o755)
    monkeypatch.setattr(outcome_git, "GIT_PATHS", (str(slow),))
    monkeypatch.setattr(outcome_git, "GIT_TIMEOUT_SECONDS", 0.2)
    assert repository.evidence()[0] == "unknown"


def test_reading_changes_nothing_in_the_repository(repository):
    repository.commit("one")
    # A stale index makes an ordinary git command want to rewrite it.
    os.utime(repository.folder / "one", (START, START))
    before = {path: path.stat().st_mtime_ns for path in repository.folder.rglob("*")}
    assert repository.evidence()[1] == 1
    assert {path: path.stat().st_mtime_ns for path in repository.folder.rglob("*")} == before
