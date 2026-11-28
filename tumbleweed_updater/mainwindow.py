"""The update window: a summary, the package list, and the embedded terminal."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from functools import partial

from PySide6.QtCore import QFileSystemWatcher, QObject, QProcess, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QIcon, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import APP_NAME, __version__, dialogs
from .icons import error_icon, idle_icon, updates_icon, window_icon
from .konsole import watched_paths as konsole_paths
from .privileged import is_plain
from .repos import list_repos
from .runner import UpdateRunner
from .settings import (
    DEFER_QUESTION,
    DEFER_SOURCES,
    SettingsStore,
    appearance_from_prefs,
    dup_args_from_prefs,
    interactive_dup_args,
)
from .settingsdialog import SettingsDialog
from .snapshotsdialog import SnapshotsDialog
from .sources import NEEDS_A_DECISION, Action, UpdateStatus, human_bytes
from .statusfile import read as read_status
from .termthemes import KONSOLE, Appearance
from .terminal import TerminalWidget
from .tray import TrayState
from .workers import FirmwareChecker, FlatpakChecker, LockWaiter

# Two looks for the one banner, and the rule for choosing is whether something
# is wrong with this computer. Orange says so. Everything else - a statement of
# fact like "VLC is switched off", and a source that cannot be reached at the
# moment - is written in the window's own text, because an orange bar tells a
# user their machine is in trouble when it is not.
#
# The warning rules are scoped by object name because a plain "background: ..."
# on the banner cascades into the button inside it, which then loses every
# trace of being a button and reads as a line of text. The plain variant wants
# exactly that cascade to stay out of the way, so it sets nothing but the
# background and lets the button keep the theme's own look.
_BANNER_STYLES = {
    # Dark text, not white: white on this orange measures 2.8:1, under the
    # 4.5:1 that normal-sized text needs to be read comfortably, and #232629
    # (Breeze's own dark grey) measures 5.4:1. The orange stays, because the
    # orange is what says something is wrong.
    "warning": """
        #banner { background: #f67400; color: #232629; border-radius: 4px; }
        #banner QLabel { color: #232629; }
        #banner QPushButton {
            background: rgba(255, 255, 255, 0.28);
            color: #232629;
            border: 1px solid rgba(35, 38, 41, 0.6);
            border-radius: 3px;
            padding: 4px 12px;
        }
        #banner QPushButton:hover { background: rgba(255, 255, 255, 0.45); }
        #banner QPushButton:disabled {
            color: rgba(35, 38, 41, 0.5);
            border-color: rgba(35, 38, 41, 0.3);
        }
    """,
    # No box, no colour, nothing overridden: the text sits in the window like
    # any other sentence and the button keeps the theme's own look. This is
    # what a software source being briefly unreachable gets. It is somebody
    # else's server having a bad day, the update has a way round it, and
    # dressing that up as an alert is what made a routine problem look like a
    # broken computer.
    "plain": """
        #banner { background: transparent; color: palette(text); }
    """,
}

# Room around the orange box; the plain text lines up with the headline above
# it instead.
_BANNER_MARGINS = {"warning": (8, 6, 8, 6), "plain": (0, 2, 0, 2)}

# The mark beside the headline, in pixels: about the height of the headline and
# the line under it together.
_MARK_SIZE = 36

# The window's own update button. It always carries this label; see
# _update_buttons() for why it no longer changes.
_UPDATE_BUTTON_TEXT = "Update now…"

# Headline and tray tooltip when the check stopped at a question from the
# solver (ZypperResult.needs_decision). The same words in both places so the
# panel and the window cannot disagree.
_WAITING_FOR_A_CHOICE = "Updates are waiting for a choice from you"

# Follows sources.NEEDS_A_DECISION in the banner. That text is shared with
# sources.py and says nothing about putting the question off, which only the
# window can do.
_PUT_OFF_A_QUESTION = "To decide later, choose when to be reminded."
# The banner once the question has been put off: one line, no buttons, and the
# way back to it is the update button, which stays live.
_DEFERRED_QUESTION = (
    "Some updates are waiting for a decision from you. Press Update now when "
    "you are ready to make it."
)

# What the window says when a check failed and nothing more specific is known.
# The reason, in zypper's or a helper's own words, goes in the banner's tooltip
# rather than its text.
_CHECK_FAILED = (
    "The update check could not finish. Nothing on this computer has changed. "
    "Try Check now again later."
)
# The tray tooltip and the headline for the same thing.
_COULD_NOT_CHECK = "Could not check for updates"
# Likewise for nothing to do: the tray once said "Up to date" here.
_UP_TO_DATE = "Your system is up to date"


def _count(n: int, singular: str, plural: str | None = None) -> str:
    """A number with the word that goes with it: "1 update", "12 updates"."""
    return f"{n} {singular if n == 1 else (plural or singular + 's')}"


# How long a source has to have been unreachable before the window stops
# calling it a passing problem. Three days: long enough that "try again
# tomorrow" has been tried and did not work, short enough to be useful.
_STALE_SOURCE_DAYS = 3


def _missing_sources_text(failed, total: int, since=None) -> str:
    """The notice for software sources that could not be reached.

    Written for someone who has never heard of a repository: what happened,
    what it means for the programs that came from the source, and whether it is
    their problem to fix. The user sees the source's display name; the alias
    stays internal.

    It says the source was left out "when checking for updates", which is the
    literal truth. Nothing has been left out of an *update* at this point: no
    update has run. The check refreshed every source, this one failed, zypper
    skipped it, and the dry run then counted what the rest had to offer.

    Nor is there anything to press. The update itself needs no help getting
    past this: helper/run-update refreshes first and then runs the dup with
    --no-refresh, so the details already on this computer stand in for the
    source that is missing and the upgrade goes ahead.

    *since* is the day the oldest of these sources was first found unreachable,
    or None if that is not known. Past _STALE_SOURCE_DAYS it stops being
    somebody else's bad afternoon and the closing sentence says so, because by
    then the only thing that will help is changing the source.
    """
    names = [name for _alias, name in failed]
    if len(names) == 1:
        opening = (
            "This application could not reach the software source "
            f'"{names[0]}", so its updates were not included in this check.'
        )
        theirs = f'"{names[0]}"'
        again = "it can be reached again"
    else:
        opening = (
            f"This application could not reach {len(names)} of your software "
            f"sources ({', '.join(names)}), so their updates were not included "
            "in this check."
        )
        theirs = "those software sources"
        again = "they can be reached again"
    # *total* counts the Flatpak updates too, so this says where the list came
    # from without claiming it all came from the other software sources.
    if total == 1:
        rest = "Everything else was checked as usual and found the update below."
    elif total:
        rest = (
            f"Everything else was checked as usual and found the {total} "
            "updates below."
        )
    else:
        rest = "Everything else was checked as usual."
    return (
        f"{opening} {rest} Programs installed from {theirs} keep working, but "
        f"will not get updates until {again}. " + _closing(names, since)
    )


def _closing(names: list[str], since) -> str:
    """The last sentence of the notice: wait, or do something about it."""
    if since is None or (date.today() - since).days < _STALE_SOURCE_DAYS:
        return "This is usually temporary, so try again tomorrow."
    one = len(names) == 1
    subject = "It" if one else "They"
    verb = "has" if one else "have"
    pronoun = "it" if one else "them"
    working = "a working address for it" if one else "working addresses for them"
    return (
        f"{subject} {verb} not been reachable since {_day(since)}, so the "
        f"problem is unlikely to fix itself. Find {working}, or remove "
        f"{pronoun}, in YaST → Software Repositories."
    )


def _stuck_sources_text(failed, since, *, can_choose: bool = False) -> str:
    """The notice when the check could not work anything out at all.

    NEEDS_A_DECISION on its own names no cause, because sources.py has only the
    solver's behaviour to go on. Here the window also knows which source went
    missing and when, so it can say the thing that is actually true and name
    the way out.

    *can_choose* is set when the solver stopped at a question rather than
    failing outright. The update button is live then, and answering in the
    terminal - keeping what is installed, say - is what someone at a terminal
    running `sudo zypper dup` would do, so the notice says it can be done here.
    """
    names = [name for _alias, name in failed]
    one = len(names) == 1
    if one:
        subject = f'The software source "{names[0]}" cannot be reached'
        them, they = "it", "it"
        been = "It has"
        working = "a working address for it"
    else:
        subject = (
            f"{len(names)} of your software sources ({', '.join(names)}) "
            "cannot be reached"
        )
        them, they = "them", "they"
        been = "They have"
        working = "working addresses for them"
    aged = f" {been} not been reachable since {_day(since)}." if since else ""
    choose = (
        " You can also press Update now and choose in the terminal what "
        f"happens to the programs that came from {them}."
        if can_choose
        else ""
    )
    return (
        "The list of updates could not be worked out, so nothing has been "
        f"installed. {subject}, and the details about {them} saved on this "
        "computer are no longer enough to work out the updates without "
        f"{them}.{aged} Find {working}, or remove {them}, in YaST → Software "
        f"Repositories, or wait until {they} can be reached again.{choose}"
    )


def _locked_text(count: int, checked: str) -> str:
    """What to say when the check could not get at the package system.

    zypper's own words for this are "System management is locked by the
    application with pid 38917 (zypper). Close this application before trying
    again", and helper/check wraps them in a count of its automatic attempts.
    Every part of that breaks the house rule, and the pid it names is usually
    one of ours - this application's own upgrade, or its own check. The
    terminal still has the real thing when an upgrade is running.
    """
    opening = (
        "The update check could not run because another program was using the "
        "package system."
    )
    if count:
        # Not "and nothing has changed since": the other program may have been
        # installing something, so the window cannot know that.
        which = (
            "The update below was"
            if count == 1
            else f"The {count} updates below were"
        )
        return f"{opening} {which} found by the last check, {checked}."
    return (
        f"{opening} Press Wait for it and retry to check again when it has "
        "finished."
    )


def _day(day) -> str:
    """A date the way the user writes one."""
    return day.strftime("%d/%m/%Y")


def _next_reminder(day) -> str:
    """Headline and tray tooltip while the check is put off.

    In the words of the buttons that put it off ("Remind me tomorrow"), and
    true: the scheduled checks still run, and only the reminding waits.
    """
    return f"Next reminder on {_day(day)}"


def _deferred_sources_text(failed: list[tuple[str, str]]) -> str:
    """The banner while the check is put off: one line, no buttons.

    The full explanation is the right thing to read once and the wrong thing to
    keep reading after deciding to ignore it. The headline carries the date;
    this says which source it was about.
    """
    names = [name for _alias, name in failed]
    subject = (
        f'The software source "{names[0]}"'
        if len(names) == 1
        else f"{len(names)} of your software sources ({', '.join(names)})"
    )
    return f"{subject} could not be reached."


def _is_stuck(z) -> bool:
    """Did the check work nothing out because a source is unreachable?

    A check that failed, or stopped at a question, while a source was
    unreachable and with no list and no held lock. It is the one situation the
    update cannot get itself past, so nothing in the window may hide it.
    """
    return (bool(z.error) or z.needs_decision) and bool(
        z.failed_repos
    ) and not (z.count or z.locked)


def _relative_time(iso: str) -> str:
    if not iso:
        return "never"
    try:
        when = datetime.fromisoformat(iso)
    except ValueError:
        return "unknown"
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    delta = datetime.now(timezone.utc) - when
    secs = int(delta.total_seconds())
    if secs < 90:
        return "just now"
    if secs < 3600:
        return f"{_count(secs // 60, 'minute')} ago"
    if secs < 86400:
        return f"{_count(secs // 3600, 'hour')} ago"
    return f"{_count(secs // 86400, 'day')} ago"


# The kinds of change, in the order their groups are listed. Removals come
# first: a package going away is the one thing in the list worth stopping for.
_KIND_TITLES = (
    (Action.REMOVE, "To be removed"),
    (Action.DOWNGRADE, "To be downgraded"),
    (Action.CHANGE_ARCH, "Changing architecture"),
    (Action.INSTALL, "To be installed"),  # not "New", which is a column
    (Action.REINSTALL, "To be reinstalled"),
    (Action.UPGRADE, "To be updated"),
)
# Architectures that go without saying, on top of whichever one most of the
# list is for (x86_64 here).
_USUAL_ARCHES = {"noarch", ""}


def _package_label(p, usual_arch: str) -> str:
    if p.arch in _USUAL_ARCHES or p.arch == usual_arch:
        return p.name
    return f"{p.name} ({p.arch})"


def _versions(p) -> tuple[str, str]:
    """The Installed and New columns for one package."""
    if p.action is Action.INSTALL:
        return "", p.new_version
    if p.action is Action.REMOVE:
        return p.old_version, ""
    return p.old_version, p.new_version


def _add_package_rows(group: QTreeWidgetItem, packages) -> None:
    """Add *packages* under *group*, split by kind when there is more than one.

    A list that is all updates stays flat. A mixed one gets a heading per kind,
    so a removal is not one line among hundreds of updates.
    """
    arches = [p.arch for p in packages if p.arch not in _USUAL_ARCHES]
    usual_arch = max(set(arches), key=arches.count) if arches else ""
    kinds = {p.action for p in packages}
    for action, title in _KIND_TITLES:
        rows = [p for p in packages if p.action is action]
        if not rows:
            continue
        parent = group
        if len(kinds) > 1:
            parent = QTreeWidgetItem([f"{title} ({len(rows)})"])
            group.addChild(parent)
            parent.setFirstColumnSpanned(True)
        for p in rows:
            parent.addChild(QTreeWidgetItem([_package_label(p, usual_arch), *_versions(p)]))


# How long a Flatpak and firmware check counts as fresh for refresh_extras():
# long enough to cover the check this window started itself, whose status file
# arrives a minute or so later, and far shorter than any check interval.
_EXTRAS_FRESH_FOR = 300  # seconds

# The firmware group's name in the list. The one place the word is explained,
# in the user's own wording.
_FIRMWARE_GROUP = "Firmware (the built-in software for your computer's hardware)"


def _firmware_tooltip(u) -> str:
    """A firmware row's tooltip: whose it is and what installing it involves."""
    lines = [", ".join(x for x in (u.vendor, u.summary) if x)]
    if u.needs_power:
        lines.append("Installs only while the computer is plugged in.")
    if u.needs_reboot:
        lines.append("Takes effect after the computer restarts.")
    return "\n".join(line for line in lines if line)


