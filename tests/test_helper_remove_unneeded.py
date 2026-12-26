"""helper/remove-unneeded: what it refuses, and when it waits."""

import importlib.machinery
import importlib.util
from pathlib import Path

import pytest

from tumbleweed_updater.repos import LOCKED_MESSAGE

REPO_ROOT = Path(__file__).resolve().parent.parent
_loader = importlib.machinery.SourceFileLoader(
    "helper_remove_unneeded", str(REPO_ROOT / "helper" / "remove-unneeded")
)
_spec = importlib.util.spec_from_loader("helper_remove_unneeded", _loader)
helper = importlib.util.module_from_spec(_spec)
_loader.exec_module(helper)


@pytest.fixture
def run(monkeypatch):
    """main() with a package lock that is free and a removal that works."""
    state = {"free": True, "error": None, "removed": None, "ignored": []}
    monkeypatch.setenv("ZYPP_LOCK_TIMEOUT", "")

    def remove(names):
        state["removed"] = names
        return state["error"]

    def wait(_seconds, ours):
        assert helper.HELPER_CHECK in ours
        return state["free"], ""

    monkeypatch.setattr(helper.unneeded, "remove", remove)
    monkeypatch.setattr(helper.packagekit, "wait_for_lock", wait)
    monkeypatch.setattr(
        helper.signal, "signal", lambda *args: state["ignored"].append(args)
    )

    def main(*args):
        monkeypatch.setattr(helper.sys, "argv", ["remove-unneeded", *args])
        return helper.main()

    return state, main


def test_success_says_nothing(run, capsys):
    state, main = run
    assert main("one", "two") == 0
    assert state["removed"] == ["one", "two"]
    # It outlives the app, and waits for a check that gets in between.
    assert state["ignored"] == [(helper.signal.SIGHUP, helper.signal.SIG_IGN)]
    assert int(helper.os.environ["ZYPP_LOCK_TIMEOUT"]) > 30
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("args", [(), ("",), ("one", "--clean-deps"), ("-y",)])
def test_an_option_or_nothing_at_all_is_refused(run, args):
    state, main = run
    assert main(*args) == 2
    assert state["removed"] is None


def test_a_failure_is_passed_on(run, capsys):
    state, main = run
    state["error"] = "zypper exited 8"
    assert main("one") == 1
    assert capsys.readouterr().err == "zypper exited 8\n"


def test_a_lock_that_stays_taken_removes_nothing(run, capsys):
    state, main = run
    state["free"] = False
    assert main("one") == 1
    assert state["removed"] is None
    assert capsys.readouterr().err.strip() == LOCKED_MESSAGE
