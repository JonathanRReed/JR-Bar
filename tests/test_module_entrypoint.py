from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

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


class ModuleEntrypointTests(unittest.TestCase):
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

if __name__ == "__main__":
    unittest.main()
