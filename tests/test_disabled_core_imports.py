"""Boot a source daemon in a fresh home and inspect disabled transport imports."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_disabled_cloud_phone_webhook_and_eventkit_stay_unloaded(tmp_path):
    script = """
import json
import sys
import threading
from jrbar import _status_bar_production, core_runtime, daemon_controller, device_inventory
from jrbar.application_composition import compose_status_bar_application
from jrbar.battery import BatterySnapshot
from jrbar.battery_runtime import BatteryObservationService

daemon_controller.discover_devices = lambda **_: ()
daemon_controller.sleep_helper_installed = lambda: False
device_inventory.inventory_mounts = lambda **_: ()
_status_bar_production.BatteryObservationService = lambda: BatteryObservationService(reader=lambda **_: BatterySnapshot())
compose_status_bar_application()
controller = core_runtime.build_headless_controller_class()
controller._core_deck_probe_now = lambda _: None
deferred = controller.coreLaunchDeferred_

def witness(self, timer):
    deferred(self, timer)
    assert self._core is not None
    expected_off = {
      "jrbar.cloud_ingest", "jrbar.serve", "jrbar.ntfy_alert", "jrbar.webhook_delivery",
      "jrbar.calendar_watch", "jrbar.reminders_watch", "jrbar.native_eventkit", "jrbar.firmware_update",
    }
    owned_threads = [thread.name for thread in threading.enumerate()]
    unexpected = sorted(expected_off & sys.modules.keys())
    unexpected_threads = [name for name in owned_threads if any(
        word in name.lower() for word in ("cloudingest", "webhook", "phonealert", "eventkit", "firmware"))]
    print("disabled-import-receipt", json.dumps([unexpected, unexpected_threads]), flush=True)
    self.coreQuit_(None)

controller.coreLaunchDeferred_ = witness
raise SystemExit(core_runtime.run_core(["--socket", sys.argv[1]]))
"""
    # Keep Darwin's Unix socket path inside its 104-byte capacity.
    socket_path = tmp_path.parent / f"off-{tmp_path.name[:16]}.sock"
    environment = {**os.environ, "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "state"),
                   "XDG_CONFIG_HOME": str(tmp_path / "config"), "JRBAR_TESTING": "1",
                   "JRBAR_STATE_DIR": str(tmp_path.parent / "off-state"), "PYTHONPATH": str(ROOT / "src")}
    environment.pop("PYTEST_CURRENT_TEST", None)
    completed = subprocess.run(
        [sys.executable, "-c", script, str(socket_path)], cwd=ROOT, env=environment,
        capture_output=True, text=True, timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    assert "disabled-import-receipt [[], []]" in completed.stdout, completed.stdout
