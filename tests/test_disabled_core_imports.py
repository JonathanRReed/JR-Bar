"""Boot a source daemon in a fresh home and inspect disabled transport imports."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_disabled_optional_services_stay_unloaded(tmp_path):
    script = """
import json
import os
import sys
import threading
from pathlib import Path

settings = Path(os.environ["XDG_CONFIG_HOME"]) / "jrbar" / "settings.json"
settings.parent.mkdir(parents=True)
settings.write_text('{"agent_keep_awake_enabled":false,"closed_lid_awake_policy":"never"}')

def refuse_power(event, args):
    if event == "subprocess.Popen" and Path(os.fsdecode(args[0])).name in {"caffeinate", "pmset", "sudo"}:
        raise OSError("power changes are outside the boot fixture")

sys.addaudithook(refuse_power)

from jrbar import _status_bar_production, core_power, core_runtime, daemon_controller, device_inventory
from jrbar.application_composition import compose_status_bar_application
from jrbar.battery import BatterySnapshot
from jrbar.battery_runtime import BatteryObservationService
from jrbar import provider_usage_sync_cache
from jrbar.provider_usage_runtime import ProviderUsageState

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
    core_power.set_presence(self, {})
    assert self._cliproxy_hub_snapshots(0.0) == ()
    assert provider_usage_sync_cache.refresh_cached_merged_sync(ProviderUsageState((), None, None, False)) is None
    expected_off = {
      "jrbar.cloud_ingest", "jrbar.serve", "jrbar.ntfy_alert", "jrbar.webhook_delivery",
      "jrbar.calendar_watch", "jrbar.reminders_watch", "jrbar.native_eventkit", "jrbar.firmware_update",
      "jrbar.remote_peers", "jrbar.effect_pack_store", "jrbar.effect_packs",
      "jrbar.creator_micro_hidapi", "jrbar.optional_integration_runtime",
      "jrbar.cliproxy_hub", "jrbar.sd_eject_guard_launch", "jrbar.provider_usage_sync",
      "jrbar.provider_usage_sync_runtime", "jrbar.provider_usage_sync_transport",
    }
    owned_threads = [thread.name for thread in threading.enumerate()]
    unexpected = sorted(expected_off & sys.modules.keys())
    unexpected_threads = [name for name in owned_threads if any(
        word in name.lower() for word in ("cloudingest", "webhook", "phonealert", "eventkit", "firmware",
                                         "remotepeer", "ledgerpublish", "optionalintegration", "deckprobe",
                                         "creatormicro", "deckslot"))]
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
