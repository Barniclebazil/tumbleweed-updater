"""Packages that may as well go: unneeded ones and orphaned ones.

``zypper packages --unneeded`` names the packages zypper installed because
something else needed them, and that nothing needs now. It works without a
password, so the Clean up window calls :func:`find` itself.
``helper/remove-unneeded`` calls it again as root, and refuses any package that
is not in its own answer. Qt-free, because both import it.

``--orphaned`` names those that no active software source has. Somebody may
have installed one on purpose, so they are a group of their own.

Nobody can tell from here what a person uses. So everything that shows a sign
of being there for a person, or for something the package database cannot see,
goes in a second group with the reason beside it (:class:`Why`). See
docs/design/cleanup.md.
"""

from __future__ import annotations

import fcntl
import html
import os
import re
import signal
import subprocess
import termios
from dataclasses import dataclass, field, replace
from enum import Enum

from . import leftovers
from .repos import LOCKED_MESSAGE
from .sources import ZYPPER_EXIT_ZYPP_LOCKED, Action, parse_zypper_dup_xml


class Why(Enum):
    """The sign that a package may be wanted. The first that fits is given."""

    IN_MENU = "menu"
    COMMAND = "command"  # detail: the command
    SERVICE = "service"
    GOES_WITH = "goes with"  # detail: the staying package it belongs to
    ADDED_FOR = "added for"  # something that is no package, or is gone
    OTHER_FILES = "other files"
    NEEDED_BY = "needed by"  # detail: the doubtful package that uses it
    ADDED_TO = "added to"  # detail: the doubtful package it belongs to
    # Orphans only. The last two cannot be removed from here.
    NO_SOURCE = "no source"
    IN_USE = "in use"  # detail: a staying package that uses it
    SEVERAL = "several"  # versions, and a name does not say which


@dataclass(frozen=True)
class Item:
    name: str
    version: str = ""
    size: int = 0  # bytes on disk, as rpm records it
    summary: str = ""
    why: Why | None = None  # None: a plain leftover
    detail: str = ""
    # The other listed packages that use this one, directly. It can only go
    # together with them.
    used_by: frozenset[str] = frozenset()
    # For the last two reasons: the listed packages it is only there for. With
    # all of them gone, nothing speaks for it any more.
    kept_by: frozenset[str] = frozenset()
    commands: tuple[str, ...] = ()
    description: str = ""


@dataclass
class Found:
    leftovers: list[Item] = field(default_factory=list)
    doubtful: list[Item] = field(default_factory=list)
    # No active software source has these. Their reason is one of the last
    # three of Why.
    orphaned: list[Item] = field(default_factory=list)
    error: str | None = None

    @property
    def removable(self) -> list[Item]:
        orphans = [item for item in self.orphaned if item.why is Why.NO_SOURCE]
        return [*self.leftovers, *self.doubtful, *orphans]

    @property
    def names(self) -> set[str]:
        return {item.name for item in self.removable}


# What this app itself runs on. It may have been installed without a package
# (make install), and then nothing in the package database says so.
_THIS_APP = "tumbleweed-updater"
_THIS_APP_USES = (
    "python3-pyside6",
    "python3-pyte",
    "zypper",
    "snapper",
    "snapper-zypp-plugin",
    "polkit",
    "pkexec",
    "flatpak",
    "fwupd",
)

# As in leftovers.py: a [...] group repeats, "=" keeps the name on every line.
_EVERYTHING = (
    r"N\t%{NAME}\t%{VERSION}-%{RELEASE}\t%{SIZE}\t%{SUMMARY}\n"
    r"[P\t%{=NAME}\t%{PROVIDENAME}\n]"
    r"[F\t%{=NAME}\t%{FILEMODES:perms}\t%{FILENAMES}\n]"
    r"[S\t%{=NAME}\t%{SUPPLEMENTNAME}\n]"
    r"[U\t%{=NAME}\t%{REQUIRENAME}\n]"
    r"[U\t%{=NAME}\t%{RECOMMENDNAME}\n]"
)

