"""run-update for the window's own screen: it installs what the user was shown,
or nothing. The dry runs are stand-ins; the same cases were run with the real
zypper in a container (docs/design/choices.md, section 5)."""

import importlib.machinery
import importlib.util
from pathlib import Path

import pytest

from tumbleweed_updater import clash, sources, statusfile
from tumbleweed_updater.sources import Action, Package, ZypperResult

REPO_ROOT = Path(__file__).resolve().parent.parent
_loader = importlib.machinery.SourceFileLoader(
    "helper_run_update_window", str(REPO_ROOT / "helper" / "run-update")
)
_spec = importlib.util.spec_from_loader("helper_run_update_window", _loader)
helper = importlib.util.module_from_spec(_spec)
_loader.exec_module(helper)


def _update(name):
    return Package(name, Action.UPGRADE, "2", "1")


def _removal(name):
    return Package(name, Action.REMOVE, "", "1")


@pytest.fixture
def world(monkeypatch, tmp_path):
    state = {
        "calls": [],
        "headings": [],
        "dup": 0,
        "trial": ZypperResult(packages=[_update("bash")]),
        "replaced": [],
        "plan": str(tmp_path / "plan.json"),
        "conf": [],
    }
    monkeypatch.setattr(helper.os, "environ", dict(helper.os.environ))
    helper.os.environ.pop("ZYPP_CONF", None)
    monkeypatch.setattr(helper.packagekit, "lock_holder", lambda: None)
    monkeypatch.setattr(helper, "_missing_sources", lambda output: [])
    monkeypatch.setattr(helper, "_heading", state["headings"].append)
    monkeypatch.setattr(
        helper.statusfile,
        "write_plan",
        lambda plan, _write=statusfile.write_plan: _write(plan, state["plan"]),
    )
    monkeypatch.setattr(sources, "dry_run", lambda args, **_k: (state["trial"], ""))
    monkeypatch.setattr(sources, "check_zypper", lambda args: state["trial"])
    monkeypatch.setattr(clash, "explain", lambda z, args: None)
    monkeypatch.setattr(clash, "replaced", lambda z: state["replaced"])

    def run_zypper(argv):
        state["calls"].append(argv)
        state["conf"].append(helper.os.environ.get("ZYPP_CONF"))
        return (state["dup"], "") if "dup" in argv else (0, "")

    monkeypatch.setattr(helper, "_run_zypper", run_zypper)
    monkeypatch.setattr(helper, "_run", lambda argv: state["calls"].append(argv) or 0)
    return state


def _main(monkeypatch, *args):
    monkeypatch.setattr(helper.sys, "argv", ["run-update", "--allow-slow-mirrors", *args])
    return helper.main()


def _dups(world):
    return [argv for argv in world["calls"] if "dup" in argv]


def _not_started(world, code):
    plan = statusfile.read_plan("3", world["plan"])
    return (
        code == 4
        and not _dups(world)
        and plan.outcome == statusfile.CHANGED
        and world["headings"][-1] == helper._NOT_WHAT_WAS_SHOWN
    )


def test_a_plain_update_writes_its_plan_first(monkeypatch, world):
    assert _main(monkeypatch, "--window=3", "--no-recommends") == 0
    assert _dups(world) == [["zypper", "--no-refresh", "dup", "--no-recommends"]]
    plan = statusfile.read_plan("3", world["plan"])
    assert plan.outcome == statusfile.GO and plan.zypper.packages == [_update("bash")]


def test_without_the_window_nothing_is_different(monkeypatch, world):
    assert _main(monkeypatch, "--no-recommends") == 0
    assert _dups(world) == [["zypper", "dup", "--no-recommends"]]
    assert not Path(world["plan"]).exists()


def test_a_clash_nobody_was_asked_about_stops_it(monkeypatch, world):
    world["trial"] = ZypperResult(needs_decision=True)
    assert _not_started(world, _main(monkeypatch, "--window=3"))


def test_a_check_that_fails_leaves_it_to_zypper_to_say_so(monkeypatch, world):
    world["trial"], world["dup"] = ZypperResult(error="no room"), 8
    assert _main(monkeypatch, "--window=3") == 8
    assert _dups(world)


def test_removing_exactly_what_was_agreed(monkeypatch, world):
    world["trial"] = ZypperResult(
        packages=[_update("lib"), _removal("prog"), _removal("old")]
    )
    world["replaced"] = ["old"]
    assert _main(monkeypatch, "--window=3", "--remove=prog") == 0
    assert _dups(world) == [["zypper", "--no-refresh", "dup", sources.SETTLE]]


@pytest.mark.parametrize("agreed", ["prog", "prog,old,more", "other"])
def test_removing_anything_else_stops_it(monkeypatch, world, agreed):
    world["trial"] = ZypperResult(packages=[_removal("prog"), _removal("old")])
    assert _not_started(world, _main(monkeypatch, "--window=3", f"--remove={agreed}"))


def test_a_clash_can_be_settled_with_nothing_removed(monkeypatch, world):
    assert _main(monkeypatch, "--window=3", "--remove=") == 0
    assert _dups(world) == [["zypper", "--no-refresh", "dup", sources.SETTLE]]
    world["calls"].clear()
    world["trial"] = ZypperResult(packages=[_removal("prog")])
    assert _not_started(world, _main(monkeypatch, "--window=3", "--remove="))


