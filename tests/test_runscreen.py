"""The steps, the list and the headlines of the update screen, without Qt."""

import pytest

from tumbleweed_updater import choices, runscreen
from tumbleweed_updater.choices import Pick
from tumbleweed_updater.follow import Stage, State
from tumbleweed_updater.runscreen import Mark, Mode, Work
from tumbleweed_updater.sources import (
    Action,
    FirmwareUpdate,
    FlatpakRef,
    Package,
    ZypperResult,
)

GONE = Package("prog", Action.REMOVE, "", "1-1", "x86_64")
LIB = Package("lib", Action.UPGRADE, "2-1", "1-1", "x86_64")
TOOL = Package("tool", Action.UPGRADE, "2-1", "1-1", "x86_64")
NEW = Package("extra", Action.INSTALL, "1-1", "", "x86_64")
CLASH = ZypperResult(
    needs_decision=True,
    settled=[LIB, GONE, TOOL, NEW],
    settled_download=19_073_934,
    kept=[TOOL],
    kept_download=3_131_035,
)
GIMP = FlatpakRef("org.gimp.GIMP", "3.0.6", "stable", "flathub", "system")
MOUSE = FirmwareUpdate("Mouse", "1.0", "1.1")


def _work(z=CLASH, pick=None, **more):
    choice = choices.before(z)
    option = next((o for o in choice.options if o.pick is pick), None) if choice else None
    options = {"system": True, "confirm": False, "flatpaks": [], "firmware": []}
    return runscreen.work(z, option, **{**options, **more})


def _marks(steps):
    return {s.name: s.mark for s in steps}


def test_the_work_is_what_the_chosen_answer_does():
    everything, keep = _work(pick=Pick.EVERYTHING), _work(pick=Pick.KEEP)
    assert everything.packages == CLASH.settled and not everything.held
    assert everything.choice == "Remove prog"
    assert (keep.packages, keep.download) == ([TOOL], 3_131_035)
    assert keep.held == [LIB, GONE] and keep.choice == "Hold prog"
    none = _work(system=False, flatpaks=[GIMP])
    assert not none.packages and not none.choice and none.flatpaks == [GIMP]


def test_steps_with_nothing_to_do_are_left_out():
    names = lambda w, mode=Mode.RUNNING: [s.name for s in runscreen.steps(w, mode)]
    everything = _work(pick=Pick.EVERYTHING, confirm=True, flatpaks=[GIMP], firmware=[MOUSE])
    assert names(everything, Mode.CHOICE) == [
        "Your choice", "Prepare", "Confirm", "Download", "Install", "Finish",
        "Flatpak apps", "Firmware",
    ]
    assert names(Work(system=False, flatpaks=[GIMP])) == ["Flatpak apps"]
    assert "Download" not in names(Work([GONE]))
    # Before an answer is selected there is nothing to download yet.
    assert names(Work(), Mode.CHOICE) == ["Your choice", "Prepare"]


def test_the_marks_follow_the_stage():
    w = _work(pick=Pick.EVERYTHING, flatpaks=[GIMP])
    before = _marks(runscreen.steps(w, Mode.CHOICE))
    assert before.pop("Your choice") is Mark.ASKING
    assert set(before.values()) == {Mark.WAITING}
    running = runscreen.steps(w, Mode.RUNNING, Stage.INSTALL, lambda s: 83)
    assert _marks(running) == {
        "Your choice": Mark.DONE, "Prepare": Mark.DONE, "Download": Mark.DONE,
        "Install": Mark.BUSY, "Finish": Mark.WAITING, "Flatpak apps": Mark.WAITING,
    }
    assert {s.name: s.note for s in running} == {
        "Your choice": "Remove prog", "Prepare": "1 min 23 s", "Download": "19.1 MB",
        "Install": "4 changes", "Finish": "", "Flatpak apps": "1 app",
    }
    asking = runscreen.steps(w, Mode.RUNNING, Stage.INSTALL, asking=True)
    assert _marks(asking)["Install"] is Mark.ASKING
    stopped = _marks(runscreen.steps(w, Mode.STOPPED, Stage.INSTALL))
    assert stopped["Install"] is Mark.STOPPED and stopped["Finish"] is Mark.WAITING


