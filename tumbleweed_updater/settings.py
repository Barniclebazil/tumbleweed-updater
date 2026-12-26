"""User-facing configuration, persisted with QSettings.

Only preferences that belong to the logged-in user live here. The *system*
check cadence is enforced by a systemd timer; this module just remembers which
cadence the user picked. The label->schedule mapping lives in
:mod:`tumbleweed_updater.intervals` so the privileged helper can share it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from PySide6.QtCore import QSettings

from . import APP_ID
from . import restart
from .dupargs import VALUED, solver_args
from .intervals import DEFAULT_INTERVAL, INTERVALS, oncalendar_for
from .konsole import read_konsole
from .termthemes import CUSTOM, DEFAULT_THEME, KONSOLE, THEMES, Appearance

__all__ = [
    "Prefs",
    "SettingsStore",
    "INTERVALS",
    "DEFAULT_INTERVAL",
    "oncalendar_for",
    "DEFAULT_TERM_BG",
    "DEFAULT_TERM_FG",
    "DEFAULT_TERM_FONT_SIZE",
    "ICON_STYLES",
    "DEFAULT_ICON_STYLE",
    "REBOOT_ACTIONS",
    "RESET_AFTER_UPDATE",
    "dup_args_from_prefs",
    "appearance_from_prefs",
]

# What to do when an upgrade reports that a reboot is needed.
REBOOT_ACTIONS = {
    "notify": "Just tell me",
    "offer": "Offer to restart now",
}
DEFAULT_REBOOT_ACTION = "notify"

# When to put the window back into its just-launched state - terminal cleared,
# log panel collapsed. The app hides to the tray rather than quitting, so
# without this the last update's transcript stays on screen for the life of
# the process. A failed run keeps its log whatever this says: the transcript
# is the only record of why it failed.
RESET_AFTER_UPDATE = {
    "on_close": "When I close the window",
    "on_finish": "As soon as the update finishes",
    "never": "Never (I will clear it myself)",
}
DEFAULT_RESET_AFTER_UPDATE = "on_close"


# Terminal appearance defaults. An empty font family means "the system's
# fixed-width font".
DEFAULT_TERM_BG = THEMES[DEFAULT_THEME].bg
DEFAULT_TERM_FG = THEMES[DEFAULT_THEME].fg
DEFAULT_TERM_FONT_SIZE = 10
# The colours before there were themes. A config still holding them never
# chose any, and gets the default theme.
_OLD_TERM_BG = "#1b1b1b"
_OLD_TERM_FG = "#f0f0f0"

# Tray/window icon styles -> label. Each name has a matching
# data/icons/styles/<name>.svg (monochrome; currentColor as the stroke for the
# line-art styles, as the fill for the two openSUSE logos).
ICON_STYLES = {
    "tumbleweed": "Tumbleweed",
    "opensuse": "openSUSE",
    "refresh": "Refresh arrows",
    "arrow": "Up arrow",
    "shield": "Shield",
    "package": "Package box",
}
DEFAULT_ICON_STYLE = "tumbleweed"

# Why the check was put off. "sources": a software source could not be
# reached, so the deferral lifts when it comes back. "question": the check
# stopped at a question only the user can answer in the terminal, so it lifts
# when the question has gone.
DEFER_SOURCES = "sources"
DEFER_QUESTION = "question"


@dataclass
class Prefs:
    check_interval: str = DEFAULT_INTERVAL
    check_on_launch: bool = True
    notify_on_updates: bool = True
    # Extra arguments appended to ``zypper dup`` (advanced; empty by default).
    zypper_dup_args: str = ""
    include_flatpak: bool = True
    # Firmware through fwupd (sources.check_firmware). Ignored where fwupd is
    # not installed, since there is then nothing to check.
    include_firmware: bool = True
    # Update behaviour toggles (all map to well-known zypper dup options).
    dup_allow_vendor_change: bool = False
    dup_non_interactive: bool = False
    # The terminal while an update runs, instead of the list of steps.
    show_terminal: bool = False
    # Whether the helpers drop download servers far slower than the rest.
    skip_slow_mirrors: bool = True
    cleanup_after_update: bool = True
    reboot_action: str = DEFAULT_REBOOT_ACTION  # key of REBOOT_ACTIONS
    # When the window returns to its clean state (key of RESET_AFTER_UPDATE).
    reset_after_update: str = DEFAULT_RESET_AFTER_UPDATE
    # Embedded-terminal appearance.
    term_font_family: str = ""
    term_font_size: int = DEFAULT_TERM_FONT_SIZE
    term_bg: str = DEFAULT_TERM_BG
    term_fg: str = DEFAULT_TERM_FG
    # A key of termthemes.THEMES, KONSOLE or CUSTOM. For CUSTOM, term_bg and
    # term_fg are the user's own and term_palette names the theme (or
    # KONSOLE) whose other 16 colours go with them.
    term_theme: str = DEFAULT_THEME
    term_palette: str = DEFAULT_THEME
    # Tray/window icon style (key of ICON_STYLES).
    icon_style: str = DEFAULT_ICON_STYLE
    # Whether the one-time question about Plasma's own update notifier has been
    # answered. Whether it is actually switched off is not stored here - that
    # is read from the autostart override on disk, since the user can also
    # change it from Plasma's own settings.
    plasma_notifier_asked: bool = False


class SettingsStore:
    def __init__(self) -> None:
        self._s = QSettings(APP_ID, "tumbleweed-updater")

    def _load_theme(self) -> tuple[str, str, str, str]:
        """The terminal's theme, palette, background and text colour."""
        s = self._s
        bg = s.value("term/bg", "", str)
        fg = s.value("term/fg", "", str)
        if not s.contains("term/theme"):
            # Saved before there were themes. Untouched colours get the
            # default theme; colours someone chose stay exactly as they look,
            # on the 16 colours the terminal had then, which are Breeze's.
            if bg in ("", _OLD_TERM_BG) and fg in ("", _OLD_TERM_FG):
                return DEFAULT_THEME, DEFAULT_THEME, DEFAULT_TERM_BG, DEFAULT_TERM_FG
            return CUSTOM, "breeze", bg or _OLD_TERM_BG, fg or _OLD_TERM_FG
        theme = _one_of(
            s.value("term/theme", DEFAULT_THEME, str),
            (*THEMES, KONSOLE, CUSTOM),
            DEFAULT_THEME,
        )
        palette = _one_of(
            s.value("term/palette", DEFAULT_THEME, str), (*THEMES, KONSOLE), DEFAULT_THEME
        )
        if theme in THEMES:
            return theme, theme, THEMES[theme].bg, THEMES[theme].fg
        return theme, palette, bg or DEFAULT_TERM_BG, fg or DEFAULT_TERM_FG

    def load(self) -> Prefs:
        d = Prefs()
        s = self._s
        interval = s.value("check/interval", d.check_interval, str)
        if interval not in INTERVALS:
            interval = d.check_interval
        term_theme, term_palette, term_bg, term_fg = self._load_theme()
        return Prefs(
            check_interval=interval,
            check_on_launch=_as_bool(s.value("check/onLaunch", d.check_on_launch)),
            notify_on_updates=_as_bool(s.value("ui/notify", d.notify_on_updates)),
            zypper_dup_args=s.value("zypper/dupArgs", d.zypper_dup_args, str),
            include_flatpak=_as_bool(s.value("flatpak/include", d.include_flatpak)),
            include_firmware=_as_bool(
                s.value("firmware/include", d.include_firmware)
            ),
            term_font_family=s.value("term/fontFamily", d.term_font_family, str),
            term_font_size=_as_int(
                s.value("term/fontSize", d.term_font_size), d.term_font_size
            ),
            term_bg=term_bg,
            term_fg=term_fg,
            term_theme=term_theme,
            term_palette=term_palette,
            icon_style=_one_of(
                s.value("ui/iconStyle", d.icon_style, str), ICON_STYLES, d.icon_style
            ),
            dup_allow_vendor_change=_as_bool(
                s.value("zypper/allowVendorChange", d.dup_allow_vendor_change)
            ),
            dup_non_interactive=_as_bool(
                s.value("zypper/nonInteractive", d.dup_non_interactive)
            ),
            show_terminal=_as_bool(s.value("update/showTerminal", d.show_terminal)),
            skip_slow_mirrors=_as_bool(
                s.value("update/skipSlowMirrors", d.skip_slow_mirrors)
            ),
            cleanup_after_update=_as_bool(
                s.value("update/cleanup", d.cleanup_after_update)
            ),
            reboot_action=_one_of(
                s.value("update/rebootAction", d.reboot_action, str),
                REBOOT_ACTIONS,
                d.reboot_action,
            ),
            reset_after_update=_one_of(
                s.value("update/resetAfter", d.reset_after_update, str),
                RESET_AFTER_UPDATE,
                d.reset_after_update,
            ),
            plasma_notifier_asked=_as_bool(
                s.value("ui/plasmaNotifierAsked", d.plasma_notifier_asked)
            ),
        )

    def save(self, p: Prefs) -> None:
        s = self._s
        s.setValue("check/interval", p.check_interval)
        s.setValue("check/onLaunch", p.check_on_launch)
        s.setValue("ui/notify", p.notify_on_updates)
        s.setValue("zypper/dupArgs", p.zypper_dup_args)
        s.setValue("flatpak/include", p.include_flatpak)
        s.setValue("firmware/include", p.include_firmware)
        s.setValue("term/fontFamily", p.term_font_family)
        s.setValue("term/fontSize", p.term_font_size)
        s.setValue("term/bg", p.term_bg)
        s.setValue("term/fg", p.term_fg)
        s.setValue("term/theme", p.term_theme)
        s.setValue("term/palette", p.term_palette)
        s.setValue("ui/iconStyle", p.icon_style)
        s.setValue("zypper/allowVendorChange", p.dup_allow_vendor_change)
        s.setValue("zypper/nonInteractive", p.dup_non_interactive)
        # A tickbox that added "--download in-advance". libzypp already
        # downloads every package before installing any unless told
        # "--download as-needed", so it changed nothing and is gone.
        s.remove("zypper/downloadInAdvance")
        s.setValue("update/showTerminal", p.show_terminal)
        s.setValue("update/skipSlowMirrors", p.skip_slow_mirrors)
        s.setValue("update/cleanup", p.cleanup_after_update)
        s.setValue("update/rebootAction", p.reboot_action)
        s.setValue("update/resetAfter", p.reset_after_update)
        s.setValue("ui/plasmaNotifierAsked", p.plasma_notifier_asked)
        s.sync()

    # Software sources this app switched off, by zypper alias.
    #
    # Deliberately not a Prefs field: the settings dialog rebuilds Prefs field
    # by field from its widgets, so anything without a widget has to be carried
    # across by hand and resets silently the day someone forgets. This list is
    # written from the main window, never from the dialog, so it gets its own
    # pair of accessors instead.
    #
    # It exists so the window only offers to switch a source back on if this
    # app is the reason it is off. Most systems have sources that were disabled
    # on purpose long ago (the debug and source repositories, the installation
    # medium), and nagging about those would be wrong.
    def disabled_sources(self) -> list[str]:
        return self._list("sources/disabledByUs")

    def set_disabled_sources(self, aliases: list[str]) -> None:
        # Sorted and de-duplicated so the stored value does not churn.
        self._s.setValue("sources/disabledByUs", sorted(set(aliases)))
        self._s.sync()

    # -- how long a source has been unreachable --------------------------- #
    #
    # A source that cannot be reached for an afternoon is somebody else's
    # server having a bad day and the window says so. One that has been gone
    # for days is a different thing to be told, so the first day each source
    # failed is remembered here and the window changes what it says once that
    # is old enough.
    #
    # Stored as "<alias>|<ISO date>" strings, the same plain-list shape as
    # disabled_sources() above and for the same reason: QSettings hands a
    # one-element list back as a bare string, and this is the shape that copes.

    def _list(self, key: str) -> list[str]:
        value = self._s.value(key, [])
        if isinstance(value, str):
            # A one-element list comes back as a bare string on some backends.
            return [value] if value else []
        if isinstance(value, (list, tuple)):
            return [str(v) for v in value if str(v)]
        return []

    def note_unreachable_sources(self, aliases: list[str]) -> None:
        """Record today for sources newly unreachable; forget the rest.

        An alias already listed keeps the day it was first seen - that is the
        whole point of the record. One that is not in *aliases* is dropped,
        because the check just reached it. An empty list therefore clears
        everything, which is what a clean check should do.
        """
        wanted = set(aliases)
        known = {}
        for entry in self._list("sources/unreachableSince"):
            alias, _, day = entry.partition("|")
            if alias in wanted:
                known[alias] = day
        today = date.today().isoformat()
        kept = sorted(
            f"{alias}|{known.get(alias) or today}" for alias in wanted
        )
        if kept:
            self._s.setValue("sources/unreachableSince", kept)
        else:
            self._s.remove("sources/unreachableSince")
        self._s.sync()

    def unreachable_since(self, alias: str) -> date | None:
        """The day *alias* was first found unreachable, if it is on record."""
        for entry in self._list("sources/unreachableSince"):
            name, _, day = entry.partition("|")
            if name != alias:
                continue
            try:
                return date.fromisoformat(day)
            except ValueError:
                return None
        return None

    # -- a restart that firmware is waiting for --------------------------- #
    #
    # zypper leaves its own mark for this (restart.py). For firmware the app
    # stores which start of the computer the update ran in, so the note goes
    # away by itself at the next one.

    def note_restart_needed(self) -> None:
        self._s.setValue("update/restartSinceBoot", restart.boot_id())
        self._s.sync()

    def restart_needed(self) -> bool:
        noted = self._s.value("update/restartSinceBoot", "", str)
        return bool(noted) and noted == restart.boot_id()

    # -- packages the user chose to keep ---------------------------------- #
    #
    # After "Keep", the same clash is not put to the user again until a day a
    # week later (choices.apply_pause). Not a deferral: updates that do not
    # touch these packages are still shown and offered.

    def keeping(self) -> tuple[list[str], date] | None:
        """The packages being kept and the day that ends, or None."""
        names = self._list("update/keeping")
        try:
            day = date.fromisoformat(self._s.value("update/keepingUntil", "", str))
        except ValueError:
            return None
        return (names, day) if names and day > date.today() else None

    def set_keeping(self, names: list[str], until: date | None = None) -> None:
        """Keep *names* until that day. No names ends it."""
        if names and until is not None:
            self._s.setValue("update/keeping", list(names))
            self._s.setValue("update/keepingUntil", until.isoformat())
        else:
            self._s.remove("update/keeping")
            self._s.remove("update/keepingUntil")
        self._s.sync()

    # -- putting the check off for a day or a week ------------------------ #
    #
    # Two things can make the check pointless for now. A source that cannot be
    # reached is usually somebody else's server having a bad afternoon. A
    # question from the solver cannot be answered by the check at all, only in
    # the terminal. For either, the window lets the user choose a day or a week
    # to be reminded. The reason is stored with the date so that a check which
    # finds the reason gone can end the deferral early. A date, not a
    # timestamp, because a date is what the window shows the user.

    def deferred_until(self) -> date | None:
        """The day the check is deferred until, or None if it is not.

        None for unset, unparseable, and - the case that does the work - a day
        that has already arrived. An expired deferral is deleted here rather
        than left to rot in the config file, so the first read after midnight
        both reports the truth and tidies up.
        """
        raw = self._s.value("check/deferredUntil", "", str)
        try:
            day = date.fromisoformat(str(raw))
        except (TypeError, ValueError):
            if raw:
                self.set_deferred_until(None)
            return None
        if day <= date.today():
            self.set_deferred_until(None)
            return None
        return day

    def deferred_for(self) -> str | None:
        """Why the check is deferred (DEFER_SOURCES or DEFER_QUESTION), or None.

        A config written before reasons existed has a date and no reason. That
        could only ever have come from an unreachable source, so it reads as
        one.
        """
        if self.deferred_until() is None:
            return None
        reason = self._s.value("check/deferredFor", "", str)
        if reason in (DEFER_SOURCES, DEFER_QUESTION):
            return reason
        return DEFER_SOURCES

    def set_deferred_until(self, day: date | None, reason: str = DEFER_SOURCES) -> None:
        if day is None:
            self._s.remove("check/deferredUntil")
            self._s.remove("check/deferredFor")
        else:
            self._s.setValue("check/deferredUntil", day.isoformat())
            self._s.setValue("check/deferredFor", reason)
        self._s.sync()


