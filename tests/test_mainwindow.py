"""Window lifecycle: returning to a clean state after an update.

The app hides to the tray rather than quitting, so the embedded terminal keeps
the last update's transcript for the life of the process unless something
clears it. These cover when that happens and when it must not.
"""

import os
from dataclasses import replace
from datetime import date, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEventLoop, QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QMessageBox

from tumbleweed_updater import dialogs, restart, runlog, wording
from tumbleweed_updater.mainwindow import MainWindow
from tumbleweed_updater.privileged import HELPER_MISSING
from tumbleweed_updater.tray import TrayState
from tumbleweed_updater.repos import Repo, ReposResult
from tumbleweed_updater.runner import Step
from tumbleweed_updater.settings import (
    DEFER_QUESTION,
    DEFER_SOURCES,
    Prefs,
    SettingsStore,
)
from tumbleweed_updater.sources import (
    NEEDS_A_DECISION,
    Action,
    FirmwareResult,
    FirmwareUpdate,
    FlatpakRef,
    FlatpakResult,
    Package,
    UpdateStatus,
    ZypperResult,
)


class _StubPrivileged(QObject):
    """Just enough of PrivilegedRunner for MainWindow to wire itself up."""

    checkFinished = Signal(bool, str)
    reposFinished = Signal(bool, str)

    def __init__(self) -> None:
        super().__init__()
        self.repo_calls = []
        self.checks_started = 0

    @property
    def check_running(self) -> bool:
        return False

    @property
    def repos_running(self) -> bool:
        return False

    removal_running = False

    def run_check(self, allow_slow_mirrors: bool = False, solver_args=None) -> bool:
        self.last_solver_args = solver_args
        self.last_allow_slow_mirrors = allow_slow_mirrors
        self.checks_started += 1
        return True

    def set_repo_enabled(self, alias: str, enabled: bool) -> bool:
        self.repo_calls.append((alias, enabled))
        return True


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_config_home(tmp_path, monkeypatch):
    # Both variables: Qt resolves QSettings through XDG_CONFIG_HOME first, so
    # patching HOME alone leaves a test writing to the real user's config.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    # Setting these is not enough on its own: Qt resolves the config directory
    # once per process and caches it, so every test after the first keeps
    # writing to the first one's file. Tests that write before they read are
    # unaffected, but anything checking a default has to start from a known
    # state, so the keys that are not written by every test are cleared here.
    SettingsStore().set_disabled_sources([])
    SettingsStore().set_deferred_until(None)
    SettingsStore().note_unreachable_sources([])
    SettingsStore().set_keeping([])
    SettingsStore()._s.remove("update/restartSinceBoot")
    # The window with the terminal. tests/test_updatescreen.py has the steps.
    SettingsStore()._s.setValue("update/showTerminal", True)


@pytest.fixture
def window(app, isolated_config_home, monkeypatch):
    # The re-check that follows a run would otherwise shell out to flatpak.
    monkeypatch.setattr(
        "tumbleweed_updater.workers.FlatpakChecker.start", lambda self: None
    )
    # ...and to fwupdmgr. Counted, so a test can see whether one was started.
    started = []
    monkeypatch.setattr(
        "tumbleweed_updater.workers.FirmwareChecker.start",
        lambda self: started.append(True),
    )
    win = MainWindow(SettingsStore(), _StubPrivileged())
    win.firmware_checks_started = started
    yield win
    win.close()


@pytest.fixture
def prefs_restored(isolated_config_home):
    """Put the preferences back afterwards. Qt caches the config file for the
    whole process (see isolated_config_home), so a preference a test saves is
    otherwise still there for every test after it."""
    before = SettingsStore().load()
    yield
    SettingsStore().save(before)


def _pump_until(predicate, timeout_ms=5000):
    loop = QEventLoop()
    timer = QTimer()
    timer.setInterval(20)
    timer.timeout.connect(lambda: loop.quit() if predicate() else None)
    timer.start()
    guard = QTimer()
    guard.setSingleShot(True)
    guard.timeout.connect(loop.quit)
    guard.start(timeout_ms)
    loop.exec()
    timer.stop()
    return predicate()


def _leave_a_finished_update_on_screen(win) -> None:
    """The state the window is in once an update has run: panel up, log in it."""
    win._terminal_box.show()
    win._arrange()
    win._terminal.feed(b"Installing: qt6-declarative-tools ...[done]\r\n")
    assert "qt6-declarative-tools" in win._terminal.buffer_text()


def _log_is_showing(win) -> bool:
    return win._terminal_box.isVisibleTo(win._splitter)


def _save(prefs_kwargs) -> None:
    SettingsStore().save(Prefs(show_terminal=True, **prefs_kwargs))


def test_closing_to_the_tray_clears_the_log_by_default(window):
    """The default: dismiss the window and it reopens the way it launched."""
    _leave_a_finished_update_on_screen(window)

    window.close()

    assert not _log_is_showing(window)
    assert "qt6-declarative-tools" not in window._terminal.buffer_text()
    assert window.isHidden(), "closing still hides to the tray rather than quitting"


def test_never_keeps_the_log_across_a_close(window):
    _save({"reset_after_update": "never"})
    _leave_a_finished_update_on_screen(window)

    window.close()

    assert _log_is_showing(window)
    assert "qt6-declarative-tools" in window._terminal.buffer_text()


def test_on_finish_clears_as_soon_as_the_run_succeeds(window):
    _save({"reset_after_update": "on_finish"})
    _leave_a_finished_update_on_screen(window)

    window._on_run_finished(True, "All updates completed.")

    assert not _log_is_showing(window)
    assert "qt6-declarative-tools" not in window._terminal.buffer_text()


def test_a_failed_run_always_keeps_its_log(window):
    """Whatever the preference says: the transcript is the only record of what
    went wrong."""
    _save({"reset_after_update": "on_finish"})
    _leave_a_finished_update_on_screen(window)

    window._on_run_finished(False, "“Upgrading the system” failed (exit 3).")

    assert _log_is_showing(window)
    assert "qt6-declarative-tools" in window._terminal.buffer_text()


def test_a_run_still_in_flight_is_never_reset(window, monkeypatch):
    """Closing mid-update keeps it running in the background, and its log is
    the only view onto it."""
    monkeypatch.setattr(dialogs, "ask", lambda *a, **k: True)
    window._terminal_box.show()
    window._runner.start([Step("sleeping", ["/bin/sh", "-c", "echo mid-run; sleep 30"])])
    assert _pump_until(lambda: "mid-run" in window._terminal.buffer_text())

    window.close()

    assert _log_is_showing(window)
    assert "mid-run" in window._terminal.buffer_text()
    assert window._runner.cancel() is True
    assert _pump_until(lambda: not window._runner.is_running)


def test_done_puts_the_log_away(window):
    assert not window._btn_done.isVisibleTo(window), "nothing to put away at launch"

    _leave_a_finished_update_on_screen(window)
    assert window._btn_done.isVisibleTo(window)
    # The list and the terminal take turns, also once the update has ended.
    assert window._splitter.widget(0).isHidden()

    window._btn_done.click()
    assert not _log_is_showing(window)
    assert not window._btn_done.isVisibleTo(window)
    assert not window._splitter.widget(0).isHidden()
    assert window._terminal.buffer_text().strip() == ""


def test_clearing_from_the_terminal_collapses_the_panel(window):
    """The context-menu entry reaches the window through clearRequested."""
    _leave_a_finished_update_on_screen(window)

    assert window._terminal.clear() is True

    assert not _log_is_showing(window)
    assert "qt6-declarative-tools" not in window._terminal.buffer_text()


# -- the lock banner ------------------------------------------------------- #


def _status(**zypper_kwargs):
    from tumbleweed_updater.sources import UpdateStatus, ZypperResult

    return UpdateStatus(zypper=ZypperResult(**zypper_kwargs))


def test_a_lock_error_offers_a_way_out(window):
    window.apply_zypper_status(
        _status(error="System management is locked by pid 3719", locked=True)
    )
    assert window._banner.isVisibleTo(window)
    assert window._banner.button.isVisibleTo(window._banner)
    text = window._banner.label.text()
    assert "using the package system" in text
    # zypper's own words for this name a pid, and it is usually one of ours.
    assert "3719" not in text


def test_an_ordinary_error_gets_no_button(window):
    # Nothing the user can do from here, so no button to imply otherwise.
    window.apply_zypper_status(_status(error="Repository 'foo' is invalid."))
    assert window._banner.isVisibleTo(window)
    assert not window._banner.button.isVisibleTo(window._banner)


def test_the_snapshot_warning_still_has_no_button(window):
    from tumbleweed_updater.sources import Action, Package

    status = _status(packages=[Package("bash", Action.UPGRADE, "2", "1", "x86_64")])
    status.snapshots_ok = False
    window.apply_zypper_status(status)
    assert window._banner.isVisibleTo(window)
    assert not window._banner.button.isVisibleTo(window._banner)


def test_waiting_disables_the_button_and_rechecks(window, monkeypatch):
    started = {"n": 0}
    monkeypatch.setattr(
        "tumbleweed_updater.workers.LockWaiter.start",
        lambda self: started.__setitem__("n", started["n"] + 1),
    )
    window.apply_zypper_status(_status(error="locked", locked=True))

    window._on_wait_for_lock_clicked()
    assert started["n"] == 1
    assert window._banner.button.isEnabled() is False


def test_waiting_is_ignored_while_a_check_runs(window, monkeypatch):
    started = {"n": 0}
    monkeypatch.setattr(
        "tumbleweed_updater.workers.LockWaiter.start",
        lambda self: started.__setitem__("n", started["n"] + 1),
    )
    monkeypatch.setattr(
        type(window._privileged), "check_running", property(lambda self: True)
    )
    window.apply_zypper_status(_status(error="locked", locked=True))

    window._on_wait_for_lock_clicked()
    assert started["n"] == 0


