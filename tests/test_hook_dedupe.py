from __future__ import annotations

import multiprocessing
from pathlib import Path

from jrbar.hook_dedupe import HookEventDeduplicator


def test_history_is_bounded_and_old_tokens_are_evicted(tmp_path: Path) -> None:
    dedupe = HookEventDeduplicator(tmp_path / "state.json", max_tokens=3)

    for token in ("a", "b", "c", "d"):
        assert dedupe.accept(token) is True

    assert dedupe.tokens() == ("b", "c", "d")
    assert dedupe.accept("a") is True


def test_invalid_token_is_rejected_without_writing(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    dedupe = HookEventDeduplicator(path)

    assert dedupe.accept("") is False
    assert dedupe.accept("x" * 1025) is False
    assert not path.exists()


def _accept_together(path: str, start, results) -> None:
    try:
        start.wait(30)
        results.put(HookEventDeduplicator(Path(path)).accept("race-token"))
    except BaseException as error:
        results.put(repr(error))


def test_concurrent_processes_accept_only_one_copy(tmp_path: Path) -> None:
    # Every round needs a lock file that does not exist yet. Created by several
    # processes at once, macOS 27.4 answers "no such file" to some of them, and
    # the event of each such process was lost.
    context = multiprocessing.get_context("fork")
    for round_number in range(5):
        start, results = context.Barrier(4), context.Queue()
        path = str(tmp_path / f"{round_number}.json")
        processes = [context.Process(target=_accept_together, args=(path, start, results)) for _ in range(4)]
        try:
            for process in processes:
                process.start()
            answers = [results.get(timeout=30) for _ in processes]
        finally:
            for process in processes:
                process.kill()
                process.join(30)
        assert sorted(answers, key=repr) == [False, False, False, True]


def test_run_once_records_only_after_callback_succeeds(tmp_path: Path) -> None:
    dedupe = HookEventDeduplicator(tmp_path / "state.json")
    calls: list[str] = []

    def fail() -> None:
        calls.append("fail")
        raise RuntimeError("write failed")

    try:
        dedupe.run_once("event", fail)
    except RuntimeError:
        pass
    else:
        raise AssertionError("callback failure must propagate")

    assert dedupe.tokens() == ()
    assert dedupe.run_once("event", lambda: calls.append("ok")) is True
    assert dedupe.run_once("event", lambda: calls.append("duplicate")) is False
    assert calls == ["fail", "ok"]