def test_a_step_that_stop_dropped_is_not_ticked_off():
    w = _work(pick=Pick.EVERYTHING, flatpaks=[GIMP])
    left_out = frozenset({Stage.FLATPAK})
    marks = _marks(runscreen.steps(w, Mode.FINISHED, Stage.FINISH, left_out=left_out))
    assert marks.pop("Flatpak apps") is Mark.WAITING
    assert set(marks.values()) == {Mark.DONE}


def test_the_list_puts_removals_first_and_names_what_stays():
    w = _work(pick=Pick.EVERYTHING, flatpaks=[GIMP], firmware=[MOUSE])
    assert [g.title for g in runscreen.groups(w)] == [
        "To be removed (1)", "To be installed (1)", "To be updated (2)",
        "Flatpak apps (1)", "Firmware (1)",
    ]
    assert runscreen.groups(w)[0].rows[0].version == "1-1"
    done = [g.title for g in runscreen.groups(w, done=True)]
    assert done[:3] == ["Removed (1)", "Installed (1)", "Updated (2)"]
    keep = runscreen.groups(_work(pick=Pick.KEEP))
    assert [g.title for g in keep] == ["To be updated (1)", "Held at the currently installed version (2)"]
    assert [(r.name, r.version) for r in keep[1].rows] == [("lib", "1-1"), ("prog", "1-1")]


def test_a_replaced_package_is_not_called_removed():
    z = ZypperResult(packages=[GONE, NEW], replaced=["prog"])
    titles = [g.title for g in runscreen.groups(_work(z))]
    assert titles == ["Replaced by a new package (1)", "To be installed (1)"]


def _row(place=None, step="", going=False):
    return runscreen.Row("x", "1", place=place, step=step, going=going)


@pytest.mark.parametrize(
    "row, options, expected",
    [
        (_row(0), {}, (State.BUSY, "Installing")),
        (_row(0, going=True), {}, (State.BUSY, "Removing")),
        (_row(1), {}, (State.DOWNLOADED, "Downloaded")),
        # Not told about, so nothing is known: still waiting.
        (_row(9), {}, (State.WAITING, "Waiting")),
        (_row(0), {"ended": True}, (State.SKIPPED, "Not finished")),
        (_row(1), {"ended": True}, (State.SKIPPED, "Not done")),
        (_row(2), {"ended": True}, (State.SKIPPED, "Left out")),
        # zypper does not mention every package it replaces.
        (_row(1), {"succeeded": {"zypper"}, "ended": True}, (State.DONE, "Installed")),
        (_row(2), {"succeeded": {"zypper"}, "ended": True}, (State.SKIPPED, "Left out")),
        (_row(), {}, (None, "Held")),
        (_row(step="firmware"), {}, (State.WAITING, "Waiting")),
        (_row(step="zypper"), {}, (State.BUSY, "Updating")),
        (_row(step="firmware"), {"ended": True}, (State.SKIPPED, "Not done")),
        (_row(step="firmware"), {"succeeded": {"firmware"}}, (State.DONE, "Installed")),
        (
            _row(step="firmware"),
            {"succeeded": {"firmware"}, "replies": {"firmware": {"n"}}},
            (State.SKIPPED, "Not updated"),
        ),
        # One device yes and one no: fwupdmgr does not say which.
        (
            _row(step="firmware"),
            {"succeeded": {"firmware"}, "replies": {"firmware": {"n", ""}}},
            (State.SKIPPED, "See terminal"),
        ),
    ],
)
def test_the_word_beside_a_row(row, options, expected):
    states = [State.BUSY, State.DOWNLOADED, State.SKIPPED]
    given = {"succeeded": set(), "replies": {}, **options}
    ended = given.pop("ended", False)
    assert (
        runscreen.row_state(row, states, "zypper", given["succeeded"], given["replies"], ended=ended)
        == expected
    )