def test_first_shown_fires_once(window):
    seen = {"n": 0}
    window.firstShown.connect(lambda: seen.__setitem__("n", seen["n"] + 1))
    window.show_and_raise()
    window.show_and_raise()
    assert seen["n"] == 1


# --------------------------------------------------------------------------- #
# The banner for a software source that could not be reached.
#
# The wording is checked here rather than left to review: this is the one place
# the app has to explain a package-manager failure to somebody who has never
# heard of a repository, and the words are the feature.
# --------------------------------------------------------------------------- #


def _apply(win, snapshots_ok=True, **zypper_kwargs):
    status = UpdateStatus(
        zypper=ZypperResult(**zypper_kwargs), snapshots_ok=snapshots_ok
    )
    win.apply_zypper_status(status)
    return win._banner.label.text()


def _banner_showing(win) -> bool:
    # isVisible() is False for everything in a window that was never shown, so
    # ask the question relative to the parent, as _log_is_showing does.
    return not win._banner.isHidden()


def _banner_button(win) -> str:
    return win._banner.button.text() if not win._banner.button.isHidden() else ""


def _some_packages(n=3):
    return [
        Package(f"pkg{i}", Action.UPGRADE, "2.0", "1.0", "x86_64") for i in range(n)
    ]


def test_one_unreachable_source_is_explained_in_plain_language(window):
    text = _apply(
        window, packages=_some_packages(43), failed_repos=[("vlc", "VLC")]
    )

    assert "VLC" in text
    assert "not included in this check" in text
    # Not "the other 43 updates": the count includes Flatpak updates, and the
    # missing source's own updates are not among them.
    assert "found the 43 updates below" in text
    assert "keep working" in text
    # Not a promise that they will install: zypper refuses the upgrade outright
    # once it has no usable details left for the missing source, and says the
    # source has to be switched off. So does this.
    assert "can still be installed" not in text
    # What to do about it is the button's job now, not another sentence's.
    assert "switch" not in text.lower()
    # None of the vocabulary the user would have to look up.
    for jargon in ("repository", "metadata", "refresh", "zypper", "exit"):
        assert jargon not in text.lower(), jargon
    # The alias is internal; only the display name is shown.
    assert "vlc" not in text.replace("VLC", "")


def test_one_unreachable_source_offers_nothing_but_the_deferral(window):
    """The banner has offered two things here over time, and both were traps:
    switching the source off for good, which orphaned everything installed from
    it, and leaving it out of one update, which does the same thing for the
    length of that update. Neither could work, because a source zypper has no
    usable details for is already equivalent to a disabled one. The update gets
    past it by itself now, so the only thing left to offer is waiting."""
    _apply(window, packages=_some_packages(43), failed_repos=[("vlc", "VLC")])

    assert _banner_button(window) == ""
    assert window._banner.tomorrow.text() == "Remind me tomorrow"
    assert window._banner.week.text() == "Remind me in a week"


def test_a_source_that_has_only_just_gone_is_a_passing_problem(window):
    text = _apply(
        window, packages=_some_packages(43), failed_repos=[("vlc", "VLC")]
    )

    assert "try again tomorrow" in text
    assert "YaST" not in text


def _gone_since(days: int) -> str:
    return (date.today() - timedelta(days=days)).isoformat()


def test_a_source_that_has_been_gone_for_days_stops_being_one(window):
    """"Try again tomorrow" has by then been tried and did not work. The only
    thing that will help is changing the source, so the banner says so."""
    store = SettingsStore()
    store._s.setValue("sources/unreachableSince", [f"vlc|{_gone_since(4)}"])
    store._s.sync()

    text = _apply(
        window, packages=_some_packages(43), failed_repos=[("vlc", "VLC")]
    )

    assert "try again tomorrow" not in text
    assert "not been reachable since" in text
    assert "Find a working address for it, or remove it" in text
    assert "YaST → Software Repositories" in text
    # The first half is unchanged: the other updates are still fine.
    assert "found the 43 updates below" in text


def test_the_wording_stays_patient_when_no_date_is_known(window):
    """Nothing on record - a fresh install, or an upgrade from a version that
    did not keep the dates. "Try again tomorrow" is the right thing to say when
    you do not know."""
    window._settings.note_unreachable_sources = lambda aliases: None
    text = _apply(
        window, packages=_some_packages(43), failed_repos=[("vlc", "VLC")]
    )

    assert "try again tomorrow" in text


def test_the_oldest_of_several_sources_decides(window):
    store = SettingsStore()
    store._s.setValue(
        "sources/unreachableSince",
        [f"vlc|{_gone_since(9)}", f"packman|{_gone_since(0)}"],
    )
    store._s.sync()

    text = _apply(
        window,
        packages=_some_packages(43),
        failed_repos=[("vlc", "VLC"), ("packman", "Packman")],
    )

    assert "have not been reachable since" in text


def test_a_check_that_worked_out_nothing_at_all_names_the_source(window):
    """The one case the update cannot get itself past: the source is gone and
    the details on disk for it have gone stale too, so the solver has nothing
    to offer for the programs that came from it. sources.py can only say "a
    that a decision is needed; here the window knows which source is behind
    it, and since when."""
    store = SettingsStore()
    store._s.setValue("sources/unreachableSince", [f"vlc|{_gone_since(11)}"])
    store._s.sync()

    text = _apply(
        window,
        needs_decision=True,
        failed_repos=[("vlc", "VLC")],
    )

    assert NEEDS_A_DECISION not in text
    assert "VLC" in text
    assert "not been reachable since" in text
    assert "nothing has been installed" in text
    assert (
        "Find a working address for it, or remove it, in YaST → Software "
        "Repositories" in text
    )
    # It is a real problem with this computer's software sources, so it keeps
    # the orange.
    assert "#f67400" in window._banner.styleSheet()


def test_a_stuck_check_says_nothing_about_the_other_updates(window):
    """The ordinary paragraph would claim "everything else was checked as
    usual", which is exactly what did not happen."""
    text = _apply(window, needs_decision=True, failed_repos=[("vlc", "VLC")])

    assert "checked as usual" not in text
    assert "Try again tomorrow" not in text


def test_a_check_that_failed_for_its_own_reasons_keeps_its_detail(window):
    """Only a check that came back with nothing *and* a missing source gets
    the missing-source advice. Anything else gets the window's own plain
    sentence, with zypper's or the helper's words kept in the tooltip."""
    text = _apply(window, error="zypper is not installed")

    assert text.startswith("The update check could not finish.")
    assert "zypper" not in text
    assert "zypper is not installed" in window._banner.label.toolTip()


def test_nothing_is_offered_when_there_is_no_upgrade_to_run(window):
    _apply(window, failed_repos=[("vlc", "VLC")])

    assert _banner_button(window) == ""


def test_the_banner_button_waits_for_the_windows_own_check(window, monkeypatch):
    """Everything the banner offers ends in a helper that needs zypper's lock,
    and this window is the thing most likely to be holding it: a check starts
    by itself the moment an update run ends, and takes half a minute. Clicking
    through that window reached zypper and came back with its refusal, which
    reads as the app being broken rather than as two of its own jobs meeting.
    """
    _apply(window, packages=_some_packages(43), failed_repos=[("vlc", "VLC")])
    assert window._banner.button.isEnabled()

    monkeypatch.setattr(
        type(window._privileged), "check_running", property(lambda self: True)
    )
    window._set_busy(True, "")
    assert not window._banner.button.isEnabled()

    # A click that was already on its way finds the door shut too.
    window._on_switch_source_back_on("vlc", "VLC")
    assert window._privileged.repo_calls == []


def test_the_banner_button_comes_back_when_the_check_ends(window):
    _apply(window, packages=_some_packages(43), failed_repos=[("vlc", "VLC")])
    window._set_busy(True, "")
    window._set_busy(False, "")
    assert window._banner.button.isEnabled()


def test_several_unreachable_sources_are_counted_and_named(window):
    text = _apply(
        window,
        packages=_some_packages(43),
        failed_repos=[("vlc", "VLC"), ("packman", "Packman")],
    )

    assert "2 of your software sources" in text
    assert "Packman" in text and "VLC" in text


def test_a_reachable_system_shows_no_banner(window):
    _apply(window, packages=_some_packages(3))
    assert not _banner_showing(window)


def test_an_unreachable_source_is_a_warning_not_an_error(window):
    """The headline still counts the updates, and the message is written in the
    window's own text rather than an orange bar. Somebody else's server being
    down for the afternoon is not something wrong with this computer, and the
    "Update now" dialog offers a way straight past it."""
    _apply(window, packages=_some_packages(43), failed_repos=[("vlc", "VLC")])

    assert "43 updates available" in window._headline.text()
    assert "#f67400" not in window._banner.styleSheet()


def test_the_things_that_are_actually_wrong_keep_the_orange(window):
    for kwargs in (
        {"error": "System management is locked by pid 5899", "locked": True},
        {"error": "zypper is not installed"},
    ):
        _apply(window, **kwargs)
        assert "#f67400" in window._banner.styleSheet(), kwargs

    # And the one that is not an error but is still a problem.
    _apply(window, packages=_some_packages(3), snapshots_ok=False)
    assert "#f67400" in window._banner.styleSheet()


def test_a_check_failure_still_wins_over_a_missing_source(window):
    text = _apply(
        window,
        error="System management is locked by pid 5899",
        locked=True,
        failed_repos=[("vlc", "VLC")],
    )

    assert "using the package system" in text
    assert "5899" not in text
    assert "VLC" in text, "both are said, rather than one hiding the other"
    assert _banner_button(window) == "Wait for it and retry"


