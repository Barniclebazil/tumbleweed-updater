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
from .wording import (
    WAIT_FIRST,
    _it,
    _requires_removing,
    _why_it_is_here,
    _why_it_matters,
    count,
    names_text,
)

SUGGESTED = "Suggested"

# How long the same clash is left alone once the user has chosen to keep.
PAUSE_DAYS = 7


class Pick(Enum):
    EVERYTHING = "everything"  # remove, or change vendor, and install all updates
    KEEP = "keep"


@dataclass(frozen=True)
class Option:
    pick: Pick
    title: str
    # The first half of the title, for the list of steps.
    short: str
    text: str
    suggested: bool
    # What the (i) button opens.
    info_title: str
    info: tuple[str, ...]


@dataclass(frozen=True)
class Choice:
    why: str
    options: tuple[Option, ...]
    # Whether to wait first, and what to do if not. Only for the screen with the
    # options on it: the reason is shown elsewhere too.
    advice: str = ""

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


def _installed(updated: int, added: int, every: bool) -> str:
    """ "All 79 updates and 1 new package are installed" """
    parts = []
    if updated:
        both = {1: "The update", 2: "Both updates"}.get(updated, f"All {updated} updates")
        parts.append(both if every else count(updated, "update"))
    if added:
        parts.append(count(added, "new package"))
    return f"{' and '.join(parts)} {'is' if updated + added == 1 else 'are'} installed"


def _changes_text(
    packages: list[Package], replaced: Sequence[str] = (), every: bool = False
) -> str:
    """ "38 updates and 1 new package are installed, and 2 packages are removed." """
    gone, updated, added = tally(packages, replaced)
    removed = f"{count(gone, 'package')} {'is' if gone == 1 else 'are'} removed"
    if not (updated or added):
        return f"{removed}." if gone else "No updates are installed."
    joint = ", and" if updated and added else " and"
    return (
        f"{_installed(updated, added, every)}{joint} "
        f"{removed if gone else 'nothing is removed'}."
    )


def _download_text(n: int) -> str:
    return f" {size_text(n)} to download." if n else ""


def outcome_text(
    packages: list[Package], download: int, replaced: Sequence[str] = ()
) -> str:
    """ "38 updates are installed and 2 packages are removed. 19.1 MB to download." """
    return _changes_text(packages, replaced) + _download_text(download)


def _subject(names: list[str]) -> str:
    """The packages a conflict is about, as the titles have them."""
    return {1: names[0], 2: "both packages"}.get(len(names), f"{len(names)} packages")


def _all_updates(z: ZypperResult) -> str:
    updated = tally(z.settled, z.replaced)[1]
    few = {0: "all updates", 1: "this update", 2: "both updates"}
    return few.get(updated, f"all {updated} updates")


def _from_and_to(z: ZypperResult) -> str:
    """ ", from Packman to openSUSE", or "" where that is not known."""
    return ", from {} to {}".format(*z.vendor_change) if len(z.vendor_change) == 2 else ""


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
    """Why packages from Packman and the like conflict, and what helps, or ""."""
    if not z.suppliers or not (z.still_wanted or z.supplier_changes):
        return ""
    names, on = names_text(list(z.suppliers)), _behind(z)
    if len(on) > 1:
        return (
            f"Some of these packages come from {names}. Each has its own codecs and "
            "its own VLC, and they often conflict, so it is better to use only one of "
            "these software sources."
        )
    if on:
        return (
            f"Some of these packages come from {on[0]}, which is often a few days "
            "behind openSUSE."
        )
    return (
        f"Some of these packages come from {names}, but that software source is not "
        "switched on, so they get no updates. If you still want them, switch it on "
        "again. If not, install all updates."
    )


