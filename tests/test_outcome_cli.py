"""``jrbar outcomes`` against a fake monitor.

A Unix socket in a temporary folder plays the monitor: it sends ``hello`` and
answers ``outcomes_report`` from the example in docs/CORE-PROTOCOL.md. No
daemon, no real records.
"""

from __future__ import annotations

import io
import json
import re
import socket
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from jrbar import cli_entry
from jrbar.outcome_cli import main

PROTOCOL = Path(__file__).parents[1] / "docs" / "CORE-PROTOCOL.md"
EXAMPLES = [json.loads(text) for text in re.findall(r"```json\n(.*?)```", PROTOCOL.read_text().partition(
    "\n### Outcomes\n")[2].partition("\n### ")[0], re.DOTALL)]
REPORT = next(example for example in EXAMPLES if "projects" in example)


def answering(**changes) -> Callable[[dict], dict]:
    """Answers like ``outcomes_report``: rows only on request."""

    def answer(command: dict) -> dict:
        report = {**REPORT, **changes}
        return {"ok": True, "result": report if command["args"].get("rows") else {**report, "rows": []}}

    return answer


class FakeCore:
    """One client at a time: ``hello``, then a reply to each command from
    ``answer``. It records every command it was sent."""

    def __init__(self, path: Path, answer: Callable[[dict], dict],
                 capabilities: tuple[str, ...] = ("sessions", "history", "outcomes")) -> None:
        self.path = path
        self.answer = answer
        self.capabilities = list(capabilities)
        self.commands: list[dict] = []
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(path))
        self.server.listen(1)
        self.server.settimeout(5)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                connection.settimeout(5)
                try:
                    self._send(connection, {"t": "hello", "v": 1, "core_version": "test",
                                            "capabilities": self.capabilities})
                    buffer = b""
                    while chunk := connection.recv(65536):
                        buffer += chunk
                        while b"\n" in buffer:
                            line, buffer = buffer.split(b"\n", 1)
                            command = json.loads(line)
                            self.commands.append(command)
                            self._send(connection, {"t": "reply", "v": 1, "id": command["id"],
                                                    **self.answer(command)})
                except OSError:
                    continue

    @staticmethod
    def _send(connection: socket.socket, frame: dict) -> None:
        connection.sendall((json.dumps(frame) + "\n").encode())

    def close(self) -> None:
        self.server.close()


@pytest.fixture
def serve(short_tmp_path):
    """Start a fake monitor that answers with the given function."""
    cores: list[FakeCore] = []

    def start(answer: Callable[[dict], dict] | None = None, **options) -> FakeCore:
        cores.append(FakeCore(short_tmp_path / f"core{len(cores)}.sock", answer or answering(), **options))
        return cores[-1]

    yield start
    for core in cores:
        core.close()


def run(*args: str, core: FakeCore) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    return main([*args, "--socket", str(core.path)], stdout=out, stderr=err), out.getvalue(), err.getvalue()


def test_the_week_in_one_sentence_and_one_table(serve) -> None:
    core = serve()
    code, out, err = run(core=core)
    assert (code, err) == (0, "")
    assert out.splitlines() == [
        "You kept 5 of the 10 sessions that finished in the last 7 days, with 3 not reviewed.",
        "",
        "Project          Kept  Not kept  Skipped  Not reviewed",
        "parser              4         1        0             1",
        "website             1         0        1             1",
        "Unknown project     0         0        0             1",
    ]
    [command] = core.commands
    assert (command["name"], command["args"]) == ("outcomes_report", {"days": 7, "rows": False})


def test_tracking_off_and_short_records_are_said_in_words(serve) -> None:
    empty = {"sessions": 0, "kept": 0, "projects": [], "rows": [], "enabled": False, "complete_from": 1_797_346_800}
    code, out, _ = run("--days", "1", core=serve(answering(**empty, days=1)))
    assert code == 0
    assert out.startswith("No sessions finished in the last day.\nOutcome tracking is off.")
    assert "Records are complete only from 2026-12-1" in out


def test_csv_is_one_line_per_session_and_no_cell_runs_as_a_formula(serve) -> None:
    row = REPORT["rows"][0]
    rows = [{**row, "project": "=1+1"}, {**row, "project": None}, {**row, "project": 'a, "b"'}]
    code, out, err = run("--csv", core=serve(answering(rows=rows, sessions=3)))
    assert (code, err) == (0, "")
    header, formula, unknown, quoted = out.splitlines()
    assert header == "finished_at,provider,project,state,turns"
    assert ",'=1+1," in formula and ",codex,,kept," in unknown and ',"a, ""b""",' in quoted


def test_json_is_the_document_and_a_short_list_is_never_silent(serve) -> None:
    code, out, err = run("--json", core=serve())
    assert code == 0 and json.loads(out) == REPORT
    assert f"only the newest {len(REPORT['rows'])} of 10 sessions" in err


@pytest.mark.parametrize(("options", "answer", "said"), [
    ({"capabilities": ("sessions",)}, None, "too old"),
    ({}, answering(version=1), "different versions"),
])
def test_another_version_is_named(serve, options, answer, said) -> None:
    code, out, err = run(core=serve(answer, **options))
    assert (code, out) == (1, "") and said in err


def test_a_bad_range_asks_nothing(serve) -> None:
    core = serve()
    assert run("--days", "0", core=core)[0] == 2
    assert core.commands == []


def test_the_jrbar_command_reaches_it(serve, capsys) -> None:
    assert cli_entry.jrbar_main(["outcomes", "--socket", str(serve().path)]) == 0
    assert capsys.readouterr().out.startswith("You kept 5 of the 10 sessions")