def test_a_source_we_switched_off_is_offered_back(window, monkeypatch):
    """Nothing in this app switches a source off for good any more, but an
    older version did, and the note it left in the preferences has to keep
    working - that button is the whole way back for anyone who pressed it."""
    SettingsStore().set_disabled_sources(["vlc"])
    monkeypatch.setattr(
        "tumbleweed_updater.mainwindow.list_repos",
        lambda: ReposResult(repos=[Repo(alias="vlc", name="VLC", enabled=False)]),
    )
    text = _apply(window, packages=_some_packages(3))
    assert text == "VLC is switched off, so its programs are not being updated."
    assert _banner_button(window) == "Switch VLC back on"


def test_the_switched_off_note_is_not_styled_as_a_problem(window, monkeypatch):
    SettingsStore().set_disabled_sources(["vlc"])
    monkeypatch.setattr(
        "tumbleweed_updater.mainwindow.list_repos",
        lambda: ReposResult(repos=[Repo(alias="vlc", name="VLC", enabled=False)]),
    )
    _apply(window, packages=_some_packages(3))

    assert "#f67400" not in window._banner.styleSheet()


def test_a_source_the_user_switched_back_on_elsewhere_is_forgotten(window, monkeypatch):
    """The user can also re-enable it in YaST, and the note must not outlive
    that."""
    SettingsStore().set_disabled_sources(["vlc"])
    monkeypatch.setattr(
        "tumbleweed_updater.mainwindow.list_repos",
        lambda: ReposResult(repos=[Repo(alias="vlc", name="VLC", enabled=True)]),
    )
    _apply(window, packages=_some_packages(3))

    assert not _banner_showing(window)


def test_a_source_that_no_longer_exists_is_dropped_from_the_preference(
    window, monkeypatch
):
    SettingsStore().set_disabled_sources(["vlc", "gone"])
    monkeypatch.setattr(
        "tumbleweed_updater.mainwindow.list_repos",
        lambda: ReposResult(repos=[Repo(alias="vlc", name="VLC", enabled=False)]),
    )
    _apply(window, packages=_some_packages(3))

    assert SettingsStore().disabled_sources() == ["vlc"]


def test_sources_we_never_touched_are_left_alone(window, monkeypatch):
    """Most systems have sources disabled on purpose long ago. Offering to
    switch those back on would be noise."""
    called = {"n": 0}

    def counting_list_repos():
        called["n"] += 1
        return ReposResult(repos=[Repo(alias="repo-debug", enabled=False)])

    monkeypatch.setattr(
        "tumbleweed_updater.mainwindow.list_repos", counting_list_repos
    )
    _apply(window, packages=_some_packages(3))

    assert not _banner_showing(window)
    # Not even asked for: nothing was ever recorded, so there is nothing to
    # check against and no subprocess to spawn.
    assert called["n"] == 0


# --------------------------------------------------------------------------- #
# "Update now" with a source that cannot be reached.
#
# Nothing is asked and nothing is offered, because there is no decision left to
# make: helper/run-update refreshes first and then runs the dup with
# --no-refresh, so the details already on this computer stand in for the source
# that is missing. The question that used to live here offered to switch that
# source off for the length of the upgrade, and could not work - see
# helper/run-update and tests/test_dupargs.py.
# --------------------------------------------------------------------------- #


def _ready_to_update(win, **kwargs):
    _apply(win, packages=_some_packages(43), **kwargs)
    win._chk_system.setChecked(True)


def _start_update(win, monkeypatch):
    """Press "Update now" and return the argv of the zypper step."""
    return _start_update_from(win, monkeypatch, win._btn_update)


def _start_update_from(win, monkeypatch, button):
    """Press *button* and return the argv of the zypper step it started."""
    started = {}
    monkeypatch.setattr(
        type(win._runner), "start", lambda self, steps, **_kw: started.setdefault(
            "steps", steps
        )
    )

    def never(self):
        raise AssertionError("asked the user a question")

    monkeypatch.setattr(QMessageBox, "exec", never)
    button.click()
    steps = started.get("steps")
    return steps[0].argv if steps else None


def test_an_unreachable_source_asks_nothing_and_starts_the_upgrade(
    window, monkeypatch
):
    _ready_to_update(window, failed_repos=[("vlc", "VLC")])
    argv = _start_update(window, monkeypatch)

    assert argv is not None
    assert "--without-unreachable" not in argv


def test_the_window_button_keeps_its_ordinary_label(window):
    """It used to read "Update with VLC anyway", because the banner was
    offering the other half of a choice. There is no choice now."""
    _ready_to_update(window, failed_repos=[("vlc", "VLC")])

    assert window._btn_update.text() == "Update now…"
    assert window._btn_update.isEnabled()
    assert _banner_button(window) == ""


def test_a_reachable_system_is_not_asked_anything(window, monkeypatch):
    _ready_to_update(window)
    assert _start_update(window, monkeypatch) is not None


# --------------------------------------------------------------------------- #
# Two of our own jobs reaching for zypper's lock at once.
#
# Pressing "Update now" during a check used to start a second job wanting the
# same lock. One of them lost; when it was the check, it spent 40s on its
# retries and then replaced the window's list of updates with an orange bar
# naming our own zypper's pid.
# --------------------------------------------------------------------------- #


def _checking(win, monkeypatch, running=True):
    """Make the window believe a privileged check is in flight."""
    monkeypatch.setattr(
        type(win._privileged), "check_running", property(lambda self: running)
    )


def test_the_update_button_is_dead_while_a_check_runs(window, monkeypatch):
    _ready_to_update(window, failed_repos=[("vlc", "VLC")])
    assert window._btn_update.isEnabled()

    _checking(window, monkeypatch)
    window._set_busy(True, "Checking for updates…")

    assert not window._btn_update.isEnabled()


def test_the_update_button_comes_back_when_the_check_ends(window, monkeypatch):
    _ready_to_update(window)
    _checking(window, monkeypatch)
    window._set_busy(True, "")
    _checking(window, monkeypatch, running=False)
    window._set_busy(False, "")

    assert window._btn_update.isEnabled()


def test_a_press_that_got_through_anyway_starts_nothing(window, monkeypatch):
    """The button is not the only route here - the tray menu and a click
    already in flight both arrive at _on_update_clicked()."""
    _ready_to_update(window)
    started = {}
    monkeypatch.setattr(
        type(window._runner), "start", lambda self, steps, **_kw: started.setdefault(
            "steps", steps
        )
    )
    _checking(window, monkeypatch)

    window._on_update_clicked()

    assert started == {}


# --------------------------------------------------------------------------- #
# A check that lost the lock keeps the list it could not replace.
# --------------------------------------------------------------------------- #


def _locked(win, **kwargs):
    return _apply(
        win,
        error="System management is locked by the application with pid 38917",
        locked=True,
        **kwargs,
    )


def test_a_locked_check_keeps_the_list_it_could_not_replace(window):
    _apply(window, packages=_some_packages(42))
    before = window._subline.text()

    text = _locked(window)

    assert window._headline.text() == "42 updates available"
    assert window._status.zypper.count == 42
    # "Last checked" belongs to the check that produced the list.
    assert window._subline.text() == before
    assert "42 updates below" in text
    assert "using the package system" in text


def test_a_locked_check_still_offers_the_way_out(window):
    _apply(window, packages=_some_packages(42))
    _locked(window)

    assert _banner_button(window) == "Wait for it and retry"
    assert "#f67400" in window._banner.styleSheet()


def test_a_locked_check_over_a_list_is_not_an_error_in_the_tray(window):
    seen = []
    _apply(window, packages=_some_packages(42))
    window.stateChanged.connect(lambda state, tip: seen.append((state, tip)))
    _locked(window)

    assert seen[-1] == (TrayState.UPDATES, "42 updates available")


def test_a_locked_check_with_nothing_to_keep_still_says_so(window):
    text = _locked(window)

    assert window._headline.text() == "Could not check for updates"
    assert "Wait for it and retry" in text


def test_any_other_failed_check_still_clears_the_list(window):
    """A lock says nothing about the system. Anything else means the app
    genuinely does not know what is installable."""
    _apply(window, packages=_some_packages(42))
    _apply(window, error="zypper is not installed")

    assert window._headline.text() == "Could not check for updates"
    assert window._status.zypper.count == 0


def test_a_locked_check_does_not_restart_the_unreachable_clock(window):
    """It learnt nothing about the sources either, so taking its empty list
    would forget how long they had been away."""
    store = SettingsStore()
    store._s.setValue(
        "sources/unreachableSince",
        [f"vlc|{(date.today() - timedelta(days=9)).isoformat()}"],
    )
    store._s.sync()
    _apply(window, packages=_some_packages(42), failed_repos=[("vlc", "VLC")])

    _locked(window)

    assert SettingsStore().unreachable_since("vlc") == date.today() - timedelta(
        days=9
    )


def test_a_check_that_worked_replaces_the_kept_list(window):
    _apply(window, packages=_some_packages(42))
    _locked(window)
    _apply(window, packages=_some_packages(7))

    assert window._status.zypper.count == 7
    assert window._status.zypper.error is None
    assert not _banner_showing(window)


# --------------------------------------------------------------------------- #
# "Remind me tomorrow" and "Remind me in a week".
#
# A source that cannot be reached is usually somebody else's server having a bad
# afternoon. Until it comes back there is nothing useful to do, so the user can
# stop being asked about it: the tray goes back to idle and the headline says
# when the app will look again. A question from the solver can be put off the
# same way, and each kind of deferral ends when its own reason has gone.
# --------------------------------------------------------------------------- #


def _tomorrow() -> str:
    return (date.today() + timedelta(days=1)).strftime("%d/%m/%Y")


def _in_a_week() -> str:
    return (date.today() + timedelta(days=7)).strftime("%d/%m/%Y")


def _defer(win):
    """Press "Remind me tomorrow"."""
    win._banner.tomorrow.click()


def _defer_for_a_week(win):
    """Press "Remind me in a week"."""
    win._banner.week.click()


def _the_remind_buttons_are_showing(win) -> bool:
    shown = not win._banner.tomorrow.isHidden(), not win._banner.week.isHidden()
    assert shown[0] == shown[1], "the two buttons appear and disappear together"
    return shown[0]


