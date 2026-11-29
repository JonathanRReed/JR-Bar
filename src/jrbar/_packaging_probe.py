"""Run the frozen daemon in an isolated home for the packaging verifier."""
from __future__ import annotations

import json
import os
import socket
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .runtime_images import loaded_images

FORBIDDEN_MODULES = frozenset({"objc", "AppKit", "Cocoa", "Foundation", "WebKit", "Quartz", "EventKit", "JavaScriptCore"})


def forbidden_images(images):
    return sorted(name for name in images if any(marker in name.lower() for marker in
                  ("/appkit.framework/", "/webkit.framework/", "/webkitlegacy.framework/", "/objc/_", "pyobjc")))


def inventory():
    images = loaded_images()
    modules = sorted(sys.modules)
    return {"images": images, "modules": modules,
            "forbidden_images": forbidden_images(images),
            "forbidden_modules": [name for name in modules if name.split(".")[0] in FORBIDDEN_MODULES]}


def run(root: Path) -> int:
    root = root.resolve(strict=True)
    if Path.home().resolve() != root or os.environ.get("JRBAR_TESTING") != "1":
        raise RuntimeError("packaging probe requires its own temporary HOME and JRBAR_TESTING=1")
    for variable, leaf in (("XDG_CONFIG_HOME", "config"), ("XDG_STATE_HOME", "state"), ("XDG_CACHE_HOME", "cache")):
        if Path(os.environ.get(variable, "/")).resolve() != root / leaf:
            raise RuntimeError("packaging probe requires isolated XDG directories")

    worker_probe_active = False
    worker_command = [sys.executable, "usage-index"] if getattr(sys, "frozen", False) else [
        sys.executable, "-m", "jrbar", "usage-index",
    ]

    def guard(event, args):
        if event == "subprocess.Popen":
            environment = args[3]
            if (worker_probe_active and args[0] == sys.executable and args[1] == worker_command
                    and isinstance(environment, dict) and environment.get("HOME") == os.environ.get("HOME")):
                return
            raise OSError("packaging probe refuses external commands")
        if event == "socket.connect":
            if args[0].family != socket.AF_UNIX or not Path(os.fsdecode(args[1])).resolve().is_relative_to(root):
                raise OSError("packaging probe permits only sockets in its temporary HOME")
        if event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
            flags = args[2]
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                path = Path(os.fsdecode(args[0])).resolve()
                if not path.is_relative_to(root) and path != Path("/dev/null"):
                    raise OSError("packaging probe refuses writes outside its temporary HOME")

    sys.addaudithook(guard)
    from . import core_runtime, daemon_controller
    from .cli_entry import jrbar_main
    from .daemon_loop import Timer, application
    from .memory_probe import resident_bytes
    from .settings import default_settings_path

    # Only the explicit re-exec below exercises the worker. Seed one known
    # local bucket so importing the module alone cannot pass the receipt.
    settings_file = default_settings_path()
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text('{"token_history_enabled":false}')
    transcript = root / ".claude" / "projects" / "synthetic" / "session.jsonl"
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps({
        "type": "assistant", "timestamp": datetime.now(timezone.utc).isoformat(),
        "sessionId": "synthetic", "message": {"id": "synthetic", "model": "claude-sonnet-4-5",
                                             "usage": {"input_tokens": 100, "output_tokens": 20}},
    }) + "\n")

    daemon_controller.discover_devices = lambda **_: []
    build = core_runtime.build_headless_controller_class

    def headless_class():
        cls = build()
        cls._core_deck_probe_now = lambda self: None
        return cls

    core_runtime.build_headless_controller_class = headless_class
    samples = []
    outcome = []
    started = time.monotonic()

    class Observer:
        def sample_(self, timer):
            nonlocal worker_probe_active
            controller = application().delegate
            fallback = controller._core_environment_fallback
            samples.append({"rss_bytes": resident_bytes(), "elapsed_seconds": time.monotonic() - started,
                            "fallback_active": fallback is not None and fallback.native is not None})
            if len(samples) < 4:
                return
            timer.invalidate()
            from ._packaging_native import exercise

            steps = exercise(inventory)
            from .usage_index_worker import history_document

            worker_probe_active = True
            try:
                document = history_document(controller.settings, "claude", 30)
                worker = {"records": document["records"], "reading_files": document["reading_files"],
                          "input_tokens": sum(day["tokens_in"] for day in document["days"])}
            except Exception as error:
                worker = {"error": type(error).__name__}
            finally:
                worker_probe_active = False
            receipt = inventory()
            receipt.update(schema=2, native_steps=steps,
                           usage_index_worker=worker,
                           doctor_appkit_loaded=controller._core_doctor_document()["appkit_loaded"],
                           frozen=bool(getattr(sys, "frozen", False)), pid=os.getpid(), samples=samples,
                           socket_ready=controller._core is not None and controller._core.socket_path == root / "core.sock"
                           and (root / "core.sock").is_socket())
            (root / "runtime.json").write_text(json.dumps(receipt, indent=2) + "\n")
            outcome.append(receipt)
            application().terminate_(None)

    observer = Observer()
    timer = Timer.timerWithTimeInterval_target_selector_userInfo_repeats_(1.0, observer, "sample:", None, True)
    timer.setFireDate_(time.monotonic() + 6.0)
    application().add_timer(timer)
    result = jrbar_main(["core", "--socket", str(root / "core.sock")])
    return result if result else (0 if outcome else 1)


if __name__ == "__main__":
    raise SystemExit(run(Path(sys.argv[1])))