_IN_MENU = re.compile(r"/usr/share/applications/.*\.desktop$")
_COMMAND = re.compile(r"/(usr/)?(local/)?(s?bin|games)/([^/]+)$")
_SERVICE = re.compile(
    r"/(etc|usr/lib)/systemd/(system|user)/.*\.(service|socket|timer|path)$"
    r"|/etc/(init\.d|xdg/autostart|cron\.[a-z]+)/."
    r"|/usr/share/dbus-1/(system-)?services/."
)
# Files that say nothing about whether the package is used: libraries that a
# program names in its own requirements, licences and documentation. Such a
# library has a version in its name, or is Haskell's, in a folder of its own. A
# plug-in is deliberately not here, nor are glibc's own (libnss_wins.so.2): a
# program looks for those while running, and no requirement says so.
_SAYS_NOTHING = re.compile(
    r"/(usr/)?lib(64)?/(glibc-hwcaps/[^/]+/)?(?!libnss_)[^/]+"
    r"(\.so\.\d[^/]*|-\d[\d.]*\.so)$"
    r"|/usr/lib(64)?/ghc-[^/]+/.*\.so$"
    r"|/usr/share/(licenses|doc|man|info|locale)/"
    r"|/usr/lib/\.build-id"
)


# The packager's own words about one package. They run over several lines, so
# each answer ends with a character that no description has. rpm does not read
# "\x1e" as an escape and has to be given the character itself.
_END = "\x1e"
_DESCRIPTION = r"%{NAME}\n%{DESCRIPTION}" + _END


@dataclass
class _System:
    """The installed packages, as far as sorting needs them."""

    items: dict[str, Item] = field(default_factory=dict)
    gives: dict[str, set[str]] = field(default_factory=dict)
    files: dict[str, list[str]] = field(default_factory=dict)
    belongs_to: dict[str, set[str]] = field(default_factory=dict)
    # Those of belongs_to that say so with a supplement, and what it says. It can
    # also name a device. The others are translations.
    supplements: dict[str, set[str]] = field(default_factory=dict)
    uses: dict[str, set[str]] = field(default_factory=dict)
    used_by: dict[str, set[str]] = field(default_factory=dict)
    # Installed in several versions at once, as kernels are. zypper has its own
    # way of clearing out old ones, and a name does not say which is meant.
    several: set[str] = field(default_factory=set)

    def companions(self, name: str) -> set[str]:
        """The installed packages *name* was added to go with."""
        return {
            giver
            for capability in self.belongs_to.get(name, ())
            for giver in self.gives.get(capability, ())
            if giver != name
        }

    def lost_its_reason(self, name: str, going: set[str]) -> bool | None:
        """Whether nothing *name* was added for is left once *going* are gone.

        "(a and b)" is lost if a goes, although b stays. None if it may be there
        for a device, or for a package that went earlier."""
        conditions = self.supplements.get(name)
        if not conditions:
            companions = self.companions(name)
            return companions <= going if companions else None

        def there(capability: str) -> bool:
            return bool(self.gives.get(capability))

        def still_there(capability: str) -> bool:
            return bool(self.gives.get(capability, set()) - going)

        return leftovers.lost(conditions, there, still_there)


def _read_system() -> _System | None:
    """Every installed package, or None if rpm gave no full answer."""
    text = leftovers._rpm("-qa", "--qf", _EVERYTHING)
    if not text:
        return None
    system = _System()
    needs: list[tuple[str, str]] = [(_THIS_APP, dep) for dep in _THIS_APP_USES]
    for line in text.splitlines():
        kind, _, rest = line.partition("\t")
        name, _, value = rest.partition("\t")
        if kind == "P":
            system.gives.setdefault(value, set()).add(name)
            if value.startswith("multiversion("):
                system.several.add(name)
            elif value.startswith("locale("):
                package, colon, _ = value.removeprefix("locale(").partition(":")
                if colon:
                    system.belongs_to.setdefault(name, set()).add(package)
        elif kind == "F":
            mode, _, path = value.partition("\t")
            system.gives.setdefault(path, set()).add(name)
            if not mode.startswith("d"):
                system.files.setdefault(name, []).append(path)
        elif kind == "S":
            system.supplements.setdefault(name, set()).add(value)
            system.belongs_to.setdefault(name, set()).update(leftovers.named_in(value))
        elif kind == "U":
            needs.append((name, value))
        elif kind == "N":
            if name in system.items:
                system.several.add(name)
            version, size, summary = (value.split("\t", 2) + ["", ""])[:3]
            system.items[name] = Item(
                name, version, int(size) if size.isdigit() else 0, summary
            )
            if name.endswith("-lang"):
                system.belongs_to.setdefault(name, set()).add(
                    name.removesuffix("-lang")
                )
    for user, dependency in needs:
        for capability in leftovers._capabilities(dependency):
            for giver in system.gives.get(capability, ()):
                if giver != user:
                    system.uses.setdefault(user, set()).add(giver)
                    system.used_by.setdefault(giver, set()).add(user)
    return system