def test_an_unreachable_source_offers_to_put_it_off(window):
    _apply(window, packages=_some_packages(42), failed_repos=[("vlc", "VLC")])

    assert _the_remind_buttons_are_showing(window)
    assert window._banner.tomorrow.text() == "Remind me tomorrow"
    assert window._banner.week.text() == "Remind me in a week"
    # The only thing the banner offers now.
    assert _banner_button(window) == ""


def test_putting_it_off_stores_tomorrow_and_says_so(window):
    _apply(window, packages=_some_packages(42), failed_repos=[("vlc", "VLC")])
    _defer(window)

    assert SettingsStore().deferred_until() == date.today() + timedelta(days=1)
    assert SettingsStore().deferred_for() == DEFER_SOURCES
    assert window._headline.text() == f"Next reminder on {_tomorrow()}"


def test_a_source_can_be_put_off_for_a_week(window):
    _apply(window, packages=_some_packages(42), failed_repos=[("vlc", "VLC")])
    _defer_for_a_week(window)

    assert SettingsStore().deferred_until() == date.today() + timedelta(days=7)
    assert SettingsStore().deferred_for() == DEFER_SOURCES
    assert window._headline.text() == f"Next reminder on {_in_a_week()}"


def test_putting_it_off_takes_the_tray_back_to_idle(window):
    seen = []
    window.stateChanged.connect(lambda state, tip: seen.append((state, tip)))
    _apply(window, packages=_some_packages(42), failed_repos=[("vlc", "VLC")])
    _defer(window)

    state, tooltip = seen[-1]
    assert state is TrayState.IDLE
    assert tooltip == f"Next reminder on {_tomorrow()}"


def test_the_banner_shrinks_to_one_line_once_it_is_put_off(window):
    _apply(window, packages=_some_packages(42), failed_repos=[("vlc", "VLC")])
    _defer(window)

    text = window._banner.label.text()
    # The date is the headline's job; this says which source it was about.
    assert text == 'The software source "VLC" could not be reached.'
    # Nothing left to press: "Check now" is the way back.
    assert _banner_button(window) == ""
    assert not _the_remind_buttons_are_showing(window)
    # And the window's own button goes back to its ordinary label.
    assert window._btn_update.text() == "Update now…"


def test_several_sources_are_named_in_the_one_line(window):
    _apply(
        window,
        packages=_some_packages(42),
        failed_repos=[("vlc", "VLC"), ("packman", "Packman")],
    )
    _defer(window)

    assert "2 of your software sources (VLC, Packman)" in window._banner.label.text()


def test_checking_now_clears_it(window):
    _apply(window, packages=_some_packages(42), failed_repos=[("vlc", "VLC")])
    _defer(window)
    window._on_check_clicked()

    assert SettingsStore().deferred_until() is None


def test_a_clean_check_lifts_it_by_itself(window):
    """The background check keeps running. If the source comes back there is
    nothing left to hide from, so the updates stop being hidden."""
    _apply(window, packages=_some_packages(42), failed_repos=[("vlc", "VLC")])
    _defer(window)

    _apply(window, packages=_some_packages(42))

    assert SettingsStore().deferred_until() is None
    assert window._headline.text() == "42 updates available"


def test_a_check_that_still_fails_keeps_it(window):
    _apply(window, packages=_some_packages(42), failed_repos=[("vlc", "VLC")])
    _defer(window)

    _apply(window, packages=_some_packages(42), failed_repos=[("vlc", "VLC")])

    assert SettingsStore().deferred_until() is not None
    assert window._headline.text() == f"Next reminder on {_tomorrow()}"


def test_a_failed_check_is_not_hidden_behind_a_deferral(window):
    """Putting off a source that cannot be reached is not the same as putting
    off a check that did not run at all. Set straight from the store rather
    than through the button, so the window has no earlier list to keep."""
    SettingsStore().set_deferred_until(date.today() + timedelta(days=1))

    _apply(
        window,
        failed_repos=[("vlc", "VLC")],
        error="System management is locked by pid 5899",
        locked=True,
    )

    assert window._headline.text() == "Could not check for updates"
    assert "using the package system" in window._banner.label.text()


# --------------------------------------------------------------------------- #
# Failures of our own jobs. _render_banner() rebuilds the banner from the
# status file on every render, so these have to be kept on the window rather
# than shown once; both used to vanish before anyone could read them.
# --------------------------------------------------------------------------- #


def test_a_failed_check_keeps_its_message_through_the_render(window, monkeypatch):
    # No status file, so _on_check_finished() falls through to a plain render.
    monkeypatch.setattr("tumbleweed_updater.mainwindow.read_status", lambda: None)

    window._on_check_finished(False, HELPER_MISSING)

    assert _banner_showing(window)
    assert "The update check could not finish" in window._banner.label.text()
    # A plain reason is said in the banner itself.
    assert HELPER_MISSING in window._banner.label.text()

    # Anything else that re-renders must not take it away either.
    window._render()
    assert "The update check could not finish" in window._banner.label.text()


def test_a_failed_check_in_a_helpers_own_words_keeps_them_out_of_sight(
    window, monkeypatch
):
    monkeypatch.setattr("tumbleweed_updater.mainwindow.read_status", lambda: None)

    window._on_check_finished(False, "Traceback: KeyError 'packages'")

    assert "KeyError" not in window._banner.label.text()
    assert "KeyError" in window._banner.label.toolTip()


def test_a_successful_check_clears_the_last_failure(window, monkeypatch):
    monkeypatch.setattr("tumbleweed_updater.mainwindow.read_status", lambda: None)
    window._on_check_finished(False, "Not authorised")

    window._on_check_finished(True, "")

    # Hiding leaves the label's old text in place, so ask about the banner.
    assert not _banner_showing(window)


def test_a_failed_run_survives_the_recheck_that_follows_it(window, monkeypatch):
    monkeypatch.setattr("tumbleweed_updater.mainwindow.read_status", lambda: None)
    _leave_a_finished_update_on_screen(window)

    window._on_run_finished(False, "“Upgrading the system” failed (exit 3).")
    assert "failed (exit 3)" in window._banner.label.text()

    # The re-check started by _on_run_finished() comes back clean.
    window._on_check_finished(True, "")
    assert _banner_showing(window)
    assert "failed (exit 3)" in window._banner.label.text()


def test_clearing_the_log_takes_the_run_failure_with_it(window, monkeypatch):
    monkeypatch.setattr("tumbleweed_updater.mainwindow.read_status", lambda: None)
    _leave_a_finished_update_on_screen(window)
    window._on_run_finished(False, "“Upgrading the system” failed (exit 3).")

    window._btn_done.click()

    assert not _banner_showing(window)


def test_closing_to_the_tray_keeps_a_failed_runs_log(window, monkeypatch):
    """The setting promises a failed run always keeps its log; closing with the
    default "on_close" used to throw it away."""
    # Written explicitly: Qt caches the settings file per process, so an
    # earlier test's "never" would otherwise make this pass for free.
    _save({"reset_after_update": "on_close"})
    monkeypatch.setattr("tumbleweed_updater.mainwindow.read_status", lambda: None)
    _leave_a_finished_update_on_screen(window)
    window._on_run_finished(False, "“Upgrading the system” failed (exit 3).")

    window.close()

    assert _log_is_showing(window)
    assert "qt6-declarative-tools" in window._terminal.buffer_text()


def test_the_lock_wait_counts_our_own_helpers():
    """Without them, a lock held by the timer's check came back at once naming
    a pid that was ours."""
    from tumbleweed_updater import paths
    from tumbleweed_updater.workers import our_helpers

    ours = our_helpers()
    assert paths.HELPER_CHECK in ours
    assert paths.HELPER_RUN_UPDATE in ours


def test_a_single_other_update_is_not_plural():
    from tumbleweed_updater.wording import locked_text, missing_sources_text

    text = missing_sources_text([("vlc", "VLC")], 1)
    assert "found the update below" in text
    assert "1 updates" not in text

    text = locked_text(1, "2 hours ago")
    assert "The update below was found" in text
    assert "1 updates" not in text


# --------------------------------------------------------------------------- #
# A question only the user can answer.
#
# The check's dry run is non-interactive, so a clash between packages stops it
# at the solver's "Choose from above solutions" with nothing listed. The
# upgrade itself is where that question can be answered, exactly as at a
# terminal running `sudo zypper dup`, so it has to stay startable - and it has
# to be allowed to ask.
# --------------------------------------------------------------------------- #


def test_a_question_keeps_the_update_button_live(window):
    _apply(window, needs_decision=True)

    assert window._btn_update.isEnabled()
    assert window._chk_system.isEnabled() and window._chk_system.isChecked()
    assert window._headline.text() == "A package conflict needs your decision"


def test_a_question_is_explained_without_orange(window):
    text = _apply(window, needs_decision=True)

    assert text == f"{NEEDS_A_DECISION} {wording.PUT_OFF_A_QUESTION}"
    # Nothing is wrong with this computer; the way on is the button.
    assert "#f67400" not in window._banner.styleSheet()


def test_a_question_asks_for_attention_in_the_tray(window):
    """UPDATES, which is also what lets the tray menu start the run."""
    seen = []
    window.stateChanged.connect(lambda state, tip: seen.append((state, tip)))
    _apply(window, needs_decision=True)

    assert seen[-1] == (
        TrayState.UPDATES, "A package conflict needs your decision"
    )


def test_the_run_that_answers_a_question_is_allowed_to_ask(window, monkeypatch):
    prefs = SettingsStore().load()
    SettingsStore().save(replace(prefs, dup_non_interactive=True))
    _apply(window, needs_decision=True)

    argv = _start_update(window, monkeypatch)

    assert argv is not None
    assert "-y" not in argv and "--no-confirm" not in argv
    # The licence answer is a different question, already settled in Settings.
    assert "--auto-agree-with-licenses" in argv
    assert "A package conflict needs your decision" in window._terminal.buffer_text()


