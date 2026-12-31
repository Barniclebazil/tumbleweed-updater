"""Which of the packages an update would remove are still wanted.

When zypper can only install everything by removing something, the window says
whether that matters: a library left behind by a program that no longer needs
it, or a program somebody uses. Asked by ``helper/check`` (as root) about the
packages a trial run would remove. Qt-free, reads only, changes nothing.

It errs towards "wanted". Calling a leftover wanted costs the user a wait;
the other way round could cost them a program. But an update that takes out an
old library is an ordinary one, and nearly every larger update does. A question
about that is a false alarm: see docs/design/choices.md, section 2.7.
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import tempfile
from collections.abc import Callable, Collection, Iterable

# zypper's own list of the packages it installed because something else needed
# them, one name to a line. Any other package was asked for by name.
AUTO_INSTALLED = "/var/lib/zypp/AutoInstalled"

# rpm repeats a [...] group once per entry and leaves it out when there are
# none. "=" keeps the package's name on every one of those lines.
_WHAT_THEY_GIVE = (
    r"[P\t%{=NAME}\t%{PROVIDENAME}\n]"
    r"[F\t%{=NAME}\t%{FILENAMES}\n]"
    r"[S\t%{=NAME}\t%{SUPPLEMENTNAME}\n]"
)
_WHAT_OTHERS_USE = (
    r"[%{=NAME}\t%{REQUIRENAME}\n][%{=NAME}\t%{RECOMMENDNAME}\n]"
)
_WHO_PROVIDES = r"[%{=NAME}\t%{PROVIDENAME}\n]"

# A copy of a library made for newer processors. The library itself is in
# another package, so without the copy a program is slower at most.
_FASTER_COPY = re.compile(r"/usr/lib(64)?/glibc-hwcaps/")
_ONLY_TEXT = re.compile(r"/usr/share/(licenses|doc|man)(/|$)|/usr/lib/\.build-id(/|$)")

_ALL, _ANY = frozenset({"and", "with"}), frozenset({"or"})
_OPERATORS = _ALL | _ANY | {"if", "unless", "else", "without"}

# The lines of "zypper info": "Requires       : [2]" and then one to a line.
_HEADING = re.compile(r"([A-Z][A-Za-z ]*?) *: ?(.*)$")
_COUNT = re.compile(r"\[\d+\]")
_ASKS = ("Requires", "Recommends")

# A program somebody can start by typing its name.
_COMMAND = re.compile(r"/(usr/)?(local/)?(s?bin|games)/[^/]+$")


def _rpm(*args: str) -> str | None:
    """rpm's output, or None if there is none to rely on.

    A failed "-qa" may have stopped part way, and a package missing from it
    would look like one that uses nothing. "-q" also fails when one of the
    names is not installed, which still_wanted() sees for itself."""
    try:
        done = subprocess.run(
            ["rpm", *args],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=60,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return None if done.returncode and args[0] == "-qa" else done.stdout


def _auto_installed() -> set[str]:
    try:
        with open(AUTO_INSTALLED, encoding="utf-8", errors="replace") as fh:
            return {line.strip() for line in fh if not line.startswith("#")}
    except OSError:
        return set()


def _capabilities(dependency: str) -> set[str]:
    """What a dependency names. A conditional one, "(a if b)", names several."""
    if not dependency.startswith("("):
        return {dependency}
    names = set()
    for word in dependency.split():
        # Brackets belong to the condition or to the name, "pkgconfig(x)".
        word = word.lstrip("(")
        while word.count(")") > word.count("("):
            word = word[:-1]
        names.add(word)
    return names


def _split(condition: str) -> tuple[list[str], list[str]]:
    """The terms of "(a = 1 and (b or c))" and the words between them."""
    terms, words, depth = [""], [], 0
    for word in condition[1:-1].split():
        if depth == 0 and word in _OPERATORS:
            words.append(word)
            terms.append("")
            continue
        depth += word.count("(") - word.count(")")
        terms[-1] = f"{terms[-1]} {word}".strip()
    return terms, words


def holds(condition: str, there: Callable[[str], bool]) -> bool:
    """Whether what *condition* names is *there*. Versions are left aside.

    "packageand(a:b)" is the old way to say "(a and b)"."""
    if condition.startswith("packageand(") and condition.endswith(")"):
        return all(map(there, named_in(condition)))
    if not condition.startswith("("):
        return there(condition.split(" ", 1)[0])
    terms, words = _split(condition)
    is_so = [bool(term) and holds(term, there) for term in terms]
    first = words[0] if words else "and"
    if first in _ALL:
        return all(is_so)
    if first in _ANY:
        return any(is_so)
    if first == "without":
        return is_so[0] and not is_so[1]
    applies = is_so[1] if first == "if" else not is_so[1]
    return is_so[0] if applies else len(is_so) < 3 or is_so[2]


def named_in(condition: str) -> set[str]:
    """Every name in a condition, whatever part it plays there."""
    if condition.startswith("packageand(") and condition.endswith(")"):
        return set(condition.removeprefix("packageand(")[:-1].split(":"))
    return _capabilities(condition)


def lost(conditions: Collection[str], before: Callable, after: Callable) -> bool | None:
    """Whether none of the *conditions* that hold before still holds after.

    None if nobody can tell from here, because one is about something that is no
    package, such as the device in "modalias(pci:…)", or because none held."""
    for name in {name for condition in conditions for name in named_in(condition)}:
        if "(" in name and not before(name):
            return None
    now = [condition for condition in conditions if holds(condition, before)]
    return not any(holds(condition, after) for condition in now) if now else None


def _asked_for(dependency: str) -> set[str]:
    """What a dependency asks for. In "(a if b)" that is a, and not b."""
    if not dependency.startswith("("):
        return {dependency.split(" ", 1)[0]}
    terms, words = _split(dependency)
    if words and words[0] in ("if", "unless", "without"):
        del terms[1]
    return {name for term in terms if term for name in _asked_for(term)}


def _on_offer(names: Collection[str]) -> dict[str, tuple[str, list[str]]] | None:
    """The version zypper would install of each of *names*, and what it requires
    and recommends. None if zypper cannot say.

    From "zypper info", since a search finds "(gdm or sddm)" by its first name
    only. It takes 2.4s for 581 packages, and lists what rpm does, apart from what
    a package provides itself and older versions of glibc (1.14.103, measured on
    3976 packages)."""
    try:
        done = subprocess.run(
            [
                *("zypper", "--no-refresh", "info", "--requires", "--recommends"),
                *sorted(names),
            ],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=180,
            # The headings are matched below, and they are translated.
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode:
        return None
    found: dict[str, tuple[str, list[str]]] = {}
    name, heading, asks = "", "", []
    for line in done.stdout.splitlines():
        if match := _HEADING.match(line):
            heading, value = match.groups()
            if heading == "Name":
                name, asks = value, []
            elif heading == "Version":
                found[name] = value, asks
            elif heading in _ASKS and value != "---" and not _COUNT.fullmatch(value):
                asks.append(value)  # a single one is on the same line
        elif line.startswith("    ") and heading in _ASKS:
            asks.append(line.strip())
        elif not line.startswith(" "):
            heading = ""
    return found


def still_wanted(
    names: list[str], coming: Collection[tuple[str, str]] = frozenset()
) -> list[str]:
    """Those of *names* that the user chose or that something staying uses.

    *coming* has the packages the same update installs, by name and version. What
    uses a library today is often in there, in a version that uses the next one.

    A package is a leftover only if zypper installed it by itself, no package
    outside *names* will require or recommend it, it was not added to go with
    another package that stays, it is no program from a pattern, and it is not in
    the application menu. If rpm or zypper cannot answer, everything counts as
    wanted.

    zypper never leaves a package without what it requires. Being required still
    counts, since something else may take over that does less, as the cut-down
    libraries for build environments do.

    A package added to go with another says so itself. Few do it with a
    "supplement": of 265 translation packages measured, 262 provide
    "locale(kf6-kio:de)" and three say nothing at all. A translation is a
    leftover only together with what it translates.
    """
    if not names:
        return []
    going = set(names)
    theirs = _rpm("-q", "--qf", _WHAT_THEY_GIVE, *names)
    used = _rpm("-qa", "--qf", _WHAT_OTHERS_USE)
    if not theirs or not used:
        return list(names)

    gives: dict[str, set[str]] = {}
    translates: dict[str, set[str]] = {}
    supplements: dict[str, set[str]] = {}
    files: dict[str, list[str]] = {}
    known, in_menu = set(), set()
    for line in theirs.splitlines():
        kind, _, rest = line.partition("\t")
        name, _, value = rest.partition("\t")
        known.add(name)
        if name.endswith("-lang"):
            translates.setdefault(name, set()).add(name.removesuffix("-lang"))
        if kind == "S":
            supplements.setdefault(name, set()).add(value)
        elif value.startswith("/usr/share/applications/") and value.endswith(".desktop"):
            in_menu.add(name)
        elif value.startswith("locale("):
            # "locale(de)" alone belongs to the whole system: "" is never going.
            package, colon, _ = value.removeprefix("locale(").partition(":")
            translates.setdefault(name, set()).add(package if colon else "")
        else:
            gives.setdefault(value, set()).add(name)
            if kind == "F" and not _ONLY_TEXT.match(value):
                files.setdefault(name, []).append(value)

    # Nobody chooses a faster copy, whatever zypper's list says about it.
    copies = {name for name, own in files.items() if all(map(_FASTER_COPY.match, own))}
    wanted = (going - _auto_installed() - copies) | in_menu
    wanted |= going - known  # rpm said nothing about it
    wanted |= _staying_with(
        {name: said for name, said in supplements.items() if name not in copies}, going
    )

    changing = {name for name, _version in coming}
    commands = {name for name, own in files.items() if any(map(_COMMAND.match, own))}
    asked_now: dict[str, list[str]] = {}
    for line in used.splitlines():
        user, _, dependency = line.partition("\t")
        givers = {g for c in _asked_for(dependency) for g in gives.get(c, ())}
        if user.startswith("patterns-"):
            # A pattern lists what somebody is meant to have. A program from it was
            # given to the user, also if openSUSE has just taken it off the list.
            wanted |= givers & commands
        if user in changing:
            asked_now.setdefault(user, []).append(dependency)
        elif user not in going:
            wanted |= givers
    if coming and going - wanted:
        offered = _on_offer(changing)
        if offered is None:
            return list(names)
        for user, version in coming:
            shown, asks = offered.get(user, ("", []))
            if shown != version:
                # Not the one that will be installed. Then the old one counts too.
                asks = [*asks, *asked_now.get(user, ())]
            for dependency in asks:
                for capability in _asked_for(dependency):
                    wanted |= gives.get(capability, set())
    for name, translated in translates.items():
        if not translated & (going - wanted):
            wanted.add(name)
    return [name for name in names if name in wanted]


def _staying_with(supplements: dict[str, set[str]], going: set[str]) -> set[str]:
    """Those of *supplements* that were added to go with something that stays."""
    if not supplements:
        return set()
    listing = _rpm("-qa", "--qf", _WHO_PROVIDES)
    if not listing:
        return set(supplements)
    here, stays = set(), set()
    for line in listing.splitlines():
        name, _, capability = line.partition("\t")
        here.add(capability)
        if name not in going:
            stays.add(capability)
    return {
        name
        for name, conditions in supplements.items()
        if lost(conditions, here.__contains__, stays.__contains__) is not True
    }


def marked_automatic(names: Iterable[str]) -> list[str]:
    """Those of *names* that zypper installed by itself, going by its list."""
    auto = _auto_installed()
    return [name for name in names if name in auto]


def mark_automatic(names: Iterable[str]) -> None:
    """Put *names* back on zypper's list of what it installed by itself.

    An update with a package on hold takes it off that list, as if the user had
    asked for it (measured, 1.14.101). Then it is never a leftover again. Only
    what is still installed is added. Needs root, and zypper must have ended."""
    missing = set(names) - _auto_installed()
    if missing:
        answer = _rpm("-q", "--qf", r"%{NAME}\n", *sorted(missing)) or ""
        missing &= set(answer.splitlines())
    if not missing:
        return
    try:
        with open(AUTO_INSTALLED, encoding="utf-8", errors="surrogateescape") as fh:
            lines = fh.read().splitlines()
        mode = os.stat(AUTO_INSTALLED).st_mode & 0o777
        handle, path = tempfile.mkstemp(dir=os.path.dirname(AUTO_INSTALLED))
    except OSError:
        return  # no such list, and none is made up
    try:
        with open(handle, "w", encoding="utf-8", errors="surrogateescape") as fh:
            fh.write("\n".join([*lines, *sorted(missing)]) + "\n")
            os.fchmod(fh.fileno(), mode)
        os.replace(path, AUTO_INSTALLED)
    except BaseException as reason:
        with contextlib.suppress(OSError):
            os.unlink(path)
        if not isinstance(reason, OSError):
            raise