def _as_bool(value: object) -> bool:
    # QSettings round-trips bools as the strings "true"/"false" on some backends.
    if isinstance(value, str):
        return value.lower() in ("1", "true", "yes", "on")
    return bool(value)


def appearance_from_prefs(p: Prefs) -> Appearance:
    """What the terminal should look like.

    Konsole is read afresh on every call, so a change made in Konsole shows
    up the next time this is asked (mainwindow.py asks when Konsole's files
    change).
    """
    if p.term_theme == KONSOLE:
        k = read_konsole()
        return Appearance(
            k.font_family, k.font_size, k.theme.bg, k.theme.fg, k.theme.colours, k.note
        )
    family, size = p.term_font_family, p.term_font_size
    if p.term_theme in THEMES:
        t = THEMES[p.term_theme]
        return Appearance(family, size, t.bg, t.fg, t.colours)
    note = None
    if p.term_palette == KONSOLE:
        k = read_konsole()
        colours, note = k.theme.colours, k.note
    else:
        colours = THEMES.get(p.term_palette, THEMES[DEFAULT_THEME]).colours
    return Appearance(family, size, p.term_bg, p.term_fg, colours, note)


def _as_int(value: object, default: int) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _one_of(value: object, choices, default: str) -> str:
    return value if isinstance(value, str) and value in choices else default


