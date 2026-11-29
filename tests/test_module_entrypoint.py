from __future__ import annotations

import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = PROJECT_ROOT / "src"


def run_jrbar_module(temp_root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    environment = {
        **os.environ,
        "HOME": str(temp_root / "home"),
        "PYTHONPATH": str(SOURCE_ROOT),
        "XDG_CONFIG_HOME": str(temp_root / "config"),
        "XDG_STATE_HOME": str(temp_root / "state"),
    }
    return subprocess.run(
        [sys.executable, "-m", "jrbar", *arguments],
        cwd=PROJECT_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        # This is a deadman switch, not a startup-performance assertion. The
        # full AppKit suite can briefly delay subprocess scheduling on macOS.
        timeout=120,
        check=False,
    )


def run_jrbar_main(*arguments: str) -> subprocess.CompletedProcess[str]:
    argv = ["jrbar", *arguments]
    stdout, stderr = io.StringIO(), io.StringIO()
    with patch.object(sys, "argv", argv), redirect_stdout(stdout), redirect_stderr(stderr):
        try:
            runpy.run_module("jrbar", run_name="__main__")
        except SystemExit as exit:
            return subprocess.CompletedProcess(argv, exit.code, stdout.getvalue(), stderr.getvalue())
    raise AssertionError("jrbar.__main__ did not exit")


class ModuleEntrypointTests(unittest.TestCase):
    def test_module_agent_monitor_help_begins_with_nested_cli_help(self) -> None:
        result = run_jrbar_main("agent-monitor", "--help")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertTrue(result.stdout.startswith("usage: jrbar agent-monitor "), result.stdout)

    def test_module_help_begins_with_jrbar_cli_help(self) -> None:
        result = run_jrbar_main("--help")

        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertTrue(result.stdout.startswith("usage: jrbar "), result.stdout)

    def test_module_machine_mode_emits_one_json_document(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            result = run_jrbar_module(Path(temp_dir), "agent-monitor", "doctor", "--json")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        payload = json.loads(result.stdout)
        self.assertEqual(
            set(payload),
            {"document", "findings", "last_failure_class", "version"},
        )
        self.assertEqual(payload["document"], "jrbar-doctor")
        # v6 drops launch_agent_state: no install has a menu-bar
        # LaunchAgent any more; v7 drops alcove_follow_state: the app
        # follows Alcove.
        self.assertEqual(payload["version"], 7)
        self.assertEqual(
            tuple(finding["check"] for finding in payload["findings"]),
            (
                "package_import_root",
                "signature_state",
                "private_path_modes",
                "hook_detector_state",
                "negotiated_source_health",
                "worker_registry_bounds",
                "timer_registry_bounds",
                "mounted_device_health",
                "event_intake_freshness",
            ),
        )
        self.assertNotIn(str(Path(temp_dir)), result.stdout)

    def test_module_cli_diagnostics_are_stderr_only(self) -> None:
        result = run_jrbar_main("not-a-command")

        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr.startswith("usage: jrbar "), result.stderr)

    def test_module_unsupported_version_is_stderr_only(self) -> None:
        result = run_jrbar_main("--version")

        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertTrue(result.stderr.startswith("usage: jrbar "), result.stderr)
        self.assertIn("jrbar: error:", result.stderr)


if __name__ == "__main__":
    unittest.main()
