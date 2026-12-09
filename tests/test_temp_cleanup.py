from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.check_temp_leaks import run

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("leak", [False, True])
def test_command_guard_detects_leaks_and_removes_only_its_run(leak, tmp_path):
    marker = tmp_path / "root.txt"
    script = (
        "import os; from pathlib import Path; "
        f"Path({str(marker)!r}).write_text(os.environ['TMPDIR']); "
        + ("(Path(os.environ['TMPDIR']) / 'TemporaryDirectory.leaked').mkdir()" if leak else "")
    )
    assert run([sys.executable, "-c", script]) == int(leak)
    assert not Path(marker.read_text()).exists()
    assert marker.is_file()


@pytest.mark.parametrize(("leak", "builder", "discarded", "workers"), [
    (False, False, False, 0), (True, False, False, 0),
    (False, True, False, 0), (False, True, True, 0),
    (False, False, False, 2), (True, False, False, 2),
])
def test_session_finish_detects_leaks_before_sandbox_cleanup(
    tmp_path, monkeypatch, leak, builder, discarded, workers,
):
    # The release gate runs this suite with options in the environment. The
    # inner run must not pick them up.
    monkeypatch.setenv("PYTEST_ADDOPTS", "-n 2")
    project = tmp_path / "project"
    project.mkdir()
    (project / "conftest.py").write_text((ROOT / "tests/conftest.py").read_text())
    (project / "pytest.ini").write_text(
        "[pytest]\ntmp_path_retention_count = 0\ntmp_path_retention_policy = none\n"
    )
    body = (
        "import tempfile\nfrom pathlib import Path\n"
        "def test_sample(tmp_path):\n"
        "    (tmp_path / 'fixture-file').touch()\n"
    )
    if leak:
        body += "    (Path(tempfile.gettempdir()) / 'jrbar-leaked').mkdir()\n"
    if builder:
        body += (
            "    import os, selectors, subprocess, sys\n"
            "    from jrbar.token_history_index import shared_index\n"
            "    index = shared_index(Path(os.environ['XDG_STATE_HOME']) / 'jrbar/token-history.sqlite3')\n"
            "    child = subprocess.Popen([sys.executable, '-c', "
            "'import signal; print(1, flush=True); signal.pause()'], stdout=subprocess.PIPE)\n"
            "    index.child = child\n"
            "    with selectors.DefaultSelector() as ready:\n"
            "        ready.register(child.stdout, selectors.EVENT_READ)\n"
            "        assert ready.select(timeout=5)\n"
            "    assert child.stdout.readline() == b'1\\n'\n"
            f"    Path({str(project / 'child.pid')!r}).write_text(str(child.pid))\n"
        )
    if discarded:
        body += "    from jrbar import token_history_index; token_history_index._INDEXES.clear()\n"
    if builder:
        (project / "late_history.py").write_text(
            "def pytest_sessionfinish(session, exitstatus):\n"
            "    from jrbar import token_history_index as history\n"
            "    history.set_enabled(True)\n"
            "    assert not history.history_enabled(), 'shutdown reopened history'\n"
        )
        with (project / "conftest.py").open("a") as stream:
            stream.write("\npytest_plugins = ['late_history']\n")
    (project / "test_sample.py").write_text(body)
    run_temp = tmp_path / "temp"
    run_temp.mkdir()
    if workers:
        (project / "late_sandbox.py").write_text(
            "import os, pytest\nfrom pathlib import Path\n"
            "@pytest.hookimpl(trylast=True)\n"
            "def pytest_unconfigure(config):\n"
            "    if hasattr(config, 'workerinput'):\n"
            "        state = Path(os.environ['XDG_STATE_HOME'])\n"
            "        state.mkdir(parents=True, exist_ok=True)\n"
            "        (state / 'late-worker-write').touch()\n"
        )
        with (project / "conftest.py").open("a") as stream:
            stream.write("\npytest_plugins = ['late_sandbox']\n")
    command = [sys.executable, "-m", "pytest", "-q", str(project)]
    if workers:
        command.extend(["-p", "xdist.plugin", "-n", str(workers), "--dist", "loadfile"])
    # The inner run takes its options from `command` alone. Options the outer
    # run was given through the environment (say `-n 4`) would change what it
    # prints.
    inner_env = dict(os.environ, TMPDIR=str(run_temp), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    inner_env.pop("PYTEST_ADDOPTS", None)
    result = subprocess.run(
        command,
        env=inner_env,
        capture_output=True, text=True, check=False, timeout=120,
    )
    if builder:
        child_pid = int((project / "child.pid").read_text())
        try:
            with pytest.raises(ProcessLookupError):
                os.kill(child_pid, 0)
        finally:
            try:
                os.kill(child_pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
    assert result.returncode == int(leak), result.stdout + result.stderr
    assert f"temporary entries left by this run: {int(leak)}" in result.stdout
    assert list(run_temp.iterdir()) == []
