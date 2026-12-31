"""The update window: a summary, the package list, and the embedded terminal."""

from __future__ import annotations

import os
import time
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta

from PySide6.QtCore import QFileSystemWatcher, QProcess, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QIcon, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import APP_NAME, __version__, choices, dialogs, restart, updatelist, wording
from .banner import Banner, Do, Facts, decide, question_put_off
from .bannerbox import BannerBox
from .cleanupdialog import CleanUpDialog
from .icons import error_icon, idle_icon, updates_icon, window_icon
from .konsole import watched_paths as konsole_paths
from .privileged import is_plain, session_is_active
from .repos import list_repos
from .runlog import RunLog, log_dir
from .runner import UpdateRunner, installs_nothing
from .runscreen import Mode, Work, work
from .runview import done_colour
from .settings import (
    DEFER_QUESTION,
    DEFER_SOURCES,
    SettingsStore,
    appearance_from_prefs,
    asks_nothing,
    dup_args_from_prefs,
    interactive_dup_args,
    solver_args_from_prefs,
)
from .settingsdialog import SettingsDialog
from .snapshotsdialog import SnapshotsDialog
from .sources import UpdateStatus, ZypperResult, human_bytes
from .statusfile import read as read_status
from .termthemes import KONSOLE, Appearance
from .terminal import TerminalWidget
from .tray import TrayState
from .updatescreen import UpdateScreen
from .workers import FirmwareChecker, FlatpakChecker, LockWaiter, UnneededFinder

# The mark beside the headline, in pixels: about the height of the headline and
# the line under it together.
_MARK_SIZE = 36

# How long a Flatpak and firmware check counts as fresh for refresh_extras():
# long enough to cover the check this window started itself, whose status file
# arrives a minute or so later, and far shorter than any check interval.
_EXTRAS_FRESH_FOR = 300  # seconds


class _Note(QLabel):
    """One line that takes the room there is: cut short with an ellipsis, and
    left out where only a word or two of it would fit."""

    def __init__(self) -> None:
        super().__init__()
        self._whole = ""
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def say(self, text: str) -> None:
        self._whole = text
        self.setToolTip(text)
        self._fit()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        metrics, room = self.fontMetrics(), self.width()
        needed = metrics.horizontalAdvance(self._whole)
        if room < min(needed, metrics.averageCharWidth() * 20):
            self.setText("")
        else:
            self.setText(metrics.elidedText(self._whole, Qt.ElideRight, room))