def test_an_ordinary_run_still_honours_no_confirm(window, monkeypatch):
    prefs = SettingsStore().load()
    SettingsStore().save(replace(prefs, dup_non_interactive=True))
    _ready_to_update(window)

    argv = _start_update(window, monkeypatch)

    assert "-y" in argv


def test_a_question_offers_both_ways_to_put_it_off(window):
    _apply(window, needs_decision=True)

    assert _the_remind_buttons_are_showing(window)
    assert window._banner.tomorrow.text() == "Remind me tomorrow"
    assert window._banner.week.text() == "Remind me in a week"
    # Still plain: nothing is wrong with this computer.
    assert "#f67400" not in window._banner.styleSheet()
    # The primary button is the update itself, the way to answer it now.
    assert _banner_button(window) == "Update now…"


def test_a_question_put_off_until_tomorrow_stores_the_reason(window):
    _apply(window, needs_decision=True)
    _defer(window)

    assert SettingsStore().deferred_until() == date.today() + timedelta(days=1)
    assert SettingsStore().deferred_for() == DEFER_QUESTION


def test_a_question_put_off_for_a_week_stores_the_reason(window):
    _apply(window, needs_decision=True)
    _defer_for_a_week(window)

    assert SettingsStore().deferred_until() == date.today() + timedelta(days=7)
    assert SettingsStore().deferred_for() == DEFER_QUESTION


def test_a_question_that_is_put_off_goes_quiet_but_stays_answerable(window):
    seen = []
    window.stateChanged.connect(lambda state, tip: seen.append((state, tip)))
    _apply(window, needs_decision=True)
    _defer_for_a_week(window)

    assert window._headline.text() == f"Next reminder on {_in_a_week()}"
    assert seen[-1] == (
        TrayState.IDLE, f"Next reminder on {_in_a_week()}"
    )
    assert window._banner.label.text() == wording.DEFERRED_QUESTION
    assert not _the_remind_buttons_are_showing(window)
    assert "#f67400" not in window._banner.styleSheet()
    # Putting it off hides the nagging, not the way to answer.
    assert window._btn_update.isEnabled()


def test_a_check_that_still_has_the_question_keeps_it_put_off(window):
    _apply(window, needs_decision=True)
    _defer_for_a_week(window)

    _apply(window, needs_decision=True)

    assert SettingsStore().deferred_for() == DEFER_QUESTION
    assert window._headline.text() == f"Next reminder on {_in_a_week()}"


def test_a_check_with_packages_lifts_a_put_off_question(window):
    """The rebuilds arrived, so there is nothing left to wait for. An
    unreachable source in the same check is a different matter and must not
    keep the week going, or it would hide real updates."""
    _apply(window, needs_decision=True)
    _defer_for_a_week(window)

    _apply(window, packages=_some_packages(5), failed_repos=[("vlc", "VLC")])

    assert SettingsStore().deferred_until() is None
    assert window._headline.text() == "5 updates available"


def test_a_failed_check_does_not_lift_a_put_off_question(window):
    """It learnt nothing about the question, either way."""
    _apply(window, needs_decision=True)
    _defer_for_a_week(window)

    _apply(window, error="the check broke")

    assert SettingsStore().deferred_for() == DEFER_QUESTION


def test_a_put_off_source_does_not_hide_a_new_question(window):
    """The deferral was for a source that cannot be reached. A question that
    turned up since is news, and has to be shown as such."""
    seen = []
    window.stateChanged.connect(lambda state, tip: seen.append((state, tip)))
    _apply(window, packages=_some_packages(42), failed_repos=[("vlc", "VLC")])
    _defer(window)

    _apply(window, needs_decision=True)

    assert window._headline.text() == wording.WAITING_FOR_A_CHOICE
    assert seen[-1] == (TrayState.UPDATES, wording.WAITING_FOR_A_CHOICE)
    assert _the_remind_buttons_are_showing(window)


def test_a_stuck_check_is_not_hidden_by_a_put_off_question(window):
    """Stuck never offers a deferral and is never hidden by one."""
    _apply(window, needs_decision=True)
    _defer_for_a_week(window)

    text = _apply(window, needs_decision=True, failed_repos=[("vlc", "VLC")])

    assert window._headline.text() == wording.WAITING_FOR_A_CHOICE
    assert "You can also press Update now" in text
    assert not _the_remind_buttons_are_showing(window)


def test_the_check_at_launch_keeps_a_deferral(window):
    """The app starts at every login. If that check cleared the deferral, a
    week would last until the next morning."""
    _apply(window, needs_decision=True)
    _defer_for_a_week(window)
    before = window._privileged.checks_started

    window.trigger_launch_check()

    assert window._privileged.checks_started == before + 1, "the check started"
    assert SettingsStore().deferred_for() == DEFER_QUESTION
    assert SettingsStore().deferred_until() == date.today() + timedelta(days=7)


def test_checking_now_clears_a_put_off_question(window):
    _apply(window, needs_decision=True)
    _defer_for_a_week(window)
    before = window._privileged.checks_started

    window._on_check_clicked()

    assert window._privileged.checks_started == before + 1
    assert SettingsStore().deferred_until() is None
    assert SettingsStore().deferred_for() is None


def test_a_stuck_check_offers_the_terminal_when_there_is_a_question(window):
    text = _apply(window, needs_decision=True, failed_repos=[("vlc", "VLC")])

    assert "You can also press Update now" in text
    assert window._btn_update.isEnabled()


def test_a_stuck_check_without_a_question_does_not(window):
    """Nothing to start, so nothing to press."""
    text = _apply(
        window, error="repository refresh failed", failed_repos=[("vlc", "VLC")]
    )

    assert "press Update now" not in text
    assert not window._btn_update.isEnabled()


# --------------------------------------------------------------------------- #
# Wording that used to say something the code did not do.
# --------------------------------------------------------------------------- #


def test_times_are_written_out_in_full():
    from datetime import datetime, timezone

    from tumbleweed_updater.wording import relative_time

    now = datetime.now(timezone.utc)
    assert relative_time((now - timedelta(minutes=5)).isoformat()) == "5 minutes ago"
    assert relative_time((now - timedelta(minutes=65)).isoformat()) == "1 hour ago"
    assert relative_time((now - timedelta(hours=49)).isoformat()) == "2 days ago"


def test_a_failed_check_tells_the_tray_in_plain_words(window):
    seen = []
    window.stateChanged.connect(lambda state, tip: seen.append((state, tip)))

    _apply(window, error="zypper exited 4")

    assert seen[-1] == (TrayState.ERROR, "Could not check for updates")


def test_the_snapshot_plugin_advice_works_as_typed(window):
    """Without sudo, zypper answers "Root privileges are required"."""
    text = _apply(window, packages=_some_packages(3), snapshots_ok=False)

    assert "sudo zypper install snapper-zypp-plugin" in text


# --------------------------------------------------------------------------- #
# The progress row over the terminal, shown while an update runs in it.
# --------------------------------------------------------------------------- #


def test_the_progress_row_is_hidden_until_an_update_runs(window):
    assert window._run_box.isHidden()


def test_an_update_shows_the_row_and_leaves_the_small_bar_to_checks(window):
    window._set_running(True)

    assert not window._run_box.isHidden()
    assert window._progress.isHidden()
    window._set_running(False)


def test_the_row_shows_what_the_runner_reports(window):
    window._set_running(True)

    window._runner.progressChanged.emit(
        "Updating the system: installing 40 of 360 packages", 553, 1000
    )
    assert window._run_text.text() == "Updating the system: installing 40 of 360 packages"
    assert (window._run_bar.value(), window._run_bar.maximum()) == (553, 1000)

    # No count to show (a Flatpak step): Qt draws a moving bar for a maximum of 0.
    window._runner.progressChanged.emit("Updating your Flatpak apps", 0, 0)
    assert window._run_bar.maximum() == 0
    window._set_running(False)


def test_the_row_goes_when_the_run_ends_however_it_ends(window):
    for ok, message in ((True, "All updates completed."), (False, "The system update did not finish.")):
        window._set_running(True)
        window._runner.progressChanged.emit("Updating the system: preparing", 0, 1000)

        window._on_run_finished(ok, message)

        assert window._run_box.isHidden(), ok
        assert window._run_text.text() == ""


def test_the_row_sits_over_the_terminal(window):
    """Under the buttons it pushed them up, so that Show terminal was no longer
    under the mouse once it had been pressed."""
    outer = window.centralWidget().layout()
    assert outer.indexOf(window._run_box) == outer.indexOf(window._splitter) - 1


def _flatpak_only(win, monkeypatch, no_confirm):
    from tumbleweed_updater.sources import FlatpakRef, FlatpakResult

    prefs = SettingsStore().load()
    SettingsStore().save(replace(prefs, dup_non_interactive=no_confirm))
    win._status.flatpak = FlatpakResult(
        refs=[FlatpakRef("org.x.App", installation="system"),
              FlatpakRef("org.y.App", installation="user")]
    )
    win._chk_system.setChecked(False)
    win._chk_flatpak.setChecked(True)
    seen = {}
    monkeypatch.setattr(
        type(win._runner), "start", lambda self, steps, **_kw: seen.setdefault("s", steps)
    )
    win._on_update_clicked()
    return seen["s"]


@pytest.mark.parametrize("no_confirm", [True, False])
def test_flatpak_asks_nothing_when_zypper_asks_nothing(
    window, monkeypatch, no_confirm, prefs_restored
):
    steps = _flatpak_only(window, monkeypatch, no_confirm)

    # System update, own update, and (cleanup is on by default) the tidy-up.
    assert [("-y" in s.argv) for s in steps] == [no_confirm] * 3
    note = "Flatpak apps update without asking to confirm"
    assert (note in window._terminal.buffer_text()) is no_confirm