def _list(option: str) -> tuple[list[str], str | None]:
    """Names from ``zypper packages <option>``, and an error message or None."""
    try:
        proc = subprocess.run(
            ["zypper", "--non-interactive", "--no-refresh", "packages", option],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=120,
            # The column headings are matched below, and they are translated.
            env={**os.environ, "LC_ALL": "C"},
        )
    except FileNotFoundError:
        return [], "zypper is not installed"
    except subprocess.TimeoutExpired:
        return [], "zypper timed out"
    except OSError as exc:
        return [], str(exc)
    if proc.returncode == ZYPPER_EXIT_ZYPP_LOCKED:
        return [], LOCKED_MESSAGE
    if proc.returncode != 0:
        said = (proc.stderr or proc.stdout).strip().splitlines()
        return [], said[-1] if said else f"zypper exited {proc.returncode}"

    names: list[str] = []
    column = None
    for line in proc.stdout.splitlines():
        cells = [cell.strip() for cell in line.split("|")]
        if column is None:
            if cells[0] == "S" and "Name" in cells:
                column = cells.index("Name")
        elif len(cells) > column and cells[0].startswith("i"):
            if cells[column] not in names:
                names.append(cells[column])
    return names, None


def _with_what_only_they_use(roots: set[str], system: _System) -> set[str]:
    """*roots*, and every package that is only there for one of them.

    zypper lists the top of each chain: ghc-pandoc, but not the two hundred
    packages that came with it. The rest would turn up one layer at a time.
    """
    auto = leftovers._auto_installed()

    def allowed(name: str) -> bool:
        return name in auto and name in system.items and name not in system.several

    found = {name for name in roots if allowed(name)}
    while True:
        more = {
            used
            for name in found
            for used in system.uses.get(name, ())
            if used not in found
            and allowed(used)
            and system.used_by[used] <= found
            and _came_along(used, found, system)
        }
        if not more:
            break
        found |= more
    # zypper and rpm's own records can disagree about a condition such as
    # "(a if b)". Whatever anything staying might use, stays.
    while True:
        used = {name for name in found if system.used_by.get(name, set()) - found}
        if not used:
            return found
        found -= used


def _came_along(name: str, going: set[str], system: _System) -> bool:
    """False if *name* was added to go with something that is staying, or with
    something that is no package, such as a piece of hardware."""
    if name not in system.belongs_to:
        return True
    return system.lost_its_reason(name, going) is True


def _commands(files: list[str]) -> list[str]:
    return sorted({m.group(4) for m in map(_COMMAND.match, files) if m})


def _sign_of_use(name: str, going: set[str], system: _System) -> tuple[Why, str] | None:
    """Why somebody may still want *name*, judged by what is in it."""
    files = system.files.get(name, [])
    if any(_IN_MENU.match(path) for path in files):
        return Why.IN_MENU, ""
    commands = _commands(files)
    if commands:
        # The one named like the package says most.
        return Why.COMMAND, name if name in commands else commands[0]
    if any(_SERVICE.match(path) for path in files):
        return Why.SERVICE, ""
    if name in system.belongs_to:
        lost = system.lost_its_reason(name, going)
        staying = system.companions(name) - going
        if staying and not lost:
            return Why.GOES_WITH, min(staying)
        if name in system.supplements and lost is None:
            return Why.ADDED_FOR, ""
    if any(not _SAYS_NOTHING.match(path) for path in files):
        return Why.OTHER_FILES, ""
    return None


