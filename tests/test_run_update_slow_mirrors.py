"""run-update's speed test: the minimum for every zypper it starts, the
option that switches it off, and the retry when the minimum was too much."""

import importlib.machinery
import importlib.util
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
_loader = importlib.machinery.SourceFileLoader(
    "helper_run_update_speed", str(REPO_ROOT / "helper" / "run-update")
)
_spec = importlib.util.spec_from_loader("helper_run_update_speed", _loader)
helper = importlib.util.module_from_spec(_spec)
_loader.exec_module(helper)
mirrorspeed = helper.mirrorspeed
FLAG = mirrorspeed.ALLOW_SLOW_MIRRORS


@pytest.fixture
def world(monkeypatch):
    """A stand-in for zypper and the network. Records each command with the
    ZYPP_CONF it would have inherited, and every heading printed."""
    state = {
        "calls": [],
        "headings": [],
        "speed_tests": 0,
        "refresh": [(0, "")],
        "dup": 0,
        "dup_output": "Operation too slow. Less than 9 bytes/sec",
        "speed": mirrorspeed.SpeedTest({"http://a/": 10_000_000}),
    }
    monkeypatch.setattr(helper.os, "environ", dict(helper.os.environ))
    helper.os.environ.pop("ZYPP_CONF", None)
    monkeypatch.setattr(helper.packagekit, "lock_holder", lambda: None)
    monkeypatch.setattr(helper, "_missing_sources", lambda output: [])
    monkeypatch.setattr(helper, "_heading", state["headings"].append)
    monkeypatch.setattr(
        mirrorspeed, "zypp_config", lambda minimum: f"[main]\nmin = {minimum}\n"
    )

    def speed_test():
        state["speed_tests"] += 1
        return state["speed"]

    monkeypatch.setattr(mirrorspeed, "run_speed_test", speed_test)

    def run_zypper(argv):
        state["calls"].append((argv, helper.os.environ.get("ZYPP_CONF")))
        return (state["dup"], state["dup_output"]) if "dup" in argv else state["refresh"].pop(0)

    def run(argv):
        state["calls"].append((argv, helper.os.environ.get("ZYPP_CONF")))
        return 0

    monkeypatch.setattr(helper, "_run_zypper", run_zypper)
    monkeypatch.setattr(helper, "_run", run)
    return state


def _main(monkeypatch, *args):
    monkeypatch.setattr(helper.sys, "argv", ["run-update", *args])
    return helper.main()


def test_every_zypper_gets_the_minimum_and_it_is_gone_afterwards(monkeypatch, world):
    assert _main(monkeypatch, "--cleanup", "-y") == 0
    confs = {c for _argv, c in world["calls"]}
    assert len(confs) == 1 and None not in confs
    assert [argv[1] for argv, _c in world["calls"]] == ["refresh", "dup", "clean"]
    assert "ZYPP_CONF" not in helper.os.environ
    assert not Path(confs.pop()).exists()
    assert world["speed_tests"] == 1
    assert any("will be skipped" in h for h in world["headings"])


def test_the_option_switches_it_off(monkeypatch, world):
    assert _main(monkeypatch, FLAG, "--cleanup", "-y") == 0
    assert world["speed_tests"] == 0
    assert {c for _argv, c in world["calls"]} == {None}
    # Stripped as our own, not handed to zypper dup.
    dup = next(argv for argv, _c in world["calls"] if "dup" in argv)
    assert FLAG not in dup and "--cleanup" not in dup


def test_the_option_after_a_dup_option_is_refused(monkeypatch, world):
    assert _main(monkeypatch, "-y", FLAG) == 2
    assert world["calls"] == []


def test_no_minimum_when_the_test_found_nothing(monkeypatch, world):
    world["speed"] = mirrorspeed.SpeedTest()
    assert _main(monkeypatch, "-y") == 0
    assert {c for _argv, c in world["calls"]} == {None}
    assert any("Couldn't test" in h for h in world["headings"])


def test_a_refresh_failed_by_the_minimum_is_run_again_without_it(monkeypatch, world):
    world["refresh"] = [(4, "Timeout reached Curl error (28)"), (0, "")]
    assert _main(monkeypatch, "-y") == 0
    refreshes = [c for argv, c in world["calls"] if "refresh" in argv]
    assert refreshes[0] is not None and refreshes[1] is None
    dup = next((argv, c) for argv, c in world["calls"] if "dup" in argv)
    assert dup[1] is None and "--no-refresh" not in dup[0]


def test_an_administrator_s_own_minimum_is_used_and_said_so(monkeypatch, world):
    monkeypatch.setattr(mirrorspeed, "zypp_config", lambda minimum: None)
    assert _main(monkeypatch, "-y") == 0
    assert {c for _argv, c in world["calls"]} == {None}
    assert any("own settings" in h for h in world["headings"])
    assert not any("skipped" in h for h in world["headings"])


def test_a_failed_upgrade_with_a_minimum_says_how_to_switch_it_off(monkeypatch, world):
    world["dup"] = 8
    assert _main(monkeypatch, "-y") == 8
    assert helper._SLOW_SERVERS_HINT in world["headings"]


def test_a_failed_upgrade_without_a_minimum_does_not_mention_it(monkeypatch, world):
    world["dup"] = 8
    assert _main(monkeypatch, FLAG, "-y") == 8
    assert helper._SLOW_SERVERS_HINT not in world["headings"]


def test_saying_no_at_a_question_brings_no_advice_about_servers(monkeypatch, world):
    """Seen on 26/12/2026: "c" at a package clash, and then this."""
    world["dup"], world["dup_output"] = 4, "Choose from above solutions (c): c"
    assert _main(monkeypatch, "-y") == 4
    assert helper._SLOW_SERVERS_HINT not in world["headings"]
