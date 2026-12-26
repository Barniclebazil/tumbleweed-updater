"""What the app recommends when an update needs a choice, and how it says so.

Qt-free. :func:`before` is about a clash the check found, with both answers
worked out. :func:`during` is about a question that a running update asks. The
rules behind the recommendations are in docs/design/choices.md, section 1. The
sentences follow the conventions for wording in CLAUDE.md.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from enum import Enum

from .clash import OWN, vital
from .questions import Kind, Question, by_number
from .sources import Action, Package, ZypperResult
from .wording import _it, _why_it_is_here, _why_it_matters, count, names_text

SUGGESTED = "Suggested"

# How long the same clash is left alone once the user has chosen to keep.
PAUSE_DAYS = 7


class Pick(Enum):
    EVERYTHING = "everything"  # remove, or switch supplier, and install it all
    KEEP = "keep"


@dataclass(frozen=True)
class Option:
    pick: Pick
    title: str
    text: str
    suggested: bool
    # What the (i) button opens.
    info_title: str
    info: tuple[str, ...]


@dataclass(frozen=True)
class Choice:
    why: str
    options: tuple[Option, ...]

    @property
    def first(self) -> Pick | None:
        """The answer selected when the screen opens: the suggested one."""
        return next((o.pick for o in self.options if o.suggested), None)


def size_text(n: int) -> str:
    """A download size: "19.1 MB". One decimal more than sources.human_bytes(),
    because two answers are compared here."""
    if n < 1_000_000:
        return f"{max(1, round(n / 1000))} kB" if n else "0 kB"
    if n < 1_000_000_000:
        return f"{n / 1_000_000:.1f} MB"
    return f"{n / 1_000_000_000:.1f} GB"


_ADDED = (Action.INSTALL,)
_GONE = (Action.REMOVE,)


def tally(packages: list[Package], replaced: Sequence[str] = ()) -> tuple[int, int, int]:
    """How many packages are removed, updated and added.

    One that is replaced under another name counts as neither gone nor new."""
    kinds = Counter(
        "gone" if p.action in _GONE else "added" if p.action in _ADDED else "updated"
        for p in packages
        if not (p.action in _GONE and p.name in replaced)
    )
    return kinds["gone"], kinds["updated"], kinds["added"]


def outcome_text(
    packages: list[Package], download: int, replaced: Sequence[str] = ()
) -> str:
    """ "2 packages are removed, 38 are updated and 1 is added. 19.1 MB to download." """
    gone, updated, added = tally(packages, replaced)
    if not (gone or updated or added):
        return "Nothing is updated."
    text = _counted(gone, updated, added)
    text = f"{text}." if gone else f"Nothing is removed and {text}."
    return f"{text} {size_text(download)} to download." if download else text


def _counted(gone: int, updated: int, added: int) -> str:
    """ "2 packages are removed, 38 are updated and 1 is added" """
    parts = []
    for n, word in ((gone, "removed"), (updated, "updated"), (added, "added")):
        if n:
            subject = str(n) if parts else count(n, "package")
            parts.append(f"{subject} {'is' if n == 1 else 'are'} {word}")
    return " and ".join([", ".join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts)


def _change_supplier(names: list[str]) -> str:
    return (
        f"{names_text(names)} can only be updated from another supplier than the one "
        f"{'it' if len(names) == 1 else 'they'} came from."
    )


# What somebody would miss at once, by the package it cannot do without.
_LOGIN = "the login screen"
_DESKTOPS = {
    "budgie-desktop": "the Budgie desktop",
    "cinnamon": "the Cinnamon desktop",
    "gnome-shell": "the GNOME desktop",
    "kwin6": "the Plasma desktop",
    "lxqt-session": "the LXQt desktop",
    "mate-session-manager": "the MATE desktop",
    "plasma6-session": "the Plasma desktop",
    "plasma6-workspace": "the Plasma desktop",
    "xfce4-session": "the Xfce desktop",
    "gdm": _LOGIN,
    "lightdm": _LOGIN,
    "plasma-login-manager": _LOGIN,
    "sddm": _LOGIN,
    "sddm-qt6": _LOGIN,
}


def _desktop(z: ZypperResult) -> str:
    """ "the Plasma desktop and the login screen", if they would go, or ""."""
    parts = dict.fromkeys(_DESKTOPS[n] for n in z.would_remove if n in _DESKTOPS)
    return names_text(sorted(parts, key=_LOGIN.__eq__)) if parts else ""


def _behind(z: ZypperResult) -> list[str]:
    """The suppliers of extra codecs in this clash whose source is switched on."""
    return [name for name, on in z.suppliers.items() if on]


def _about_suppliers(z: ZypperResult) -> str:
    """Why packages from Packman and the like clash, and what helps, or ""."""
    if not z.suppliers or not (z.still_wanted or z.supplier_changes):
        return ""
    names, on = names_text(list(z.suppliers)), _behind(z)
    if len(on) > 1:
        return (
            f"Some of these packages come from {names}. Each has codecs and a VLC of "
            "its own, and they often clash, so it is better to use only one of these "
            "software sources."
        )
    if on:
        return (
            f"Some of these packages come from {on[0]}, which is often a few days "
            "behind openSUSE. A clash like this usually goes away once it has caught up."
        )
    return (
        f"Some of these packages come from {names}, but that software source is not "
        "switched on, so they get no updates. If you still want them, switch it on "
        "again. If not, install everything."
    )


def _why(z: ZypperResult) -> str:
    going, wanted = z.would_remove, z.still_wanted
    unused = [name for name in going if name not in wanted]
    parts = []
    if wanted:
        parts.append(
            f"Installing all of these updates would remove {names_text(wanted)}. "
            f"{_why_it_matters(wanted)}"
        )
        if desktop := _desktop(z):
            parts.append(f"That includes {desktop}.")
        if unused and not vital(going):
            parts.append(
                f"{names_text(unused)} would go too. No other software uses {_it(unused)}."
            )
    elif going:
        parts.append(
            f"{count(len(going), 'package')} cannot stay if you install all of these "
            f"updates: {names_text(going)}. "
            f"{'It' if len(going) == 1 else 'They'} {_why_it_is_here(going)}"
        )
    about = _about_suppliers(z)
    # With Packman the next sentences say why, and the answers name the packages.
    if z.supplier_changes and not (parts and about):
        parts.append(_change_supplier(z.supplier_changes))
    if not parts:
        parts.append("Some of these updates clash with software you have.")
    if about:
        parts.append(about)
    elif z.unasked and wanted:
        parts.append(
            f"No software source has {names_text(wanted)} any more, so this comes back "
            f"with later updates until you remove {_it(wanted)}."
        )
    if needed := vital(going):
        if all(name in OWN for name in needed):
            reason = f"This app cannot run without {names_text(needed)}"
        else:
            reason = f"This computer needs {names_text(needed)} to start or to be updated"
        parts.append(f"{reason}, so removing {_it(needed)} is not offered.")
    return " ".join(parts)


def _commands(z: ZypperResult) -> str:
    """The sentence about commands that go, or ""."""
    commands = [c for name in z.would_remove for c in z.commands.get(name, [])]
    if not commands:
        return ""
    one = len(commands) == 1
    return (
        f"The command{'' if one else 's'} {names_text(commands)} "
        f"{'goes' if one else 'go'} with {_it(z.would_remove)}. "
        f"{'It is' if one else 'They are'} used by typing "
        f"{'it' if one else 'them'} in a terminal or a script."
    )


def _everything(z: ZypperResult, snapshots_ok: bool, suggested: bool) -> Option:
    going, wanted = z.would_remove, z.still_wanted
    n = len(going)
    if not going:
        title = (
            "Switch supplier and install everything"
            if z.supplier_changes
            else "Install everything"
        )
        info_title = "If you install everything"
    elif not wanted:
        title = f"Remove {_it(going)} and install everything"
        info_title = f"If you remove {_it(going)}"
    else:
        what = going[0] if n == 1 else "both" if n == 2 else f"all {n}"
        title, info_title = f"Remove {what} and install everything", f"If you remove {what}"

    text = outcome_text(z.settled, z.settled_download, z.replaced)
    if going and z.supplier_changes:
        # The title names only what is removed.
        switching = len(z.supplier_changes)
        text += (
            f" {switching} of these updates {'comes' if switching == 1 else 'come'} "
            "from another supplier."
        )
    desktop = _desktop(z)
    if desktop:
        text += f" This removes {desktop}."
    command = _commands(z)
    named = [c for name in going for c in z.commands.get(name, [])]
    if named and not wanted:
        # On the card itself: it is the one thing somebody might miss.
        text += (
            f" The command{'' if len(named) == 1 else 's'} {names_text(named)} "
            f"{'goes' if len(named) == 1 else 'go'} too."
        )
    info = []
    if wanted:
        info.append(
            f"{names_text(wanted)} {'is' if len(wanted) == 1 else 'are'} removed, and "
            f"you can no longer use {_it(wanted)}."
            + (f" That includes {desktop}." if desktop else "")
        )
        unused = [name for name in going if name not in wanted]
        if unused:
            info.append(
                f"{names_text(unused)} {'goes' if len(unused) == 1 else 'go'} too. No "
                f"other software uses {_it(unused)}."
            )
    elif going:
        info.append(
            f"{names_text(going)} {'is' if n == 1 else 'are'} removed. No other "
            f"software on this computer uses {_it(going)}."
        )
    if command:
        info.append(command)
    if z.supplier_changes:
        names = z.supplier_changes
        info.append(
            f"{names_text(names)} {'comes' if len(names) == 1 else 'come'} from "
            "another supplier from now on. A program can lose features that way, "
            "such as support for some kinds of video."
        )
    _gone, updated, added = tally(z.settled, z.replaced)
    rest = updated + added
    if rest:
        updates = {1: "The update is", 2: "Both updates are"}.get(
            rest, f"All {rest} updates are"
        )
        info.append(f"{updates} installed, and you are not asked about this again.")
    if _about_suppliers(z):
        on = _behind(z)
        info.append(
            f"Choose this if you no longer want packages from "
            f"{names_text(on or list(z.suppliers))}"
            + (
                ", or if the same clash has come back for weeks."
                if on
                else ". If you do, switch that software source on again instead. Nothing "
                "has to change then."
            )
        )
    elif wanted or z.supplier_changes:
        info.append(
            "If you recently switched off a software source, switch it back on "
            "instead. Nothing has to change then."
        )
    info.append(
        "A snapshot is taken first. To undo the update, open Snapshots in the menu "
        "and go back to it."
        if snapshots_ok
        else "No snapshot is taken first, so the update cannot be undone that way."
    )
    return Option(Pick.EVERYTHING, title, text, suggested, info_title, tuple(info))


def _keep(z: ZypperResult, suggested: bool) -> Option:
    stake, held, kept = z.at_stake, z.held, z.kept or []
    wanted = z.still_wanted
    what = names_text(wanted, 2) if wanted else _it(stake)
    title = f"Keep {what} and install the rest"
    if not kept:
        title = f"Keep {what} and wait"
    text = outcome_text(kept, z.kept_download, z.replaced)
    if held:
        n, one = len(held), len(held) == 1
        if kept:
            others = "1 other stays" if one else f"{n} others stay"
        else:
            others = f"{count(n, 'package')} {'stays' if one else 'stay'}"
        first, _, download = text.partition(". ")
        text = f"{first.rstrip('.')}. {others} at the version you have."
        if download:
            text += f" {download}"
    stays = "stays, and works as it does" if len(stake) == 1 else "stay, and work as they do"
    info = [f"{names_text(stake)} {stays} now."]
    if kept:
        _gone, updated, added = tally(kept, z.replaced)
        info.append(
            f"{_counted(0, updated, added)}. None of the updates needs anything removed."
        )
    if held:
        one = len(held) == 1
        info.append(
            f"{count(len(held), 'package')} that {'goes' if one else 'go'} with "
            f"{_it(stake)} {'stays' if one else 'stay'} at the version you have, so "
            f"{'it gets' if one else 'they get'} no fixes for now."
        )
    on = _behind(z)
    if len(on) == 1 and _about_suppliers(z):
        info.append(f"When {on[0]} has caught up, everything is updated as usual.")
    info.append(
        "You are not asked about this again for a week. Updates that do not clash are "
        "still offered."
    )
    return Option(Pick.KEEP, title, text, suggested, f"If you keep {what}", tuple(info))


def suggestion(z: ZypperResult) -> Pick | None:
    """The recommended answer, or None when that is to wait."""
    if z.still_wanted or z.supplier_changes or vital(z.would_remove):
        return Pick.KEEP if z.kept is not None else None
    return Pick.EVERYTHING


WAITING_IS_BETTER = (
    "It is usually better to wait, so choose when to be reminded: a later update may "
    "not need this."
)


def before(z: ZypperResult, snapshots_ok: bool = True) -> Choice | None:
    """The choice for the clash in *z*, or None if there is none to offer.

    None as well when the check could not work out what the answers come to.
    Then only zypper's own question in the terminal is left. A choice without
    options means that waiting is all that can be recommended."""
    if not z.needs_decision or not z.settled:
        return None
    best = suggestion(z)
    options = []
    why = _why(z)
    if not vital(z.would_remove):
        options.append(_everything(z, snapshots_ok, best is Pick.EVERYTHING))
    if z.kept is not None and z.at_stake:
        options.append(_keep(z, best is Pick.KEEP))
        if best is Pick.KEEP:
            options.reverse()
    elif best is None and not (z.unasked and z.still_wanted and options):
        # Waiting does not bring back what no software source has any more.
        why += f" {WAITING_IS_BETTER}"
    return Choice(why, tuple(options))


# --------------------------------------------------------------------------- #
# the week after "keep"
# --------------------------------------------------------------------------- #


def apply_pause(z: ZypperResult, names: list[str]) -> ZypperResult:
    """*z* as it is shown while the user is keeping *names*.

    Only for the same clash: the same packages at stake. What can be installed
    without touching them is then an ordinary list of updates."""
    if not (names and z.needs_decision and z.kept is not None):
        return z
    if set(z.at_stake) != set(names):
        return z
    return replace(
        z,
        needs_decision=False,
        packages=list(z.kept),
        download_size=z.kept_download,
        space_diff=0,
        keeping=list(z.at_stake),
    )


def helper_options(z: ZypperResult, pick: Pick | None) -> list[str]:
    """What helper/run-update is told about a clash (its --keep=, …).

    The names are the ones the user was shown. The helper starts nothing if the
    answer would now do anything else to the packages on this computer."""
    keep = z.at_stake if pick is Pick.KEEP else z.keeping
    if keep:
        return ["--keep=" + ",".join(keep)]
    if pick is not Pick.EVERYTHING:
        return []
    options = ["--remove=" + ",".join(z.would_remove)]
    if z.supplier_changes:
        options.append("--switch=" + ",".join(z.supplier_changes))
    return options


def keeping_text(z: ZypperResult, until: str) -> str:
    held = len(z.held)
    waiting = f" {count(held, 'update')} {'waits' if held == 1 else 'wait'} for that." if held else ""
    return f"You are keeping {names_text(z.keeping)} until {until}.{waiting}"


CHOOSE_AGAIN = "Choose again"


# --------------------------------------------------------------------------- #
# questions of a running update
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Answer:
    label: str
    send: str
    suggested: bool = False
    # Whether it ends the update, which is then no failure.
    stops: bool = False


@dataclass(frozen=True)
class Card:
    title: str
    text: str
    answers: tuple[Answer, ...]
    # Whether the program's own words are worth reading before answering.
    show_words: bool = True


# In the list of clashing files, an installed package that stays as it is. This is
# the same in every language (measured in German).
_INSTALLED = re.compile(r"^\s*(\S+)-[^-\s]+-[^-\s]+ \(@System\)\s*$", re.MULTILINE)

_STOP = "Stop the update"
_NOTHING_YET = "Nothing has been installed yet."


def _in_the_way(words: str) -> str:
    """What to do about the installed packages in a list of clashing files."""
    names = list(dict.fromkeys(_INSTALLED.findall(words)))
    if not names:
        return ""
    it = _it(names)
    return (
        f" If this comes up again, {names_text(names)} may be left over from a software "
        f"source you no longer use. Clean up in the menu lists {it} then, and you can "
        f"remove {it} there."
    )


def during(question: Question, times: int = 1) -> Card | None:
    """What to show for *question*, or None if only the terminal will do.

    *times* counts how often this kind has come up in this update, this time
    included, since trying again for ever is no advice."""
    kind = question.kind
    first, second, third = by_number(1), by_number(2), by_number(3)
    if kind is Kind.KEY:
        return Card(
            "A software source has a new signing key",
            "The key is how this computer checks that updates really come from that "
            "source. Trust it only if you have just added the source yourself, or "
            "if the fingerprint below is the one on the source's own website. "
            "Without it, the update leaves that source out for now.",
            (
                Answer("Do not trust it", first, suggested=True),
                Answer("Trust this key", by_number(question.answers)),
            ),
        )
    if kind is Kind.UNVERIFIED:
        return Card(
            "A software source could not be verified",
            "What it sent has no valid signature, so nobody can say who made it. "
            "The update can go on without that source for now.",
            (
                Answer("Leave it out", second, suggested=True),
                Answer("Use it anyway", first),
            ),
        )
    if kind is Kind.LICENCE:
        return Card(
            "An update has a licence to agree to",
            f"The licence is below. If you do not agree, the update stops. {_NOTHING_YET}",
            (Answer("I agree", first), Answer("I do not agree", second, stops=True)),
        )
    if kind is Kind.DOWNLOAD:
        again = times <= 2
        return Card(
            "A download did not work",
            f"{_NOTHING_YET} "
            + (
                "This is often temporary, so try again first."
                if again
                else f"It has failed {times} times now. Stop here, and update again "
                "later."
            ),
            (
                Answer("Try again", second, suggested=again),
                Answer(_STOP, first, suggested=not again, stops=True),
            ),
        )
    if kind is Kind.DAMAGED:
        return Card(
            "A downloaded file is damaged",
            f"{_NOTHING_YET} The file is not what the software source says it should "
            "be. Throw it away. You can then try the download again.",
            (Answer("Throw it away", "", suggested=True),),
        )
    if kind is Kind.SAME_FILE:
        return Card(
            "Two packages contain the same file",
            f"{_NOTHING_YET} Going on would overwrite a file of one program with that "
            "of another, and the first may stop working. This is a mistake in the "
            "packages that a later update can put right, so stop here and update "
            f"again in a few days.{_in_the_way(question.words)}",
            (
                Answer(_STOP, second, suggested=True, stops=True),
                Answer("Overwrite and go on", first),
            ),
        )
    if kind is Kind.INSTALL:
        again = times <= 1
        return Card(
            "A package could not be installed",
            (
                "Try again first. "
                if again
                else "It did not work again. Skip this package: it stays at the "
                "version you have, and the rest is installed. "
            )
            + "Stopping now would leave old and new packages side by side.",
            (
                Answer("Try again", second, suggested=again),
                Answer("Skip this package", third, suggested=not again),
                Answer(_STOP, first, stops=True),
            ),
        )
    if kind is Kind.CLASH:
        return Card(
            "The updates have changed",
            f"{_NOTHING_YET} There is a clash that was not there when the list was "
            "made. Stop here, and the app looks for updates again and shows you the "
            "choice.",
            (Answer("Stop and look again", "", suggested=True, stops=True),),
            show_words=False,
        )
    if kind is Kind.FLATPAK:
        return Card(
            "Flatpak has a question",
            "Its own words are below. Answer yes to install the updates. If an app "
            "asks for a permission that you do not expect, answer no.",
            (Answer("Yes", "y", suggested=True), Answer("No", "n")),
        )
    if kind is Kind.FIRMWARE:
        return Card(
            "The firmware update has a question",
            "Its own words are below. There is no snapshot to go back to, so read "
            "them first. If they mention disk encryption, have your recovery key at "
            "hand. If you answer no, the update is offered again later.",
            (Answer("Yes", "y"), Answer("No", "n")),
        )
    return None
