"""The refresh metric reaches Local Health, and an unreadable Focus is not an inactive one."""

from __future__ import annotations

import time
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from jrbar.core_state import StateDelta
from tests.test_jrbar import isolate_controller


class HealthAndFocusWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        isolate_controller(self)

    def test_live_refresh_records_its_metric_before_the_local_health_snapshot(self) -> None:
        events: list[tuple[str, bool]] = []
        delta = StateDelta(1, 0, 0, frozenset(), False)
        real_snapshot = self.controller.local_health_snapshot

        def legacy_refresh(controller, _sender):
            events.append(
                ("legacy", controller._performance().snapshot().metric("refresh") is not None)
            )

        def health(*args, **kwargs):
            events.append(
                ("health", self.controller._performance().snapshot().metric("refresh") is not None)
            )
            return real_snapshot(*args, **kwargs)

        self.controller._production_force_refresh = True
        self.controller._production_refresh_active = False
        refresh = self.controller.__class__.refresh_
        with (
            patch.object(self.controller, "_observe_refresh_state", return_value=delta),
            patch.dict(
                refresh.__globals__,
                {"_LegacyStatusBarController": SimpleNamespace(refresh_=legacy_refresh)},
            ),
            patch.object(self.controller, "local_health_snapshot", side_effect=health),
        ):
            refresh(self.controller, None)

        self.assertEqual(events, [("legacy", False), ("health", True)])

    def test_display_poll_caches_focus_observation_availability(self) -> None:
        self.controller.settings = replace(self.controller.settings, focus_named_rules_enabled=True)
        command = self.status_bar.RuntimeWorkCommand(
            self.status_bar.RuntimeWorkerDomain.OS_POLL,
            "display-environment",
            1,
            time.monotonic() + 10.0,
            self.status_bar.DisplayEnvironmentRequest(
                read_brightness=False,
                read_focus=True,
                read_accessibility=False,
            ),
        )
        with patch.object(
            self.status_bar.focus_sync,
            "active_focus_mode_identifiers",
            side_effect=self.status_bar.focus_sync.FocusSyncUnavailableError(
                "unavailable"
            ),
        ):
            result = self.controller._execute_os_poll_command(command)

        self.controller._apply_display_environment_result(result)

        self.assertFalse(result.focus_available)
        self.assertFalse(self.controller._focus_observation_available)
