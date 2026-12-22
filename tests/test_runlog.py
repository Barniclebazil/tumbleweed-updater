"""The copy of each update's output that is kept on disk."""

import os
import stat
from datetime import datetime, timedelta

import pytest

from tumbleweed_updater.runlog import RunLog, log_dir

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