def _why(z: ZypperResult) -> str:
    going, wanted = z.would_remove, z.still_wanted
    unused = [name for name in going if name not in wanted]
    updates = _all_updates(z)
    parts = []
    if wanted:
        them = names_text(wanted)
        if unused and vital(going):
            them = f"{len(going)} packages, including {them}"
        parts.append(f"{_requires_removing(z, them, updates)} {_why_it_matters(wanted)}")
        if desktop := _desktop(z):
            parts.append(f"That includes {desktop}.")
        if unused and not vital(going):
            parts.append(
                f"{names_text(unused)} would be removed too. No other installed package "
                f"needs {_it(unused)}."
            )
    elif going:
        them = names_text(going)
        if len(going) > 1:
            them = f"{count(len(going), 'package')}: {them}"
        parts.append(
            f"{_requires_removing(z, them, updates)} "
            f"{'It' if len(going) == 1 else 'They'} {_why_it_is_here(going)}"
        )
    about = _about_suppliers(z)
    # With Packman the next sentences say why, and the answers name the packages.
    if z.supplier_changes and not (parts and about):
        changing = "The updates also require" if parts else f"Installing {updates} requires"
        parts.append(
            f"{changing} changing the vendor of {names_text(z.supplier_changes)}"
            f"{_from_and_to(z)}."
        )
    if not parts:
        parts.append("Some of these updates conflict with installed packages.")
    if about:
        parts.append(about)
    elif z.unasked and wanted:
        parts.append(
            f"No software source has {names_text(wanted)} any more, so this conflict "
            f"comes back with later updates until you remove {_it(wanted)}."
        )
    if needed := vital(going):
        if all(name in OWN for name in needed):
            reason = f"This app cannot run without {names_text(needed)}"
        else:
            reason = f"This computer needs {names_text(needed)} to start or to be updated"
        parts.append(f"{reason}, so removing {_it(needed)} is not offered.")
    return " ".join(parts)


def _commands(z: ZypperResult) -> list[str]:
    """The commands in the packages that would be removed."""
    return [c for name in z.would_remove for c in z.commands.get(name, [])]


def _everything(z: ZypperResult, snapshots_ok: bool, suggested: bool) -> Option:
    going, wanted, changing = z.would_remove, z.still_wanted, z.supplier_changes
    if going:
        short = f"Remove {_subject(going)}"
        info_title = f"If you remove {_subject(going)}"
    else:
        short = "Change vendor" if changing else "Install all updates"
        info_title = "If you install all updates"
    title = f"{short} and install all updates" if going or changing else short

    text = _changes_text(z.settled, z.replaced, every=True)
    if changing:
        text += (
            f" {count(len(changing), 'package')} "
            f"{'changes' if len(changing) == 1 else 'change'} vendor{_from_and_to(z)}."
        )
    desktop, commands = _desktop(z), _commands(z)
    if desktop:
        text += f" This removes {desktop}."
    if commands and not wanted:
        # On the card itself: it is the one thing somebody might miss.
        text += (
            f" This also removes the command{'' if len(commands) == 1 else 's'} "
            f"{names_text(commands)}."
        )
    text += _download_text(z.settled_download)

    info = []
    unused = [name for name in going if name not in wanted]
    if wanted:
        info.append(
            f"{names_text(wanted)} {'is' if len(wanted) == 1 else 'are'} removed, and "
            f"you can no longer use {_it(wanted)}."
            + (f" That includes {desktop}." if desktop else "")
        )
    if unused:
        info.append(
            f"{names_text(unused)} {'is' if len(unused) == 1 else 'are'} removed"
            f"{' too' if wanted else ''}. No other installed package needs {_it(unused)}."
        )
    if commands:
        one = len(commands) == 1
        info.append(
            f"The command{'' if one else 's'} {names_text(commands)} "
            f"{'is' if one else 'are'} removed with {_it(going)}. "
            f"{'It is' if one else 'They are'} used by typing "
            f"{'it' if one else 'them'} in a terminal or a script."
        )
    if changing:
        info.append(
            f"{names_text(changing)} {'changes' if len(changing) == 1 else 'change'} "
            f"vendor{_from_and_to(z)}. The vendor is whoever built the package. A "
            "program can lose features that way, such as support for some video formats."
        )
    _gone, updated, added = tally(z.settled, z.replaced)
    if updated or added:
        info.append(
            f"{_installed(updated, added, every=True)}, and you are not asked about this "
            "conflict again."
        )
    if _about_suppliers(z):
        on = _behind(z)
        info.append(
            f"Choose this if you no longer want packages from "
            f"{names_text(on or list(z.suppliers))}"
            + (
                ", or if the same conflict has come back for weeks."
                if on
                else ". If you do want them, switch that software source on again "
                "instead. That may resolve the conflict."
            )
        )
    elif wanted or changing:
        info.append(
            "If you recently switched off a software source, switch it back on "
            "instead. That may resolve the conflict."
        )
    info.append(
        "A snapshot is taken first. To undo the update, open Snapshots in the menu "
        "and roll back to it."
        if snapshots_ok
        else "No snapshot is taken first, so the update cannot be undone that way."
    )
    return Option(
        Pick.EVERYTHING, title, short, text, suggested, info_title, tuple(info)
    )