def dup_args_from_prefs(p: Prefs) -> list[str]:
    """Turn the update-behaviour toggles + free-text field into ``zypper dup`` args.

    Tokens already produced by the toggles are dropped from the free-text field
    so the two cannot contradict each other, but only whole options: a value
    following an option (``--download as-needed``) is always kept, or dropping
    a duplicate value would leave a bare ``--download`` behind.
    """
    args: list[str] = []
    if p.dup_non_interactive:
        args += ["-y", "--auto-agree-with-licenses"]
    if p.dup_allow_vendor_change:
        args.append("--allow-vendor-change")

    skip_value = False
    for token in p.zypper_dup_args.split():
        if skip_value:
            skip_value = False
            continue
        if token in args:
            # Drop this option, and its value too if it takes one.
            skip_value = token in VALUED
            continue
        args.append(token)
    return args


def solver_args_from_prefs(p: Prefs) -> list[str]:
    """The user's options that change which packages an update picks."""
    return solver_args(dup_args_from_prefs(p))


# The two spellings of "do not ask me anything", which on a clash between
# packages means "cancel": zypper's non-interactive answer to the solver's
# question is to give up, not to pick a solution (that is --force-resolution,
# which is not on the allow-list).
_NO_CONFIRM = ("-y", "--no-confirm")


def asks_nothing(args: list[str]) -> bool:
    """Whether *args* tell zypper to go ahead without asking."""
    return any(a in _NO_CONFIRM for a in args)


def interactive_dup_args(args: list[str]) -> list[str]:
    """*args* without the options that stop zypper asking.

    For the run that exists to ask: when the check found a question only the
    user can answer, a run that will not ask it can only fail. Everything else
    stays, --auto-agree-with-licenses included, since that answers a different
    question the user already settled in Settings.
    """
    return [a for a in args if a not in _NO_CONFIRM]