def _sort(names: set[str], system: _System) -> tuple[list[Item], list[Item]]:
    """The plain leftovers and the doubtful ones, each in order of name."""
    reasons: dict[str, tuple[Why, str]] = {}
    for name in names:
        sign = _sign_of_use(name, names, system)
        if sign is not None:
            reasons[name] = sign
    # What a doubtful package needs has to stay as long as it does, and so does
    # what was added to go with it.
    waiting = sorted(reasons)
    while waiting:
        user = waiting.pop(0)
        for used in sorted(system.uses.get(user, set()) & names):
            if used not in reasons:
                reasons[used] = (Why.NEEDED_BY, user)
                waiting.append(used)
        for name in sorted(names - reasons.keys()):
            if user in system.companions(name):
                reasons[name] = (Why.ADDED_TO, user)
                waiting.append(name)

    plain, doubtful = [], []
    for name in sorted(names, key=str.lower):
        why, detail = reasons.get(name, (None, ""))
        used_by = frozenset(system.used_by.get(name, set()) & names)
        kept_by = {
            Why.NEEDED_BY: used_by,
            Why.ADDED_TO: frozenset(system.companions(name) & names),
        }.get(why, frozenset())
        item = replace(
            system.items[name],
            why=why,
            detail=detail,
            used_by=used_by,
            kept_by=kept_by,
        )
        (doubtful if why else plain).append(item)
    return plain, doubtful


def _sort_orphans(orphans: set[str], names: set[str], system: _System) -> list[Item]:
    """The orphans in order of name, each with whether it can go and why not.

    Unlike the others, an orphan may be used by something that is staying, and
    zypper would remove that along with it. *names* are the unneeded packages.
    """
    reasons = {
        name: (Why.SEVERAL, "") if name in system.several else (Why.NO_SOURCE, "")
        for name in orphans
    }
    while True:
        can_go = names | {n for n in orphans if reasons[n][0] is Why.NO_SOURCE}
        in_use = {
            name: (Why.IN_USE, min(system.used_by.get(name, set()) - can_go))
            for name in can_go & orphans
            if system.used_by.get(name, set()) - can_go
        }
        if not in_use:
            break
        reasons.update(in_use)
    return [
        replace(
            system.items[name],
            why=reasons[name][0],
            detail=reasons[name][1],
            used_by=frozenset(system.used_by.get(name, set()) & can_go),
        )
        for name in sorted(orphans, key=str.lower)
    ]


def _with_details(items: list[Item], system: _System) -> list[Item]:
    """*items* with what only a person reads. If rpm does not answer, the
    descriptions stay empty: nothing is decided by them."""
    names = [item.name for item in items]
    answer = leftovers._rpm("-q", "--qf", _DESCRIPTION, *names) if names else ""
    said = {}
    for entry in (answer or "").split(_END):
        name, _, description = entry.partition("\n")
        said[name] = description.strip()
    return [
        replace(
            item,
            commands=tuple(_commands(system.files.get(item.name, []))),
            description=said.get(item.name, ""),
        )
        for item in items
    ]


def find() -> Found:
    """What could be removed, sorted. Reads only."""
    roots, error = _list("--unneeded")
    if error:
        return Found(error=error)
    orphans, error = _list("--orphaned")
    if error:
        return Found(error=error)
    system = _read_system()
    if system is None:
        return Found(error="rpm could not list the installed packages")
    names = _with_what_only_they_use(set(roots), system)
    plain, doubtful = _sort(names, system)
    listed_once = {n for n in orphans if n in system.items and n not in names}
    orphaned = _sort_orphans(listed_once, names, system)
    return Found(*(_with_details(g, system) for g in (plain, doubtful, orphaned)))


# --------------------------------------------------------------------------- #
# removing (root)
# --------------------------------------------------------------------------- #

# Sentences for the window; privileged.is_plain() knows them.
LIST_CHANGED = (
    "The installed packages have changed since the list was made, so nothing "
    "was removed. Look at the new list and choose again."
)
WOULD_TAKE_MORE = (
    "Removing these would change other packages as well, so nothing was removed."
)
FAILURES = frozenset({LIST_CHANGED, WOULD_TAKE_MORE})