@pytest.mark.parametrize("cleanup", [True, False])
def test_flatpak_tidying_follows_free_up_disk_space(
    window, monkeypatch, cleanup, prefs_restored
):
    prefs = SettingsStore().load()
    SettingsStore().save(replace(prefs, cleanup_after_update=cleanup))
    steps = _flatpak_only(window, monkeypatch, no_confirm=False)

    assert ("--cleanup" in steps[0].argv) is cleanup
    assert any("--unused" in s.argv for s in steps) is cleanup
    note = "Remove the shared Flatpak parts (runtimes)"
    assert (note in window._terminal.buffer_text()) is cleanup


# --------------------------------------------------------------------------- #
# The list: columns, kinds and the tickbox on the group row


def _rows(item):
    return [item.child(i) for i in range(item.childCount())]


def test_a_mixed_list_gets_a_heading_per_kind_with_removals_first(window):
    window.apply_zypper_status(UpdateStatus(zypper=ZypperResult(packages=[
        Package("firefox", Action.UPGRADE, "146.0", "145.0", "x86_64"),
        Package("yast2-packager", Action.REMOVE, "", "5.0.12", "noarch"),
        Package("libavcodec62", Action.INSTALL, "8.0.1", "", "x86_64"),
    ])))
    group = window._tree.topLevelItem(0)
    assert group.text(0) == "System packages (3)"
    kinds = [row.text(0) for row in _rows(group)]
    assert kinds == ["To be removed (1)", "To be installed (1)", "To be updated (1)"]
    removed = _rows(group)[0].child(0)
    assert [removed.text(i) for i in range(3)] == ["yast2-packager", "5.0.12", ""]
    updated = _rows(group)[2].child(0)
    assert [updated.text(i) for i in range(3)] == ["firefox", "145.0", "146.0"]


def test_a_list_of_only_updates_stays_flat_and_names_odd_architectures(window):
    window.apply_zypper_status(UpdateStatus(zypper=ZypperResult(packages=[
        Package("mesa", Action.UPGRADE, "25.3.1", "25.3.0", "x86_64"),
        Package("wine-32bit", Action.UPGRADE, "10.1", "10.0", "i586"),
        Package("kernel-default", Action.UPGRADE, "6.18.2", "6.18.1", "x86_64"),
    ])))
    names = [row.text(0) for row in _rows(window._tree.topLevelItem(0))]
    assert names == ["mesa", "wine-32bit (i586)", "kernel-default"]


def test_a_list_of_one_other_kind_says_what_happens_to_the_packages(window):
    # On 31 December 2026 the update was the removal of three old libraries, and
    # an empty column was the only sign of it.
    old = ("libcodec2-1_2", "libcodec2-1_2-32bit", "libcodec2-1_2-x86-64-v3")
    window.apply_zypper_status(UpdateStatus(zypper=ZypperResult(packages=[
        Package(name, Action.REMOVE, "", "1.2.0-2.8", "x86_64") for name in old
    ])))
    kind, = _rows(window._tree.topLevelItem(0))
    assert kind.text(0) == "To be removed (3)"
    assert [row.text(0) for row in _rows(kind)] == list(old)

    window.apply_zypper_status(UpdateStatus(zypper=ZypperResult(packages=[
        Package("libcodec2-1_3", Action.INSTALL, "1.3.0-1.1", "", "x86_64"),
    ])))
    kind, = _rows(window._tree.topLevelItem(0))
    assert kind.text(0) == "To be installed (1)"


def test_unticking_the_group_row_turns_the_update_button_off(window):
    _ready_to_update(window)
    assert window._btn_update.isEnabled()
    group = window._tree.topLevelItem(0)
    group.setCheckState(0, Qt.Unchecked)
    assert not window._chk_system.isChecked()
    assert not window._btn_update.isEnabled()
    # A fresh check keeps the choice, as the old tickbox did.
    _apply(window, packages=_some_packages(43))
    assert window._tree.topLevelItem(0).checkState(0) == Qt.Unchecked


def test_nothing_to_list_shows_a_quiet_line_instead_of_an_empty_table(window):
    window.apply_zypper_status(
        UpdateStatus(zypper=ZypperResult(), generated="2026-11-27T10:00:00+00:00")
    )
    assert window._list_stack.currentIndex() == 1
    assert window._empty_text.text() == "Nothing to install."
    _ready_to_update(window)
    assert window._list_stack.currentIndex() == 0


def test_the_question_banner_offers_the_update_that_answers_it(window, monkeypatch):
    _apply(window, needs_decision=True)
    assert _banner_button(window) == "Update now…"
    assert window._banner.button.isEnabled()
    argv = _start_update_from(window, monkeypatch, window._banner.button)
    assert argv is not None and "-y" not in argv


def test_the_mark_beside_the_headline_follows_the_tray_state(window):
    _ready_to_update(window)
    assert window._mark_state is TrayState.UPDATES
    assert not window._state_mark.pixmap().isNull()
    window.apply_zypper_status(UpdateStatus(zypper=ZypperResult(error="boom")))
    assert window._mark_state is TrayState.ERROR
    window.apply_zypper_status(
        UpdateStatus(zypper=ZypperResult(), generated="2026-11-27T10:00:00+00:00")
    )
    assert window._mark_state is TrayState.IDLE


def test_the_list_steps_aside_while_an_update_runs(window):
    _ready_to_update(window)
    window._set_running(True)
    assert not window._splitter.widget(0).isVisibleTo(window._splitter)
    window._set_running(False)
    assert window._splitter.widget(0).isVisibleTo(window._splitter)


def test_the_tray_says_up_to_date_in_the_headline_s_words(window):
    seen = []
    window.stateChanged.connect(lambda state, tip: seen.append((state, tip)))
    _apply(window, packages=[])

    assert seen[-1] == (TrayState.IDLE, window._headline.text())
    # Nothing has been checked yet: no status file, or none with a date in it.
    assert window._headline.text() == "Not checked for updates yet"

    window._status.generated = "2026-12-01T08:00:00+00:00"
    window._render()
    assert seen[-1] == (TrayState.IDLE, window._headline.text())
    assert window._headline.text() == "Your system is up to date"


def test_the_menu_lists_snapshots_first_and_quit_last(window):
    texts = [a.text() for a in window._menu_btn.menu().actions()
             if not a.isSeparator() and a.isVisible()]
    assert texts == [
        "Snapshots…",
        "Clean up…",
        "Saved logs",
        "Settings…",
        "About Tumbleweed Updater",
        "Quit",
    ]


# True last: QSettings keeps the first config path it saw for the whole run,
# so what this saves outlives the test, and the default is what to leave behind.
@pytest.mark.parametrize("skip", [False, True])
def test_the_slow_server_preference_reaches_the_check_and_the_update(
    window, monkeypatch, skip
):
    SettingsStore().save(replace(SettingsStore().load(), skip_slow_mirrors=skip))
    window._start_check(clear_deferral=False)
    assert window._privileged.last_allow_slow_mirrors is (not skip)

    _ready_to_update(window)
    seen = {}
    monkeypatch.setattr(
        type(window._runner), "start", lambda self, s, **_kw: seen.setdefault("s", s)
    )
    window._on_update_clicked()
    argv = seen["s"][0].argv
    assert ("--allow-slow-mirrors" in argv) is (not skip)
    note = "Wait for slow download servers instead of moving on"
    assert (note in window._terminal.buffer_text()) is (not skip)


# --------------------------------------------------------------------------- #
# Firmware: a third group, counted like the others, last in the run


def _gpu(**kw):
    return FirmwareUpdate(
        "Radeon RX 9070 XT", installed="100", version="101", vendor="AMD", **kw
    )


def _with_firmware(win, *updates):
    win._on_firmware_result(FirmwareResult(updates=list(updates)))


def _top_rows(win):
    return [win._tree.topLevelItem(i) for i in range(win._tree.topLevelItemCount())]


def test_firmware_is_its_own_group_explained_in_its_name(window):
    _with_firmware(window, _gpu(needs_reboot=True))
    (group,) = _top_rows(window)
    assert group.text(0) == (
        "Firmware (the built-in software for your computer's hardware)"
    )
    row = group.child(0)
    assert [row.text(i) for i in range(3)] == ["Radeon RX 9070 XT", "100", "101"]
    assert "restarts" in row.toolTip(0)
    assert window._chk_firmware.isChecked() and window._chk_firmware.isEnabled()


def test_firmware_counts_in_the_headline_and_the_tray(window):
    window.apply_zypper_status(UpdateStatus(zypper=ZypperResult(packages=[
        Package("firefox", Action.UPGRADE, "146.0", "145.0", "x86_64"),
    ])))
    _with_firmware(window, _gpu())
    assert window._headline.text() == "2 updates available"
    assert window._tray_state() == (TrayState.UPDATES, "2 updates available")


def test_firmware_switched_off_is_neither_shown_nor_counted_nor_checked(
    window, prefs_restored
):
    SettingsStore().save(replace(SettingsStore().load(), include_firmware=False))
    _with_firmware(window, _gpu())
    assert _top_rows(window) == []
    assert window._tray_state()[0] is TrayState.IDLE
    window._on_check_clicked()
    assert window.firmware_checks_started == []


def test_a_check_looks_for_firmware_too(window):
    window._on_check_clicked()
    assert window.firmware_checks_started == [True]


def test_a_failed_firmware_check_is_not_a_problem_to_show(window):
    window._on_firmware_result(FirmwareResult(error="Failed to connect to daemon"))
    assert window._tray_state()[0] is TrayState.IDLE
    assert not window._banner.isVisibleTo(window)


def _run_steps(win, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        type(win._runner), "start", lambda self, steps, **_kw: seen.setdefault("s", steps)
    )
    win._on_update_clicked()
    return seen.get("s")