def test_a_supplier_change_has_to_be_agreed_to(monkeypatch, world):
    world["trial"] = ZypperResult(
        packages=[_removal("prog"), _update("codec")], supplier_changes=["codec"]
    )
    assert _not_started(world, _main(monkeypatch, "--window=3", "--remove=prog"))
    code = _main(monkeypatch, "--window=3", "--remove=prog", "--switch=codec")
    assert code == 0 and len(_dups(world)) == 1


def test_an_answer_that_still_leaves_a_question_stops_it(monkeypatch, world):
    world["trial"] = ZypperResult(needs_decision=True)
    assert _not_started(world, _main(monkeypatch, "--window=3", "--remove=prog"))


def test_keeping_pins_the_packages_for_the_update_only(monkeypatch, world):
    asked = []

    def keep(names, solver):
        asked.append(names)
        return ZypperResult(packages=[_update("free")]), ["lib", "prog"]

    monkeypatch.setattr(clash, "keep", keep)
    monkeypatch.setattr(clash.mirrorspeed, "whole_config", lambda: "[main]\n")
    assert _main(monkeypatch, "--window=3", "--keep=prog", "--cleanup") == 0
    assert asked == [["prog"]]
    refresh, dup = world["conf"]
    assert refresh is None and dup is not None and not Path(dup).exists()
    assert "ZYPP_CONF" not in helper.os.environ
    assert sources.SETTLE not in _dups(world)[0]
    assert world["calls"][-1] == ["zypper", "clean"]


@pytest.mark.parametrize("code", [0, 8])
def test_after_keeping_zypper_still_knows_what_it_installed_itself(
    monkeypatch, world, tmp_path, code
):
    auto = tmp_path / "AutoInstalled"
    auto.write_text("# generated\nbash\nlib\n")
    monkeypatch.setattr(helper.leftovers, "AUTO_INSTALLED", str(auto))
    monkeypatch.setattr(helper.leftovers, "_rpm", lambda *a: "bash\nlib\nprog\n")
    kept = ZypperResult(packages=[_update("free")]), ["lib", "prog"]
    monkeypatch.setattr(clash, "keep", lambda names, solver: kept)
    monkeypatch.setattr(clash.mirrorspeed, "whole_config", lambda: "[main]\n")
    world["dup"] = code
    run = helper._run_zypper

    def forgets_what_is_locked(argv):
        if "dup" in argv:
            auto.write_text("# generated\nbash\n")
        return run(argv)

    monkeypatch.setattr(helper, "_run_zypper", forgets_what_is_locked)
    _main(monkeypatch, "--window=3", "--keep=prog")
    # prog was the user's own choice, and stays that.
    assert auto.read_text() == "# generated\nbash\nlib\n"


def test_a_stop_waits_until_the_marks_are_back(monkeypatch, world):
    during = []
    kept = ZypperResult(packages=[_update("free")]), ["prog"]
    monkeypatch.setattr(clash, "keep", lambda names, solver: kept)
    monkeypatch.setattr(clash.mirrorspeed, "whole_config", lambda: "[main]\n")
    blocked = lambda: helper.signal.pthread_sigmask(helper.signal.SIG_BLOCK, ())  # noqa: E731
    monkeypatch.setattr(helper.leftovers, "mark_automatic", lambda _n: during.append(blocked()))
    before = blocked()
    assert _main(monkeypatch, "--window=3", "--keep=prog") == 0
    assert {helper.signal.SIGINT, helper.signal.SIGTERM} <= during[0]
    assert blocked() == before


def test_keeping_that_no_longer_works_stops_it(monkeypatch, world):
    monkeypatch.setattr(clash, "keep", lambda names, solver: None)
    assert _not_started(world, _main(monkeypatch, "--window=3", "--keep=prog"))


@pytest.mark.parametrize(
    "args",
    [
        ["--remove=prog"],  # not without a window to have asked
        ["--window=3", "--remove=pr*"],
        ["--window=3", "--keep="],
        ["--window=3", "--switch="],
        ["--window=3", "--remove=", "--keep=a"],
        ["--window=3", "--remove=prog,-y"],
        ["--window=3", "--keep=a", "--remove=b"],
        ["--window=3", "--remove=b", "--keep=a"],
        ["--window=x"],
        ["--window="],
        ["--window=3", "--force-resolution"],
        ["--no-recommends", "--window=3"],
    ],
)
def test_a_malformed_answer_is_refused(monkeypatch, world, capsys, args):
    assert _main(monkeypatch, *args) == 2
    assert world["calls"] == [] and "refusing" in capsys.readouterr().err


def test_a_script_that_failed_is_an_update_that_finished(monkeypatch, world):
    """Exit 107, measured: every package is installed."""
    world["dup"] = 107
    assert _main(monkeypatch, "--window=3", "--cleanup") == 107
    assert world["calls"][-1] == ["zypper", "clean"]


def test_a_stop_while_working_it_out_starts_nothing(monkeypatch, world):
    monkeypatch.setattr(helper, "_must_stop", lambda: "Working out the update" in world["headings"])
    with pytest.raises(SystemExit) as stop:
        _main(monkeypatch, "--window=3")
    assert stop.value.code == 130 and not _dups(world)


@pytest.mark.parametrize("name", ["systemd", "python3-pyside6"])
def test_what_the_computer_needs_is_never_removed(monkeypatch, world, name):
    """Even if that is exactly what the dry run does and the window asked for."""
    world["trial"] = ZypperResult(packages=[_removal(name)])
    assert _not_started(world, _main(monkeypatch, "--window=3", f"--remove={name}"))