def _keep(z: ZypperResult, suggested: bool) -> Option:
    kept = z.kept or []
    # The titles of both cards name the same packages. Those that would only
    # change vendor are held as well, and are among the others.
    named = z.would_remove or z.at_stake
    what, one = _subject(named), len(named) == 1
    short = f"Hold {what}"
    title = f"{short} and {'install the other updates' if kept else 'wait'}"

    others = len(z.at_stake) + len(z.held) - len(named)
    if len(named) > 2:
        staying = f"{len(named) + others} packages stay"
    else:
        first = what if one else "Both packages"
        more = f" and {count(others, 'other')}" if others else ""
        staying = f"{first}{more} {'stays' if one and not others else 'stay'}"
    text = (
        f"{_changes_text(kept, z.replaced, z.holds_nothing_back)} {staying} at the "
        f"currently installed version for now.{_download_text(z.kept_download)}"
    )

    works = "stays installed and works as it does" if one else "stay installed and work as they do"
    info = [f"{names_text(named)} {works} now."]
    if others:
        info.append(
            f"{count(others, 'other package')} also "
            f"{'stays' if others == 1 else 'stay'} at the currently installed version, "
            f"so {'it gets' if others == 1 else 'they get'} no fixes for now."
        )
    info.append(
        "The hold lasts for up to a week. It ends as soon as a check finds that the "
        "conflict is resolved, and the update is then offered as usual. If the "
        "conflict is still there after a week, the app asks again."
    )
    info.append("Updates that do not conflict are still offered in the meantime.")
    return Option(
        Pick.KEEP, title, short, text, suggested, f"If you hold {what}", tuple(info)
    )


def suggestion(z: ZypperResult) -> Pick | None:
    """The recommended answer, or None when that is to wait."""
    if z.still_wanted or z.supplier_changes or vital(z.would_remove):
        return Pick.KEEP if z.kept is not None else None
    return Pick.EVERYTHING


def _advice(z: ZypperResult, options: int) -> str:
    """Wait first, where that can help, and what to do otherwise."""
    if not options:
        return f"{WAIT_FIRST} Choose when to be reminded."
    which = "choose one of the options below" if options > 1 else "select the option below"
    if _about_suppliers(z):
        on = _behind(z)
        if len(on) != 1:
            # Switched off, or two that conflict with each other: the reason says
            # what helps, and time does not.
            return f"To proceed, {which}."
        wait = (
            "It is usually best to wait a few days and check again, since a conflict "
            f"like this often resolves itself once {on[0]} has caught up."
        )
    elif z.unasked and z.still_wanted:
        # Waiting does not bring back what no software source has any more.
        return f"To proceed, {which}."
    else:
        wait = WAIT_FIRST
    return f"{wait} If you want to proceed now, {which}."


def before(z: ZypperResult, snapshots_ok: bool = True) -> Choice | None:
    """The choice for the clash in *z*, or None if there is none to offer.

    None as well when the check could not work out what the answers come to.
    Then only zypper's own question in the terminal is left. A choice without
    options means that waiting is all that can be recommended."""
    if not z.needs_decision or not z.settled:
        return None
    best = suggestion(z)
    options = []
    if not vital(z.would_remove):
        options.append(_everything(z, snapshots_ok, best is Pick.EVERYTHING))
    if z.kept is not None and z.at_stake:
        options.append(_keep(z, best is Pick.KEEP))
        if best is Pick.KEEP:
            options.reverse()
    return Choice(_why(z), tuple(options), _advice(z, len(options)))


