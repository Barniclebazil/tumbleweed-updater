"""The window with the list of steps: the choice, an update, and how it ends.

A shell script stands in for pkexec and the helper. It prints what zypper
prints, so the real runner, terminal and window work together."""

import os
import shlex
from dataclasses import replace
from datetime import date, timedelta

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEvent, QEventLoop, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from tumbleweed_updater import dialogs, restart, runner as runner_module, runscreen, wording
from tumbleweed_updater.choices import Pick
from tumbleweed_updater.mainwindow import MainWindow
from tumbleweed_updater.runscreen import Mark, Mode
from tumbleweed_updater.runview import _Colours
from tumbleweed_updater.settings import DEFER_QUESTION, Prefs, SettingsStore
from tumbleweed_updater.sources import (
    Action,
    FlatpakRef,
    FlatpakResult,
    Package,
    UpdateStatus,
    ZypperResult,
)
from tumbleweed_updater.statusfile import CHANGED, GO, Plan

GONE = Package("prog", Action.REMOVE, "", "1-1", "noarch")
LIB = Package("lib", Action.UPGRADE, "2-1", "1-1", "noarch")
TOOL = Package("tool", Action.UPGRADE, "2-1", "1-1", "noarch")
CLASH = ZypperResult(
    needs_decision=True,
    settled=[GONE, LIB, TOOL],
    settled_download=19_073_934,
    kept=[TOOL],
    kept_download=3_131_035,
)
PLAIN = ZypperResult(packages=[LIB, TOOL], download_size=19_073_934)
GIMP = FlatpakRef("org.gimp.GIMP", "3.0.6", "stable", "flathub", "system")
MINE = FlatpakRef("org.kde.kate", "26.08", "stable", "flathub", "user")
# zypper would remove prog without asking (ZypperResult.unasked).
UNASKED = ZypperResult(
    needs_decision=True,
    settled=[GONE, LIB, TOOL],
    still_wanted=["prog"],
    unasked=True,
    kept=[TOOL],
)

# zypper takes "#2" for its second answer, "no" (questions.by_number).
ASKS = (
    "printf 'Continue? [y/n/v/...? shows all options] (y): '; read a\n"
    "case \"$a\" in n|'#2') exit 4;; esac\n"
)
START = "echo '==> zypper --no-refresh dup'\n" + ASKS
REMOVE = "echo '(1/3) Removing: prog-1-1.noarch ...[done]'\n"
INSTALL = (
    "echo '(2/3) Installing: lib-2-1.noarch ...[done]'\n"
    "echo '(3/3) Installing: tool-2-1.noarch ...[done]'\n"
)
ALL = START + REMOVE + INSTALL
ASKS_LATE = "sleep 0.3\n" + START
HANGS = START + "echo '(1/3) Removing: prog-1-1.noarch ...[done]'; sleep 30\n"


# While the log of an update that was answered in the terminal is kept.
LOG_BUTTONS = {"_btn_terminal", "_btn_update", "_btn_done"}


class _Privileged(QObject):
    checkFinished = Signal(bool, str)
    reposFinished = Signal(bool, str)
    repos_running = removal_running = check_running = False

    def run_check(self, **_kw) -> bool:
        self.check_running = True
        return True


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _wait(pred, timeout=5000):
    loop, poll = QEventLoop(), QTimer()
    poll.setInterval(10)
    poll.timeout.connect(lambda: loop.quit() if pred() else None)
    poll.start()
    QTimer.singleShot(timeout, loop.quit)
    loop.exec()
    poll.stop()
    return pred()


class Desk:
    """The window, and what a test does with it."""

    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.patch = tmp_path, monkeypatch
        self.store = SettingsStore()
        self.asked = []  # dialogs that opened

    def open(self, z=CLASH, *, script=ALL, plan=GO, does=None, lists="oss 1", flatpaks=(), **prefs):
        """*does*: what the helper finds the update would do, if not what the
        window shows."""
        self.store.save(Prefs(include_firmware=False, **prefs))
        tool = self.tmp / "pkexec"
        tool.write_text(
            f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> {shlex.quote(str(self.tmp / 'argv'))}\n"
            f'case "$*" in *--flatpak*) echo "Updating 1/1…"; exit 0;; esac\n{script}'
        )
        tool.chmod(0o755)
        self.window = w = MainWindow(self.store, _Privileged())

        def read_plan(run):
            packages = does if does is not None else w._screen.work.packages
            size = w._screen.work.download
            found = ZypperResult(packages=list(packages), download_size=size)
            return Plan(plan, found, run, lists)

        self.patch.setattr(runner_module, "read_plan", read_plan)
        w._status.flatpak = FlatpakResult(refs=list(flatpaks))
        w._flatpak_checked = True
        self.check_found(z, first=True)
        w.show()
        return w

    def check_found(self, z, *, first=False, at="2026-12-26T10:00:00+00:00"):
        status = UpdateStatus(zypper=z, generated=at)
        if first:
            self.window.apply_zypper_status(status)
            return
        self.patch.setattr("tumbleweed_updater.mainwindow.read_status", lambda: status)
        self.window._privileged.check_running = False
        self.window._privileged.checkFinished.emit(True, "")

    def buttons(self):
        w = self.window
        return {
            name
            for name in vars(w)
            if name.startswith("_btn_") and not getattr(w, name).isHidden()
        }

    def commands(self):
        log = self.tmp / "argv"
        return log.read_text().splitlines() if log.exists() else []

    def to_the_end(self):
        assert _wait(lambda: not self.window._runner.is_running and self.commands())

    @property
    def headline(self):
        return self.window._headline.text()


