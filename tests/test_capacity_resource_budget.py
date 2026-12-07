from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from jrbar.capacity_refresh import RefreshStatusKind
from jrbar.capacity_types import SourceKey
from tests.test_jrbar import isolate_controller

CODEX_QUOTA = SourceKey(
    "codex",
    "quota",
    "local",
    "remote_quota_windows",
)
CLAUDE_QUOTA = SourceKey(
    "claude",
    "quota",
    "experimental-remote",
    "remote_quota_windows",
)
CODEX_TRANSCRIPTS = SourceKey(
    "codex",
    "transcripts",
    "local",
    "transcript_usage",
)
CLAUDE_TRANSCRIPTS = SourceKey(
    "claude",
    "transcripts",
    "local",
    "transcript_usage",
)


@pytest.fixture
def controller(request):
    class ControllerCase:
        def __init__(self) -> None:
            self._cleanups = []

        def addCleanup(self, callback) -> None:
            self._cleanups.append(callback)

        def skipTest(self, reason: str) -> None:
            pytest.skip(reason)

        def close(self) -> None:
            for callback in reversed(self._cleanups):
                callback()

    case = ControllerCase()
    isolate_controller(case)
    request.addfinalizer(case.close)
    return case.controller, case.status_bar


def test_disabled_remote_capacity_never_owns_a_timer_or_healthy_state(
    controller,
) -> None:
    target, _status_bar = controller
    rows = {
        row.key.source: row
        for row in target._capacity_refresh_coordinator.snapshot_state(100.0).sources
    }

    assert rows[CODEX_QUOTA].enabled is True
    assert rows[CODEX_QUOTA].status is RefreshStatusKind.IDLE
    assert CLAUDE_QUOTA not in rows

    with (
        patch("jrbar.status_bar.threading.Thread") as thread_type,
    ):
        assert target.request_usage_refresh((CLAUDE_QUOTA,), reason="menu-open") == ()

    assert target._capacity_refresh_deadline_timers == {}
    thread_type.assert_not_called()


def test_duplicate_exact_sources_create_one_generation_and_one_batch_worker(
    controller,
) -> None:
    target, status_bar = controller
    timer_api = MagicMock()
    timer_api.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_.return_value = (
        MagicMock()
    )

    with (
        patch.object(status_bar, "NSTimer", timer_api),
        patch("jrbar.status_bar.threading.Thread") as thread_type,
    ):
        started = target.request_usage_refresh(
            (
                CODEX_TRANSCRIPTS,
                CODEX_TRANSCRIPTS,
                CODEX_QUOTA,
                CODEX_QUOTA,
            ),
            reason="menu-open",
        )

    assert started == (CODEX_TRANSCRIPTS, CODEX_QUOTA)
    thread_type.assert_called_once()
    assert thread_type.call_args.kwargs["args"][0] == {
        CODEX_TRANSCRIPTS: 1,
        CODEX_QUOTA: 1,
    }
    schedule = (
        timer_api.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_
    )
    assert schedule.call_count == 1