# --name: a package name only, never something a package provides.
# --no-clean-deps: zypper must not add packages of its own choosing.
_REMOVE = (
    *("zypper", "--no-refresh", "--xmlout"),
    *("rm", "--name", "--no-clean-deps", "--details"),
)


def _start(names: list[str]) -> tuple[subprocess.Popen, int]:
    """zypper, about to ask whether to remove *names*, and its terminal.

    zypper takes answers from its terminal and nowhere else. Without one, or
    with one that hangs up, it says "Cannot read input" and changes nothing.
    Its output comes through a pipe, so it stays XML.
    """
    terminal, its_end = os.openpty()

    def take_the_terminal() -> None:
        # Once it has started removing, losing this program must not stop it.
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        fcntl.ioctl(its_end, termios.TIOCSCTTY, 0)

    try:
        zypper = subprocess.Popen(
            [*_REMOVE, *names],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            pass_fds=(its_end,),
            # At least four characters in PAGER: see docs/design/updating.md.
            env={**os.environ, "LC_ALL": "C", "PAGER": "/usr/bin/cat"},
            start_new_session=True,
            preexec_fn=take_the_terminal,
        )
    except OSError:
        os.close(terminal)
        raise
    finally:
        os.close(its_end)
    return zypper, terminal


def _is_only(names: list[str], output: str) -> bool:
    """Whether zypper's summary is the removal of *names* and nothing else."""
    before_the_question = output[: output.rindex("<prompt")]
    plan = parse_zypper_dup_xml(before_the_question + "</stream>")
    return (
        not plan.error
        and all(p.action is Action.REMOVE for p in plan.packages)
        and sorted(p.name for p in plan.packages) == sorted(names)
    )


_MESSAGE = re.compile(r'<message type="(\w+)">(.*?)</message>', re.DOTALL)


def _reason(output: str) -> str:
    """What went wrong in zypper's and rpm's words, on one line, or "".

    rpm's own lines say most, and zypper passes them on as information. The
    parser in sources.py leaves errors out once there is a summary.
    """
    said = [
        html.unescape(text)
        for kind, text in _MESSAGE.findall(output)
        if kind == "error" or text.startswith("error:")
    ]
    return " ".join(" ".join(said).split())


def _still_installed(names: list[str]) -> list[str]:
    """Those of *names* rpm still has. All of them if it cannot say."""
    answer = leftovers._rpm("-qa", "--qf", r"%{NAME}\n")
    if answer is None:
        return names
    installed = set(answer.split())
    return [name for name in names if name in installed]


def remove(names: list[str]) -> str | None:
    """Remove exactly *names*. None on success, else a message.

    zypper removes whatever uses a package along with it: ghc-text took 110
    packages. So its summary is read when it asks whether to go on, and it gets
    a yes only if the summary is what was asked for. It holds the package lock
    from working the summary out to the end, so nothing can change in between.
    Needs root.
    """
    found = find()
    if found.error:
        return found.error
    if not names or len(set(names)) < len(names) or set(names) - found.names:
        return LIST_CHANGED
    try:
        zypper, terminal = _start(names)
    except FileNotFoundError:
        return "zypper is not installed"
    output = b""
    questions, agreed = 0, False
    try:
        # No time limit: stopping zypper could leave a package half gone.
        while chunk := os.read(zypper.stdout.fileno(), 65536):
            output += chunk
            if output.count(b"</prompt>") == questions:
                continue
            questions = output.count(b"</prompt>")
            if questions == 1 and _is_only(names, output.decode("utf-8", "replace")):
                agreed = True
                os.write(terminal, b"y\n")
            elif terminal >= 0:
                # Hanging up is the answer to anything else.
                os.close(terminal)
                terminal = -1
    finally:
        if terminal >= 0:
            os.close(terminal)
        zypper.stdout.close()
        code = zypper.wait()
    if questions and not agreed:
        return WOULD_TAKE_MORE
    if code == ZYPPER_EXIT_ZYPP_LOCKED:
        return LOCKED_MESSAGE
    # What is gone says more than the exit code, which is also non-zero for a
    # package whose own clean-up script complained.
    if not _still_installed(names):
        return None
    return _reason(output.decode("utf-8", "replace")) or f"zypper exited {code}"