@pytest.fixture
def desk(app, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr("tumbleweed_updater.workers.FlatpakChecker.start", lambda self: None)
    monkeypatch.setattr("tumbleweed_updater.workers.FirmwareChecker.start", lambda self: None)
    monkeypatch.setattr(runner_module, "_QUIET_MS", 40)
    monkeypatch.setattr(runner_module, "_QUIET_LONGER_MS", 80)
    monkeypatch.setattr(runner_module, "package_lists", lambda: "oss 1")
    desk = Desk(tmp_path, monkeypatch)
    before = desk.store.load()
    # Qt keeps one settings file for the whole process, whatever HOME says.
    desk.store.set_keeping([])
    desk.store.set_deferred_until(None)
    monkeypatch.setattr(dialogs, "ask", lambda *a, **k: desk.asked.append(a[1]) or False)
    monkeypatch.setattr(
        QMessageBox, "information", staticmethod(lambda *a, **k: desk.asked.append(a[1]))
    )
    yield desk
    window = desk.window
    if window._runner.is_running:
        window._runner.cancel()
        _wait(lambda: not window._runner.is_running)
    window.close()
    desk.store.save(before)
    desk.store.set_keeping([])
    desk.store.set_deferred_until(None)


# -- the choice --------------------------------------------------------------- #


def test_a_clash_is_put_as_a_choice(desk):
    w = desk.open()
    assert w._screen.mode is Mode.CHOICE and w._screen.pick is Pick.EVERYTHING
    assert desk.headline == wording.WAITING_FOR_A_CHOICE
    assert desk.buttons() == {"_btn_terminal", "_btn_tomorrow", "_btn_week", "_btn_update"}
    assert w._btn_update.isEnabled() and w._check_act.isVisible()
    # The screen says it all, so there is no banner.
    assert w._banner.isHidden() and w._splitter.widget(0).isHidden()


def test_the_list_follows_the_answer(desk):
    w = desk.open()
    titles = lambda: [g.title for g in w._screen._groups]
    assert titles() == ["To be removed (1)", "To be updated (2)"]
    w._screen.view.choice.cards[1].radio.click()
    assert w._screen.pick is Pick.KEEP
    assert titles() == ["To be updated (1)", "Held at the currently installed version (2)"]
    # The same clash, found again by a later check, does not undo it.
    desk.check_found(CLASH)
    assert w._screen.pick is Pick.KEEP
    # Another one does.
    other = [Package("game", Action.REMOVE, "", "1-1", "noarch"), LIB, TOOL]
    desk.check_found(ZypperResult(needs_decision=True, settled=other, kept=[TOOL]))
    assert w._screen.pick is Pick.EVERYTHING


@pytest.mark.parametrize("place, option", [(0, "--remove=prog"), (1, "--keep=prog")])
def test_the_helper_is_told_what_was_chosen(desk, place, option):
    w = desk.open(dup_non_interactive=True)
    w._screen.view.choice.cards[place].radio.click()
    w._btn_update.click()
    desk.to_the_end()
    [command] = desk.commands()
    assert option in command.split() and "--window=" in command
    # Asked by the app itself, so the helper must see zypper's questions.
    assert "-y" not in command.split()


def test_choosing_in_the_terminal_leaves_the_question_to_zypper(desk):
    w = desk.open()
    w._btn_terminal.click()
    assert w._terminal_shown and w._screen.view.isHidden()
    assert _wait(lambda: w._runner.question)
    [command] = desk.commands()
    assert "--window" not in command and "--remove" not in command
    assert not w._screen.confirming and w._btn_install.isHidden()
    w._runner._session.write(b"n\n")
    desk.to_the_end()
    # The log stays where it is, and Update now leads to the choice.
    assert w._screen.mode is None and w._terminal_shown
    assert desk.buttons() == LOG_BUTTONS and w._splitter.widget(0).isHidden()
    desk.check_found(CLASH)
    assert w._screen.mode is None and w._terminal_shown
    assert wording.UPDATE_TO_CHOOSE in w._banner.label.text()
    w._banner.button.click()
    assert w._screen.mode is Mode.CHOICE and not w._terminal_shown
    assert len(desk.commands()) == 1


def test_putting_the_log_away_brings_the_choice_back(desk):
    w = desk.open()
    w._btn_terminal.click()
    assert _wait(lambda: w._runner.question)
    w._runner._session.write(b"n\n")
    desk.to_the_end()
    w._btn_done.click()
    # Not before the check that follows: this is from before the update.
    assert w._screen.mode is None
    desk.check_found(CLASH)
    assert w._screen.mode is Mode.CHOICE


def test_a_clash_with_no_answers_worked_out_goes_to_the_terminal(desk):
    w = desk.open(ZypperResult(needs_decision=True))
    assert w._screen.mode is None
    w._btn_update.click()
    assert w._terminal_shown and _wait(lambda: desk.commands())
    assert "--window" not in desk.commands()[0]


def test_the_terminal_preference_leaves_the_questions_to_zypper(desk):
    w = desk.open(show_terminal=True)
    assert w._screen.mode is None
    w._btn_update.click()
    assert w._terminal_shown and _wait(lambda: desk.commands())
    assert "--window" not in desk.commands()[0]


def test_the_headline_is_the_same_over_the_steps_and_the_terminal(desk):
    w = desk.open(PLAIN, show_terminal=True)
    w._btn_update.click()
    assert w._terminal_shown and desk.headline == "Updating your computer"
    assert _wait(lambda: w._runner.question)
    for _view in ("terminal", "steps", "terminal"):
        assert desk.headline == "The update needs an answer"
        w._btn_terminal.click()


@pytest.mark.parametrize("in_terminal", [False, True])
def test_the_buttons_stay_put_when_the_view_changes(desk, in_terminal):
    w = desk.open(PLAIN, show_terminal=in_terminal, script=HANGS)
    w._btn_update.click()
    assert _wait(lambda: w._runner.is_running)
    places = []
    for _press in range(3):
        QApplication.processEvents()
        places.append([b.mapTo(w, b.rect().topLeft()) for b in (w._btn_terminal, w._btn_cancel)])
        places.append(w.size())
        w._btn_terminal.click()
    assert places[:2] == places[2:4] == places[4:]


def test_a_removal_zypper_would_not_ask_about_is_asked_about_here(desk):
    """Even with the terminal preferred: it would go without a question."""
    z = ZypperResult(
        needs_decision=True, settled=[GONE, LIB], still_wanted=["prog"], unasked=True, kept=[]
    )
    w = desk.open(z, show_terminal=True)
    assert w._screen.mode is Mode.CHOICE and w._screen.pick is Pick.KEEP
    # Nor can the terminal be offered as the place to choose.
    assert "_btn_terminal" not in desk.buttons()


def test_putting_it_off_and_coming_back(desk):
    w = desk.open()
    w._btn_tomorrow.click()
    assert w._screen.mode is None
    assert desk.store.deferred_for() == DEFER_QUESTION
    w._btn_update.click()
    assert w._screen.mode is Mode.CHOICE and not desk.commands()
    # The tray's Update now does the same.
    w._btn_week.click()
    assert w._screen.mode is None
    w.trigger_update()
    assert w._screen.mode is Mode.CHOICE and not desk.commands()


# -- keep --------------------------------------------------------------------- #


def test_keep_is_not_asked_about_again_for_a_week(desk):
    w = desk.open(dup_non_interactive=True)
    w._screen.view.choice.cards[1].radio.click()
    w._btn_update.click()
    desk.to_the_end()
    names, until = desk.store.keeping()
    assert names == ["prog"] and until == date.today() + timedelta(days=7)
    assert w._screen.mode is Mode.FINISHED
    assert desk.headline == "The updates you chose are installed"
    held = ZypperResult(needs_decision=True, settled=[GONE, LIB], kept=[])
    desk.check_found(held)
    w._btn_done.click()
    assert desk.headline == wording.REST_UP_TO_DATE
    assert "1 other update is held back with it." in w._banner.label.text()
    # Choose again is the way back.
    w._banner.button.click()
    assert w._screen.mode is Mode.CHOICE and desk.store.keeping() is None


def test_a_hold_ends_as_soon_as_the_conflict_is_resolved(desk):
    desk.store.set_keeping(["prog"], date.today() + timedelta(days=6))
    w = desk.open()
    assert w._status.zypper.keeping == ["prog"]
    newer = Package("prog", Action.UPGRADE, "2-1", "1-1", "x86_64")
    desk.check_found(ZypperResult(packages=[LIB, TOOL, newer]))
    # The package that was held is among the updates, and nothing holds it back.
    assert desk.store.keeping() is None and desk.headline == wording.updates_available(3)
    w._btn_update.click()
    assert _wait(lambda: desk.commands())
    assert "--keep" not in desk.commands()[0]


def test_other_updates_are_still_offered_while_keeping(desk):
    desk.store.set_keeping(["prog"], date.today() + timedelta(days=3))
    w = desk.open(dup_non_interactive=True)
    assert w._screen.mode is None and desk.headline == wording.updates_available(1)
    w._btn_update.click()
    desk.to_the_end()
    assert "--keep=prog" in desk.commands()[0].split()
    # The week is not started again by it.
    assert desk.store.keeping()[1] == date.today() + timedelta(days=3)


def test_another_clash_is_a_new_question(desk):
    desk.store.set_keeping(["game"], date.today() + timedelta(days=3))
    w = desk.open()
    assert w._screen.mode is Mode.CHOICE and desk.store.keeping() is None


def test_an_unused_library_that_goes_as_well_does_not_end_the_hold(desk):
    until = date.today() + timedelta(days=3)
    desk.store.set_keeping(["prog"], until)
    w = desk.open()
    old = Package("oldlib", Action.REMOVE, "", "1-1", "x86_64")
    found = ZypperResult(
        needs_decision=True, settled=[GONE, old, LIB], kept=[TOOL], still_wanted=["prog"]
    )
    desk.check_found(found)
    assert w._screen.mode is None and desk.store.keeping() == (["prog"], until)
    assert w._status.zypper.keeping == ["prog", "oldlib"]


def test_keeping_with_nothing_else_to_install_starts_nothing(desk):
    w = desk.open(ZypperResult(needs_decision=True, settled=[GONE, LIB], kept=[]))
    w._screen.view.choice.cards[1].radio.click()
    assert w._btn_update.text() == "Hold"
    w._btn_update.click()
    assert not desk.commands() and w._screen.mode is None
    assert desk.store.keeping()[0] == ["prog"]


def test_an_update_that_failed_keeps_nothing(desk):
    w = desk.open(dup_non_interactive=True, script=START + "exit 8\n")
    w._screen.view.choice.cards[1].radio.click()
    w._btn_update.click()
    desk.to_the_end()
    assert w._screen.mode is Mode.STOPPED and desk.store.keeping() is None


# -- an update ---------------------------------------------------------------- #


def test_install_is_the_go_ahead(desk):
    w = desk.open(PLAIN, script=START + INSTALL)
    assert w._screen.mode is None
    w._btn_update.click()
    assert _wait(lambda: w._screen.confirming)
    assert desk.headline == "Ready to install" and w._screen.view.isVisible()
    assert desk.buttons() == {"_btn_terminal", "_btn_cancel", "_btn_install"}
    w._btn_install.click()
    desk.to_the_end()
    assert w._screen.mode is Mode.FINISHED and desk.headline == wording.UP_TO_DATE
    assert desk.buttons() == {"_btn_terminal", "_btn_done"}
    assert all(s.mark is Mark.DONE for s in w._screen._steps())


def test_no_question_for_a_user_who_does_not_want_one(desk):
    w = desk.open(PLAIN, script=START + INSTALL, dup_non_interactive=True)
    w._btn_update.click()
    desk.to_the_end()
    assert w._screen.mode is Mode.FINISHED
    assert "Confirm" not in [s.name for s in w._screen._steps()]


def test_done_shows_nothing_from_before_the_update(desk):
    """The check that follows takes half a minute."""
    w = desk.open(dup_non_interactive=True)
    w._btn_update.click()
    desk.to_the_end()
    w._btn_done.click()
    assert w._privileged.check_running and w._screen.mode is None
    assert desk.headline == wording.UP_TO_DATE and not w._btn_update.isEnabled()


def test_a_later_check_with_news_ends_the_finished_screen(desk):
    w = desk.open(PLAIN, script=START + INSTALL, dup_non_interactive=True)
    w._btn_update.click()
    desk.to_the_end()
    desk.check_found(ZypperResult(), at="2026-12-26T11:00:00+00:00")
    assert w._screen.mode is Mode.FINISHED
    desk.check_found(PLAIN, at="2026-12-26T18:00:00+00:00")
    assert w._screen.mode is None and desk.headline == wording.updates_available(2)


def test_updates_that_changed_are_not_installed(desk):
    w = desk.open(script="exit 4\n", plan=CHANGED)
    w._btn_update.click()
    desk.to_the_end()
    assert w._screen.mode is None
    desk.check_found(CLASH)
    assert w._screen.mode is Mode.CHOICE
    # Said without the colour of a fault.
    assert "nothing was installed" in w._banner.label.text()
    assert not w._banner.isHidden() and w._run_declined


def test_other_package_lists_than_the_ones_shown_stop_it(desk):
    w = desk.open(dup_non_interactive=True, lists="oss 0")
    w._btn_update.click()
    desk.to_the_end()
    assert w._runner.changed and w._runner.nothing_installed


def test_a_failed_update_says_so_and_offers_the_terminal(desk):
    w = desk.open(PLAIN, script="exit 1\n")
    w._btn_update.click()
    desk.to_the_end()
    assert w._screen.mode is Mode.STOPPED
    assert desk.headline == "The update did not finish"
    assert w._screen.view.stopped.button.isVisible()
    # Once, on the screen, and not in a banner as well.
    assert w._banner.isHidden()
    # Not while the check that follows has zypper's lock.
    assert not w._screen.view.stopped.button.isEnabled()
    desk.check_found(PLAIN)
    w._screen.view.stopped.button.click()
    assert w._terminal_shown and _wait(lambda: len(desk.commands()) == 2)
    assert "--window" not in desk.commands()[1]


def test_stop_part_way(desk):
    w = desk.open(script=HANGS, dup_non_interactive=True, flatpaks=[GIMP])
    w._btn_update.click()
    assert _wait(lambda: w._runner.progress and w._runner.progress.installed_any)
    w._btn_cancel.click()
    assert not w._btn_cancel.isEnabled()
    assert w._screen._now().title == "Stopping the update"
    desk.to_the_end()
    assert w._screen.mode is Mode.STOPPED and desk.headline == "The update was stopped"
    # Another update by itself in the terminal is no answer to that.
    assert w._screen.view.stopped.button.isHidden()
    marks = {s.name: s.mark for s in w._screen._steps()}
    assert marks["Install"] is Mark.STOPPED and marks["Flatpak apps"] is Mark.WAITING


def test_stopping_before_anything_is_installed_goes_back_to_the_choice(desk):
    w = desk.open()
    w._btn_update.click()
    assert _wait(lambda: w._screen.confirming)
    w._btn_cancel.click()
    desk.to_the_end()
    # At once, although the check that follows is still running.
    assert w._privileged.check_running and w._screen.mode is Mode.CHOICE
    assert not w._btn_update.isEnabled()
    assert "before it installed anything" in w._banner.label.text()


# -- questions ---------------------------------------------------------------- #

FAILS = START + (
    "while :; do printf '(2/3) Installing: lib-2-1.noarch ...[error]\\n"
    "Installation of lib-2-1.noarch failed:\\nAbort, retry, ignore? [a/r/i] (a): '\n"
    "read a; [ \"$a\" = '#3' ] && break; [ \"$a\" = '#1' ] && exit 8; done\n"
    "echo '(3/3) Installing: tool-2-1.noarch ...[done]'; exit 107\n"
)


def _button(w, text):
    return next(b for b in w._screen.view.question.buttons if b.text() == text)


def test_a_question_is_answered_with_a_button(desk):
    w = desk.open(script=FAILS, dup_non_interactive=True)
    w._btn_update.click()
    assert _wait(lambda: w._runner.question)
    assert desk.headline == "The update needs an answer"
    assert w._screen.view.question.isVisible()
    # One of the answers stops the update, so there is no second Stop.
    assert "_btn_cancel" not in desk.buttons()
    _button(w, "Skip this package").click()
    desk.to_the_end()
    assert w._screen.mode is Mode.FINISHED
    assert "except lib" in w._subline.text()


def test_stopping_at_a_question_is_no_failure(desk):
    w = desk.open(script=FAILS, dup_non_interactive=True)
    w._btn_update.click()
    assert _wait(lambda: w._runner.question)
    _button(w, "Stop the update").click()
    desk.to_the_end()
    assert w._screen.mode is Mode.STOPPED and desk.headline == "The update was stopped"


@pytest.mark.parametrize("in_terminal", [False, True])
def test_the_view_changes_in_one_go(desk, in_terminal):
    """A progress bar repaints the window at once, which showed it half changed."""

    class Painted(QObject):
        during = 0

        def eventFilter(self, _watched, event):  # noqa: N802
            self.during += event.type() is QEvent.Type.Paint
            return False

    w = desk.open(PLAIN, show_terminal=in_terminal, script=HANGS)
    QApplication.processEvents()
    painted = Painted()
    QApplication.instance().installEventFilter(painted)
    try:
        w._on_update_clicked()
        starting = painted.during
        # A bar with nothing on it has nothing to repaint when it is emptied.
        w._runner.progressChanged.emit("Updating the system", 10, 1000)
        painted.during = 0
        w._runner.finished.emit(True, "All updates completed.")
        ending = painted.during
    finally:
        QApplication.instance().removeEventFilter(painted)
    assert (starting, ending) == (0, 0) and w.updatesEnabled()


def test_a_question_nobody_foresaw_sends_the_user_to_the_terminal(desk):
    odd = START + "printf 'What is this? [x/y] (x): '; read a; sleep 1\n" + REMOVE
    w = desk.open(script=odd, dup_non_interactive=True)
    w._btn_update.click()
    assert _wait(lambda: w._runner.question)
    # The window stays as it is, and says what to press.
    assert not w._terminal_shown and w._screen.view.isVisible()
    assert "in the terminal" in w._screen.view.question.title.text()
    assert "What is this?" in w._screen.view.question.words.toPlainText()
    assert w._btn_terminal.isDefault() and w._btn_terminal.hasFocus()
    w._btn_terminal.click()
    assert w._terminal_shown and not w._btn_terminal.isDefault()
    w._runner._session.write(b"x\n")
    assert _wait(lambda: w._runner.question is None)
    # The user opened it, so it goes when the user says so.
    assert w._terminal_shown
    w._btn_terminal.click()
    assert w._screen.view.isVisible() and not w._screen.view.question.isVisible()


def test_a_terminal_the_user_opened_stays_open(desk):
    odd = START + "printf 'What is this? [x/y] (x): '; read a; sleep 1\n"
    w = desk.open(script=odd, dup_non_interactive=True)
    w._btn_update.click()
    w._btn_terminal.click()
    assert w._terminal_shown and w._btn_terminal.text() == "Hide terminal"
    assert _wait(lambda: w._runner.question)
    w._runner._session.write(b"x\n")
    assert _wait(lambda: w._runner.question is None)
    assert w._terminal_shown


# -- the restart -------------------------------------------------------------- #


def test_the_finished_screen_offers_the_restart(desk, monkeypatch):
    monkeypatch.setattr(restart, "zypper_wants_restart", lambda: True)
    w = desk.open(dup_non_interactive=True, reboot_action="offer")
    w._btn_update.click()
    desk.to_the_end()
    assert desk.headline == wording.RESTART_TO_FINISH
    assert "_btn_restart" in desk.buttons() and not desk.asked
    w._btn_restart.click()
    assert desk.asked == ["Restart now?"]


def test_a_hidden_window_still_asks_about_the_restart(desk, monkeypatch):
    monkeypatch.setattr(restart, "zypper_wants_restart", lambda: True)
    w = desk.open(dup_non_interactive=True, reboot_action="offer")
    w._btn_update.click()
    w.hide()
    desk.to_the_end()
    assert desk.asked == ["Restart now?"]


def test_a_finished_screen_that_goes_at_once_does_not_take_the_restart_with_it(
    desk, monkeypatch
):
    monkeypatch.setattr(restart, "zypper_wants_restart", lambda: True)
    w = desk.open(
        dup_non_interactive=True, reboot_action="offer", reset_after_update="on_finish"
    )
    w._btn_update.click()
    desk.to_the_end()
    assert w._screen.mode is None and desk.asked == ["Restart now?"]


def test_no_button_for_a_user_who_only_wants_to_be_told(desk, monkeypatch):
    monkeypatch.setattr(restart, "zypper_wants_restart", lambda: True)
    w = desk.open(dup_non_interactive=True, reboot_action="notify")
    w._btn_update.click()
    desk.to_the_end()
    assert desk.headline == wording.RESTART_TO_FINISH
    assert "_btn_restart" not in desk.buttons()


# -- the view ----------------------------------------------------------------- #


def test_the_i_explains_and_escape_closes_it(desk):
    w = desk.open()
    pane = w._screen.view.choice
    first, second = pane.cards
    first.info.click()
    box = w._screen.view.explainer
    assert box.isVisible() and box.title.text() == first.option.info_title
    second.info.click()
    assert box.title.text() == second.option.info_title and not first.info.isChecked()
    # Reading about an answer does not choose it.
    assert w._screen.pick is Pick.EVERYTHING
    QTest.keyClick(w, Qt.Key_Escape)
    assert not box.isVisible()


def test_the_arrow_keys_choose(desk):
    w = desk.open()
    pane = w._screen.view.choice
    QTest.keyClick(pane, Qt.Key_Down)
    assert w._screen.pick is Pick.KEEP
    QTest.keyClick(pane, Qt.Key_Down)
    assert w._screen.pick is Pick.KEEP
    QTest.keyClick(pane, Qt.Key_Up)
    assert w._screen.pick is Pick.EVERYTHING


def test_the_window_stays_as_wide_as_it_was(desk):
    """Parts that are shown together for a moment widened it for good."""
    w = desk.open()
    w.resize(max(780, w.minimumSizeHint().width()), 620)
    width = w.width()
    w._btn_tomorrow.click()
    w._btn_update.click()
    w._statusbar("A long message about what has just happened. " * 5)
    QApplication.processEvents()
    assert w.width() == width


def test_nothing_turns_while_nothing_happens(desk):
    w = desk.open(script=HANGS, dup_non_interactive=True)
    frames = w._screen.view._frames
    assert not frames.isActive()
    w._btn_update.click()
    assert _wait(lambda: frames.isActive())
    w._btn_terminal.click()
    assert not frames.isActive()


# -- found in review ---------------------------------------------------------- #


def test_the_terminal_is_no_way_round_what_is_kept(desk):
    """zypper would remove the program there, without a question."""
    w = desk.open(UNASKED, script="exit 1\n", dup_non_interactive=True)
    assert w._screen.pick is Pick.KEEP
    w._btn_update.click()
    desk.to_the_end()
    assert w._screen.mode is Mode.STOPPED
    assert w._screen.view.stopped.button.isHidden()
    desk.check_found(UNASKED)
    assert w._screen.view.stopped.button.isHidden()


def test_nor_is_it_during_the_week_of_keeping(desk):
    desk.store.set_keeping(["prog"], date.today() + timedelta(days=3))
    w = desk.open(script="exit 1\n", dup_non_interactive=True)
    w._btn_update.click()
    desk.to_the_end()
    assert w._screen.mode is Mode.STOPPED
    assert w._screen.view.stopped.button.isHidden()


def test_the_terminal_is_not_offered_when_nothing_is_left_to_update(desk):
    w = desk.open(PLAIN, script="exit 1\n", flatpaks=[GIMP])
    w._btn_update.click()
    desk.to_the_end()
    assert w._screen.view.stopped.button.isVisible()
    desk.check_found(ZypperResult(error="no answer"))
    assert w._screen.mode is Mode.STOPPED
    assert w._screen.view.stopped.button.isHidden()


def test_a_new_choice_closes_what_explained_the_old_one(desk):
    w = desk.open()
    box = w._screen.view.explainer
    w._screen.view.choice.cards[0].info.click()
    assert box.isVisible()
    desk.check_found(replace(CLASH, settled_download=20_000_000))
    assert w._screen.mode is Mode.CHOICE and not box.isVisible()


def test_an_update_answered_in_the_terminal_ends_with_its_log(desk):
    """The screen cannot tell what was installed."""
    w = desk.open()
    w._btn_terminal.click()
    assert _wait(lambda: w._runner.question)
    w._runner._session.write(b"y\n")
    desk.to_the_end()
    assert w._runner.succeeded == {"zypper"}
    assert w._screen.mode is None and w._terminal_shown
    # Not the updates from before, nor a guess, until the check is back.
    assert desk.headline == wording.UPDATE_ENDED
    assert w._terminal_hint.text() == wording.DONE_READING
    desk.check_found(ZypperResult())
    assert desk.headline == wording.UP_TO_DATE and w._terminal_shown
    assert desk.buttons() == LOG_BUTTONS and not w._btn_update.isEnabled()
    # A later check with news ends it, as it ends the finished steps.
    desk.check_found(PLAIN, at="2026-12-27T10:00:00+00:00")
    assert not w._terminal_shown and w._splitter.widget(0).isVisible()


def test_a_terminal_the_user_hid_stays_hidden_at_the_end(desk):
    w = desk.open()
    w._btn_terminal.click()
    assert _wait(lambda: w._runner.question)
    w._btn_terminal.click()
    assert not w._terminal_shown
    w._runner._session.write(b"n\n")
    desk.to_the_end()
    assert not w._terminal_shown and w._splitter.widget(0).isVisible()
    # Said over the list as over the terminal: its count is from before.
    assert desk.headline == wording.UPDATE_ENDED
    desk.check_found(CLASH)
    assert w._screen.mode is None
    # The log can be looked at and put aside again. The buttons stay the same.
    for shown in (True, False, True):
        w._btn_terminal.click()
        assert w._terminal_shown is shown and desk.buttons() == LOG_BUTTONS
        assert w._splitter.widget(0).isVisible() is not shown
        assert "Continue?" in w._terminal.buffer_text()
    w._btn_done.click()
    assert w._screen.mode is Mode.CHOICE and not w._log_hidden


def test_a_later_check_with_news_ends_a_hidden_log_too(desk):
    w = desk.open()
    w._btn_terminal.click()
    assert _wait(lambda: w._runner.question)
    w._btn_terminal.click()
    w._runner._session.write(b"y\n")
    desk.to_the_end()
    desk.check_found(ZypperResult())
    assert w._log_kept and "_btn_done" in desk.buttons()
    desk.check_found(CLASH, at="2026-12-27T10:00:00+00:00")
    assert not w._log_kept and w._screen.mode is Mode.CHOICE


def test_an_update_that_has_to_be_started_again_can_be(desk):
    """The banner says to press Update now, so the button has to be there."""
    w = desk.open(PLAIN, plan=CHANGED, script="echo '==> Not started'; sleep 0.2; exit 1\n")
    w._btn_update.click()
    w._btn_terminal.click()
    desk.to_the_end()
    desk.check_found(PLAIN)
    assert w._terminal_shown and "press Update now again" in w._banner.label.text()
    assert desk.buttons() == LOG_BUTTONS and w._btn_update.isEnabled()
    assert w._btn_done.isDefault() and not w._btn_update.isDefault()


def test_the_time_goes_on_while_the_terminal_is_shown(desk, monkeypatch):
    monkeypatch.setattr("tumbleweed_updater.updatescreen._CLOCK_MS", 20)
    w = desk.open(PLAIN, script=HANGS, dup_non_interactive=True)
    w._btn_update.click()
    w._btn_terminal.click()
    assert "less than a minute" in w._subline.text()
    monkeypatch.setattr(type(w._runner), "minutes_ago", property(lambda self: 10))
    assert _wait(lambda: "10 min ago" in w._subline.text(), 1000)
    w._runner.cancel()
    desk.to_the_end()
    assert _wait(lambda: not w._screen._clock.isActive(), 1000)


# -- a steady list ------------------------------------------------------------ #

MANY = [Package(f"lib{i:02d}", Action.UPGRADE, "2-1", "1-1", "noarch") for i in range(60)]
# As zypper does it: downloaded in one order, installed in another, neither of
# them the list's (measured on 26/12/2026, docs/design/window.md, section 3.4).
_DOWN = sorted(range(60), key=lambda i: i * 37 % 60)
_IN = sorted(range(60), key=lambda i: i * 23 % 60)
SHUFFLED = (
    START
    + "".join(
        f"echo 'Preloading: lib{i:02d}-2-1.noarch.rpm [done]'; sleep 0.01\n" for i in _DOWN
    )
    + "".join(
        f"echo '({n}/60) Installing: lib{i:02d}-2-1.noarch ...[done]'; sleep 0.01\n"
        for n, i in enumerate(_IN, 1)
    )
)


@pytest.mark.parametrize("scrolled", [0, 200])
def test_the_list_never_moves_by_itself(desk, scrolled):
    w = desk.open(ZypperResult(packages=MANY), script=SHUFFLED, dup_non_interactive=True)
    w._btn_update.click()
    shown = w._screen.view.list
    bar, header = shown.verticalScrollBar(), shown.header()
    assert _wait(lambda: w._runner.stage is not None and bar.maximum() > 200)
    bar.setValue(scrolled)
    seen, words = set(), set()

    def look():
        seen.add((bar.value(), *(header.sectionSize(n) for n in range(3))))
        words.update(item.text(2) for _row, item in shown._rows)
        return not w._runner.is_running

    assert _wait(look, 15000)
    assert {"Waiting", "Downloaded", "Installed"} <= words
    assert len(seen) == 1 and seen.pop()[0] == scrolled
    # Nor at the end, when the headings change.
    assert w._screen.mode is Mode.FINISHED and shown.groups[0].title == "Updated (60)"
    assert bar.value() == scrolled


def test_a_long_name_does_not_push_the_list_down(desk):
    w = desk.open(PLAIN, script=HANGS, dup_non_interactive=True)
    w.resize(480, 420)
    w._btn_update.click()
    assert _wait(lambda: w._runner.is_running)
    now = w._screen.view.now
    tall = []
    # Once more than it takes, for the window to settle at its new size.
    for name in ("lib", "lib", "ghc-skylighting-format-blaze-html-with-a-long-name"):
        now.show_now(runscreen.Now("Installing", 0.5, f"Installing {name}", "40 of 82"))
        QApplication.processEvents()
        tall.append((now.height(), w._screen.view.list.y()))
    assert tall[1] == tall[2] and now.left.text().endswith("…")


def test_the_versions_stay_put_at_the_confirm_step(desk):
    w = desk.open(PLAIN, script=ASKS_LATE + INSTALL)
    w._btn_update.click()
    shown = w._screen.view.list
    places = {}

    def look():
        QApplication.processEvents()
        words = {item.text(2) for _row, item in shown._rows}
        return shown.header().sectionPosition(1), words

    places["before"] = look()
    assert _wait(lambda: w._screen.confirming)
    places["confirm"] = look()
    w._btn_install.click()
    desk.to_the_end()
    places["after"] = look()
    assert len({place for place, _words in places.values()}) == 1
    # Nothing is being done at that step, so nothing says that it is.
    assert [words for _place, words in places.values()] == [{"Waiting"}, {""}, {"Installed"}]


def test_another_list_starts_at_the_top(desk):
    w = desk.open(CLASH)
    shown = w._screen.view.list
    shown.show_groups(runscreen.groups(runscreen.Work(MANY)), running=True)
    shown.verticalScrollBar().setValue(100)
    assert shown.verticalScrollBar().value() == 100
    shown.show_groups(runscreen.groups(runscreen.Work(MANY[1:])), running=True)
    assert shown.verticalScrollBar().value() == 0


def test_stop_between_two_kinds_of_flatpak_leaves_one_out(desk):
    (desk.tmp / "flatpak").write_text("#!/bin/sh\nexit 0\n")
    (desk.tmp / "flatpak").chmod(0o755)
    w = desk.open(PLAIN, script=START + INSTALL, flatpaks=[GIMP, MINE], dup_non_interactive=True)
    w._btn_update.click()
    desk.to_the_end()
    assert w._screen.mode is Mode.FINISHED and desk.headline == wording.UP_TO_DATE
    w._runner.succeeded.discard("flatpak-user")
    w._screen.draw()
    assert desk.headline == "The updates you chose are installed"
    assert w._screen._steps()[-1].mark is Mark.WAITING


@pytest.mark.parametrize(
    "z", [ZypperResult(needs_decision=True, settled=[GONE, LIB], kept=[]), ZypperResult(error="x")]
)
def test_only_the_apps_were_updated(desk, z):
    """Packages are held back, or could not be checked: not "up to date"."""
    w = desk.open(z, flatpaks=[GIMP], dup_non_interactive=True)
    if z.needs_decision:
        w._screen.view.choice.cards[1].radio.click()
    w._btn_update.click()
    desk.to_the_end()
    assert ["--flatpak" in c for c in desk.commands()] == [True]
    assert w._screen.mode is Mode.FINISHED
    assert desk.headline == "The updates you chose are installed"
    assert w._subline.text().startswith("1 app was installed.")


def test_done_after_a_skipped_package_does_not_ask_again(desk):
    w = desk.open(script=FAILS, dup_non_interactive=True)
    w._btn_update.click()
    assert _wait(lambda: w._screen.view.question.isVisible())
    _button(w, "Skip this package").click()
    desk.to_the_end()
    assert w._runner.skipped == ["lib"]
    w._btn_done.click()
    # prog is gone, so there is nothing to choose. Only lib is left.
    assert w._privileged.check_running and w._screen.mode is None
    assert desk.headline == wording.updates_available(1)


def test_a_trial_run_typed_in_settings_answers_nothing(desk):
    w = desk.open(zypper_dup_args="--dry-run")
    assert w._screen.mode is None
    w._btn_update.click()
    assert w._terminal_shown and _wait(lambda: w._runner.question)
    w._runner._session.write(b"y\n")
    desk.to_the_end()
    assert desk.store.keeping() is None


def test_the_week_can_end_while_the_window_is_open(desk):
    desk.store.set_keeping(["prog"], date.today() + timedelta(days=1))
    w = desk.open()
    assert w._screen.mode is None
    desk.store.set_keeping(["prog"], date.today())
    w._render()
    assert w._screen.mode is Mode.CHOICE and not w._status.zypper.keeping


def test_no_restart_for_firmware_the_user_declined(desk):
    w = desk.open(ZypperResult())
    w._runner.succeeded = {"firmware"}
    w._runner.replies = {"firmware": {"n"}}
    w._run_firmware_reboot = True
    w._on_run_finished(True, "Done.")
    assert not desk.store.restart_needed() and not desk.asked


def test_stop_is_there_when_the_terminal_covers_the_question(desk):
    w = desk.open(script=FAILS, dup_non_interactive=True)
    w._btn_update.click()
    assert _wait(lambda: w._screen.card_stops)
    # The question has a button that stops the update.
    assert "_btn_cancel" not in desk.buttons()
    w._btn_terminal.click()
    assert "_btn_cancel" in desk.buttons()


def test_a_window_in_the_background_keeps_its_accent():
    """Breeze dims the accent there, and a dimmed orange looks like a failure."""
    palette = QPalette()
    palette.setColor(QPalette.Active, QPalette.Highlight, QColor("#ab4f32"))
    palette.setColor(QPalette.Inactive, QPalette.Highlight, QColor("#592f23"))
    palette.setCurrentColorGroup(QPalette.Inactive)
    assert _Colours.of(palette).accent == QColor("#ab4f32")


def test_without_a_recommendation_the_user_picks_first(desk):
    z = ZypperResult(needs_decision=True, settled=[GONE, LIB], still_wanted=["prog"])
    w = desk.open(z, dup_non_interactive=True)
    page = w._screen.view.choice
    assert w._screen.mode is Mode.CHOICE and w._screen.pick is None
    assert not w._btn_update.isEnabled() and not page.cards[0].radio.isChecked()
    # The page does not spread out over the empty place of the list.
    assert page.cards[0].height() <= page.cards[0].sizeHint().height() + 40
    # Nothing is listed as if it were about to happen.
    assert w._screen.view.list.isHidden()
    w._on_update_clicked()
    assert not desk.commands()

    QTest.keyClick(page, Qt.Key_Down)
    assert w._screen.pick is Pick.EVERYTHING and w._btn_update.isEnabled()
    assert not w._screen.view.list.isHidden()
    w._btn_update.click()
    desk.to_the_end()
    assert "--remove=prog" in desk.commands()[0]


def test_where_all_there_is_to_do_is_wait(desk):
    systemd = Package("systemd", Action.REMOVE, "", "1-1", "noarch")
    w = desk.open(ZypperResult(needs_decision=True, settled=[systemd, LIB], still_wanted=["systemd"]))
    assert w._screen.mode is Mode.CHOICE and w._screen.view.choice.cards == []
    assert not w._btn_update.isEnabled() and not w._btn_tomorrow.isHidden()
    QTest.keyClick(w._screen.view.choice, Qt.Key_Down)
    assert w._screen.pick is None
