"""What the update screen says: its steps, its list and the lines between them.

Qt-free, so each state can be tested without a window. runview.py draws it, and
mainwindow.py decides when it is shown. choices.py has the words of the choice
itself and of the questions. The layout is the "Steps and list" design the user
picked on 26/12/2026 (docs/design/window.md).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum, auto

from .choices import Option, Pick, outcome_text, size_text, tally
from .follow import Stage, State
from .sources import Action, FirmwareUpdate, FlatpakRef, Package, ZypperResult
from .wording import RESTART_TO_FINISH, UP_TO_DATE, count, names_text


class Mode(Enum):
    CHOICE = auto()  # nothing has started: how to settle a clash
    RUNNING = auto()
    FINISHED = auto()
    STOPPED = auto()


class Mark(Enum):
    WAITING = auto()
    ASKING = auto()  # waiting for the user
    BUSY = auto()
    DONE = auto()
    STOPPED = auto()


@dataclass(frozen=True)
class Work:
    """What one update consists of."""

    packages: list[Package] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)
    download: int = 0
    # Whether the user holds something, and every package that stays for it.
    keeping: bool = False
    held: list[Package] = field(default_factory=list)
    flatpaks: list[FlatpakRef] = field(default_factory=list)
    firmware: list[FirmwareUpdate] = field(default_factory=list)
    system: bool = True
    # The answer to a clash, in the words of its card, or "" without one.
    choice: str = ""
    pick: Pick | None = None
    # Whether zypper's "Continue?" is put to the user.
    confirm: bool = False


def work(
    z: ZypperResult,
    option: Option | None,
    *,
    system: bool,
    confirm: bool,
    flatpaks: list[FlatpakRef],
    firmware: list[FirmwareUpdate],
) -> Work:
    """The update as it stands, with *option* chosen if there is a clash."""
    common = {"flatpaks": flatpaks, "firmware": firmware, "system": system}
    # Packages on hold stay on hold, also in an update of only the apps.
    keeping = bool(z.keeping)
    if not system:
        return Work(keeping=keeping, held=z.all_held if keeping else [], **common)
    if option is None:
        return Work(
            z.packages,
            z.replaced,
            z.download_size,
            keeping,
            z.all_held if keeping else [],
            confirm=confirm,
            **common,
        )
    keep = option.pick is Pick.KEEP
    return Work(
        (z.kept or []) if keep else z.settled,
        z.replaced,
        z.kept_download if keep else z.settled_download,
        keep,
        z.all_held if keep else [],
        choice=option.short,
        pick=option.pick,
        confirm=confirm,
        **common,
    )


# --------------------------------------------------------------------------- #
# the steps
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Step:
    stage: Stage | None  # None for "Your choice"
    name: str
    note: str
    mark: Mark


def seconds_text(n: int) -> str:
    if n < 60:
        return f"{n} s"
    minutes, rest = divmod(n, 60)
    return f"{minutes} min {rest} s" if rest else f"{minutes} min"


def _install_note(w: Work) -> str:
    gone, updated, added = tally(w.packages, w.replaced)
    n = gone + updated + added
    return count(n, "change") if gone else count(n, "package")


def steps(
    w: Work,
    mode: Mode,
    stage: Stage | None = None,
    seconds: Callable[[Stage], int] = lambda stage: 0,
    asking: bool = False,
    left_out: frozenset[Stage] = frozenset(),
) -> list[Step]:
    """The list on the left. Steps with nothing to do are left out.

    *stage* is where the update is, or where it stopped. *left_out* names the
    steps that an update which finished did not get to."""
    lines: list[tuple[Stage | None, str, str]] = []
    if w.choice or mode is Mode.CHOICE:
        lines.append((None, "Your choice", "" if mode is Mode.CHOICE else w.choice))
    if w.system:
        lines.append((Stage.READY, "Prepare", ""))
        if w.confirm:
            lines.append((Stage.CONFIRM, "Confirm", ""))
        if any(p.action is not Action.REMOVE for p in w.packages):
            size = size_text(w.download) if w.download else ""
            lines.append((Stage.DOWNLOAD, "Download", size))
        if w.packages:
            lines.append((Stage.INSTALL, "Install", _install_note(w)))
            lines.append((Stage.FINISH, "Finish", ""))
    if w.flatpaks:
        lines.append((Stage.FLATPAK, "Flatpak apps", count(len(w.flatpaks), "app")))
    if w.firmware:
        devices = names_text([u.device for u in w.firmware], 2)
        lines.append((Stage.FIRMWARE, "Firmware", devices))

    order = [None, *Stage]
    here = None if mode is Mode.CHOICE else stage or Stage.READY
    out = []
    for which, name, note in lines:
        if mode is Mode.FINISHED:
            mark = Mark.WAITING if which in left_out else Mark.DONE
        elif order.index(which) < order.index(here):
            mark = Mark.DONE
        elif which is not here:
            mark = Mark.WAITING
        elif mode is Mode.STOPPED:
            mark = Mark.STOPPED
        elif mode is Mode.CHOICE or asking:
            mark = Mark.ASKING
        else:
            mark = Mark.BUSY
        if mark is Mark.DONE and which in (Stage.READY, Stage.FINISH):
            note = seconds_text(seconds(which))
        elif mark is Mark.DONE and which is Stage.CONFIRM:
            note = "Confirmed"
        out.append(Step(which, name, note, mark))
    return out


# --------------------------------------------------------------------------- #
# the list
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Row:
    name: str
    version: str
    tooltip: str = ""
    # The package's place in Work.packages, for the ones zypper reports on.
    place: int | None = None
    # The step that updates it (runner.Step.kind), for the others.
    step: str = ""
    going: bool = False


@dataclass(frozen=True)
class Group:
    title: str
    rows: list[Row]


# What the groups are called before and after the update.
_REMOVED = ("To be removed", "Removed")
_KINDS = (
    (("To be downgraded", "Downgraded"), (Action.DOWNGRADE,)),
    (("To be installed", "Installed"), (Action.INSTALL,)),
    (
        ("To be updated", "Updated"),
        (Action.UPGRADE, Action.CHANGE_ARCH, Action.REINSTALL),
    ),
)


def _package_row(p: Package, place: int | None) -> Row:
    going = p.action is Action.REMOVE
    lines = []
    if p.old_version:
        lines.append(f"Installed: {p.old_version}")
    if p.new_version and place is not None:
        lines.append(f"New: {p.new_version}")
    shown = p.old_version if going or place is None else p.new_version
    return Row(p.name, shown, "\n".join(lines), place, going=going)


def groups(w: Work, *, done: bool = False) -> list[Group]:
    """The list on the right, removals first: a package going away is the one
    thing in it worth stopping for. *done* once everything in it has happened."""
    placed = list(enumerate(w.packages))
    going = [(i, p) for i, p in placed if p.action is Action.REMOVE]
    kinds = [
        (_REMOVED[done], [(i, p) for i, p in going if p.name not in w.replaced]),
        ("Replaced by a new package", [(i, p) for i, p in going if p.name in w.replaced]),
    ]
    kinds += [(t[done], [(i, p) for i, p in placed if p.action in a]) for t, a in _KINDS]
    out = [
        Group(f"{title} ({len(found)})", [_package_row(p, i) for i, p in found])
        for title, found in kinds
        if found
    ]
    if w.flatpaks:
        rows = [
            Row(
                r.ref_id,
                r.version or "newer version",
                f"Installed {'for all users' if r.installation == 'system' else 'for you'}"
                f", from {r.origin}",
                step=f"flatpak-{r.installation}",
            )
            for r in w.flatpaks
        ]
        out.append(Group(f"Flatpak apps ({len(rows)})", rows))
    if w.firmware:
        rows = [
            Row(u.device, u.version, f"Installed: {u.installed}", step="firmware")
            for u in w.firmware
        ]
        out.append(Group(f"Firmware ({len(rows)})", rows))
    if w.held:
        out.append(
            Group(
                f"Held at the currently installed version ({len(w.held)})",
                [_package_row(p, None) for p in w.held],
            )
        )
    return out


# What the last column says of a package.
_STATES = {
    State.WAITING: ("Waiting", "Waiting"),
    State.DOWNLOADED: ("Downloaded", "Waiting"),
    State.BUSY: ("Installing", "Removing"),
    State.DONE: ("Installed", "Removed"),
    State.SKIPPED: ("Left out", "Left out"),
}
# Every word that row_state() has, so the list can keep room for the longest.
STATE_WORDS = (
    *(word for pair in _STATES.values() for word in pair),
    *("Held", "Not done", "Not finished", "Not updated", "See terminal", "Updating"),
)


def row_state(
    row: Row,
    packages: list[State],
    step: str,
    succeeded: set[str],
    replies: dict[str, set[str]],
    *,
    ended: bool = False,
) -> tuple[State | None, str]:
    """How far *row* has got, and the word for it. *step* is the one running.

    The state is None for a package that the update leaves as it is."""
    if row.place is not None:
        state = packages[row.place] if row.place < len(packages) else State.WAITING
        if "zypper" in succeeded and state is not State.SKIPPED:
            # A package that is replaced goes without a line of its own.
            state = State.DONE
        elif ended and state is not State.DONE:
            word = "Not finished" if state is State.BUSY else "Not done"
            return State.SKIPPED, "Left out" if state is State.SKIPPED else word
        return state, _STATES[state][row.going]
    if not row.step:
        return None, "Held"
    if row.step in succeeded:
        said = replies.get(row.step, set())
        if said == {"n"}:
            return State.SKIPPED, "Not updated"
        # fwupdmgr asks about one device at a time and does not say which.
        if "n" in said:
            return State.SKIPPED, "See terminal"
        return State.DONE, "Installed"
    if ended:
        return State.SKIPPED, "Not done"
    return (State.BUSY, "Updating") if row.step == step else (State.WAITING, "Waiting")


# --------------------------------------------------------------------------- #
# what is happening now
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Now:
    title: str
    # 0 to 1, or None for a bar that only moves.
    share: float | None = None
    left: str = ""
    right: str = ""


TITLES = {
    Stage.READY: "Preparing",
    Stage.CONFIRM: "Ready to install",
    Stage.DOWNLOAD: "Downloading",
    Stage.INSTALL: "Installing",
    Stage.FINISH: "Finishing",
    Stage.FLATPAK: "Updating Flatpak apps",
    Stage.FIRMWARE: "Updating firmware",
}

# The helper's own headings, by how they begin, and what the screen makes of
# them. The rest are for the terminal.
_DOING = (
    ("Testing how fast", "Testing how fast the download servers are"),
    ("The fastest download server", "Checking for new versions"),
    ("Checking for new versions", "Checking for new versions"),
    ("A download timed out", "Checking for new versions"),
    ("Waiting for the package lock", "Waiting for another program to finish"),
    ("Still waiting", "Waiting for another program to finish"),
    ("Working out the update", "Working out the update"),
)


def now(
    stage: Stage | None,
    *,
    doing: str = "",
    got: int = 0,
    need: int = 0,
    speed: int = 0,
    done: int = 0,
    total: int = 0,
    package: Package | None = None,
    flatpak: float | None = None,
    flatpaks: list[FlatpakRef] | None = None,
) -> Now:
    """The lines above the list while an update runs."""
    title = TITLES.get(stage, "Updating")
    if stage is Stage.READY:
        said = next((text for start, text in _DOING if doing.startswith(start)), "")
        return Now(title, None, said)
    if stage is Stage.DOWNLOAD:
        if need:
            pace = f"{size_text(speed)} a second" if speed else ""
            return Now(title, got / need, f"{_part_of(got, need)}", pace)
        if total:
            return Now(title, done / total, f"{done} of {count(total, 'package')}")
        return Now(title)
    if stage is Stage.INSTALL:
        what = ""
        if package is not None:
            verb = "Removing" if package.action is Action.REMOVE else "Installing"
            what = f"{verb} {package.name}"
        share = max(done - 1, 0) / total if total else None
        return Now(title, share, what, f"{done} of {total}" if total else "")
    if stage is Stage.FINISH:
        return Now(title, None, "Running the packages' set-up scripts and cleaning up")
    if stage is Stage.FLATPAK:
        return Now(title, flatpak, names_text([r.ref_id for r in flatpaks or []] or [""], 2))
    if stage is Stage.FIRMWARE:
        return Now(title, None, "Keep the computer switched on. This step cannot be stopped.")
    return Now(title)


def _part_of(got: int, need: int) -> str:
    """ "11.5 of 19.1 MB": one unit, that of the whole."""
    whole = size_text(need)
    number, _, unit = whole.partition(" ")
    if unit == "kB":
        return f"{round(got / 1000)} of {whole}"
    scale = 1_000_000 if unit == "MB" else 1_000_000_000
    return f"{got / scale:.1f} of {number} {unit}"


def confirm_text(w: Work) -> str:
    """The summary on the Confirm screen."""
    text = outcome_text(w.packages, w.download, w.replaced)
    later = []
    if w.flatpaks:
        later.append(count(len(w.flatpaks), "Flatpak app"))
    if w.firmware:
        later.append("the firmware")
    if later:
        one = later == ["1 Flatpak app"] or later == ["the firmware"]
        text += (
            f" After that, {' and '.join(later)} {'is' if one else 'are'} updated, and "
            "you are asked about that separately."
        )
    return text


# --------------------------------------------------------------------------- #
# headlines
# --------------------------------------------------------------------------- #

CHOSEN_INSTALLED = "The updates you chose are installed"


def running_headline(
    minutes: int, *, asking: bool = False, confirming: bool = False
) -> tuple[str, str]:
    """*minutes* since it started. *confirming* when there is an Install button."""
    if confirming:
        return TITLES[Stage.CONFIRM], "Nothing is installed until you press Install"
    if asking:
        return "The update needs an answer", "It continues when you have answered"
    ago = f"{minutes} min ago" if minutes else "less than a minute ago"
    return "Updating your computer", f"Started {ago}"


def finished_headline(
    w: Work,
    *,
    seconds: int,
    restart: bool,
    left: int = 0,
    skipped: list[str] | None = None,
    declined: bool = False,
) -> tuple[str, str]:
    """*left* counts the updates that were on offer and not part of this one."""
    partly = bool(w.keeping or skipped or left or declined)
    if restart:
        headline = RESTART_TO_FINISH
    else:
        headline = CHOSEN_INSTALLED if partly else UP_TO_DATE
    if skipped:
        stay = "stays" if len(skipped) == 1 else "stay"
        return headline, (
            f"All updates were installed except {names_text(skipped)}, which {stay} at "
            "the currently installed version."
        )
    if not partly:
        return headline, f"All updates were installed in {seconds_text(seconds)}."
    if declined:
        return headline, "The list shows what was left out."
    parts = []
    if w.packages:
        parts.append(count(len(w.packages), "package"))
    if w.flatpaks:
        parts.append(count(len(w.flatpaks), "app"))
    if w.firmware:
        parts.append("the firmware")
    one = len(parts) == 1 and parts[0].startswith(("1 ", "the "))
    said = (
        f"{names_text(parts)} {'was' if one else 'were'} installed."
        if parts
        else "There was nothing to install."
    )
    said = said[0].upper() + said[1:]
    if w.held:
        stay = "stays" if len(w.held) == 1 else "stay"
        said += (
            f" {count(len(w.held), 'package')} {stay} at the currently installed version."
        )
    return headline, said


def finished_notes(*, script_failed: bool, notes: bool) -> str:
    said = []
    if script_failed:
        said.append(
            "The updates are installed, but the set-up script of one package reported "
            "an error. "
            "The terminal shows which one."
        )
    if notes:
        said.append("Some packages have a note for you. It is in the terminal.")
    return "\n".join(said)


def stopped_headline(
    *, nothing: bool, system_done: bool, stopped: bool
) -> tuple[str, str]:
    """*stopped* if the user did that, *nothing* if nothing was installed."""
    if nothing:
        below = "Nothing on this computer has changed"
    elif system_done:
        below = "The system packages are installed"
    else:
        below = "Some of the updates may be installed"
    return "The update was stopped" if stopped else "The update did not finish", below