def test_firmware_alone_runs_one_firmware_step(window, monkeypatch):
    _with_firmware(window, _gpu(needs_power=True))
    steps = _run_steps(window, monkeypatch)
    assert [s.argv[-1] for s in steps] == ["--firmware"]
    text = window._terminal.buffer_text()
    assert "Firmware update. It asks before it installs anything" in text
    assert "Keep the computer plugged in" in text
    # A warning of its own, not one of the options in effect.
    assert text.index("Keep the computer plugged in") > text.find("Options in effect")


def test_unticking_firmware_leaves_it_out_of_the_run(window, monkeypatch):
    window.apply_zypper_status(UpdateStatus(zypper=ZypperResult(packages=[
        Package("firefox", Action.UPGRADE, "146.0", "145.0", "x86_64"),
    ])))
    _with_firmware(window, _gpu())
    window._chk_firmware.setChecked(False)
    steps = _run_steps(window, monkeypatch)
    assert not any("--firmware" in s.argv for s in steps)
    assert "Keep the computer plugged in" not in window._terminal.buffer_text()


@pytest.mark.parametrize("needs_reboot", [True, False])
def test_firmware_that_needs_a_restart_gets_the_restart_offer(
    window, monkeypatch, needs_reboot
):
    _with_firmware(window, _gpu(needs_reboot=needs_reboot))
    _run_steps(window, monkeypatch)
    offered = []
    monkeypatch.setattr(window, "_handle_reboot_needed", lambda: offered.append(True))
    window._runner.succeeded = {"firmware"}
    window._on_run_finished(True, "All updates completed.")
    assert bool(offered) is needs_reboot


def test_a_firmware_refusal_keeps_the_restart_a_system_update_earned(
    window, monkeypatch
):
    window.apply_zypper_status(UpdateStatus(zypper=ZypperResult(
        packages=[Package("kernel-default", Action.UPGRADE, "6.19", "6.18", "x86_64")],
    )))
    _zypper_wants_a_restart()
    _with_firmware(window, _gpu(needs_power=True))
    _run_steps(window, monkeypatch)
    offered = []
    monkeypatch.setattr(window, "_handle_reboot_needed", lambda: offered.append(True))
    window._runner.succeeded = {"zypper"}
    window._on_run_finished(False, "The firmware update did not finish.")
    assert offered == [True]


def _zypper_wants_a_restart():
    with open(restart.REBOOT_FLAG, "w"):
        pass


def test_firmware_that_failed_to_install_offers_no_restart(window, monkeypatch):
    _with_firmware(window, _gpu(needs_reboot=True))
    _run_steps(window, monkeypatch)
    offered = []
    monkeypatch.setattr(window, "_handle_reboot_needed", lambda: offered.append(True))
    window._runner.succeeded = set()
    window._on_run_finished(False, "The firmware update did not finish.")
    assert offered == []


def test_stop_is_greyed_out_while_firmware_installs(window, monkeypatch):
    window._set_running(True)
    monkeypatch.setattr(type(window._runner), "can_stop", property(lambda self: False))
    window._on_step_started("Updating firmware")
    assert not window._btn_cancel.isEnabled()
    assert "cannot be stopped" in window._btn_cancel.toolTip()
    window._set_running(False)
    window._set_running(True)
    assert window._btn_cancel.isEnabled()


def test_a_failed_firmware_check_keeps_the_list_it_had(window):
    _with_firmware(window, _gpu())
    window._on_firmware_result(FirmwareResult(error="daemon busy"))
    assert window._status.firmware.count == 1


# --------------------------------------------------------------------------- #
# One count per check, once every part is back, for the desktop notification


def _counts(win):
    seen = []
    win.updatesCounted.connect(lambda total, _waiting: seen.append(total))
    return seen


def test_no_count_until_flatpak_and_firmware_are_both_back(window):
    seen = _counts(window)
    window.apply_zypper_status(UpdateStatus(zypper=ZypperResult(packages=[
        Package("firefox", Action.UPGRADE, "146.0", "145.0", "x86_64"),
    ])))
    window._on_flatpak_result(window._status.flatpak)
    assert seen == []  # firmware is on by default and has not answered
    _with_firmware(window, _gpu())
    assert seen == [2]


def test_with_firmware_off_the_count_comes_after_flatpak(window, prefs_restored):
    SettingsStore().save(replace(SettingsStore().load(), include_firmware=False))
    seen = _counts(window)
    window._on_flatpak_result(window._status.flatpak)
    assert seen == [0]


def test_no_count_while_a_part_is_still_running(window, monkeypatch):
    seen = _counts(window)
    window._on_flatpak_result(window._status.flatpak)
    monkeypatch.setattr(type(window._firmware), "is_running", property(lambda self: True))
    window._on_firmware_result(FirmwareResult())
    assert seen == []


