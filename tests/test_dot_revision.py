"""A Dot gets firmware only when its hardware revision is known and matches.

Two Dot boards exist, revision 2 and revision 5, and each needs its own image;
every package JR-Bar pins is for revision 2. STATUS.TXT of the builds in the
field does not name the board, so revision 2 is proved by a build only ever
made for it. The serials here are invented.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from jrbar import device_firmware as firmware
from jrbar.firmware_update import eligibility

REV2_BUILD = "app_version 1.0.4\napp_git bedb63ebd0bf\napp_build 2026-08-19T20:08:39Z\nfw_state idle\n"
OTHER_BUILD = "app_version 1.0.4\napp_git 0123456789ab\napp_build 2026-12-01T00:00:00Z\nfw_state idle\n"


def _reading(text: str) -> firmware.FirmwareReading:
    reading = firmware.reading_from_fields(firmware.parse_status_fields("serial SPD-000905\n" + text))
    assert reading is not None
    return reading


def _refusal(text: str):
    return eligibility(_reading(text), firmware.release_for("dot"), battery=None)


def test_a_dot_that_cannot_prove_its_revision_is_never_offered_an_update() -> None:
    refusal = _refusal(OTHER_BUILD)
    assert refusal is not None and refusal.code == "revision_unknown"
    assert "hardware revision" in refusal.message
    identity = _reading(OTHER_BUILD).identity
    assert firmware.is_behind_latest(identity) is None
    assert "firmware upgrade" not in firmware.describe_identity(identity)


def test_a_revision_5_dot_is_told_there_is_no_release_for_it() -> None:
    refusal = _refusal(OTHER_BUILD + "board_revision 5\n")
    assert refusal is not None and refusal.code == "no_release"
    assert "revision 5" in refusal.message


def test_a_dot_running_a_known_revision_2_build_can_be_updated() -> None:
    assert _refusal(REV2_BUILD) is None
    assert _refusal(OTHER_BUILD + "board_revision 2\n") is None


@pytest.mark.parametrize("line", ["board_revision 5", "board_rev 5", "board_revision", "board_revision two"])
def test_a_status_that_disagrees_with_its_build_names_no_revision(line: str) -> None:
    refusal = _refusal(REV2_BUILD + line + "\n")
    assert refusal is not None and refusal.code == "revision_unknown"


def test_the_version_command_says_which_board_it_found(tmp_path: Path) -> None:
    for text, words in ((REV2_BUILD, "hardware revision 2"), (OTHER_BUILD, "hardware revision unknown")):
        (tmp_path / "STATUS.TXT").write_text("serial SPD-000905\n" + text)
        out = io.StringIO()
        assert firmware.run_version_command(tmp_path, as_json=False, out=out) == 0
        assert words in out.getvalue()


def test_every_pinned_dot_package_names_the_board_it_is_for() -> None:
    assert [release.board_revision for release in firmware.RELEASES if release.model == "dot"] == [2]
    assert [release.board_revision for release in firmware.RELEASES if release.model == "pro"] == [None]
