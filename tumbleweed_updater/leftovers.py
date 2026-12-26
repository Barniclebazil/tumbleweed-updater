"""Which of the packages an update would remove are still wanted.

When zypper can only install everything by removing something, the window says
whether that matters: a library left behind by a program that no longer needs
it, or a program somebody uses. Asked by ``helper/check`` (as root) about the
packages a trial run would remove. Qt-free, reads only, changes nothing.

It errs towards "wanted". Calling a leftover wanted costs the user a wait;
the other way round could cost them a program.
"""

from __future__ import annotations

import os
import subprocess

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


def still_wanted(names: list[str]) -> list[str]:
    """Those of *names* that the user chose or that something staying uses.

    A package is a leftover only if zypper installed it by itself, no package
    outside *names* requires or recommends it, it was not added to go with
    another package, and it is not in the application menu. If rpm cannot
    answer, everything counts as wanted.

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

    wanted = going - _auto_installed()
    gives: dict[str, set[str]] = {}
    translates: dict[str, set[str]] = {}
    known = set()
    for line in theirs.splitlines():
        kind, _, rest = line.partition("\t")
        name, _, value = rest.partition("\t")
        known.add(name)
        if name.endswith("-lang"):
            translates.setdefault(name, set()).add(name.removesuffix("-lang"))
        if kind == "S" or (
            value.startswith("/usr/share/applications/") and value.endswith(".desktop")
        ):
            wanted.add(name)
        elif value.startswith("locale("):
            # "locale(de)" alone belongs to the whole system: "" is never going.
            package, colon, _ = value.removeprefix("locale(").partition(":")
            translates.setdefault(name, set()).add(package if colon else "")
        else:
            gives.setdefault(value, set()).add(name)
    wanted |= going - known  # rpm said nothing about it

    for line in used.splitlines():
        user, _, dependency = line.partition("\t")
        if user in going:
            continue
        for capability in _capabilities(dependency):
            wanted |= gives.get(capability, set())
    for name, translated in translates.items():
        if not translated & (going - wanted):
            wanted.add(name)
    return [name for name in names if name in wanted]
