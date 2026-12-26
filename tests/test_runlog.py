"""The copy of each update's output that is kept on disk."""

import os
import stat
from datetime import datetime, timedelta

import pytest

from tumbleweed_updater.runlog import KEEP, REMOVALS, RunLog, add_removal, log_dir

NOW = datetime(2026, 12, 1, 9, 30, 5)


def _text(log):
    log.close()
    with open(log.path, encoding="utf-8") as fh:
        return fh.read()


def test_the_file_is_named_for_the_time_and_only_ours_to_read():
    log = RunLog.start(NOW)
    assert log.path == os.path.join(log_dir(), "update-2026-12-01_09-30-05.log")
    assert stat.S_IMODE(os.stat(log.path).st_mode) == 0o600


def test_a_redrawn_line_is_written_once_as_it_ended():
    log = RunLog.start(NOW)
    log.feed(b"Retrieving: a [10%]\rRetrieving: a [90%]\r")
    log.feed(b"\x1b[2KRetrieving: a [\x1b[32mdone\x1b[0m]\r\nnext\r\n")
    assert _text(log) == "Retrieving: a [done]\nnext\n"


def test_text_cut_in_the_middle_of_a_character_survives():
    log = RunLog.start(NOW)
    data = "Müller\r\n".encode()
    log.feed(data[:2])
    log.feed(data[2:])
    assert _text(log) == "Müller\n"


def test_a_question_with_no_newline_is_not_lost():
    log = RunLog.start(NOW)
    log.feed(b"Continue? [y/n]: ")
    assert _text(log) == "Continue? [y/n]: ".rstrip() + "\n"


def test_a_bar_redrawn_for_ever_does_not_pile_up_in_memory():
    log = RunLog.start(NOW)
    for n in range(20_000):
        log.feed(b"\r%05d of 99999 done" % n)
    assert len(log._pending) < 70_000
    assert _text(log) == "19999 of 99999 done\n"


def test_only_the_newest_logs_are_kept_and_nothing_else_is_touched():
    os.makedirs(log_dir())
    other = os.path.join(log_dir(), "notes.log")
    with open(other, "w"):
        pass
    for n in range(5):
        RunLog.start(NOW + timedelta(days=n), keep=3).close()
    assert sorted(os.listdir(log_dir())) == [
        "notes.log",
        "update-2026-12-03_09-30-05.log",
        "update-2026-12-04_09-30-05.log",
        "update-2026-12-05_09-30-05.log",
    ]


def test_no_room_for_a_log_does_not_stop_the_update(monkeypatch):
    def full(*_a, **_k):
        raise OSError(28, "No space left on device")

    log = RunLog.start(NOW)
    real, log._fh = log._fh, type("Full", (), {"write": full, "close": full})()
    log.feed(b"one\ntwo\n")
    log.close()
    real.close()
    monkeypatch.setattr(os, "makedirs", full)
    assert RunLog.start(NOW) is None


@pytest.mark.parametrize("value", ["", None])
def test_the_folder_falls_back_to_the_usual_one(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("XDG_STATE_HOME")
    else:
        monkeypatch.setenv("XDG_STATE_HOME", value)
    monkeypatch.setenv("HOME", "/home/x")
    assert log_dir() == "/home/x/.local/state/tumbleweed-updater/logs"


def test_removals_are_added_to_one_file_only_we_can_read():
    assert add_removal("first\n") and add_removal("second: Müller\n")
    path = os.path.join(log_dir(), REMOVALS)
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    assert text.startswith("Packages removed with Clean up")
    assert text.count("Packages removed with") == 1
    assert text.endswith("first\nsecond: Müller\n")
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_updates_never_push_the_list_of_removals_out():
    add_removal("first\n")
    for n in range(KEEP + 2):
        RunLog.start(NOW + timedelta(days=n)).close()
    assert REMOVALS in os.listdir(log_dir())
    assert len(os.listdir(log_dir())) == KEEP + 1


def test_a_list_that_cannot_be_written_says_so(tmp_path, monkeypatch):
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "file"))
    assert add_removal("first\n") is False