class _GroupToggle(QObject):
    """The tickbox on a group row, with the part of QCheckBox the window uses.

    The rows are rebuilt on every render, so the choice lives here and is put
    back on each new row by bind(). An explicit untick is kept for as long as
    the group stays in the list (see _render()).
    """

    toggled = Signal(bool)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._checked = True
        self._enabled = False
        self.item: QTreeWidgetItem | None = None

    def isChecked(self) -> bool:  # noqa: N802 (QCheckBox's name)
        return self._checked

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        checked = bool(checked)
        changed = checked != self._checked
        self._checked = checked
        self._sync()
        if changed:
            self.toggled.emit(checked)

    def isEnabled(self) -> bool:  # noqa: N802
        return self._enabled

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        self._enabled = bool(enabled)
        self._sync()

    def bind(self, item: QTreeWidgetItem) -> None:
        self.item = item
        self._sync()

    def unbind(self) -> None:
        self.item = None

    def _sync(self) -> None:
        if self.item is None:
            return
        tree = self.item.treeWidget()
        blocked = tree.blockSignals(True) if tree else False
        flags = self.item.flags() | Qt.ItemIsUserCheckable
        if self._enabled:
            flags |= Qt.ItemIsEnabled
        else:
            flags &= ~Qt.ItemIsEnabled
        self.item.setFlags(flags)
        self.item.setCheckState(0, Qt.Checked if self._checked else Qt.Unchecked)
        if tree:
            tree.blockSignals(blocked)