# --------------------------------------------------------------------------- #
# the week after "keep"
# --------------------------------------------------------------------------- #


def same_clash(z: ZypperResult, names: list[str]) -> bool:
    """Whether the question in *z* is one the user answered by keeping *names*.

    It is about the packages still in use. A library that nothing uses may join
    them with any update, and one of them may be settled: neither is a new
    question. With none in use left, holding has lost its reason, unless it was
    about these unused ones from the start."""
    in_use = {*z.still_wanted, *z.supplier_changes}
    return in_use <= set(names) if in_use else set(z.at_stake) == set(names)


def apply_pause(z: ZypperResult, names: list[str]) -> ZypperResult:
    """*z* as it is shown while the user is keeping *names*.

    Only for the same clash. What can be installed without touching the packages
    at stake is then an ordinary list of updates."""
    if not (names and z.needs_decision and z.kept is not None):
        return z
    if not same_clash(z, names):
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
    one, held = len(z.keeping) == 1, len(z.held)
    others = ""
    if held:
        others = (
            f" {count(held, 'other update')} {'is' if held == 1 else 'are'} held back "
            f"with {_it(z.keeping)}."
        )
    return (
        f"{names_text(z.keeping)} {'is' if one else 'are'} held at the currently "
        f"installed version until {until}.{others}"
    )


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
                Answer("Reject the key", first, suggested=True),
                Answer("Always trust this key", by_number(question.answers)),
            ),
        )
    if kind is Kind.UNVERIFIED:
        return Card(
            "A software source could not be verified",
            "The data from it has no valid signature, so its origin cannot be "
            "confirmed. The update can continue without that source for now.",
            (
                Answer("Leave it out", second, suggested=True),
                Answer("Use it anyway", first),
            ),
        )
    if kind is Kind.LICENCE:
        return Card(
            "An update has a licence agreement",
            f"The licence is below. If you do not agree, the update stops. {_NOTHING_YET}",
            (Answer("I agree", first), Answer("I do not agree", second, stops=True)),
        )
    if kind is Kind.DOWNLOAD:
        again = times <= 2
        return Card(
            "A package could not be downloaded",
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
            f"{_NOTHING_YET} The file does not match the checksum from the software "
            "source. Discard it. You can then try the download again.",
            (Answer("Discard the file", "", suggested=True),),
        )
    if kind is Kind.SAME_FILE:
        return Card(
            "Two packages contain the same file",
            f"{_NOTHING_YET} Continuing would overwrite a file of one package with that "
            "of another, and the first may stop working. This is a fault in the "
            "packages that a later update can correct, so stop here and update "
            f"again in a few days.{_in_the_way(question.words)}",
            (
                Answer(_STOP, second, suggested=True, stops=True),
                Answer("Overwrite and continue", first),
            ),
        )
    if kind is Kind.INSTALL:
        again = times <= 1
        return Card(
            "A package could not be installed",
            (
                "Try again first. "
                if again
                else "It failed again. Skip this package: it is not updated for now, "
                "and the other updates are installed. "
            )
            + "Stopping now would leave the system only partly updated.",
            (
                Answer("Try again", second, suggested=again),
                Answer("Skip this package", third, suggested=not again),
                Answer(_STOP, first, stops=True),
            ),
        )
    if kind is Kind.CLASH:
        return Card(
            "The updates have changed",
            f"{_NOTHING_YET} There is a conflict that was not there when the list was "
            "made. Stop here, and the app checks for updates again and shows you the "
            "choice.",
            (Answer("Stop and check again", "", suggested=True, stops=True),),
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
            "Its own words are below. There is no snapshot to roll back to, so read "
            "them first. If they mention disk encryption, have your recovery key at "
            "hand. If you answer no, the update is offered again later.",
            (Answer("Yes", "y"), Answer("No", "n")),
        )
    return None