def test_a_status_file_from_the_timer_re_checks_flatpak_and_firmware(window, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("tumbleweed_updater.mainwindow.time.monotonic", lambda: clock[0])
    window.refresh_extras()
    assert window.firmware_checks_started == [True]
    # The file a check this window started arrives a minute later: no second run.
    clock[0] += 60
    window.refresh_extras()
    assert window.firmware_checks_started == [True]
    # The timer's check, hours on, does start them again.
    clock[0] += 3 * 3600
    window.refresh_extras()
    assert window.firmware_checks_started == [True, True]


def test_no_re_check_during_an_update_run(window, monkeypatch):
    # Undone inside the test: closing a window with a run in progress asks
    # first, and nobody would answer.
    with monkeypatch.context() as m:
        m.setattr(type(window._runner), "is_running", property(lambda self: True))
        window.refresh_extras()
    assert window.firmware_checks_started == []


# --------------------------------------------------------------------------- #
# What the terminal shows before and after a run, and the copy on disk


def _really_run(window, monkeypatch, script):
    """Press Update now with a shell script in place of zypper."""
    _ready_to_update(window)
    monkeypatch.setattr(
        type(window._runner),
        "build_queue",
        lambda self, **_kw: [
            Step("Updating the system", ["/bin/sh", "-c", script], kind="zypper")
        ],
    )
    window._on_update_clicked()


def test_the_introduction_is_still_there_once_the_run_has_started(window, monkeypatch):
    """The runner used to clear the terminal just after it was written, so
    nobody ever saw what was about to run. Every other test replaces
    UpdateRunner.start(), which is how that went unnoticed."""
    window._terminal.feed(b"FROM THE RUN BEFORE\r\n")
    _really_run(window, monkeypatch, "echo WORKING")
    done_too_early = not window._btn_done.isHidden()
    assert _pump_until(lambda: not window._runner.is_running)
    assert not done_too_early  # there is nothing to put away until it ends
    text = window._terminal.buffer_text()
    assert text.index("The following will run") < text.index("$ zypper dup")
    assert text.index("$ zypper dup") < text.index("WORKING")
    assert "FROM THE RUN BEFORE" not in text


def test_an_update_is_logged_to_a_file_that_outlives_clear_log(window, monkeypatch):
    _really_run(window, monkeypatch, "echo WORKING; exit 3")
    assert _pump_until(lambda: not window._runner.is_running)
    window._reset_log_view()
    assert window._terminal.log is None
    logs = os.listdir(runlog.log_dir())
    assert len(logs) == 1
    with open(os.path.join(runlog.log_dir(), logs[0])) as fh:
        text = fh.read()
    assert "The following will run" in text and "WORKING" in text and "exit 3" in text


def test_the_logs_menu_item_opens_the_folder_once_there_is_one(window, monkeypatch):
    opened = []
    monkeypatch.setattr(
        "tumbleweed_updater.mainwindow.QDesktopServices.openUrl",
        lambda url: opened.append(url.toLocalFile()),
    )
    window._open_logs()
    assert opened == []
    os.makedirs(runlog.log_dir())
    window._open_logs()
    assert opened == [runlog.log_dir()]


def test_stop_can_be_pressed_only_once(window, monkeypatch):
    """A second Ctrl-C makes zypper leave at once, wherever it has got to."""
    monkeypatch.setattr(window._runner, "cancel", lambda: True)
    window._set_running(True)
    window._runner_cancel()
    assert not window._btn_cancel.isEnabled()
    window._set_running(False)


# --------------------------------------------------------------------------- #
# A restart that is still to come


def _checked(window, **zypper):
    window.apply_zypper_status(
        UpdateStatus(
            zypper=ZypperResult(**zypper), generated="2026-12-01T08:00:00+00:00"
        )
    )


def test_a_waiting_restart_stays_in_the_window_and_the_tray(window):
    seen = []
    window.stateChanged.connect(lambda state, tip: seen.append((state, tip)))
    _zypper_wants_a_restart()
    _checked(window)
    assert window._headline.text() == wording.RESTART_TO_FINISH
    assert seen[-1] == (TrayState.IDLE, wording.RESTART_TO_FINISH)
    assert wording.RESTART_NEEDED in window._banner.label.text()

    _checked(window, packages=[Package("a", Action.UPGRADE, "2", "1", "x86_64")])
    assert window._headline.text() == "1 update available"
    assert seen[-1][1].splitlines() == ["1 update available", wording.RESTART_NEEDED]


def test_no_restart_is_suggested_while_an_update_runs(window, monkeypatch):
    _zypper_wants_a_restart()
    assert window._restart_needed()
    with monkeypatch.context() as patch:
        patch.setattr(type(window._runner), "is_running", property(lambda s: True))
        assert not window._restart_needed()


def test_the_restart_button_asks_first(window, monkeypatch, prefs_restored):
    _save({"reboot_action": "offer"})
    _zypper_wants_a_restart()
    _checked(window)
    asked, ran = [], []
    monkeypatch.setattr(dialogs, "ask", lambda *a, **k: asked.append(a) or False)
    monkeypatch.setattr(
        "tumbleweed_updater.mainwindow.QProcess.startDetached",
        lambda *a: ran.append(a),
    )
    assert window._banner.button.text() == wording.RESTART_BUTTON
    window._banner.button.click()
    assert len(asked) == 1 and ran == []


def test_a_run_that_answered_a_question_gets_the_restart_offer(window, monkeypatch):
    """The dry run listed nothing, so it could not say a restart was needed."""
    _checked(window, needs_decision=True)
    offered = []
    monkeypatch.setattr(window, "_handle_reboot_needed", lambda: offered.append(True))
    window._runner.succeeded = {"zypper"}
    window._on_run_finished(True, "All updates completed.")
    assert offered == []
    _zypper_wants_a_restart()
    window._on_run_finished(True, "All updates completed.")
    assert offered == [True]


def test_firmware_s_restart_is_remembered_until_the_computer_starts_again(
    window, monkeypatch
):
    _with_firmware(window, _gpu(needs_reboot=True))
    _run_steps(window, monkeypatch)
    monkeypatch.setattr(window, "_handle_reboot_needed", lambda: None)
    window._runner.succeeded = {"firmware"}
    window._on_run_finished(True, "All updates completed.")
    assert window._restart_needed()
    monkeypatch.setattr(restart, "boot_id", lambda: "the next start")
    assert not window._restart_needed()


# --------------------------------------------------------------------------- #
# A Flatpak check that failed is not "no Flatpak updates"


_REF = FlatpakRef("org.kde.kate", "26.1", "flathub", "system")
_NO_NETWORK = FlatpakResult(error="Unable to load summary", failed=("system",))


def test_a_failed_flatpak_check_keeps_the_list_and_says_so(window):
    _checked(window)
    window._on_flatpak_result(FlatpakResult(refs=[_REF]))
    window._on_flatpak_result(_NO_NETWORK)
    assert window._status.flatpak.refs == [_REF]
    assert wording.FLATPAK_NOT_CHECKED in window._banner.label.text()
    assert "Unable to load summary" in window._banner.label.toolTip()
    assert window._banner.week.isHidden()


def test_a_failed_flatpak_check_is_not_called_up_to_date(window, prefs_restored):
    _checked(window)
    window._on_flatpak_result(_NO_NETWORK)
    assert window._headline.text() == wording.PARTLY_CHECKED
    # Not worth a word to someone who switched Flatpak off.
    _save({"include_flatpak": False})
    window._render()
    assert window._headline.text() == wording.UP_TO_DATE
    assert window._banner.isHidden()


def test_installed_flatpak_updates_are_not_kept_by_a_failed_check(window, monkeypatch):
    window._on_flatpak_result(FlatpakResult(refs=[_REF]))
    window._runner.succeeded = {"flatpak-system"}
    window._on_run_finished(True, "All updates completed.")
    window._on_flatpak_result(_NO_NETWORK)
    assert window._status.flatpak.refs == []


# --------------------------------------------------------------------------- #
# The list answers for the options the update will really use


def test_the_check_is_made_with_the_update_s_own_options(window, prefs_restored):
    _save({"dup_allow_vendor_change": True, "zypper_dup_args": "--no-recommends"})
    window._start_check(clear_deferral=False)
    assert window._privileged.last_solver_args == [
        "--allow-vendor-change",
        "--no-recommends",
    ]


def test_a_list_made_with_other_options_is_checked_again_once(window, prefs_restored):
    """The scheduled check cannot read the user's settings."""
    checks = window._privileged
    _checked(window)
    assert checks.checks_started == 0
    _save({"dup_allow_vendor_change": True})
    _checked(window)
    assert checks.checks_started == 1
    _checked(window)  # the same list again: the second check did not help
    assert checks.checks_started == 1


def test_no_check_is_started_for_someone_who_is_not_at_the_screen(
    window, monkeypatch, prefs_restored
):
    """It would bring up a password window on another person's session."""
    monkeypatch.setattr("tumbleweed_updater.mainwindow.session_is_active", lambda: False)
    _save({"dup_allow_vendor_change": True})
    _checked(window)
    assert window._privileged.checks_started == 0


def test_a_failed_check_reports_no_count(window, prefs_restored):
    """It would look like no updates, and the next check like new ones."""
    _save({"include_firmware": False})
    seen = _counts(window)
    _checked(window, error="zypper is not installed")
    window._on_flatpak_result(FlatpakResult())
    assert seen == []


def test_a_question_is_reported_unless_it_was_put_off(window, prefs_restored):
    _save({"include_firmware": False})
    seen = []
    window.updatesCounted.connect(lambda *a: seen.append(a))
    window._on_flatpak_result(FlatpakResult())
    _checked(window, needs_decision=True)
    assert seen[-1] == (0, True)
    window._banner.tomorrow.click()
    _checked(window, needs_decision=True)
    assert seen[-1] == (0, False)


def test_the_list_stays_where_it_was_scrolled_to(window, app):
    packages = [
        Package(f"package-{n}", Action.UPGRADE, "2", "1", "x86_64") for n in range(200)
    ]
    window.show()
    _checked(window, packages=packages)
    app.processEvents()
    bar = window._tree.verticalScrollBar()
    bar.setValue(80)
    window._on_flatpak_result(FlatpakResult())
    app.processEvents()
    assert bar.value() == 80


def test_no_restart_button_and_no_old_failure_during_a_run(
    window, monkeypatch, prefs_restored
):
    _save({"reboot_action": "offer"})
    _zypper_wants_a_restart()
    window._run_failure = "The system update did not finish."
    _really_run(window, monkeypatch, "sleep 0.5")
    assert window._runner.is_running
    assert window._banner.isHidden() or window._banner.button.isHidden()
    assert "did not finish" not in window._banner.label.text() or (
        window._banner.isHidden()
    )
    asked = []
    monkeypatch.setattr(dialogs, "ask", lambda *a, **k: asked.append(a) or False)
    window._offer_restart()
    assert asked == []
    monkeypatch.setattr(window, "_handle_reboot_needed", lambda: None)
    assert _pump_until(lambda: not window._runner.is_running)


def test_a_check_with_other_options_does_not_lift_a_question_put_off(
    window, prefs_restored
):
    _save({"dup_allow_vendor_change": True})
    mine = ["--allow-vendor-change"]
    window.apply_zypper_status(
        UpdateStatus(zypper=ZypperResult(needs_decision=True), solver_args=mine)
    )
    window._banner.week.click()
    _checked(window)  # the scheduled check, without the option
    assert SettingsStore().deferred_for() == DEFER_QUESTION
    window.apply_zypper_status(UpdateStatus(solver_args=mine))
    assert SettingsStore().deferred_for() is None


def test_what_a_stop_left_out_is_still_on_screen_after_the_run(window):
    window._on_run_finished(True, "It finished. The updates after it did not run.")
    assert "did not run" in window._note.text()


def test_putting_off_reports_a_count(window, prefs_restored):
    """The app has to hear of it, or the reminder would find nothing new."""
    _save({"include_firmware": False})
    window._on_flatpak_result(FlatpakResult())
    seen = _counts(window)
    _checked(window, needs_decision=True)
    window._banner.tomorrow.click()
    assert len(seen) == 2


def test_a_question_lists_what_would_change_without_counting_it(window):
    """The list depends on the answer, so it is shown but is not "2 updates"."""
    _apply(
        window,
        needs_decision=True,
        settled=[
            Package("ghc-pandoc", Action.REMOVE, "", "3.14", "x86_64"),
            Package("alts", Action.UPGRADE, "1.3", "1.2", "x86_64"),
        ],
    )
    group = window._tree.topLevelItem(0)
    assert group.text(0) == "System packages (waiting for your decision)"
    assert [group.child(i).text(0) for i in range(2)] == [
        "To be removed (1)", "To be updated (1)"
    ]
    row = group.child(0).child(0)
    assert (row.text(0), row.text(1), row.text(2)) == ("ghc-pandoc", "3.14", "")
    assert window._headline.text() == wording.WAITING_FOR_A_CHOICE
    assert window._visible_total() == 0
    assert _banner_button(window) == "Update now…"


def test_a_question_about_something_in_use_leaves_the_update_to_the_window(window):
    text = _apply(
        window,
        needs_decision=True,
        settled=[Package("steam", Action.REMOVE, "", "1.0", "x86_64")],
        still_wanted=["steam"],
    )
    assert "best to wait" in text
    assert window._banner.button.isHidden()
    assert _the_remind_buttons_are_showing(window)
    assert window._btn_update.isEnabled()


def test_the_banner_follows_a_question_through_the_update(window, monkeypatch):
    """Help while it is asked, then no orange over the user's own "no"."""
    _apply(
        window,
        needs_decision=True,
        settled=[Package("ghc-pandoc", Action.REMOVE, "", "3.14", "x86_64")],
    )
    _start_update(window, monkeypatch)
    assert window._banner.label.text().startswith("ghc-pandoc was installed automatically")
    assert not _the_remind_buttons_are_showing(window)

    window._runner.nothing_installed = True
    window._on_run_finished(False, "The system update ended before it installed anything.")
    text = window._banner.label.text()
    assert "ended before" in text and "requires removing 1 package" in text
    assert "#f67400" not in window._banner.styleSheet()

    # A real failure still is one.
    window._runner.nothing_installed = False
    window._on_run_finished(False, "The system update did not finish.")
    assert "#f67400" in window._banner.styleSheet()


def test_nothing_starts_while_packages_are_being_removed(window):
    window._privileged.removal_running = True
    assert window._busy_with_the_package_system()
    assert window._busy_reason() == "Still removing packages…"
    before = window._privileged.checks_started
    window._start_check(clear_deferral=False)
    assert window._privileged.checks_started == before


@pytest.mark.parametrize("changed", [True, False])
def test_a_clean_up_that_removed_something_checks_again(window, monkeypatch, changed):
    class Dialog:
        def __init__(self, privileged, finder, busy, snapshots_ok, parent) -> None:
            assert busy == window._busy_with_the_package_system
            self.changed = changed

        def exec(self) -> None:
            pass

    monkeypatch.setattr("tumbleweed_updater.mainwindow.CleanUpDialog", Dialog)
    before = window._privileged.checks_started
    window._open_cleanup()
    assert window._privileged.checks_started == before + changed
