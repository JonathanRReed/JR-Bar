"""A fresh install must be told apart from one that hears nothing.

The failure that opened this project: installed hooks spoke a stale wire
format, every event died in a TypeError, and the app said Idle for an hour.
These tests hold the three cases apart and the per-provider "last heard from"
ledger honest.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from jrbar.doctor import DiagnosticCheck, DiagnosticCode
from jrbar import intake_health

NOW = 1_800_000_000.0


def probe(
    provider: str,
    label: str,
    *,
    installed: bool = True,
    wire: float | None = None,
    probed: bool = True,
) -> intake_health.ProviderProbe:
    return intake_health.ProviderProbe(
        provider=provider,
        label=label,
        probed=probed,
        installed=installed,
        wire_written_at=wire,
    )


def report(probes, accepted=None, *, now: float = NOW) -> intake_health.IntakeReport:
    return intake_health.build_intake_report(
        tuple(probes),
        accepted_by_provider=accepted or {},
        now_epoch=now,
    )


def isolated_controller(case):
    """A real controller whose every disk touch lands in a temp dir."""
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    case.addCleanup(tmp.cleanup)
    for target in (
        "jrbar.settings.default_settings_path",
        "jrbar.status_bar.default_settings_path",
    ):
        patcher = patch(target, return_value=Path(tmp.name) / "settings.json")
        patcher.start()
        case.addCleanup(patcher.stop)
    for target, value in (
        ("jrbar.status_bar.default_latest_state_path", Path(tmp.name) / "latest.json"),
        ("jrbar.status_bar.discover_devices", []),
    ):
        patcher = patch(target, return_value=value)
        patcher.start()
        case.addCleanup(patcher.stop)
    try:
        from jrbar import status_bar
    except SystemExit as exc:  # pragma: no cover - non-macOS runners
        case.skipTest(str(exc))
    controller = status_bar.StatusBarController.alloc().init()
    return status_bar, controller


class IntakeVerdictTests(unittest.TestCase):
    """The evidence ladder, one rung at a time."""

    def test_nothing_installed_reads_as_not_configured(self) -> None:
        current = report([probe("claude", "Claude", installed=False)])
        self.assertIs(current.hook_state.check, DiagnosticCheck.HOOK_DETECTOR_STATE)
        self.assertIs(current.hook_state.code, DiagnosticCode.NOT_CONFIGURED)

    def test_a_hook_writing_ahead_of_canonical_state_reads_as_partial(self) -> None:
        current = report([probe("claude", "Claude", wire=NOW - 10.0)], {"claude": NOW - 4_000.0})
        self.assertIs(current.providers[0].code, DiagnosticCode.PARTIAL)
        self.assertIs(current.source_health.check, DiagnosticCheck.NEGOTIATED_SOURCE_HEALTH)
        self.assertIs(current.source_health.code, DiagnosticCode.UNAVAILABLE)

    def test_a_write_inside_the_ingest_lag_is_not_yet_a_fault(self) -> None:
        """A hook that fired two seconds ago has not been ingested yet."""
        current = report(
            [probe("claude", "Claude", wire=NOW - 2.0)],
            {"claude": NOW - 3.0},
        )
        self.assertIs(current.providers[0].code, DiagnosticCode.HEALTHY)

    def test_an_unlanded_write_from_last_week_is_silence_not_activity(self) -> None:
        current = report([probe("claude", "Claude", wire=NOW - 8 * 86_400.0)])
        self.assertIs(current.providers[0].code, DiagnosticCode.UNAVAILABLE)
        self.assertIs(current.source_health.code, DiagnosticCode.UNAVAILABLE)
        self.assertIsNone(current.providers[0].heard_age_seconds)

    def test_a_clock_from_the_future_convicts_nobody(self) -> None:
        current = report(
            [probe("claude", "Claude", wire=NOW + 90_000.0)],
            {"claude": NOW - 60.0},
        )
        self.assertIs(current.providers[0].code, DiagnosticCode.HEALTHY)

    def test_a_long_silence_reads_as_unavailable(self) -> None:
        current = report(
            [probe("claude", "Claude", wire=NOW - 300_000.0)],
            {"claude": NOW - 300_000.0},
        )
        self.assertIs(current.providers[0].code, DiagnosticCode.UNAVAILABLE)
        self.assertEqual(int(current.providers[0].heard_age_seconds // 86_400.0), 3)

    def test_installed_and_never_spoken_is_configured_not_broken(self) -> None:
        current = report([probe("claude", "Claude")])
        self.assertIs(current.providers[0].code, DiagnosticCode.CONFIGURED)
        self.assertIs(current.source_health.code, DiagnosticCode.HEALTHY)

    def test_an_unreadable_config_is_not_reported_as_an_absent_one(self) -> None:
        current = report([probe("claude", "Claude", installed=False, probed=False)])
        self.assertIs(current.hook_state.code, DiagnosticCode.UNAVAILABLE)

    def test_one_stuck_provider_beside_a_live_one_is_the_only_one_named(self) -> None:
        current = report(
            [probe("claude", "Claude", wire=NOW - 60.0), probe("codex", "Codex", wire=NOW - 5.0)],
            {"claude": NOW - 60.0},
        )
        self.assertEqual([item.provider for item in current.stuck_providers], ["codex"])

    def test_some_installed_reads_as_partial_installation(self) -> None:
        current = report(
            [probe("claude", "Claude"), probe("codex", "Codex", installed=False)]
        )
        self.assertIs(current.hook_state.code, DiagnosticCode.PARTIAL)
        self.assertEqual(current.hook_state.count, 1)
        self.assertEqual(current.hook_state.limit, 2)

    def test_a_real_filesystem_with_no_configs_reads_as_not_configured(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            probes = intake_health.probe_providers(home=Path(home))
        self.assertTrue(probes)
        self.assertTrue(all(item.probed for item in probes))
        self.assertIs(report(probes).hook_state.code, DiagnosticCode.NOT_CONFIGURED)


class LastHeardFromTests(unittest.TestCase):
    """A dead hook must be visible instead of looking like an idle agent."""


    def test_the_wire_is_read_from_the_last_record_not_the_files_mtime(self) -> None:
        """Hook logs are compacted in place. mtime says "a janitor rewrote
        this file", not "an agent said something"."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "claude.jsonl"
            path.write_text(
                "\n".join(
                    json.dumps({"record_kind": "normalized", "occurred_at_epoch": epoch})
                    for epoch in (NOW - 900.0, NOW - 600.0)
                )
                + "\n",
                encoding="utf-8",
            )
            os.utime(path, (NOW + 100_000.0, NOW + 100_000.0))
            found = intake_health._newest_record_epoch(
                path, tail_bytes=intake_health.MAX_LOG_TAIL_BYTES
            )
        self.assertEqual(found, NOW - 600.0)

    def test_a_truncated_tail_never_reports_a_fragment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "claude.jsonl"
            filler = json.dumps(
                {"record_kind": "normalized", "occurred_at_epoch": NOW - 900.0, "pad": "x" * 200}
            )
            path.write_text(
                "\n".join([filler] * 40)
                + "\n"
                + json.dumps({"record_kind": "normalized", "occurred_at_epoch": NOW - 5.0})
                + "\n",
                encoding="utf-8",
            )
            found = intake_health._newest_record_epoch(path, tail_bytes=512)
        self.assertEqual(found, NOW - 5.0)

    def test_a_missing_or_empty_log_reports_nothing_rather_than_zero(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "absent.jsonl"
            empty = Path(directory) / "empty.jsonl"
            empty.write_text("", encoding="utf-8")
            self.assertIsNone(intake_health._newest_record_epoch(missing, tail_bytes=512))
            self.assertIsNone(intake_health._newest_record_epoch(empty, tail_bytes=512))


class IntakeRefreshTests(unittest.TestCase):
    """The controller owns the probe so the menu never pays for it."""

    def setUp(self) -> None:
        self.status_bar, self.controller = isolated_controller(self)

    def test_the_filesystem_probe_is_cached_but_delivery_is_not(self) -> None:
        # The probe runs off-main in production; a synchronous stand-in
        # delivers its result inline so the caching contract is observable.
        probes = (probe("claude", "Claude", wire=NOW - 60.0),)
        from jrbar.intake_runtime import IntakeProbeResult

        controller = self.controller
        status_bar = self.status_bar

        class _SyncIntakeService:
            def request(self, _callback, *, force: bool = False):
                del force
                controller.applyIntakeProbeResult_(
                    IntakeProbeResult(1, tuple(status_bar.probe_providers()))
                )
                return 1

            def close(self):
                return None

        controller._production_intake_service = _SyncIntakeService()
        with patch.object(
            self.status_bar, "probe_providers", return_value=probes
        ) as probe_providers:
            first = self.controller.refresh_intake_report()
            second = self.controller.refresh_intake_report()
        self.assertEqual(probe_providers.call_count, 1)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertIsNot(first, second)

    def test_installing_a_hook_reprobes_instead_of_waiting_out_the_cache(self) -> None:
        calls: list[str] = []
        reprobed = threading.Event()

        def _probe(**_kwargs):
            calls.append("probe")
            if len(calls) == 2:
                reprobed.set()
            return (probe("claude", "Claude"),)

        # Instance attributes, not class patches: refresh_ is an ObjC
        # selector and cannot be replaced on the class.
        for name in (
            "reload_monitor",
            "refresh_",
            "set_settings_message",
        ):
            setattr(self.controller, name, lambda *_args, **_kwargs: None)
        # The daemon's hooksUpdated_ is the one the install thread lands on.
        from jrbar import core_runtime

        hooks_updated = core_runtime.build_headless_controller_class().hooksUpdated_
        with patch.object(self.status_bar, "probe_providers", side_effect=_probe):
            self.controller.refresh_intake_report()
            hooks_updated(
                self.controller,
                {"ok": True, "changed": True, "provider": "claude", "install": True},
            )
            self.assertTrue(reprobed.wait(1.0))
        self.assertEqual(len(calls), 2)

    def test_a_probe_that_explodes_never_takes_the_menu_bar_with_it(self) -> None:
        with patch.object(
            self.status_bar, "probe_providers", side_effect=OSError("boom")
        ):
            self.assertIsNone(self.controller.refresh_intake_report())
        self.assertIsNone(self.controller.current_intake_report)

    def _run_refresh(self, order: list[str] | None = None) -> None:
        """One real refresh_ tick, with only the hardware tails stubbed.

        This machine has real SidePulse volumes mounted; the LED and
        keep-awake tails are not what these tests are about.
        """
        record = order if order is not None else []
        with (
            patch.object(
                self.status_bar.StatusBarController,
                "refresh_intake_report",
                autospec=True,
                side_effect=lambda _self, **_kwargs: record.append("intake"),
            ),
            patch.object(
                self.status_bar.StatusBarController,
                "set_status",
                autospec=True,
                side_effect=lambda _self, *_args, **_kwargs: record.append("status"),
            ),
            patch.object(
                self.status_bar.StatusBarController, "sync_keep_awake", autospec=True
            ),
            patch.object(self.status_bar.StatusBarController, "sync_leds", autospec=True),
        ):
            self.controller.refresh_(None)

    def test_the_report_is_current_before_the_status_is_set(self) -> None:
        """refresh_() must judge intake before set_status, or the lights keep
        the old answer for one more tick after the daemon knew better."""
        order: list[str] = []
        self._run_refresh(order)
        self.assertEqual(order[:2], ["intake", "status"])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