def test_what_is_happening_now():
    now = runscreen.now
    assert now(Stage.READY, doing="Testing how fast the servers are").left == (
        "Testing how fast the download servers are"
    )
    # A heading nobody has translated for the screen stays in the terminal.
    assert now(Stage.READY, doing="Something else").left == ""
    down = now(Stage.DOWNLOAD, got=11_500_000, need=19_073_934, speed=5_400_000)
    assert (down.left, down.right) == ("11.5 of 19.1 MB", "5.4 MB a second")
    assert 0.6 < down.share < 0.61
    # Before zypper has given a size, packages are counted.
    assert now(Stage.DOWNLOAD, done=2, total=8).left == "2 of 8 packages"
    install = now(Stage.INSTALL, done=3, total=4, package=LIB)
    assert (install.left, install.right, install.share) == ("Installing lib", "3 of 4", 0.5)
    assert now(Stage.INSTALL, done=1, total=4, package=GONE).left == "Removing prog"
    flatpak = now(Stage.FLATPAK, flatpak=0.4, flatpaks=[GIMP])
    assert (flatpak.share, flatpak.left) == (0.4, "org.gimp.GIMP")
    assert "cannot be stopped" in now(Stage.FIRMWARE).left


def test_the_summary_before_confirming_mentions_what_comes_later():
    w = _work(pick=Pick.EVERYTHING, confirm=True, flatpaks=[GIMP], firmware=[MOUSE])
    text = runscreen.confirm_text(w)
    assert text.startswith("2 updates and 1 new package are installed, and 1 package is removed.")
    assert "1 Flatpak app and the firmware are updated, and you are asked" in text
    assert "After that" not in runscreen.confirm_text(_work(pick=Pick.KEEP))


def test_the_headline_while_it_runs():
    head = runscreen.running_headline
    assert head(0) == ("Updating your computer", "Started less than a minute ago")
    assert head(4)[1] == "Started 4 min ago"
    assert head(4, asking=True)[0] == "The update needs an answer"
    assert head(4, asking=True, confirming=True)[0] == "Ready to install"


def test_the_headline_does_not_claim_more_than_was_installed():
    def head(w, **more):
        return runscreen.finished_headline(w, **{"seconds": 96, "restart": False, **more})

    everything, keep = _work(pick=Pick.EVERYTHING), _work(pick=Pick.KEEP, flatpaks=[GIMP])
    assert head(everything) == (
        "Your system is up to date", "All updates were installed in 1 min 36 s."
    )
    assert head(everything, restart=True)[0] == "Restart to finish updating"
    assert head(keep) == (
        "The updates you chose are installed",
        "1 package and 1 app were installed. 2 packages stay at the currently installed "
        "version.",
    )
    # Nothing may be waiting for what is kept, and it is still not everything.
    alone = _work(ZypperResult(packages=[TOOL], keeping=["prog"]))
    assert head(alone) == (
        "The updates you chose are installed", "1 package was installed."
    )
    assert head(everything, left=1)[0] == "The updates you chose are installed"
    assert "except lib, which stays" in head(everything, skipped=["lib"])[1]
    assert "left out" in head(everything, declined=True)[1]


def test_a_stopped_update_says_how_far_it_got():
    def head(nothing=False, system_done=False, stopped=True):
        return runscreen.stopped_headline(
            nothing=nothing, system_done=system_done, stopped=stopped
        )

    assert head(nothing=True)[1] == "Nothing on this computer has changed"
    assert head(system_done=True)[1] == "The system packages are installed"
    assert head()[1] == "Some of the updates may be installed"
    assert head(stopped=False)[0] == "The update did not finish"


def test_notes_point_at_the_terminal():
    assert runscreen.finished_notes(script_failed=False, notes=False) == ""
    both = runscreen.finished_notes(script_failed=True, notes=True)
    assert "reported an error" in both and "have a note for you" in both


def test_the_list_has_room_for_every_word():
    rows = [
        runscreen.Row("a", "1", place=0),
        runscreen.Row("a", "1", place=0, going=True),
        runscreen.Row("a", "1", step="firmware"),
        runscreen.Row("a", "1"),
    ]
    said = {
        runscreen.row_state(row, [state], step, done, {"firmware": replies}, ended=ended)[1]
        for row in rows
        for state in State
        for step in ("zypper", "firmware")
        for done in (set(), {"zypper"}, {"zypper", "firmware"})
        for replies in (set(), {"n"}, {"y", "n"})
        for ended in (False, True)
    }
    assert said == set(runscreen.STATE_WORDS)