class MainWindow(QMainWindow):
    stateChanged = Signal(object, str)  # TrayState, tooltip
    # Once every part of a check is back (the package check, Flatpak and, unless
    # switched off, firmware): the number of updates in the list, and whether
    # the updates are waiting for the user to answer a question. The desktop
    # notification is decided from this (app._on_updates_counted), so one check
    # gives one notification with the whole count.
    updatesCounted = Signal(int, bool)
    checkRequested = Signal()
    settingsApplied = Signal()  # emitted after the settings dialog is accepted
    restartRequested = Signal()  # "Restart App" clicked on the update notice
    quitRequested = Signal()  # Menu -> Quit; the app owns the confirmation
    # Emitted the first time the window is actually put on screen. Anything
    # that must not pop up over an empty desktop (the app can start straight
    # into the tray) waits for this.
    firstShown = Signal()

    def __init__(self, settings: SettingsStore, privileged) -> None:
        super().__init__()
        self._settings = settings
        self._privileged = privileged
        self._status = UpdateStatus()
        self._flatpak_checked = False
        # Failures of our own jobs, as opposed to anything in the status file.
        # _render_banner() rebuilds the banner from the status every time, so
        # a message shown once and not kept here is wiped by the next render -
        # which, for a failed check, is the very next line.
        self._check_failure: str | None = None
        # The helper's own words for that failure, when they are not plain:
        # kept for the banner's tooltip rather than shown in its text.
        self._check_failure_detail = ""
        self._run_failure: str | None = None
        self._run_declined = False
        # The update that is running asks zypper's question (banner.Facts).
        self._answering = False
        # What the last check found, before choices.apply_pause().
        self._checked = self._status.zypper
        # The user has asked to see the choice although it was put off.
        self._choose_now = False
        # An update is running, or about to.
        self._in_run = False
        # The packages to stop asking about once this update has worked.
        self._to_keep: list[str] = []
        # The check that follows an update by itself has not come back yet, and
        # the list it made, which is no news for the finished screen.
        self._rechecking = False
        self._finished_with = ""
        # The headline and the line under it when the screen has none.
        self._plain_headline = ("", "")

        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(window_icon(self._settings.load().icon_style))
        self.resize(760, 620)

        self._mark_state = TrayState.IDLE
        self._terminal = self._build_terminal()
        self._runner = UpdateRunner(self._terminal, self)
        self._screen = UpdateScreen(self._runner, self)
        self._build_ui()
        self._refresh_marks()

        # "Same as Konsole" follows Konsole while the app runs, which can be
        # days from the tray. Konsole's files are few and small, so any change
        # in their folders, a second after it settles, means a fresh read.
        self._konsole_watch = QFileSystemWatcher(self)
        self._konsole_watch.directoryChanged.connect(
            lambda _path: self._konsole_settle.start()
        )
        self._konsole_settle = QTimer(self)
        self._konsole_settle.setSingleShot(True)
        self._konsole_settle.setInterval(1000)
        self._konsole_settle.timeout.connect(self._follow_konsole)
        self._watch_konsole(self._settings.load())

        # The list _recheck_with_own_options() last acted on.
        self._rechecked = ""
        self._has_been_shown = False
        self._flatpak = FlatpakChecker(self)
        self._flatpak.finished.connect(self._on_flatpak_result)
        self._firmware = FirmwareChecker(self)
        self._unneeded = UnneededFinder(self)
        self._firmware.finished.connect(self._on_firmware_result)
        # Whether the run in progress installs firmware that takes effect
        # only after a restart. Set when the run starts, from the list the
        # user was looking at; the check after the run replaces that list.
        self._run_firmware_reboot = False
        self._firmware_checked = False
        # When the Flatpak and firmware checks last started (time.monotonic),
        # so that a status file arriving from a check this window started
        # does not start them a second time (refresh_extras()).
        self._extras_started: float | None = None
        self._lock_waiter = LockWaiter(self)
        self._lock_waiter.finished.connect(self._on_lock_wait_done)

        # The row under the buttons names each step and how far it has got,
        # so the step names no longer go to the status bar as well.
        self._runner.progressChanged.connect(self._on_run_progress)
        self._runner.finished.connect(self._on_run_finished)
        self._runner.stepStarted.connect(self._on_step_started)
        self._terminal.clearRequested.connect(self._reset_log_view)
        # The log of an ended update that was answered in the terminal, while the
        # terminal itself is hidden. Show terminal brings it back.
        self._log_hidden = False
        self._screen.changed.connect(self._follow_screen)
        self._screen.needsTerminal.connect(self._on_terminal_needed)
        self._screen.view.updateInTerminal.connect(
            lambda: self._start_update(in_terminal=True)
        )

        self._privileged.checkFinished.connect(self._on_check_finished)

        self._render()

    # -- construction ---------------------------------------------------- #

    def _build_terminal(self) -> TerminalWidget:
        self._appearance = a = appearance_from_prefs(self._settings.load())
        return TerminalWidget(
            font_family=a.font_family,
            font_size=a.font_size,
            bg=a.bg,
            fg=a.fg,
            colours=a.colours,
        )

    def _build_ui(self) -> None:
        central = QWidget()
        outer = QVBoxLayout(central)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(8)

        self._headline = QLabel()
        self._headline.setStyleSheet("font-size: 15pt; font-weight: 600;")
        self._subline = QLabel()
        # The theme's own colour for secondary text. palette(mid) was darker
        # than the window background on a dark theme, which made this unreadable.
        self._subline.setStyleSheet("color: palette(placeholder-text);")
        # The headline and the line under it on the left, the menu button on
        # the right, in one row. KDE's own apps (Dolphin, Okular) put their
        # menu in a button like this rather than a menu bar with one entry.
        header = QHBoxLayout()
        header.setSpacing(10)
        self._state_mark = QLabel()
        self._state_mark.setFixedSize(_MARK_SIZE, _MARK_SIZE)
        header.addWidget(self._state_mark, 0, Qt.AlignVCenter)
        heading = QVBoxLayout()
        heading.setSpacing(4)
        heading.addWidget(self._headline)
        heading.addWidget(self._subline)
        header.addLayout(heading, 1)
        self._menu_btn = QToolButton()
        self._menu_btn.setIcon(
            QIcon.fromTheme("application-menu", QIcon.fromTheme("open-menu"))
        )
        self._menu_btn.setToolTip("Menu")
        self._menu_btn.setAutoRaise(True)
        self._menu_btn.setPopupMode(QToolButton.InstantPopup)
        header.addWidget(self._menu_btn, 0, Qt.AlignTop)
        outer.addLayout(header)
        # QLabel would otherwise sniff these for markup and render it.
        self._headline.setTextFormat(Qt.PlainText)
        self._subline.setTextFormat(Qt.PlainText)

        self._update_notice = QWidget()
        self._update_notice.setAttribute(Qt.WA_StyledBackground, True)
        # A deeper blue than Breeze's #2a7fff, which gave white text 3.8:1;
        # this one gives 5.6:1.
        self._update_notice.setStyleSheet(
            "background: #1d63d1; color: white; border-radius: 4px;"
        )
        notice_l = QHBoxLayout(self._update_notice)
        notice_l.setContentsMargins(8, 6, 8, 6)
        self._update_label = QLabel()
        self._update_label.setWordWrap(True)
        notice_l.addWidget(self._update_label, 1)
        # Not "Restart now": the dialog after an update uses that for
        # restarting the computer, and this only restarts the app.
        restart_btn = QPushButton("Restart the app")
        restart_btn.clicked.connect(self.restartRequested.emit)
        notice_l.addWidget(restart_btn)
        self._update_notice.hide()
        outer.addWidget(self._update_notice)

        self._banner = BannerBox()
        self._banner.pressed.connect(self._on_banner_button)
        self._banner.putOff.connect(self._put_off)
        outer.addWidget(self._banner)

        # How far an update has got, while it is followed in the terminal: a line
        # of text over a full-width bar. Above the terminal, about where the
        # steps have theirs, so that the buttons under both stay where they are.
        # Checks keep the small bar beside "Check now".
        self._run_box = QWidget()
        run_l = QVBoxLayout(self._run_box)
        run_l.setContentsMargins(0, 0, 0, 0)
        run_l.setSpacing(4)
        self._run_text = QLabel()
        self._run_text.setWordWrap(True)
        self._run_bar = QProgressBar()
        self._run_bar.setRange(0, 0)
        self._run_bar.setFormat("%p%")
        run_l.addWidget(self._run_text)
        run_l.addWidget(self._run_bar)
        self._run_box.hide()
        outer.addWidget(self._run_box)

        self._splitter = QSplitter(Qt.Vertical)
        outer.addWidget(self._splitter, 1)

        top = QWidget()
        top_l = QVBoxLayout(top)
        top_l.setContentsMargins(0, 0, 0, 0)

        self._tree = QTreeWidget()
        # The version columns are what a reader compares, so they are sized to
        # their contents and never cut off; the name column takes what is left.
        # Architecture is not a column: it is almost always the same for every
        # row, so updatelist.package_label() adds it to the name only when it is not.
        self._tree.setHeaderLabels(["Package", "Installed", "New"])
        self._tree.setRootIsDecorated(True)
        self._tree.setSelectionMode(QAbstractItemView.NoSelection)
        self._tree.setAlternatingRowColors(True)
        header = self._tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)

        # With nothing to list, an empty table with column headings says
        # nothing, so the list gives way to the mark and one quiet line.
        empty = QWidget()
        empty_l = QVBoxLayout(empty)
        empty_l.addStretch(1)
        self._empty_mark = QLabel()
        self._empty_mark.setAlignment(Qt.AlignCenter)
        self._empty_text = QLabel()
        self._empty_text.setAlignment(Qt.AlignCenter)
        self._empty_text.setStyleSheet("color: palette(placeholder-text);")
        empty_l.addWidget(self._empty_mark)
        empty_l.addWidget(self._empty_text)
        empty_l.addStretch(2)
        self._list_stack = QStackedWidget()
        self._list_stack.addWidget(self._tree)
        self._list_stack.addWidget(empty)
        top_l.addWidget(self._list_stack, 1)

        # The tickboxes are on the group rows themselves ("System packages",
        # "Flatpak apps"), next to what they choose, rather than in a row of
        # their own above the list.
        self._chk_system = updatelist.GroupToggle(self)
        self._chk_flatpak = updatelist.GroupToggle(self)
        self._chk_firmware = updatelist.GroupToggle(self)
        for chk in (self._chk_system, self._chk_flatpak, self._chk_firmware):
            chk.toggled.connect(self._update_buttons)
        self._tree.itemChanged.connect(self._on_tree_item_changed)
        self._splitter.addWidget(top)

        # The update screen takes the place of the list (_arrange()).
        self._splitter.addWidget(self._screen.view)
        self._screen.view.hide()

        self._terminal_box = QWidget()
        tb_l = QVBoxLayout(self._terminal_box)
        tb_l.setContentsMargins(0, 0, 0, 0)
        self._terminal_hint = QLabel(wording.ANSWER_BELOW)
        # On one line it would widen the window for somebody with large text.
        self._terminal_hint.setWordWrap(True)
        tb_l.addWidget(self._terminal_hint)
        tb_l.addWidget(self._terminal, 1)
        self._splitter.addWidget(self._terminal_box)
        self._terminal_box.hide()
        for place, stretch in enumerate((3, 3, 4)):
            self._splitter.setStretchFactor(place, stretch)

        buttons = QHBoxLayout()
        self._btn_check = QPushButton("Check now")
        self._btn_check.clicked.connect(self._on_check_clicked)
        self._btn_terminal = QPushButton()
        self._btn_terminal.setIcon(QIcon.fromTheme("utilities-terminal"))
        self._btn_terminal.clicked.connect(self._on_terminal_button)
        self._progress = QProgressBar()
        self._progress.setRange(0, 0)
        self._progress.setMaximumWidth(140)
        self._progress.hide()
        self._btn_update = QPushButton(wording.UPDATE_BUTTON)
        self._btn_update.setDefault(True)
        self._btn_update.clicked.connect(self._on_update_clicked)
        # The same verb as the progress row's "Stopping the update" once it
        # is pressed; "Cancel" reads as closing a dialog.
        self._btn_cancel = QPushButton("Stop update")
        self._btn_cancel.clicked.connect(self._runner_cancel)
        self._btn_cancel.hide()
        # The update screen's own buttons; _arrange() shows the ones that apply.
        self._btn_tomorrow = QPushButton("Remind me tomorrow")
        self._btn_tomorrow.clicked.connect(lambda: self._put_off(1, DEFER_QUESTION))
        self._btn_week = QPushButton("Remind me in a week")
        self._btn_week.clicked.connect(lambda: self._put_off(7, DEFER_QUESTION))
        self._btn_install = QPushButton("Install")
        self._btn_install.clicked.connect(self._screen.confirm)
        self._btn_restart = QPushButton(wording.RESTART_BUTTON)
        self._btn_restart.clicked.connect(self._offer_restart)
        self._btn_done = QPushButton("Done")
        self._btn_done.clicked.connect(self._reset_log_view)
        buttons.addWidget(self._btn_check)
        buttons.addWidget(self._btn_terminal)
        buttons.addWidget(self._progress)
        # Short-lived messages ("Update check complete.") that used to go to a
        # status bar along the bottom, which was a whole strip of window for a
        # line that is gone in eight seconds.
        self._note = _Note()
        self._note.setStyleSheet("color: palette(placeholder-text);")
        self._note_timer = QTimer(self)
        self._note_timer.setSingleShot(True)
        self._note_timer.setInterval(8000)
        self._note_timer.timeout.connect(lambda: self._note.say(""))
        buttons.addWidget(self._note, 1)
        for button in (
            self._btn_tomorrow,
            self._btn_week,
            self._btn_cancel,
            self._btn_install,
            self._btn_update,
            self._btn_restart,
            self._btn_done,
        ):
            buttons.addWidget(button)
        outer.addLayout(buttons)

        self.setCentralWidget(central)

        # Only while the update screen has taken the place of the button.
        self._check_act = QAction("Check now", self)
        self._check_act.triggered.connect(self._on_check_clicked)
        settings_act = QAction("Settings…", self)
        settings_act.triggered.connect(self.open_settings)
        snapshots_act = QAction("Snapshots…", self)
        snapshots_act.triggered.connect(self._open_snapshots)
        cleanup_act = QAction("Clean up…", self)
        cleanup_act.triggered.connect(self._open_cleanup)
        # No ellipsis: it opens a folder and asks for nothing.
        logs_act = QAction("Saved logs", self)
        logs_act.triggered.connect(self._open_logs)
        # No ellipsis: it only shows information and asks for nothing.
        about_act = QAction(f"About {APP_NAME}", self)
        about_act.triggered.connect(self._open_about)
        quit_act = QAction("Quit", self)
        # Not QApplication.quit directly: that would skip the "an update is
        # still running" confirmation the tray's Quit goes through.
        quit_act.triggered.connect(self.quitRequested.emit)
        menu = QMenu(self)
        self._menu_btn.setMenu(menu)
        # The old menu bar opened with Alt+M; keep that working.
        QShortcut(QKeySequence("Alt+M"), self, activated=self._menu_btn.showMenu)
        # What you do first, then how the app behaves, then about and quit,
        # the order KDE apps use.
        menu.addAction(self._check_act)
        menu.addAction(snapshots_act)
        menu.addAction(cleanup_act)
        menu.addAction(logs_act)
        menu.addAction(settings_act)
        menu.addSeparator()
        menu.addAction(about_act)
        menu.addSeparator()
        menu.addAction(quit_act)

    # -- external API -------------------------------------------------------- #

    def apply_zypper_status(self, status: UpdateStatus) -> None:
        """Called when the status file (written by the root checker) changes."""
        # The background check runs every few hours whether or not the user put
        # anything off. A deferral ends when the thing it was for has gone, and
        # only then: a week put off for a question must not keep hiding real
        # updates because some other source failed one night, and a day put off
        # for a source must not end because a question turned up. A check that
        # failed outright learnt nothing, so it ends nothing.
        # Nor does one made with other options than ours learn whether our
        # question has gone: _recheck_with_own_options() finds out.
        same_options = status.solver_args == solver_args_from_prefs(
            self._settings.load()
        )
        gone = {
            DEFER_QUESTION: same_options and not status.zypper.needs_decision,
            DEFER_SOURCES: not status.zypper.failed_repos,
        }
        reason = self._settings.deferred_for()
        if not status.zypper.error and reason is not None and gone[reason]:
            self._settings.set_deferred_until(None)
        if self._lost_the_lock(status.zypper):
            # A check that could not get the lock learnt nothing, and nothing
            # on this computer changed while it was failing to. Keeping the
            # list it could not replace is the difference between a banner over
            # the updates and a window that says it knows of none - which is
            # what a scheduled check colliding with our own upgrade used to do.
            # generated is deliberately not touched: "Last checked" belongs to
            # the check that produced the list, not to the one that failed.
            self._checked = replace(
                self._checked, error=status.zypper.error, locked=True
            )
        else:
            self._checked = status.zypper
            self._status.generated = status.generated
            if same_options:
                self._forget_what_is_kept_if_settled()
        self._status.zypper = self._without_what_is_kept()
        self._status.snapshots_ok = status.snapshots_ok
        # After the merge, not before, and from the result the window is about
        # to show. _render() reads these dates back out to decide how much of a
        # problem to call an unreachable source, and a check that never got the
        # lock learnt nothing about the sources either - taking its empty list
        # would forget how long they had been away and start the clock again.
        # A check that did run and reached everything passes an empty list,
        # which forgets the lot, and that is the point.
        self._settings.note_unreachable_sources(
            [alias for alias, _name in self._status.zypper.failed_repos]
        )
        if self._rechecking:
            self._finished_with = status.generated
        elif self._success_kept and (
            status.generated != self._finished_with
            and (self._visible_total() or self._status.zypper.needs_decision)
        ):
            # A later check, the scheduled one say, has news.
            self._reset_log_view()
        self._render()
        self._recheck_with_own_options(status)
        self._report_count()

    def _without_what_is_kept(self):
        """What the check found, as it is shown while packages are being kept."""
        kept = self._settings.keeping()
        return choices.apply_pause(self._checked, kept[0] if kept else [])

    def _forget_what_is_kept_if_settled(self) -> None:
        """The clash has gone or become another one, so the next is a new
        question. A check that could not work one out has learnt nothing."""
        kept, z = self._settings.keeping(), self._checked
        if kept is None or z.error or (z.needs_decision and not z.settled):
            return
        if not z.needs_decision or not choices.same_clash(z, kept[0]):
            self._settings.set_keeping([])

    def _recheck_with_own_options(self, status: UpdateStatus) -> None:
        """Check again if the list was worked out with other options than ours.

        The scheduled check runs as root with no session, so it cannot read
        "Allow packages to change vendor" or the options typed in Settings,
        and either can change what an update would install. Once per list: an
        answer that still differs (an older helper, say) is left alone.
        """
        if status.zypper.error or not status.generated:
            return
        if status.solver_args == solver_args_from_prefs(self._settings.load()):
            return
        if status.generated == self._rechecked:
            return
        if self._privileged.check_running or self._runner.is_running:
            return
        self._rechecked = status.generated
        if session_is_active():
            self._start_check(clear_deferral=False)

    def _lost_the_lock(self, incoming) -> bool:
        """Is *incoming* a locked-out check arriving over a list we already have?

        Narrow on purpose. Any other failed check still clears the window,
        because then the app genuinely does not know what is installable; a
        held lock is the one failure that says nothing about the system at all.
        """
        return bool(
            incoming.locked
            and incoming.error
            and not incoming.packages
            and self._status.zypper.packages
        )

    def show_update_available(self, new_version: str) -> None:
        """Called once the running app is older than its own installed files."""
        self._update_label.setText(
            f"Tumbleweed Updater has been updated to version {new_version}. "
            "Restart the app to use it."
        )
        self._update_notice.show()

    def trigger_check(self) -> None:
        self._on_check_clicked()

    def trigger_launch_check(self) -> None:
        """The check made when the app starts: it keeps a deferral.

        The app starts at every login, so a check that cleared the deferral
        would undo a week put off the next morning. It can still end it, by
        finding that the reason has gone (see apply_zypper_status()).
        """
        self._start_check(clear_deferral=False)

    def trigger_update(self) -> None:
        self.show_and_raise()
        if self._question() is not None and not self._busy_with_the_package_system():
            # From the tray, so nobody has seen what is selected.
            self._show_the_choice()
        else:
            self._on_update_clicked()

    @property
    def runner_active(self) -> bool:
        return self._runner.is_running

    @property
    def removal_active(self) -> bool:
        return self._privileged.removal_running

    @property
    def run_outlives_the_app(self) -> bool:
        return self._runner.outlives_the_app

    def reload_icon(self) -> None:
        """Rebuild the window icon: the style changed, or the theme did."""
        self.setWindowIcon(window_icon(self._settings.load().icon_style))
        self._refresh_marks()

    def show_and_raise(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if not self._has_been_shown:
            self._has_been_shown = True
            self.firstShown.emit()

    # -- checking ---------------------------------------------------------- #

    def _on_check_clicked(self) -> None:
        # No argument, because this is connected to QPushButton.clicked.
        if self._success_kept:
            self._reset_log_view()
        self._start_check(clear_deferral=True)

    def _start_check(self, clear_deferral: bool) -> None:
        if (
            self._privileged.check_running
            or self._privileged.removal_running
            or self._runner.is_running
        ):
            return
        # Asking for a check is the plain opposite of putting one off. Nearly
        # every route clears it outright: the window's own button, the tray
        # menu's, and the re-checks that follow an update run, a wait for the
        # lock or a change to a source. The check at launch is the exception,
        # because nobody asked for it.
        if clear_deferral:
            self._settings.set_deferred_until(None)
        # Started before the UI is touched, so that _set_busy() sees the check
        # as running and greys the banner's button out with the rest.
        prefs = self._settings.load()
        self._privileged.run_check(
            allow_slow_mirrors=not prefs.skip_slow_mirrors,
            solver_args=solver_args_from_prefs(prefs),
        )
        self._set_busy(True, "Checking for updates…")
        self.stateChanged.emit(TrayState.CHECKING, "Checking for updates…")
        self._start_extras()

    def _start_extras(self) -> None:
        """Start the Flatpak and firmware checks, which run as the user."""
        self._extras_started = time.monotonic()
        self._flatpak.start()
        # Not at all when firmware is switched off in Settings: no download
        # from the LVFS for someone who said they do not want it.
        if self._settings.load().include_firmware:
            self._firmware.start()

    def refresh_extras(self) -> None:
        """Re-check Flatpak and firmware after a check this window did not start.

        The scheduled check runs as root from a timer and only covers the
        system's packages, so without this a Flatpak or firmware update would
        wait for someone to press Check now. Called by the app whenever the
        status file changes; skipped when they started in the last few
        minutes, which is the case for every check this window started itself.
        """
        if self._runner.is_running:
            return
        if (
            self._extras_started is not None
            and time.monotonic() - self._extras_started < _EXTRAS_FRESH_FOR
        ):
            return
        self._start_extras()

    def _report_count(self) -> None:
        """Emit updatesCounted, but only once every part of a check is back."""
        if (
            self._privileged.check_running
            or self._flatpak.is_running
            or self._firmware.is_running
            or not self._flatpak_checked
        ):
            return
        if self._settings.load().include_firmware and not self._firmware_checked:
            return
        z = self._status.zypper
        if z.error and not z.count:
            # Nothing was counted. Reporting 0 would make the same updates look
            # new when the next check finds them again.
            return
        waiting = (
            z.needs_decision
            and not z.count
            and not question_put_off(z, self._deferral())
        )
        self.updatesCounted.emit(self._visible_total(), waiting)

    def _on_wait_for_lock_clicked(self) -> None:
        """Wait for PackageKit or our own check to finish, then check again."""
        if self._privileged.check_running or self._runner.is_running:
            return
        self._banner.button.setEnabled(False)
        self._statusbar(
            "Waiting for another program to finish using the package system…"
        )
        self._lock_waiter.start()

    def _on_lock_wait_done(self, free: bool, _detail: str) -> None:
        # *_detail* names the holder and its pid, which is for the terminal and
        # the logs; the status bar says what it means.
        self._statusbar(
            "The other program has finished. Checking for updates…"
            if free
            else "The other program is still using the package system. "
            "Checking for updates anyway…"
        )
        # Re-check either way. helper/check waits again as root anyway, so a
        # timeout here costs nothing, and the fresh status decides whether the
        # button comes back.
        self._on_check_clicked()

    def _on_check_finished(self, ok: bool, message: str) -> None:
        self._set_busy(False, "")
        # Kept rather than shown: the render below rebuilds the banner from the
        # status file, and a banner set here directly never survived it.
        if ok:
            self._check_failure = None
            self._check_failure_detail = ""
        elif is_plain(message):
            # The helper never ran, for a reason written for the user (a
            # cancelled password prompt, say), so say which.
            self._check_failure = f"The update check could not finish. {message}"
            self._check_failure_detail = ""
        else:
            self._check_failure = wording.CHECK_FAILED
            self._check_failure_detail = message
        # Re-read the status file directly rather than relying on the app's
        # file-system watcher having already fired — don't let a missed or
        # delayed watch event leave the window showing stale data.
        status = read_status()
        if ok and not (status is not None and status.zypper.error):
            self._statusbar("Update check complete.")
        if status is not None:
            self.apply_zypper_status(status)
        else:
            self._render()
        self._rechecking = False

    def _on_flatpak_result(self, result) -> None:
        if result.failed:
            # What could not be checked is unknown, not gone, so the updates
            # an earlier check found there stay in the list.
            kept = [
                r
                for r in self._status.flatpak.refs
                if r.installation in result.failed
            ]
            result = replace(result, refs=[*result.refs, *kept])
        self._status.flatpak = result
        self._flatpak_checked = True
        self._render()
        self._report_count()

    def _on_firmware_result(self, result) -> None:
        # A failed firmware check is not shown as a problem: the computer's
        # software was still checked, and fwupd's own words would be the only
        # thing to say. It leaves the firmware group empty until next time.
        self._firmware_checked = True
        # Nor does it throw away a list an earlier check found: fwupd being
        # busy for a moment says nothing about whether the updates are there.
        if not (result.error and not result.updates and self._status.firmware.updates):
            self._status.firmware = result
            self._render()
        self._report_count()

    def _apply_appearance(self, a: Appearance) -> None:
        """Style the terminal from one Appearance.

        Only the terminal. The update list follows the system theme like the
        rest of the window: copying the terminal's colours into it put a dark
        purple block in the middle of a light window.
        """
        self._appearance = a
        self._terminal.apply_appearance(
            font_family=a.font_family,
            font_size=a.font_size,
            bg=a.bg,
            fg=a.fg,
            colours=a.colours,
        )

    def _watch_konsole(self, prefs) -> None:
        """Watch Konsole's folders only while the terminal copies Konsole."""
        uses = KONSOLE in (prefs.term_theme, prefs.term_palette)
        watched = self._konsole_watch.directories()
        if watched:
            self._konsole_watch.removePaths(watched)
        if uses:
            paths = konsole_paths()
            if paths:
                self._konsole_watch.addPaths(paths)

    def _follow_konsole(self) -> None:
        prefs = self._settings.load()
        if KONSOLE not in (prefs.term_theme, prefs.term_palette):
            return
        a = appearance_from_prefs(prefs)
        if a != self._appearance:
            self._apply_appearance(a)

    # -- updating -------------------------------------------------------- #

    def _put_off(self, days: int, reason: str) -> None:
        """Stop asking about this for *days* days.

        No confirmation. It changes nothing on the computer, and "Check now" is
        two inches away and undoes it.
        """
        day = date.today() + timedelta(days=days)
        self._settings.set_deferred_until(day, reason)
        self._choose_now = False
        self._statusbar(f"Reminder set for {wording.day(day)}.")
        self._render()
        # So the app knows a deferral is in force, and the first count after it
        # is a reminder.
        self._report_count()

    def _question(self) -> choices.Choice | None:
        """The clash to put to the user on the update screen, if there is one.

        None as well for someone who prefers the terminal, where zypper asks. It
        does not ask about every removal, though (ZypperResult.unasked). And None
        when the options typed in Settings say to install nothing: such an update
        is only there to be read, so an answer would not be carried out."""
        z, prefs = self._status.zypper, self._settings.load()
        if prefs.show_terminal and not z.unasked:
            return None
        if installs_nothing(dup_args_from_prefs(prefs)):
            return None
        return choices.before(z, self._status.snapshots_ok)

    def _show_the_choice(self) -> None:
        """Although it was put off, or a finished update is still on show."""
        if self._screen.mode is not Mode.CHOICE:
            self._reset_log_view()
        self._choose_now = True
        self._render()

    def _on_update_clicked(self) -> None:
        """Start the update, or show the choice that comes first."""
        option = self._screen.option
        if option is None and self._chk_system.isChecked() and self._question():
            if self._busy_with_the_package_system():
                self._statusbar(self._busy_reason())
            else:
                self._show_the_choice()
            return
        self._start_update(option)

    def _keep_and_wait(self, option: choices.Option | None) -> bool:
        """Whether keeping the packages at stake leaves no package to update."""
        kept = self._status.zypper.kept
        return option is not None and option.pick is choices.Pick.KEEP and not kept

    def _start_update(
        self, option: choices.Option | None = None, *, in_terminal: bool = False
    ) -> None:
        """Start an update run.

        *option* is the user's answer to a clash. *in_terminal* leaves the clash
        to zypper's own question, as does an update for which the check could
        not work out the answers. Otherwise the run is for the update screen:
        the helper then does what is shown there, or nothing.

        A software source that could not be reached needs nothing from the user
        here and asks nothing: helper/run-update refreshes first and then runs
        the dup with --no-refresh, so the details already on this computer
        stand in for the missing source. There used to be a question at this
        point, offering to switch that source off for the length of the
        upgrade. It could not work - see helper/run-update - and it is gone.

        The button is greyed out while one of our own jobs has zypper's lock,
        and this asks again, because the button is not the only route here: the
        tray menu and a click already in flight both arrive at this method. Two
        of our own jobs reaching for the lock at once is not a deadlock, it is
        one of them losing - and when the loser was the check, the window
        replaced the update list with its own zypper's pid in an orange bar.
        """
        if self._busy_with_the_package_system():
            self._statusbar(self._busy_reason())
            return
        prefs = self._settings.load()
        do_zypper = self._chk_system.isChecked() and self._system_update_possible()
        self._to_keep = []
        if option is not None and option.pick is choices.Pick.KEEP:
            self._to_keep = self._status.zypper.at_stake
            if self._keep_and_wait(option):
                do_zypper = False
                self._keep_what_was_chosen()
        dup_args = dup_args_from_prefs(prefs)
        # What the check found, whatever is being kept: only a run for the
        # window can keep it.
        z = self._checked if in_terminal else self._status.zypper
        # The check stopped at a question from the solver. This run is where
        # the user answers it, so it must be allowed to ask.
        ask = do_zypper and z.needs_decision and option is None
        for_window = not (
            in_terminal
            or ask
            or installs_nothing(dup_args)
            or (prefs.show_terminal and option is None and not z.keeping)
        )
        flatpak_refs = self._status.flatpak.refs if prefs.include_flatpak else []
        do_fp_sys = self._chk_flatpak.isChecked() and any(
            r.installation == "system" for r in flatpak_refs
        )
        do_fp_user = self._chk_flatpak.isChecked() and any(
            r.installation == "user" for r in flatpak_refs
        )
        do_fw = self._chk_firmware.isChecked() and self._firmware_count() > 0
        if not (do_zypper or do_fp_sys or do_fp_user or do_fw):
            self._render()
            return

        agree = asks_nothing(dup_args)
        if ask or for_window:
            dup_args = interactive_dup_args(dup_args)
        # Any number will do that no earlier update had.
        window = str(time.time_ns()) if for_window else ""

        introduction = wording.introduction(
            system=do_zypper,
            flatpak_system=do_fp_sys,
            flatpak_user=do_fp_user,
            firmware=do_fw,
            snapshots_ok=self._status.snapshots_ok,
            question=z if ask else None,
            choice=(
                f"{option.title} ({wording.names_text(z.at_stake)})" if option else ""
            ),
            no_confirm=prefs.dup_non_interactive,
            vendor_change=prefs.dup_allow_vendor_change,
            wait_for_slow_servers=not prefs.skip_slow_mirrors,
            cleanup=prefs.cleanup_after_update,
            firmware_needs_power=any(
                u.needs_power for u in self._status.firmware.updates
            ),
            dup_args=dup_args,
        )

        steps = self._runner.build_queue(
            do_zypper=do_zypper,
            dup_args=dup_args,
            allow_slow_mirrors=not prefs.skip_slow_mirrors,
            cleanup=prefs.cleanup_after_update,
            do_flatpak_system=do_fp_sys,
            do_flatpak_user=do_fp_user,
            flatpak_yes=prefs.dup_non_interactive,
            do_firmware=do_fw,
            window=window,
            answer=choices.helper_options(z, option.pick if option else None),
        )
        self._run_firmware_reboot = do_fw and self._status.firmware.needs_reboot
        # Emptied here, not by the runner: the introduction has to survive.
        self._terminal.reset()
        self._terminal.log = RunLog.start()
        self._terminal.append_notice(introduction)
        # A new run makes the last one's failure history; the terminal it
        # pointed at is about to be reset anyway.
        self._run_failure = None
        self._log_hidden = False
        self._answering = ask
        self._choose_now = False
        todo = work(
            z,
            option,
            system=do_zypper,
            confirm=for_window and not agree,
            flatpaks=[
                r
                for r in flatpak_refs
                if (do_fp_sys if r.installation == "system" else do_fp_user)
            ],
            firmware=self._status.firmware.updates if do_fw else [],
        )
        with self._in_one_go():
            self._terminal_box.setVisible(not for_window or prefs.show_terminal)
            self._set_running(True)
            self.stateChanged.emit(TrayState.INSTALLING, "Installing updates…")
            self._runner.start(
                steps, window=window, agree=agree, packages=todo.packages
            )
            if self._runner.is_running:
                self._screen.begin(todo, left=self._not_included(todo))
            # Again, now that it runs: the last run's failure and the offer to
            # restart the computer have to go.
            self._render_banner(self._deferral())
        if self._terminal_shown:
            self._terminal.setFocus()

    def _not_included(self, todo: Work) -> int:
        """How many of the updates on offer *todo* leaves out.

        What could not be checked counts as one: there may be updates."""
        flatpaks = self._status.flatpak.count if self._include_flatpak() else 0
        there = (self._system_update_possible(), flatpaks, self._firmware_count())
        chosen = (todo.system, len(todo.flatpaks), len(todo.firmware))
        unchecked = bool(self._status.zypper.error) or not self._status.generated
        unknown = (unchecked and not todo.system) + self._flatpak_failed()
        return sum(n - m for n, m in zip(there, chosen)) + unknown

    def _keep_what_was_chosen(self) -> None:
        """Do not ask about these packages again for a week."""
        until = date.today() + timedelta(days=choices.PAUSE_DAYS)
        self._settings.set_keeping(self._to_keep, until)
        self._to_keep = []
        self._status.zypper = self._without_what_is_kept()
        # The question is answered, so nothing is put off any more.
        if self._settings.deferred_for() == DEFER_QUESTION:
            self._settings.set_deferred_until(None)

    def _choose_again(self) -> None:
        self._settings.set_keeping([])
        self._status.zypper = self._without_what_is_kept()
        self._show_the_choice()

    # -- the update screen ------------------------------------------------ #

    @property
    def _terminal_shown(self) -> bool:
        # Not isVisible(), which is False for everything in a hidden window.
        return not self._terminal_box.isHidden()

    def _on_terminal_button(self) -> None:
        if self._screen.mode is Mode.CHOICE:
            self._start_update(in_terminal=True)
            return
        self._log_hidden = self._log_kept and self._terminal_shown
        self._terminal_box.setVisible(not self._terminal_shown)
        self._arrange()
        if self._terminal_shown:
            self._terminal.setFocus()

    def _on_terminal_needed(self) -> None:
        """A question has come up that is answered in the terminal."""
        (self._terminal if self._terminal_shown else self._btn_terminal).setFocus()

    @property
    def _log_kept(self) -> bool:
        """Whether an update has ended whose log is all there is of it, and the
        user has yet to press Done. The terminal may be shown or hidden."""
        log = self._terminal_shown or self._log_hidden
        return log and self._screen.mode is None and not self._in_run

    @property
    def _success_kept(self) -> bool:
        """The same for an update that worked, also one with a finished screen."""
        log = self._log_kept and self._run_failure is None
        return log or self._screen.mode is Mode.FINISHED

    def _follow_screen(self) -> None:
        """The screen has another state, headline or question."""
        self._show_headline()
        self._arrange()
        if self._in_run and self._runner.question is not None:
            self._attention()

    def _offer_the_choice(self, deferral) -> None:
        """Show the choice on the screen, or take it away, as things stand."""
        if self._screen.mode not in (None, Mode.CHOICE) or self._in_run:
            return
        z = self._status.zypper
        choice = self._question()
        put_off = question_put_off(z, deferral) and not self._choose_now
        # The log of an update that was followed in the terminal stays until
        # Done. The buttons of the choice have no way back to it.
        if choice is None or put_off or self._terminal_shown or self._log_hidden:
            if self._screen.mode is Mode.CHOICE:
                self._screen.dismiss()
            return
        # There is no tickbox on the screen, and the choice is about these.
        self._chk_system.setChecked(True)
        prefs = self._settings.load()
        self._screen.offer(
            z,
            choice,
            confirm=not asks_nothing(dup_args_from_prefs(prefs)),
            flatpaks=self._status.flatpak.refs if self._chk_flatpak.isChecked() else [],
            firmware=(
                self._status.firmware.updates if self._chk_firmware.isChecked() else []
            ),
        )

    @contextmanager
    def _in_one_go(self):
        """Paint the window once all of a change has been made.

        A QProgressBar repaints the window the moment its value is set. That put
        an empty window on the screen for a frame between the list and the steps."""
        self.setUpdatesEnabled(False)
        try:
            yield
        finally:
            self.setUpdatesEnabled(True)

    def _arrange(self) -> None:
        """Show the parts and the buttons that go with the state of things.

        The list, the steps and the terminal take turns: each has the whole
        height, and the user decides when the terminal comes and goes."""
        mode, running, terminal = self._screen.mode, self._in_run, self._terminal_shown
        choosing = mode is Mode.CHOICE and not running
        log = self._log_kept
        ended = mode in (Mode.FINISHED, Mode.STOPPED) or log
        # zypper asks nothing about some removals, and a check takes the room
        # for its moving bar.
        in_terminal = not (
            self._status.zypper.unasked or self._privileged.check_running
        )
        screen = mode is not None and (choosing or not terminal)
        parts = {
            self._splitter.widget(0): mode is None and not running and not terminal,
            self._screen.view: screen,
            # The screen has a bar of its own.
            self._run_box: running and not screen,
            self._btn_check: mode is None and not ended,
            self._btn_terminal: (
                in_terminal
                if choosing
                else mode is not None or running or log
            ),
            self._btn_tomorrow: choosing,
            self._btn_week: choosing,
            self._btn_cancel: running and not (screen and self._screen.card_stops),
            self._btn_install: running and self._screen.confirming,
            # A log may be of an update that has to be started again.
            self._btn_update: not running and (log or not ended),
            self._btn_restart: mode is Mode.FINISHED and self._screen.offer_restart,
            self._btn_done: ended,
        }
        # What goes, goes first: the window grows at once to hold whatever is
        # shown together, and does not shrink back.
        for part, there in sorted(parts.items(), key=lambda p: p[1]):
            part.setVisible(there)
        self._check_act.setVisible(choosing or ended)
        self._btn_terminal.setText(
            "Choose in the terminal…"
            if choosing
            else "Hide terminal" if terminal else "Show terminal"
        )
        self._terminal_hint.setText(
            wording.ANSWER_BELOW if running else wording.DONE_READING
        )
        for button in (self._btn_install, self._btn_done):
            button.setDefault(parts[button])
        self._btn_update.setDefault(parts[self._btn_update] and not ended)
        self._btn_terminal.setDefault(self._screen.terminal_has_it and not terminal)
        self._update_buttons()

    def _show_headline(self) -> None:
        """The screen's headline while there is one, also over the terminal."""
        plain, plain_below = self._plain_headline
        said = self._screen.headline()
        checking = self._rechecking and self._privileged.check_running
        if said is None and checking and not self._runner.for_the_window:
            # Answered in the terminal, so the plain one still counts the updates
            # from before (_forget_what_is_installed()).
            said = wording.UPDATE_ENDED, wording.CHECKING_WHAT_IS_LEFT
        headline, below = said or (plain, plain_below)
        self._headline.setText(headline)
        self._subline.setText(plain_below if below is None else below)
        self._refresh_marks()

    def _on_run_progress(self, text: str, value: int, maximum: int) -> None:
        self._run_text.setText(text)
        # A maximum of 0 makes Qt draw a moving bar with no percentage. The
        # zypper step never sends one; the Flatpak steps and Cancel do.
        self._run_bar.setRange(0, maximum)
        if maximum:
            self._run_bar.setValue(value)

    def _on_step_started(self, _label: str) -> None:
        # Firmware cannot be stopped part way without risking the device, and
        # Ctrl-C would only stop fwupdmgr while the flashing carried on.
        can_stop = self._runner.can_stop
        self._btn_cancel.setEnabled(can_stop)
        self._btn_cancel.setToolTip(
            ""
            if can_stop
            else "A firmware update cannot be stopped part way through. It "
            "usually takes a minute or two."
        )

    def _runner_cancel(self) -> None:
        # Stop update sends Ctrl-C to the step that is running now and drops the
        # rest (UpdateRunner.cancel). The progress row then says it is stopping,
        # and the button goes grey: a second Ctrl-C would make zypper leave at
        # once, wherever it had got to.
        if self._runner.cancel():
            self._btn_cancel.setEnabled(False)
        else:
            self._statusbar("Nothing to stop.")

    def _on_run_finished(self, ok: bool, message: str) -> None:
        with self._in_one_go():
            wants_restart = self._wind_up(ok, message)
        # Last, because it waits for an answer. Not if the finished screen says
        # it, but that may be gone already, and nobody sees a hidden window's.
        told = self._screen.mode is Mode.FINISHED and self.isVisible()
        if wants_restart and not told:
            self._handle_reboot_needed()

    def _wind_up(self, ok: bool, message: str) -> bool:
        """Show how the update ended and check what is left. True if the
        computer has to restart for what was installed."""
        self._set_running(False)
        self._statusbar(message)
        if self._terminal.log is not None:
            self._terminal.log.close()
            self._terminal.log = None
        # By the steps that finished, not by the run as a whole: firmware runs
        # last and may refuse (on battery), which must not lose the offer a
        # finished system update earned.
        done = self._runner.succeeded
        # fwupdmgr also ends well if the user said no to every device.
        flashed = "firmware" in done and self._runner.replies.get("firmware") != {"n"}
        if flashed and self._run_firmware_reboot:
            # fwupd leaves no mark that lasts until the restart, so the app
            # keeps its own. zypper leaves one (restart.py).
            self._settings.note_restart_needed()
        wants_restart = "zypper" in done and restart.zypper_wants_restart() or (
            flashed and self._run_firmware_reboot
        )
        self._run_firmware_reboot = False
        # Installed, so no longer updates a failed Flatpak check should keep.
        self._status.flatpak = replace(
            self._status.flatpak,
            refs=[
                r
                for r in self._status.flatpak.refs
                if f"flatpak-{r.installation}" not in done
            ],
        )
        # Kept until the next run or until the log is cleared, not merely
        # shown: the re-check below ends in a render, which used to wipe it
        # half a minute later.
        self._run_failure = None if ok else message
        self._run_declined = self._answering and self._runner.nothing_installed
        self._answering = False
        if self._to_keep and "zypper" in done:
            self._keep_what_was_chosen()
        self._to_keep = []
        self._rechecking = True
        if "zypper" in done:
            self._forget_what_is_installed()
        self._end_on_screen(ok, message, wants_restart)
        if not ok:
            self._render_banner(self._deferral())
        # A run that failed keeps its log whatever the preference says: the
        # transcript is the only record of what went wrong.
        if ok and self._settings.load().reset_after_update == "on_finish":
            self._reset_log_view()
        # Re-check so the list and counts reflect reality. This puts its own
        # message in the status bar, so it has to come after the reset.
        self._start_check(clear_deferral=True)
        if ok:
            # Over the check's own note, which its moving bar repeats: this may
            # be the one place that says Stop left updates out.
            self._statusbar(message)
        return wants_restart

    def _forget_what_is_installed(self) -> None:
        """Take what an update has installed off the list, which is on show
        again before the next check is back if the user presses Done."""
        runner, z = self._runner, self._checked
        if not runner.for_the_window:
            return  # it is not certain what was installed
        left = [p for p in self._screen.work.packages if p.name in runner.skipped]
        if self._status.zypper.keeping:
            installed = {p.name for p in z.kept or ()}.difference(runner.skipped)
            settled = [p for p in z.settled if p.name not in installed]
            self._checked = replace(z, settled=settled, kept=left, kept_download=0)
        else:
            self._checked = ZypperResult(packages=left, failed_repos=z.failed_repos)
        self._status.zypper = self._without_what_is_kept()

    def _end_on_screen(self, ok: bool, message: str, wants_restart: bool) -> None:
        """What the update screen shows of an update that has ended."""
        screen, runner = self._screen, self._runner
        if screen.mode is not Mode.RUNNING:
            return
        if not runner.for_the_window:
            # Answered in the terminal, so only the log can tell what came of it.
            # It stays where it is: behind the list, if the terminal is hidden.
            self._log_hidden = not self._terminal_shown
            screen.dismiss()
        elif ok:
            offer = wants_restart and self._settings.load().reboot_action == "offer"
            screen.finish(restart=wants_restart, offer_restart=offer)
            self._attention()
        elif runner.changed or (runner.was_stopped and runner.nothing_installed):
            # Not a failure, so back to the list, and the banner says why.
            self._run_declined = True
            screen.dismiss()
            if not runner.changed:
                self._render()  # nothing has, so the choice is still the one
        else:
            screen.stop(message, offer_terminal=self._terminal_is_another_way())
            self._attention()

    def _terminal_is_another_way(self) -> bool:
        """Whether an update that ended early could be made in the terminal.

        Not when zypper would remove a program there without asking about it, nor
        while something is being kept, which only an update for the window does."""
        runner, there = self._runner, self._system_update_possible()
        if not (runner.installed_nothing or runner.nothing_installed):
            return False
        if not self._screen.work.system:
            return True
        kept = self._checked.unasked or self._status.zypper.keeping
        return there and self._chk_system.isChecked() and not kept

    def _attention(self) -> None:
        """Mark the window in the task manager if the user is elsewhere."""
        if not self.isActiveWindow():
            QApplication.alert(self)

    def _handle_reboot_needed(self) -> None:
        if self._settings.load().reboot_action == "offer":
            self._offer_restart()
        else:
            QMessageBox.information(self, "Restart recommended", wording.RESTART_WHY)

    def _offer_restart(self) -> None:
        if self._runner.is_running:
            return  # never in the middle of an update
        if dialogs.ask(
            self, "Restart now?", wording.RESTART_WHY, "Restart now", "Later"
        ):
            # logind allows an active local session to reboot without pkexec.
            QProcess.startDetached("systemctl", ["reboot"])

    # -- rendering ----------------------------------------------------------- #

    def _include_flatpak(self) -> bool:
        return self._settings.load().include_flatpak

    def _firmware_count(self) -> int:
        """Firmware updates on offer, or 0 while firmware is switched off."""
        if not self._settings.load().include_firmware:
            return 0
        return self._status.firmware.count

    def _render(self) -> None:
        if self._status.zypper.keeping and not self._in_run:
            # The week may have ended since the check.
            self._status.zypper = self._without_what_is_kept()
        z = self._status.zypper
        f = self._status.flatpak
        fp_count = f.count if self._include_flatpak() else 0
        fw_count = self._firmware_count()

        # Rebuilding the rows fires itemChanged for every check state set on
        # the way; none of those is the user ticking anything.
        self._tree.blockSignals(True)
        scrolled_to = self._tree.verticalScrollBar().value()
        self._tree.clear()
        self._chk_system.unbind()
        self._chk_flatpak.unbind()
        self._chk_firmware.unbind()
        if z.count:
            # Counted the same way as the kind headings under it, "To be
            # updated (6)", so the two levels read as one list.
            group = self._add_group(f"System packages ({z.count})", self._chk_system)
            updatelist.add_package_rows(group, z.packages)
        elif z.needs_decision:
            # What would change if the clash were settled, when the check could
            # work that out. Not counted, since it depends on the answer. The
            # group is there either way: an empty list reads as nothing to do.
            group = self._add_group(
                "System packages (waiting for your decision)", self._chk_system
            )
            updatelist.add_package_rows(group, z.settled)
        if fp_count:
            group = self._add_group(f"Flatpak apps ({f.count})", self._chk_flatpak)
            for r in f.refs:
                row = QTreeWidgetItem([r.ref_id, "", r.version or "newer version"])
                # Where it is installed and where it comes from, for anyone
                # who wants to know, without a column of "system · flathub".
                where = "for all users" if r.installation == "system" else "for you"
                row.setToolTip(0, f"Installed {where}, from {r.origin}")
                group.addChild(row)
        if fw_count:
            # The one place the word is explained, as the group's own name.
            group = self._add_group(updatelist.FIRMWARE_GROUP, self._chk_firmware)
            for u in self._status.firmware.updates:
                row = QTreeWidgetItem([u.device, u.installed, u.version])
                row.setToolTip(0, updatelist.firmware_tooltip(u))
                group.addChild(row)
        self._tree.expandAll()
        self._tree.blockSignals(False)
        self._tree.verticalScrollBar().setValue(scrolled_to)
        self._list_stack.setCurrentIndex(0 if self._tree.topLevelItemCount() else 1)

        # A category defaults to "checked" when it first has something to do;
        # an explicit uncheck is kept as long as the category stays available.
        for chk, available in (
            (self._chk_system, self._system_update_possible()),
            (self._chk_flatpak, fp_count > 0),
            (self._chk_firmware, fw_count > 0),
        ):
            if not available:
                chk.setChecked(False)
                chk.setEnabled(False)
            else:
                if not chk.isEnabled():
                    chk.setChecked(True)
                chk.setEnabled(not self._runner.is_running)

        # Read once and passed down, so the headline, the banner and the tray
        # cannot disagree within a single pass.
        deferral = self._deferral()
        state, headline = self._summary(deferral)
        self._offer_the_choice(deferral)
        self._screen.offer_terminal(self._terminal_is_another_way())
        self._render_banner(deferral)
        self._empty_text.setText(self._empty_list_text(z, deferral))

        generated = self._status.generated
        # The list goes when the computer starts, so with none there may still
        # have been checks before that: not "never".
        bits = [
            f"Last checked {wording.relative_time(generated)}"
            if generated
            else "Press Check now to look for updates."
        ]
        if z.count and z.download_size:
            bits.append(f"{human_bytes(z.download_size)} to download")
        if z.count and z.space_diff > 0:
            bits.append(f"uses {human_bytes(z.space_diff)} more disk space")
        elif z.count and z.space_diff < 0:
            bits.append(f"frees {human_bytes(-z.space_diff)} of disk space")
        self._plain_headline = headline, " · ".join(bits)
        self._mark_state = state
        self._show_headline()
        self._arrange()
        self._emit_state(deferral)

    def _empty_list_text(self, z, deferral) -> str:
        """The line shown in place of the list when there is nothing in it."""
        if z.error and not z.count:
            return "No list of updates to show."
        if deferral is not None:
            return "Nothing to show until the next reminder."
        if not self._status.generated:
            return "Not checked yet."
        if self._flatpak_failed():
            return "Nothing to install, apart from any Flatpak updates."
        return "Nothing to install."

    def _refresh_marks(self) -> None:
        """Draw the window's two marks for the current state and theme.

        Beside the headline, the mark the tray is showing: orange when there
        are updates, a red dot when the check failed, the text colour
        otherwise. In the empty list, the same mark in the quiet text colour.
        """
        style = self._settings.load().icon_style
        text = self.palette().color(QPalette.WindowText)
        if self._screen.mode is Mode.FINISHED:
            mark = idle_icon(style, done_colour(self.palette()))
        elif self._mark_state is TrayState.UPDATES:
            mark = updates_icon(style)
        elif self._mark_state is TrayState.ERROR:
            mark = error_icon(style, text)
        else:
            mark = idle_icon(style, text)
        self._state_mark.setPixmap(mark.pixmap(_MARK_SIZE, _MARK_SIZE))
        quiet = self.palette().color(QPalette.PlaceholderText)
        self._empty_mark.setPixmap(idle_icon(style, quiet).pixmap(64, 64))

    def _add_group(self, title: str, toggle: updatelist.GroupToggle) -> QTreeWidgetItem:
        parent = QTreeWidgetItem([title])
        font = parent.font(0)
        font.setBold(True)
        parent.setFont(0, font)
        self._tree.addTopLevelItem(parent)
        parent.setFirstColumnSpanned(True)
        toggle.bind(parent)
        return parent

    def _on_tree_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        # Only a group row's tickbox means anything; package rows have none.
        for toggle in (self._chk_system, self._chk_flatpak, self._chk_firmware):
            if toggle.item is item and column == 0:
                toggle.setChecked(item.checkState(0) == Qt.Checked)

    def _deferral(self) -> tuple[date, str] | None:
        """The day the check is put off until and why, or None.

        Both are read here and passed down together, so a deferral that ends at
        midnight between two reads cannot leave a date with no reason.
        """
        day = self._settings.deferred_until()
        reason = self._settings.deferred_for()
        if day is None or reason is None:
            return None
        return day, reason

    def _emit_state(self, deferral=None) -> None:
        if self._runner.is_running or self._privileged.check_running:
            return
        self.stateChanged.emit(*self._tray_state(deferral))

    def _tray_state(self, deferral=None) -> tuple[TrayState, str]:
        """The tray's state and its tooltip.

        The tooltip's first line is the window's headline (tray.py also uses it
        as the menu's heading), and a restart that is waiting goes on a second.
        """
        state, headline = self._summary(deferral)
        if self._restart_needed() and headline != wording.RESTART_TO_FINISH:
            headline += f"\n{wording.RESTART_NEEDED}"
        return state, headline

    def _summary(self, deferral) -> tuple[TrayState, str]:
        """What the status comes to: a state and a headline.

        The headline, the mark beside it and the tray all come from this one
        answer, so the window and the panel cannot disagree.
        """
        z = self._status.zypper
        total = self._visible_total()
        if z.error and not z.count:
            # Only when the check left the window with nothing. One that lost
            # the lock over a list we already had keeps that list and its
            # count, and the banner says so. Not hidden by a deferral: a check
            # that failed is not what the user put off.
            return TrayState.ERROR, wording.COULD_NOT_CHECK
        if z.needs_decision and not z.count and not question_put_off(z, deferral):
            # UPDATES, not ERROR: there are updates, and this is also the state
            # that lets the tray menu's "Update now…" start the run that asks.
            return TrayState.UPDATES, wording.WAITING_FOR_A_CHOICE
        if deferral is not None:
            # The point of putting it off: the icon stops looking like there
            # is something to attend to.
            return TrayState.IDLE, wording.next_reminder(deferral[0])
        if total > 0:
            return TrayState.UPDATES, wording.updates_available(total)
        if not self._status.generated:
            return TrayState.IDLE, wording.NOT_CHECKED_YET
        if self._flatpak_failed():
            return TrayState.IDLE, wording.PARTLY_CHECKED
        if self._restart_needed():
            return TrayState.IDLE, wording.RESTART_TO_FINISH
        if z.keeping:
            return TrayState.IDLE, wording.REST_UP_TO_DATE
        return TrayState.IDLE, wording.UP_TO_DATE

    # -- ui state helpers ------------------------------------------------- #

    def _system_update_possible(self) -> bool:
        """Whether there is a system upgrade to start.

        Not only when the check listed packages. When it stopped at a question
        from the solver it listed none, and the upgrade is the only place the
        user can answer that question - so it has to stay startable, as
        `sudo zypper dup` would be.
        """
        z = self._status.zypper
        return z.count > 0 or z.needs_decision

    def _update_buttons(self) -> None:
        fp = self._status.flatpak.count if self._include_flatpak() else 0
        has = (
            (self._chk_system.isChecked() and self._system_update_possible())
            or (self._chk_flatpak.isChecked() and fp > 0)
            or (self._chk_firmware.isChecked() and self._firmware_count() > 0)
        )
        # Not just the runner: a check holds zypper's lock for half a minute
        # at a time, and an update started inside that window is two of our own
        # jobs fighting over it.
        # Where nothing is recommended, the user has to select an answer first.
        option = self._screen.option
        undecided = self._screen.mode is Mode.CHOICE and option is None
        self._btn_update.setEnabled(
            has and not undecided and not self._busy_with_the_package_system()
        )
        # One button, one label. It used to change to "Update with X anyway"
        # while the banner offered the other half of a choice; there is no
        # choice to offer any more, because the update gets past an unreachable
        # source by itself.
        waits = self._keep_and_wait(option)
        alone = waits and not (self._screen.work.flatpaks or self._screen.work.firmware)
        self._btn_update.setText("Hold" if alone else wording.UPDATE_BUTTON)

    def _set_busy(self, busy: bool, text: str) -> None:
        self._btn_check.setEnabled(not busy)
        self._check_act.setEnabled(not busy)
        self._progress.setVisible(busy)
        self._show_headline()
        self._update_banner_button()
        # The update button reads check_running through
        # _busy_with_the_package_system(), so it has to be re-evaluated here as
        # well as in _render(): a check starting is the moment it has to go
        # grey, and _render() does not run until the check comes back.
        self._arrange()
        if text:
            self._statusbar(text)

    def _set_running(self, running: bool) -> None:
        self._in_run = running
        # Each run starts stoppable; _on_step_started() greys it for firmware.
        self._btn_cancel.setEnabled(True)
        self._btn_cancel.setToolTip("")
        self._btn_check.setEnabled(not running)
        self._chk_system.setEnabled(not running and self._system_update_possible())
        self._chk_flatpak.setEnabled(
            not running and self._status.flatpak.count > 0
        )
        self._chk_firmware.setEnabled(not running and self._firmware_count() > 0)
        if not running:
            # Ready for the next run: no count left over from this one.
            self._run_text.clear()
            self._run_bar.setRange(0, 0)
        self._update_banner_button()
        self._arrange()

    def _reset_log_view(self) -> None:
        """Put the window back into its just-launched state.

        The app hides to the tray rather than quitting, so without this the last
        update's transcript - and the terminal's 20,000-line scrollback - stay
        around for the life of the process. A run still in flight keeps its log
        whichever path got here: it is the only view onto what is happening.
        """
        if self._runner.is_running:
            return
        # The failure pointed at the transcript being thrown away here.
        if self._run_failure is not None:
            self._run_failure = None
            self._render_banner(self._deferral())
        self._terminal.reset()
        ended = self._screen.mode in (Mode.FINISHED, Mode.STOPPED)
        # A choice may have waited for the log to go, but not one from before
        # the update: the check that follows knows better.
        log = self._terminal_shown or self._log_hidden
        waited = log and not self._rechecking
        self._log_hidden = False
        self._terminal_box.hide()
        self._note.say("")
        if ended:
            self._screen.dismiss()
        if ended or waited:
            self._render()
        self._arrange()

    def _statusbar(self, text: str) -> None:
        """Show a short-lived message beside the buttons for eight seconds."""
        self._note.say(text)
        self._note_timer.start()

    def _update_banner_button(self) -> None:
        """Grey the banner's button out while the package system is ours.

        Every action it offers ends in a helper that needs zypper's lock, and
        this window is the thing most likely to be holding it: a check starts
        by itself as soon as an update run finishes, and takes half a minute.
        Clicking through that window used to reach zypper and come back with
        its refusal, which the user reads as the app breaking rather than as
        two of its own jobs colliding.
        """
        busy = self._busy_with_the_package_system()
        self._banner.button.setEnabled(not busy)
        self._screen.view.stopped.button.setEnabled(not busy)
        # Not the "Remind me" pair: the only thing they do is put the check off,
        # which writes a date into this user's preferences and touches nothing
        # zypper owns.

    def _on_banner_button(self, banner: Banner) -> None:
        if banner.action is Do.UPDATE:
            self._on_update_clicked()
        elif banner.action is Do.WAIT_FOR_LOCK:
            self._on_wait_for_lock_clicked()
        elif banner.action is Do.SWITCH_SOURCE_ON:
            self._on_switch_source_back_on(*banner.source)
        elif banner.action is Do.RESTART:
            self._offer_restart()
        elif banner.action is Do.CHOOSE:
            self._choose_again()

    # -- banner ------------------------------------------------------------ #

    def _render_banner(self, deferral) -> None:
        """Show what banner.decide() makes of the current state.

        The banner is rebuilt from scratch on every render, so nothing may be
        shown in it directly: a message that must last is kept on the window
        (_run_failure, _check_failure) and passed in here.
        """
        z = self._status.zypper
        prefs = self._settings.load()
        # What the update screen says itself is not said twice.
        mode = self._screen.mode
        kept = self._settings.keeping()
        choice = self._question() if mode is None else None
        self._banner.show_banner(
            decide(
                Facts(
                    zypper=z,
                    total=self._visible_total(),
                    checked=wording.relative_time(self._status.generated),
                    deferral=deferral,
                    unreachable_since=self._oldest_unreachable(z.failed_repos),
                    snapshots_ok=self._status.snapshots_ok,
                    run_failure=None if mode is Mode.STOPPED else self._run_failure,
                    run_declined=self._run_declined,
                    answering=self._answering,
                    choosing=mode is not None and not self._answering,
                    why_choose=choice.why if choice else "",
                    keeping_until=kept[1] if kept and mode is None else None,
                    check_failure=self._check_failure,
                    check_failure_detail=self._check_failure_detail,
                    switched_off=tuple(self._sources_we_switched_off()),
                    flatpak_failed=self._flatpak_failed(),
                    flatpak_error=self._status.flatpak.error or "",
                    restart_needed=self._restart_needed() and mode is not Mode.FINISHED,
                    offer_restart=prefs.reboot_action == "offer",
                )
            )
        )
        self._update_banner_button()

    def _flatpak_failed(self) -> bool:
        """Whether some Flatpak updates are unknown, and the user wants them."""
        return self._include_flatpak() and bool(self._status.flatpak.failed)

    def _restart_needed(self) -> bool:
        """Whether an update already installed is waiting for a restart.

        Not during a run, when the answer is about to change and a restart is
        the last thing to suggest.
        """
        return not self._runner.is_running and (
            restart.zypper_wants_restart() or self._settings.restart_needed()
        )

    def _oldest_unreachable(self, failed) -> date | None:
        """When the longest-missing of *failed* was first found unreachable.

        None when nothing is on record, which is the case for the first check
        after the app is installed and for anyone upgrading from a version that
        did not keep the dates. The wording then stays at "try again tomorrow",
        which is the right thing to say when you do not know.
        """
        days = [
            day
            for day in (
                self._settings.unreachable_since(alias) for alias, _name in failed
            )
            if day is not None
        ]
        return min(days) if days else None

    def _sources_we_switched_off(self) -> list[tuple[str, str]]:
        """Sources this app disabled that are still disabled, as (alias, name).

        Only ones this app switched off: most systems have sources disabled on
        purpose (the debug and source repositories, the installation medium),
        and offering to turn those back on would be noise. Aliases that have
        since vanished from zypper's configuration are forgotten, so a deleted
        source cannot leave a permanent note behind.

        Listing costs a `zypper repos` (about 15ms, no network, no root) and
        only happens when the list is non-empty, which for almost everyone
        means never.
        """
        remembered = self._settings.disabled_sources()
        if not remembered:
            return []
        listing = list_repos()
        if listing.error:
            return []
        known = {r.alias for r in listing.repos}
        still_there = [a for a in remembered if a in known]
        if len(still_there) != len(remembered):
            self._settings.set_disabled_sources(still_there)
        out = []
        for alias in still_there:
            repo = listing.by_alias(alias)
            if repo is not None and not repo.enabled:
                out.append((repo.alias, repo.label))
        return out

    # There is deliberately no "switch this source off for good" here any
    # more. It was the banner's button until a real machine showed what it
    # costs: switch off a source that installed packages came from, and every
    # one of them is orphaned, so the next check gets a solver question per
    # orphan, answers none of them, and computes nothing at all. The window
    # then said "Could not check for system updates" with no way back except
    # this method's opposite. The banner now offers nothing for an unreachable
    # source beyond putting the check off: helper/run-update gets past it by
    # itself. _on_switch_source_back_on() stays, for anything an older version
    # of this app switched off.

    def _on_switch_source_back_on(self, alias: str, name: str) -> None:
        if self._busy_with_the_package_system():
            return
        self._change_source(alias, name, enabled=True)

    def _busy_reason(self) -> str:
        """What to tell someone whose update request arrived while we are busy."""
        if self._runner.is_running:
            return "An update is already running."
        if self._privileged.repos_running:
            return "Still changing a software source\u2026"
        if self._privileged.removal_running:
            return "Still removing packages\u2026"
        return "Still checking for updates\u2026"

    def _visible_total(self) -> int:
        fp = self._status.flatpak.count if self._include_flatpak() else 0
        return self._status.zypper.count + fp + self._firmware_count()

    def _busy_with_the_package_system(self) -> bool:
        """Is one of our own jobs holding zypper's lock?

        What _update_banner_button() greys the button on, and checked again on
        the way in because the button is not the only route here: a click
        already in flight when a check starts would otherwise get through.
        """
        return (
            self._privileged.check_running
            or self._privileged.repos_running
            or self._privileged.removal_running
            or self._runner.is_running
        )

    def _change_source(self, alias: str, name: str, enabled: bool) -> None:
        self._banner.button.setEnabled(False)
        self._statusbar(f"Switching {name} {'back on' if enabled else 'off'}…")

        def done(ok: bool, message: str) -> None:
            self._privileged.reposFinished.disconnect(done)
            if not ok:
                self._update_banner_button()
                self._statusbar(f"Could not change {name}.")
                dialogs.show_failure(
                    self,
                    f"Could not change {name}",
                    f"{name} was left as it was.",
                    message,
                )
                return
            remembered = set(self._settings.disabled_sources())
            if enabled:
                remembered.discard(alias)
            else:
                remembered.add(alias)
            self._settings.set_disabled_sources(sorted(remembered))
            self._statusbar(
                f"{name} is now {'switched on' if enabled else 'switched off'}."
            )
            # Check again: the package list and the banner both depend on which
            # sources are in use.
            self._on_check_clicked()

        self._privileged.reposFinished.connect(done)
        if not self._privileged.set_repo_enabled(alias, enabled):
            self._privileged.reposFinished.disconnect(done)
            self._update_banner_button()

    # -- settings -------------------------------------------------------- #

    def open_settings(self) -> None:
        before = self._settings.load()
        dlg = SettingsDialog(self._settings, self._privileged, self)
        dlg.exec()
        p = self._settings.load()
        self._apply_appearance(appearance_from_prefs(p))
        self._watch_konsole(p)
        # Switched on just now: look for firmware at once rather than at the
        # next check, which can be hours away.
        if (
            p.include_firmware
            and not before.include_firmware
            and not self._runner.is_running
        ):
            self._firmware.start()
        self.setWindowIcon(window_icon(p.icon_style))
        self._render()
        self.settingsApplied.emit()
        # These options change what an update would install, so the list no
        # longer answers for it.
        if solver_args_from_prefs(p) != solver_args_from_prefs(before):
            self._start_check(clear_deferral=False)

    # -- clean up ---------------------------------------------------------- #

    def _open_cleanup(self) -> None:
        dlg = CleanUpDialog(
            self._privileged,
            self._unneeded,
            self._busy_with_the_package_system,
            self._status.snapshots_ok,
            self,
        )
        dlg.exec()
        # A removal can settle or change what an update would do.
        if dlg.changed:
            self._start_check(clear_deferral=False)

    # -- snapshots --------------------------------------------------------- #

    def _open_snapshots(self) -> None:
        dlg = SnapshotsDialog(self._privileged, self)
        dlg.exec()

    # -- saved logs -------------------------------------------------------- #

    def _open_logs(self) -> None:
        folder = log_dir()
        if not os.path.isdir(folder):
            self._statusbar("There are no saved logs yet.")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    # -- about ------------------------------------------------------------ #

    def _open_about(self) -> None:
        QMessageBox.about(
            self,
            f"About {APP_NAME}",
            f"<b>{APP_NAME}</b><br>Version {__version__}"
            "<br><br>Checks for and installs openSUSE Tumbleweed, Flatpak "
            "and firmware updates from the system tray."
            '<br><br><a href="https://github.com/Barniclebazil/tumbleweed-updater">'
            "github.com/Barniclebazil/tumbleweed-updater</a>",
        )

    # -- window lifecycle ----------------------------------------------- #

    @property
    def _failure_on_show(self) -> bool:
        """Whether the record of a failed update can be read in the window."""
        log = self._terminal_shown or self._log_hidden
        return log or self._screen.mode is Mode.STOPPED

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._runner.is_running:
            if not dialogs.ask(
                self,
                "Update in progress",
                "An update is still running. Hide the window and keep it "
                "running in the background?",
                "Hide window",
                "Keep window open",
                default_yes=True,
            ):
                event.ignore()
                return
        elif (
            self._settings.load().reset_after_update == "on_close"
            and not (self._run_failure is not None and self._failure_on_show)
        ):
            # A failed run keeps its log, as the setting promises: the
            # transcript is the only record of what went wrong.
            self._reset_log_view()
        # Hide to tray instead of quitting.
        event.ignore()
        self.hide()