class MainWindow(QMainWindow):
    stateChanged = Signal(object, str)  # TrayState, tooltip
    # The number of updates in the list, once every part of a check is back:
    # the package check, Flatpak and (unless switched off) firmware. What the
    # desktop notification is decided from (app._on_updates_counted), so one
    # check gives one notification with the whole count, never "3" and then
    # "5" as the parts arrive.
    updatesCounted = Signal(int)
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

        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(window_icon(self._settings.load().icon_style))
        self.resize(760, 620)

        self._mark_state = TrayState.IDLE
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

        self._has_been_shown = False
        self._flatpak = FlatpakChecker(self)
        self._flatpak.finished.connect(self._on_flatpak_result)
        self._firmware = FirmwareChecker(self)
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

        self._runner = UpdateRunner(self._terminal, self)
        # The row under the buttons names each step and how far it has got,
        # so the step names no longer go to the status bar as well.
        self._runner.progressChanged.connect(self._on_run_progress)
        self._runner.finished.connect(self._on_run_finished)
        self._runner.stepStarted.connect(self._on_step_started)
        self._terminal.clearRequested.connect(self._reset_log_view)

        self._privileged.checkFinished.connect(self._on_check_finished)

        self._render()

    # -- construction ---------------------------------------------------- #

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

        self._banner = QWidget()
        self._banner.setObjectName("banner")  # the style rules select on this
        self._banner.setAttribute(Qt.WA_StyledBackground, True)
        self._banner.setStyleSheet(_BANNER_STYLES["warning"])
        # Stacked, not side by side: these messages are a few sentences long
        # now, and a button sitting at the end of a wrapped paragraph reads as
        # part of the sentence rather than as something to press.
        banner_l = QVBoxLayout(self._banner)
        self._banner_layout = banner_l
        banner_l.setContentsMargins(*_BANNER_MARGINS["warning"])
        banner_l.setSpacing(6)
        self._banner_label = QLabel()
        self._banner_label.setWordWrap(True)
        # These three carry zypper's and the helpers' own words. QLabel would
        # otherwise sniff them for markup and render it.
        for label in (self._headline, self._subline, self._banner_label):
            label.setTextFormat(Qt.PlainText)
        banner_l.addWidget(self._banner_label)
        # The buttons' jobs depend on what the banner is saying, so each is
        # wired once to a dispatcher and _show_banner() sets the rest. The two
        # that put the check off sit to the *left* of the primary one, the way
        # a dialog puts its lesser choices there. They only ever offer the
        # deferral, so _show_banner() gives them the reason, not an action.
        self._banner_btn = QPushButton()
        self._banner_action = None
        self._banner_btn.clicked.connect(self._on_banner_button)
        self._banner_btn.hide()
        self._banner_put_off = None
        self._banner_btn_alt = QPushButton("Remind me tomorrow")
        self._banner_btn_alt.clicked.connect(self._on_remind_tomorrow)
        self._banner_btn_alt.hide()
        self._banner_btn_week = QPushButton("Remind me in a week")
        self._banner_btn_week.clicked.connect(self._on_remind_in_a_week)
        self._banner_btn_week.hide()
        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.addStretch(1)
        btn_row.addWidget(self._banner_btn_alt)
        btn_row.addWidget(self._banner_btn_week)
        btn_row.addWidget(self._banner_btn)
        banner_l.addLayout(btn_row)
        self._banner.hide()
        outer.addWidget(self._banner)

        self._splitter = QSplitter(Qt.Vertical)
        outer.addWidget(self._splitter, 1)

        top = QWidget()
        top_l = QVBoxLayout(top)
        top_l.setContentsMargins(0, 0, 0, 0)

        self._tree = QTreeWidget()
        # The version columns are what a reader compares, so they are sized to
        # their contents and never cut off; the name column takes what is left.
        # Architecture is not a column: it is almost always the same for every
        # row, so _package_label() adds it to the name only when it is not.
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
        self._chk_system = _GroupToggle(self)
        self._chk_flatpak = _GroupToggle(self)
        self._chk_firmware = _GroupToggle(self)
        for chk in (self._chk_system, self._chk_flatpak, self._chk_firmware):
            chk.toggled.connect(self._update_buttons)
        self._tree.itemChanged.connect(self._on_tree_item_changed)
        self._splitter.addWidget(top)

        self._appearance = appearance_from_prefs(self._settings.load())
        a = self._appearance

        self._terminal_box = QWidget()
        tb_l = QVBoxLayout(self._terminal_box)
        tb_l.setContentsMargins(0, 0, 0, 0)
        tb_l.addWidget(
            QLabel(
                "If the update asks a question, type your answer in the "
                "terminal below."
            )
        )
        self._terminal = TerminalWidget(
            font_family=a.font_family,
            font_size=a.font_size,
            bg=a.bg,
            fg=a.fg,
            colours=a.colours,
        )
        tb_l.addWidget(self._terminal, 1)
        self._splitter.addWidget(self._terminal_box)
        self._terminal_box.hide()
        self._splitter.setStretchFactor(0, 3)
        self._splitter.setStretchFactor(1, 4)

        buttons = QHBoxLayout()
        self._btn_check = QPushButton("Check now")
        self._btn_check.clicked.connect(self._on_check_clicked)
        self._btn_hide_log = QPushButton("Clear log")
        self._btn_hide_log.setToolTip("Clear the update log and hide the terminal.")
        self._btn_hide_log.clicked.connect(self._reset_log_view)
        self._btn_hide_log.hide()
        self._progress = QProgressBar()
        self._progress.setRange(0, 0)
        self._progress.setMaximumWidth(140)
        self._progress.hide()
        self._btn_update = QPushButton(_UPDATE_BUTTON_TEXT)
        self._btn_update.setDefault(True)
        self._btn_update.clicked.connect(self._on_update_clicked)
        # The same verb as the progress row's "Stopping the update" once it
        # is pressed; "Cancel" reads as closing a dialog.
        self._btn_cancel = QPushButton("Stop update")
        self._btn_cancel.clicked.connect(self._runner_cancel)
        self._btn_cancel.hide()
        buttons.addWidget(self._btn_check)
        buttons.addWidget(self._btn_hide_log)
        buttons.addWidget(self._progress)
        # Short-lived messages ("Update check complete.") that used to go to a
        # status bar along the bottom, which was a whole strip of window for a
        # line that is gone in eight seconds.
        self._note = QLabel()
        self._note.setStyleSheet("color: palette(placeholder-text);")
        self._note_timer = QTimer(self)
        self._note_timer.setSingleShot(True)
        self._note_timer.setInterval(8000)
        self._note_timer.timeout.connect(self._note.clear)
        buttons.addWidget(self._note)
        buttons.addStretch(1)
        buttons.addWidget(self._btn_cancel)
        buttons.addWidget(self._btn_update)
        outer.addLayout(buttons)

        # How far an update has got: a line of text above a full-width bar,
        # shown only while an update runs. Checks keep the small bar beside
        # "Check now". The status bar is outside the central widget, so this
        # row sits directly above it.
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

        self.setCentralWidget(central)

        settings_act = QAction("Settings…", self)
        settings_act.triggered.connect(self.open_settings)
        snapshots_act = QAction("Snapshots…", self)
        snapshots_act.triggered.connect(self._open_snapshots)
        # No ellipsis: it only shows information and asks for nothing.
        about_act = QAction(f"About {APP_NAME}", self)
        about_act.triggered.connect(self._open_about)
        quit_act = QAction("Quit", self)
        # Not QApplication.quit directly: that would skip the "an update is
        # still running" confirmation the tray's Quit goes through, and
        # tearing down the terminal SIGHUPs a zypper transaction in flight.
        quit_act.triggered.connect(self.quitRequested.emit)
        menu = QMenu(self)
        self._menu_btn.setMenu(menu)
        # The old menu bar opened with Alt+M; keep that working.
        QShortcut(QKeySequence("Alt+M"), self, activated=self._menu_btn.showMenu)
        # What you do first, then how the app behaves, then about and quit,
        # the order KDE apps use.
        menu.addAction(snapshots_act)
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
        gone = {
            DEFER_QUESTION: not status.zypper.needs_decision,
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
            self._status.zypper = replace(
                self._status.zypper,
                error=status.zypper.error,
                locked=True,
            )
        else:
            self._status.zypper = status.zypper
            self._status.generated = status.generated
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
        self._render()
        self._report_count()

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
        self._on_update_clicked()

    @property
    def runner_active(self) -> bool:
        return self._runner.is_running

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
        self._start_check(clear_deferral=True)

    def _start_check(self, clear_deferral: bool) -> None:
        if self._privileged.check_running or self._runner.is_running:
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
        self._privileged.run_check(
            allow_slow_mirrors=not self._settings.load().skip_slow_mirrors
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
        self.updatesCounted.emit(self._visible_total())

    def _on_wait_for_lock_clicked(self) -> None:
        """Wait for PackageKit or our own check to finish, then check again."""
        if self._privileged.check_running or self._runner.is_running:
            return
        self._banner_btn.setEnabled(False)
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
            self._check_failure = _CHECK_FAILED
            self._check_failure_detail = message
        if ok:
            self._statusbar("Update check complete.")
        # Re-read the status file directly rather than relying on the app's
        # file-system watcher having already fired — don't let a missed or
        # delayed watch event leave the window showing stale data.
        status = read_status()
        if status is not None:
            self.apply_zypper_status(status)
        else:
            self._render()

    def _on_flatpak_result(self, result) -> None:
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
        self._statusbar(f"Reminder set for {_day(day)}.")
        self._render()

    def _on_remind_tomorrow(self) -> None:
        if self._banner_put_off is not None:
            self._put_off(1, self._banner_put_off)

    def _on_remind_in_a_week(self) -> None:
        if self._banner_put_off is not None:
            self._put_off(7, self._banner_put_off)

    def _on_update_clicked(self) -> None:
        """Start an update run.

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
        # The check stopped at a question from the solver. This run is where
        # the user answers it, so it must be allowed to ask.
        ask = do_zypper and self._status.zypper.needs_decision
        flatpak_refs = self._status.flatpak.refs if prefs.include_flatpak else []
        do_fp_sys = self._chk_flatpak.isChecked() and any(
            r.installation == "system" for r in flatpak_refs
        )
        do_fp_user = self._chk_flatpak.isChecked() and any(
            r.installation == "user" for r in flatpak_refs
        )
        do_fw = self._chk_firmware.isChecked() and self._firmware_count() > 0
        if not (do_zypper or do_fp_sys or do_fp_user or do_fw):
            return

        dup_args = dup_args_from_prefs(prefs)
        if ask:
            dup_args = interactive_dup_args(dup_args)

        steps_run = []
        if do_zypper:
            steps_run.append(
                "System update (a snapshot is taken first, so you can roll back)"
                if self._status.snapshots_ok
                else "System update. No snapshot will be taken first, because "
                "snapper-zypp-plugin is not installed."
            )
        if do_fp_sys:
            steps_run.append("Flatpak update for all users")
        if do_fp_user:
            steps_run.append("Flatpak update for your own apps")
        if do_fw:
            steps_run.append(
                "Firmware update. It asks before it installs anything, and "
                "there is no snapshot to go back to."
            )
        lines = ["The following will run in the terminal below:"]
        lines += [f"  {i}. {text}" for i, text in enumerate(steps_run, 1)]

        notes = []
        if do_zypper:
            if prefs.dup_allow_vendor_change:
                notes.append(
                    "Packages may switch to a different supplier (vendor change)"
                )
            if prefs.dup_non_interactive and not ask:
                notes.append(
                    "Install without asking to confirm. If packages clash, the "
                    "update stops instead of asking."
                )
            if not prefs.skip_slow_mirrors:
                notes.append(
                    "Wait for slow download servers instead of moving on"
                )
            if prefs.cleanup_after_update:
                notes.append("Delete the downloaded package files afterwards")
        # The solver's question turns -y off for zypper only.
        if (do_fp_sys or do_fp_user) and prefs.dup_non_interactive:
            notes.append("Flatpak apps update without asking to confirm")
        if (do_fp_sys or do_fp_user) and prefs.cleanup_after_update:
            notes.append(
                "Remove the shared Flatpak parts (runtimes) that no app "
                "uses any more"
            )
        if notes:
            lines.append("")
            lines.append("Options in effect:")
            lines += [f"  {i}. {n}" for i, n in enumerate(notes, 1)]
        if do_fw and any(u.needs_power for u in self._status.firmware.updates):
            lines.append("")
            lines.append(
                "Keep the computer plugged in. Some of the firmware will not "
                "install while it runs on battery."
            )
        if do_zypper:
            # Spell the command out: the free-text options field is stored in
            # the user's config, so this is the only place the exact argument
            # list that will run as root is visible.
            if ask:
                lines.append("")
                lines.append(
                    "This update needs a choice from you. zypper will explain "
                    "the problem and list numbered ways to settle it. Type a "
                    "number and press Enter."
                )
                if prefs.dup_non_interactive:
                    lines.append(
                        '"Install without asking me to confirm" is overridden '
                        "for this update, so zypper will also ask before it "
                        "installs anything."
                    )
            lines.append("")
            lines.append("  $ zypper dup " + " ".join(dup_args))

        steps = self._runner.build_queue(
            do_zypper=do_zypper,
            dup_args=dup_args,
            allow_slow_mirrors=not prefs.skip_slow_mirrors,
            cleanup=prefs.cleanup_after_update,
            do_flatpak_system=do_fp_sys,
            do_flatpak_user=do_fp_user,
            flatpak_yes=prefs.dup_non_interactive,
            do_firmware=do_fw,
        )
        self._run_firmware_reboot = do_fw and self._status.firmware.needs_reboot
        self._terminal_box.show()
        self._update_log_controls()
        self._terminal.append_notice("\n".join(lines))
        # A new run makes the last one's failure history; the terminal it
        # pointed at is about to be reset anyway.
        self._run_failure = None
        self._set_running(True)
        self.stateChanged.emit(TrayState.INSTALLING, "Installing updates…")
        self._runner.start(steps)
        self._terminal.setFocus()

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
        # rest (UpdateRunner.cancel). The progress row then says it is stopping.
        if not self._runner.cancel():
            self._statusbar("Nothing to stop.")

    def _on_run_finished(self, ok: bool, message: str) -> None:
        self._set_running(False)
        self._statusbar(message)
        # By the steps that finished, not by the run as a whole: firmware runs
        # last and may refuse (on battery), which must not lose the offer a
        # finished system update earned.
        done = self._runner.succeeded
        if ("zypper" in done and self._status.zypper.need_reboot) or (
            "firmware" in done and self._run_firmware_reboot
        ):
            self._handle_reboot_needed()
        self._run_firmware_reboot = False
        # Kept until the next run or until the log is cleared, not merely
        # shown: the re-check below ends in a render, which used to wipe it
        # half a minute later.
        self._run_failure = None if ok else message
        if not ok:
            self._render_banner(
                self._status.zypper, self._visible_total(), self._deferral()
            )
        # A run that failed keeps its log whatever the preference says: the
        # transcript is the only record of what went wrong.
        if ok and self._settings.load().reset_after_update == "on_finish":
            self._reset_log_view()
        # Re-check so the list and counts reflect reality. This puts its own
        # message in the status bar, so it has to come after the reset.
        self._on_check_clicked()

    def _handle_reboot_needed(self) -> None:
        body = "Some of the updates take effect only after the computer restarts."
        if self._settings.load().reboot_action == "offer":
            if dialogs.ask(self, "Restart now?", body, "Restart now", "Later"):
                # logind allows an active local session to reboot without pkexec.
                QProcess.startDetached("systemctl", ["reboot"])
        else:
            QMessageBox.information(self, "Restart recommended", body)

    # -- rendering ----------------------------------------------------------- #

    def _include_flatpak(self) -> bool:
        return self._settings.load().include_flatpak

    def _firmware_count(self) -> int:
        """Firmware updates on offer, or 0 while firmware is switched off."""
        if not self._settings.load().include_firmware:
            return 0
        return self._status.firmware.count

    def _render(self) -> None:
        z = self._status.zypper
        f = self._status.flatpak
        fp_count = f.count if self._include_flatpak() else 0
        fw_count = self._firmware_count()
        total = z.count + fp_count + fw_count

        # Rebuilding the rows fires itemChanged for every check state set on
        # the way; none of those is the user ticking anything.
        self._tree.blockSignals(True)
        self._tree.clear()
        self._chk_system.unbind()
        self._chk_flatpak.unbind()
        self._chk_firmware.unbind()
        if z.count:
            # Counted the same way as the kind headings under it, "To be
            # updated (6)", so the two levels read as one list.
            group = self._add_group(f"System packages ({z.count})", self._chk_system)
            _add_package_rows(group, z.packages)
        elif z.needs_decision:
            # Nothing to list, since the solver stopped before listing it, but
            # an empty table under a "System upgrade" tickbox reads as nothing
            # to do.
            self._add_group(
                "System packages (waiting for your choice)", self._chk_system
            )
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
            group = self._add_group(_FIRMWARE_GROUP, self._chk_firmware)
            for u in self._status.firmware.updates:
                row = QTreeWidgetItem([u.device, u.installed, u.version])
                row.setToolTip(0, _firmware_tooltip(u))
                group.addChild(row)
        self._tree.expandAll()
        self._tree.blockSignals(False)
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
        question_put_off = self._question_put_off(z, deferral)

        checked = _relative_time(self._status.generated)
        if z.error and not z.count:
            # A check that actually failed is not something the user put off,
            # so it still wins the headline - but only when it left the window
            # with nothing. A check that lost the lock over a list we already
            # had keeps that list, and its count, and says so in the banner.
            self._headline.setText(_COULD_NOT_CHECK)
        elif z.needs_decision and not z.count and not question_put_off:
            # Not "up to date": the updates are there, and waiting on the user
            # rather than on anyone's server. Hidden only by a deferral that
            # was made for this question.
            self._headline.setText(_WAITING_FOR_A_CHOICE)
        elif deferral is not None:
            self._headline.setText(_next_reminder(deferral[0]))
        elif total == 0:
            self._headline.setText(_UP_TO_DATE)
        else:
            self._headline.setText(f"{_count(total, 'update')} available")
        self._render_banner(z, total, deferral)
        self._empty_text.setText(self._empty_list_text(z, deferral))

        bits = [f"Last checked {checked}"]
        if z.count and z.download_size:
            bits.append(f"{human_bytes(z.download_size)} to download")
        if z.count and z.space_diff > 0:
            bits.append(f"uses {human_bytes(z.space_diff)} more disk space")
        elif z.count and z.space_diff < 0:
            bits.append(f"frees {human_bytes(-z.space_diff)} of disk space")
        self._subline.setText(" · ".join(bits))

        self._update_buttons()
        self._mark_state = self._tray_state(deferral)[0]
        self._refresh_marks()
        self._emit_state(deferral)

    def _empty_list_text(self, z, deferral) -> str:
        """The line shown in place of the list when there is nothing in it."""
        if z.error and not z.count:
            return "No list of updates to show."
        if deferral is not None:
            return "Nothing to show until the next reminder."
        if not self._status.generated:
            return "Not checked yet."
        return "Nothing to install."

    def _refresh_marks(self) -> None:
        """Draw the window's two marks for the current state and theme.

        Beside the headline, the mark the tray is showing: orange when there
        are updates, a red dot when the check failed, the text colour
        otherwise. In the empty list, the same mark in the quiet text colour.
        """
        style = self._settings.load().icon_style
        text = self.palette().color(QPalette.WindowText)
        if self._mark_state is TrayState.UPDATES:
            mark = updates_icon(style)
        elif self._mark_state is TrayState.ERROR:
            mark = error_icon(style, text)
        else:
            mark = idle_icon(style, text)
        self._state_mark.setPixmap(mark.pixmap(_MARK_SIZE, _MARK_SIZE))
        quiet = self.palette().color(QPalette.PlaceholderText)
        self._empty_mark.setPixmap(idle_icon(style, quiet).pixmap(64, 64))

    def _add_group(self, title: str, toggle: "_GroupToggle") -> QTreeWidgetItem:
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

    @staticmethod
    def _question_put_off(z, deferral) -> bool:
        """Is the solver's question hidden behind a deferral made for it?

        Not by one made for an unreachable source, which says nothing about a
        question that has turned up since. Not while a source is unreachable
        too: that is the stuck case, and it is never hidden.
        """
        return bool(
            deferral is not None
            and deferral[1] == DEFER_QUESTION
            and z.needs_decision
            and not z.count
            and not _is_stuck(z)
        )

    def _emit_state(self, deferral=None) -> None:
        if self._runner.is_running or self._privileged.check_running:
            return
        self.stateChanged.emit(*self._tray_state(deferral))

    def _tray_state(self, deferral=None) -> tuple[TrayState, str]:
        """What the status says, as the tray shows it: a state and a tooltip.

        The mark beside the headline is drawn from the same answer, so the
        window and the panel cannot disagree.
        """
        z = self._status.zypper
        total = self._visible_total()
        if z.error and not z.count:
            # z.error is zypper's or the helper's own wording; the window's
            # banner keeps it in a tooltip, and the panel says what it means.
            return TrayState.ERROR, _COULD_NOT_CHECK
        if z.needs_decision and not z.count and not self._question_put_off(
            z, deferral
        ):
            # UPDATES, not ERROR: there are updates, and this is also the state
            # that lets the tray menu's "Update now…" start the run that asks.
            return TrayState.UPDATES, _WAITING_FOR_A_CHOICE
        if deferral is not None:
            # The whole point of putting it off: the icon stops looking like
            # there is something to attend to.
            return TrayState.IDLE, _next_reminder(deferral[0])
        if total > 0:
            return TrayState.UPDATES, f"{_count(total, 'update')} available"
        return TrayState.IDLE, _UP_TO_DATE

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
        self._btn_update.setEnabled(
            has and not self._busy_with_the_package_system()
        )
        # One button, one label. It used to change to "Update with X anyway"
        # while the banner offered the other half of a choice; there is no
        # choice to offer any more, because the update gets past an unreachable
        # source by itself.
        self._btn_update.setText(_UPDATE_BUTTON_TEXT)

    def _set_busy(self, busy: bool, text: str) -> None:
        self._btn_check.setEnabled(not busy)
        self._progress.setVisible(busy)
        self._update_banner_button()
        # The update button reads check_running through
        # _busy_with_the_package_system(), so it has to be re-evaluated here as
        # well as in _render(): a check starting is the moment it has to go
        # grey, and _render() does not run until the check comes back.
        self._update_buttons()
        if text:
            self._statusbar(text)

    def _set_running(self, running: bool) -> None:
        # The list cannot change while the update runs, and the terminal is
        # where anything happens (including a question to answer), so the
        # terminal gets the whole height until the run is over.
        self._splitter.widget(0).setVisible(not running)
        self._btn_update.setVisible(not running)
        self._btn_cancel.setVisible(running)
        # Each run starts stoppable; _on_step_started() greys it for firmware.
        self._btn_cancel.setEnabled(True)
        self._btn_cancel.setToolTip("")
        self._btn_check.setEnabled(not running)
        self._chk_system.setEnabled(not running and self._system_update_possible())
        self._chk_flatpak.setEnabled(
            not running and self._status.flatpak.count > 0
        )
        self._chk_firmware.setEnabled(not running and self._firmware_count() > 0)
        self._run_box.setVisible(running)
        if not running:
            # Ready for the next run: no count left over from this one.
            self._run_text.clear()
            self._run_bar.setRange(0, 0)
        self._update_banner_button()
        self._update_log_controls()

    def _update_log_controls(self) -> None:
        # isVisibleTo(), not isVisible(): a child of a window that has never
        # been shown reports isVisible() == False, which is wrong both while the
        # app sits in the tray and under the offscreen platform the tests use.
        self._btn_hide_log.setVisible(
            self._terminal_box.isVisibleTo(self._splitter)
            and not self._runner.is_running
        )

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
            self._render_banner(
                self._status.zypper, self._visible_total(), self._deferral()
            )
        self._terminal.reset()
        self._terminal_box.hide()
        self._note.clear()
        self._update_log_controls()

    def _statusbar(self, text: str) -> None:
        """Show a short-lived message beside the buttons for eight seconds."""
        self._note.setText(text)
        self._note_timer.start()

    def _show_banner(
        self,
        text: str,
        button: str = "",
        on_click=None,
        put_off: str | None = None,
        tone: str = "warning",
        details: str = "",
    ) -> None:
        self._banner_label.setText(text)
        self._banner_label.setToolTip(
            f"Technical details:\n{details}" if details else ""
        )
        if tone not in _BANNER_STYLES:
            tone = "warning"
        self._banner.setStyleSheet(_BANNER_STYLES[tone])
        self._banner_layout.setContentsMargins(*_BANNER_MARGINS[tone])
        self._banner_action = on_click
        self._banner_btn.setText(button)
        self._banner_btn.setVisible(bool(button))
        # The reason the two "Remind me" buttons will store, or None to hide
        # them. They always appear and disappear together.
        self._banner_put_off = put_off
        self._banner_btn_alt.setVisible(put_off is not None)
        self._banner_btn_week.setVisible(put_off is not None)
        self._banner.show()
        self._update_banner_button()

    def _hide_banner(self) -> None:
        self._banner_label.setToolTip("")
        self._banner_action = None
        self._banner_put_off = None
        self._banner.hide()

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
        self._banner_btn.setEnabled(not busy)
        # Not the "Remind me" pair: the only thing they do is put the check off,
        # which writes a date into this user's preferences and touches nothing
        # zypper owns.

    def _on_banner_button(self) -> None:
        if self._banner_action is not None:
            self._banner_action()

    # -- banner ------------------------------------------------------------ #

    def _render_banner(self, z, total: int, deferral=None) -> None:
        """Decide what the banner says.

        More than one of these can be true at once - a source that could not be
        reached *and* no snapshot plugin, say - so the messages are joined
        rather than one silently hiding another. The primary button belongs to
        the first message that wants one; the two "Remind me" buttons only ever
        offer the deferral, and *deferral* is the (day, reason) one in force.
        """
        parts: list[str] = []
        # Other programs' own words for what went wrong. They are kept for the
        # tooltip so the banner's text can stay plain.
        details: list[str] = []
        problem = False
        # Our own jobs failing come first: they are what just happened, and
        # nothing in the status file describes them.
        for failure in (self._run_failure, self._check_failure):
            if failure:
                parts.append(failure)
                problem = True
        if self._check_failure and self._check_failure_detail:
            details.append(self._check_failure_detail)
        button = ""
        on_click = None
        put_off = None
        # The oldest day any of the missing sources was first found
        # unreachable, which is what decides between "try again tomorrow" and
        # "this one is not coming back".
        since = self._oldest_unreachable(z.failed_repos)
        # The check failed, a source was unreachable, and nothing was worked
        # out: the three together mean the details on disk for that source have
        # gone stale too, which is the one situation the update cannot get
        # itself past. A held lock is excluded - that is its own problem with
        # its own button, and it is not what the missing source did.
        stuck = _is_stuck(z)

        if z.needs_decision and not z.count and not stuck:
            # Plain, not orange: nothing is wrong with this computer, and the
            # way on is the update button, not the banner. The words stay off
            # the cause, which zypper states itself once the run starts.
            if self._question_put_off(z, deferral):
                # One line and no buttons, like a source put off: the choice
                # has been made, and the update button is still the way in.
                parts.append(_DEFERRED_QUESTION)
            else:
                parts.append(f"{NEEDS_A_DECISION} {_PUT_OFF_A_QUESTION}")
                put_off = DEFER_QUESTION
                # The action that answers the question sits in the banner that
                # asks it, as well as at the foot of the window. It is the same
                # action as the window's own button, checks and all.
                button = _UPDATE_BUTTON_TEXT
                on_click = self._on_update_clicked

        if stuck:
            # A check that worked nothing out while a source was unreachable is
            # the one case where the window can say something better than the
            # error itself. sources.py sees only the solver giving up
            # (needs_decision) and cannot tell a source that is switched off
            # from one that is unreachable; helper/check's own message for the
            # same situation is written in zypper's words, and a banner is not
            # the place for those.
            parts.append(
                _stuck_sources_text(
                    z.failed_repos, since, can_choose=z.needs_decision
                )
            )
            problem = True
        elif z.error:
            if z.locked:
                parts.append(
                    _locked_text(z.count, _relative_time(self._status.generated))
                )
            else:
                parts.append(_CHECK_FAILED)
                details.append(z.error)
            problem = True
            # A lock is the one check failure the user can do something about
            # from here, so it is the one that gets a button.
            if z.locked:
                button = "Wait for it and retry"
                on_click = self._on_wait_for_lock_clicked

        if z.failed_repos and deferral is not None and deferral[1] == DEFER_SOURCES:
            # Put off for a source, so the paragraph and the buttons go and
            # one line stays. Nothing else in this method is suppressed: a
            # failed check, a held lock and a missing snapshot plugin are real
            # problems and are not what the user put off.
            parts.append(_deferred_sources_text(z.failed_repos))
        elif z.failed_repos and not stuck:
            # Deliberately does not set `problem`. A source that cannot be
            # reached is not something wrong with this computer: the update
            # runs anyway, using the details already here for it.
            #
            # No button either, for the same reason. There used to be one
            # offering to leave the source out of the update, and before that
            # one offering to switch it off for good. Neither could work - a
            # source zypper has no usable details for is already equivalent to
            # a disabled one, so switching it off orphans everything installed
            # from it and buys nothing. The deferral is all that is left,
            # because it is the only thing here that is genuinely the user's
            # choice: wait, or update without the newest versions from that
            # source. A deferral made for a question does not cover this, so
            # it is offered again here.
            parts.append(_missing_sources_text(z.failed_repos, total, since))
            put_off = DEFER_SOURCES

        for alias, name in self._sources_we_switched_off():
            parts.append(
                f"{name} is switched off, so its programs aren't being updated."
            )
            if not button:
                button = f"Switch {name} back on"
                on_click = partial(self._on_switch_source_back_on, alias, name)

        if not z.error and total and not self._status.snapshots_ok and z.count:
            parts.append(
                "Updates will not take a snapshot first, so you will not be "
                "able to roll back if an update goes wrong. To fix this, install "
                "the snapper-zypp-plugin package, for example with: "
                "sudo zypper install snapper-zypp-plugin"
            )
            problem = True

        if not parts:
            self._hide_banner()
            return
        self._show_banner(
            "\n\n".join(parts),
            details="\n".join(details),
            button=button,
            on_click=on_click,
            put_off=put_off,
            # One rule: orange for something wrong with this computer, plain
            # text for everything else. A failed check, a held lock and a
            # missing snapshot plugin set `problem`; an unreachable source the
            # update can get past, and a source the user switched off
            # themselves, do not.
            tone="warning" if problem else "plain",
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
            or self._runner.is_running
        )

    def _change_source(self, alias: str, name: str, enabled: bool) -> None:
        self._banner_btn.setEnabled(False)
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
        had_firmware = self._settings.load().include_firmware
        dlg = SettingsDialog(self._settings, self._privileged, self)
        dlg.exec()
        p = self._settings.load()
        self._apply_appearance(appearance_from_prefs(p))
        self._watch_konsole(p)
        # Switched on just now: look for firmware at once rather than at the
        # next check, which can be hours away.
        if p.include_firmware and not had_firmware and not self._runner.is_running:
            self._firmware.start()
        self.setWindowIcon(window_icon(p.icon_style))
        self._render()
        self.settingsApplied.emit()

    # -- snapshots --------------------------------------------------------- #

    def _open_snapshots(self) -> None:
        dlg = SnapshotsDialog(self._privileged, self)
        dlg.exec()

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
            and self._run_failure is None
        ):
            # A failed run keeps its log, as the setting promises: the
            # transcript is the only record of what went wrong.
            self._reset_log_view()
        # Hide to tray instead of quitting.
        event.ignore()
        self.hide()
