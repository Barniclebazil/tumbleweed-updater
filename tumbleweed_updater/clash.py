"""What each answer to a clash between packages comes to.

An update cannot always install everything and leave everything. Then the user
chooses: remove what stands in the way, or keep it and hold some updates back.
:func:`explain` works out both, so the window can show them in full. It uses dry
runs, which change nothing, and needs root because those do. Qt-free: both
``helper/check`` and ``helper/run-update`` import it. See docs/design/choices.md.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator

from . import leftovers, mirrorspeed, repos, unneeded
from .sources import SETTLE, Action, Package, ZypperResult, dry_run, removals

# How often keep() may find something more that has to stay.
MOST_ROUNDS = 20
# For this many rounds it follows zypper's first solution. After that it takes
# everything zypper names: a program that needs the old Qt would otherwise take a
# round for almost every package that uses Qt. Measured, both hold back the same.
CAREFUL_ROUNDS = 2

# Without these the computer does not start, or cannot be updated or put right.
ESSENTIAL = frozenset(
    "aaa_base bash btrfsprogs coreutils coreutils-systemd dbus-broker dracut "
    "filesystem glibc grub2 grub2-x86_64-efi grub2-x86_64-efi-bls libzypp "
    "openSUSE-release pam pkexec polkit rpm shadow shim sudo systemd systemd-boot "
    "udev util-linux util-linux-systemd zypper".split()
)
# And without these this app does not. It runs on the system's own Python.
_PYTHON = f"python{sys.version_info.major}{sys.version_info.minor}"
OWN = frozenset(
    f"{python}-{module}" for python in ("python3", _PYTHON) for module in ("pyside6", "pyte")
) | {"tumbleweed-updater"}

# Suppliers of the codecs that openSUSE leaves out, and of the players built with
# them. The word is in the supplier's name and in the address of its sources.
# They follow openSUSE by some days, which is what most clashes about video come
# from (docs/design/choices.md, section 2.6).
EXTRA_SUPPLIERS = {"Packman": "packman", "VideoLAN": "videolan"}
ALLOW_SUPPLIERS = "--allow-vendor-change"

# A package name, and nothing that a pattern would match.
VALID_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")

LOCKS_FILE = "/etc/zypp/locks"
_LOCKS_ELSEWHERE = re.compile(r"^\s*locksfile\.path\s*=\s*(\S+)\s*$", re.MULTILINE)
_PIN = """
type: package
match_type: glob
case_sensitive: on
solvable_name: {}
"""

_SOLUTION = re.compile(r"^ Solution \d+: ", re.MULTILINE)
_KEEP = re.compile(r"keep obsolete (\S+)-[^-\s]+-[^-\s]+")
# A package in zypper's description of a problem: "vlc-3.0.24-1.2.x86_64[oss]".
_PACKAGE = re.compile(r"(?<!\S)([A-Za-z0-9]\S*)-[^-\s]+-[^-\s]+")


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


@contextlib.contextmanager
def pins(names: list[str]) -> Iterator[dict[str, str]]:
    """Environment in which zypper leaves *names* as they are.

    zypper calls this a lock. These live in a temporary file, so nothing is
    left behind however the run ends, and the user's own locks still count.
    The config is the one in force, which may carry a minimum download speed.
    """
    current = os.environ.get("ZYPP_CONF")
    config = _read(current) if current else mirrorspeed.whole_config()
    elsewhere = _LOCKS_ELSEWHERE.findall(config)
    folder = tempfile.mkdtemp(prefix="tumbleweed-updater-keep-")
    try:
        locks = os.path.join(folder, "locks")
        with open(locks, "w", encoding="utf-8") as fh:
            fh.write(_read(elsewhere[-1] if elsewhere else LOCKS_FILE))
            fh.writelines(_PIN.format(name) for name in names)
        conf = os.path.join(folder, "zypp.conf")
        with open(conf, "w", encoding="utf-8") as fh:
            fh.write(f"{config}\n[main]\nlocksfile.path = {locks}\n")
        yield {"ZYPP_CONF": conf}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _what_has_to_stay(xml_text: str) -> set[str]:
    """The packages in zypper's first solution that only keeps things.

    Read in English, which is what the dry runs here are made in."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return set()
    description = root.findtext(".//prompt/description") or ""
    for solution in _SOLUTION.split(description)[1:]:
        actions = [line.strip() for line in solution.splitlines() if line.strip()]
        if actions and actions[0].startswith("Following actions"):
            actions = actions[1:]
        kept = [_KEEP.match(action) for action in actions]
        if kept and all(kept):
            return {match[1] for match in kept}
    return set()


def _named(xml_text: str) -> set[str]:
    """What zypper names when it describes the problems, by package name.

    With several problems it lists them all, although it asks only about the
    first. Words that are no package may be among these. Read in English."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return set()
    texts = [m.text or "" for m in root.iter("message")]
    texts = [text for text in texts if text.startswith("Problem: ")]
    description = root.findtext(".//prompt/description") or ""
    texts.append(_SOLUTION.split(description)[0])
    return {name for text in texts for name in _PACKAGE.findall(text)}


def _vendors(names: Iterable[str]) -> dict[str, str]:
    """The supplier of each of *names* that is installed."""
    names = sorted(names)
    listing = leftovers._rpm("-q", "--qf", r"%{NAME}\t%{VENDOR}\n", *names) if names else ""
    pairs = (line.partition("\t") for line in (listing or "").splitlines())
    return {name: vendor for name, tab, vendor in pairs if tab}


def _from_extra(names: Iterable[str]) -> dict[str, str]:
    """Those of *names* that came from one of EXTRA_SUPPLIERS, and from which."""
    return {
        name: supplier
        for name, vendor in _vendors(names).items()
        for supplier, word in EXTRA_SUPPLIERS.items()
        if word in vendor.lower()
    }


def _vendor_name(vendor: str) -> str:
    """A vendor as the window names it, or "" for one that is only an address."""
    for name, word in EXTRA_SUPPLIERS.items():
        if word in vendor.lower():
            return name
    return "openSUSE" if vendor == "openSUSE" else ""


def _from_and_to(names: list[str], solver_args: list[str]) -> list[str]:
    """The vendor all of *names* have now and the one they would get, or [].

    Only zypper's text output with --details says it: "old -> new" on the last
    line about each package (measured, 1.14.101). The XML names the source."""
    try:
        out = subprocess.run(
            [
                *("zypper", "--non-interactive", "--no-refresh", "dup", "--dry-run"),
                *("--details", *solver_args),
            ],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=120,
            env={**os.environ, "LC_ALL": "C"},
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    changes: dict[str, tuple[str, str]] = {}
    name, listed = "", False
    for line in out.splitlines():
        if not line.strip():
            listed = False
        elif re.match(r"The following .* change vendor:", line):
            listed = True
        elif listed and not line.startswith(" "):
            name = line.strip()
        elif listed and " -> " in line:
            old, _, new = line.strip().partition(" -> ")
            changes[name] = (_vendor_name(old), _vendor_name(new))
    pairs = {changes.get(name, ("", "")) for name in names}
    return list(pairs.pop()) if len(pairs) == 1 and all(min(pairs)) else []


def _switched_on(suppliers: Iterable[str]) -> dict[str, bool]:
    """Whether a software source of each of *suppliers* is in use here.

    Empty if that cannot be told."""
    suppliers = sorted(set(suppliers))
    found = repos.list_repos() if suppliers else None
    if found is None or found.error:
        return {}
    on = [f"{r.url} {r.alias} {r.name}".lower() for r in found.repos if r.enabled]
    return {s: any(EXTRA_SUPPLIERS[s] in text for text in on) for s in suppliers}


def _leaving(result: ZypperResult) -> list[str]:
    """The packages that would lose their extra codecs in *result*: they change
    supplier although the source they came from is still in use."""
    extra = _from_extra(result.supplier_changes)
    on = _switched_on(extra.values())
    return [name for name in result.supplier_changes if on.get(extra.get(name))]


def vital(names: Iterable[str]) -> list[str]:
    """Those of *names* that must never be removed to settle a clash."""
    return [name for name in names if name in ESSENTIAL or name in OWN]


def keep(
    names: list[str], solver_args: list[str] | None = None
) -> tuple[ZypperResult, list[str]] | None:
    """What an update does if *names* stay, and all it has to pin for that.

    None if there is no such update. In the one returned nothing is removed,
    except what is replaced under another name.
    """
    pinned = set(names)
    for turn in range(MOST_ROUNDS):
        try:
            with pins(sorted(pinned)) as env:
                trial, xml_text = dry_run(solver_args, env={**env, "LC_ALL": "C"})
        except OSError:
            return None  # no room for the temporary files
        if trial.error:
            return None
        if trial.needs_decision:
            more = _what_has_to_stay(xml_text) - pinned
            if turn >= CAREFUL_ROUNDS or not more:
                more |= set(_vendors(_named(xml_text) - pinned))
        else:
            trial.replaced = replaced(trial)
            more = set(removals(trial.packages)) - set(trial.replaced) - pinned
            more |= set(_leaving(trial)) - pinned
            if not more:
                if set(removals(trial.packages)) & pinned:
                    return None
                return trial, sorted(pinned)
        if not more:
            return None
        pinned |= more
    return None


def _obsoleting(going: list[Package]) -> set[tuple[str, str]]:
    """The packages on offer, by name and version, that replace any of *going*.

    Asked for with the installed version: xorg-x11-server replaces only
    xorg-x11-driver-video older than 7.6_1, and by name alone zypper lists it for
    every version (measured, 1.14.103)."""
    try:
        proc = subprocess.run(
            [
                *("zypper", "--no-refresh", "--xmlout", "search", "--details"),
                *("--obsoletes", "--match-exact"),
                *(f"{p.name} = {p.old_version}" for p in going),
            ],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=60,
        )
        root = ET.fromstring(proc.stdout)
    except (OSError, subprocess.SubprocessError, ET.ParseError):
        return set()
    return {(s.get("name", ""), s.get("edition", "")) for s in root.iter("solvable")}


def _coming(result: ZypperResult) -> set[tuple[str, str]]:
    """What *result* installs, by name and version."""
    return {(p.name, p.new_version) for p in result.packages if p.new_version}


def replaced(result: ZypperResult) -> list[str]:
    """Those of the removals in *result* that something going in replaces.

    Under another name, or under the same one: a driver that can be installed in
    several versions, one for each kernel, goes in one and comes in another. Not
    so a kernel. The one that goes may be the one in use, or the one to go back to."""
    coming = _coming(result)
    names = {name for name, _version in coming if not name.startswith("kernel-")}
    going = [p for p in result.packages if p.action is Action.REMOVE]
    others = [p for p in going if p.name not in names]
    staying = {p.name for p in others}
    if others and coming and _obsoleting(others) & coming:
        staying = {p.name for p in others if not _obsoleting([p]) & coming}
    return [name for name in removals(going) if name not in staying]


def _files(names: list[str]) -> dict[str, list[str]]:
    listing = leftovers._rpm("-q", "--qf", r"[%{=NAME}\t%{FILENAMES}\n]", *names)
    files: dict[str, list[str]] = {}
    for line in (listing or "").splitlines():
        name, tab, path = line.partition("\t")
        if tab:
            files.setdefault(name, []).append(path)
    return files


def _dropped_pattern(name: str, files: list[str]) -> bool:
    """Whether *name* is a pattern: a list of packages, and nothing in it. Those
    packages stay when openSUSE drops the list."""
    only_text = bool(files) and all(map(leftovers._ONLY_TEXT.match, files))
    return only_text and name.startswith("patterns-")


def _wanted(
    going: list[str],
    files: dict[str, list[str]],
    coming: set[tuple[str, str]],
    asked: bool,
) -> list[str]:
    """Those of *going* that are still in use. A service runs unseen, so a
    package with one counts whoever installed it. rpm does not know what this app
    uses if it was put here by "make install".

    *asked*: zypper has a question of its own. Without one a pattern goes only
    because openSUSE has dropped it, and that is nothing to ask about."""
    if not asked:
        going = [n for n in going if not _dropped_pattern(n, files.get(n, []))]
    wanted = {*leftovers.still_wanted(going, coming), *vital(going)}
    return [
        name
        for name in going
        if name in wanted or any(map(unneeded._SERVICE.match, files.get(name, [])))
    ]


def explain(result: ZypperResult, solver_args: list[str] | None = None) -> None:
    """Fill in what each answer to the question in *result* comes to.

    Also makes a question of two things zypper would do without asking: removing
    a package that is still wanted, and replacing packages with extra codecs
    because their supplier is behind, where Settings allow another supplier. If a
    dry run fails, *result* is left as it was, and the window says only that there
    is a question. The clash measured on 26/12/2026 took about 3s.
    """
    solver_args = solver_args or []
    allowed = ALLOW_SUPPLIERS in solver_args
    named: set[str] = set()
    trial = result
    if result.needs_decision:
        trial, _ = dry_run([*solver_args, SETTLE])
        if trial.error or trial.needs_decision:
            return
        # Once more for zypper's description, in the language _named() reads.
        named = _named(dry_run(solver_args, env={**os.environ, "LC_ALL": "C"})[1])

    # Where the user lets packages switch supplier, that alone is no question.
    changes = _leaving(trial) if allowed else list(trial.supplier_changes)
    trial.replaced = replaced(trial)
    going = [n for n in removals(trial.packages) if n not in trial.replaced]
    files = _files(going) if going else {}
    asked = result.needs_decision
    wanted = _wanted(going, files, _coming(trial), asked) if going else []
    if not result.needs_decision:
        if not wanted and not (allowed and changes):
            return
        result.needs_decision = result.unasked = True

    result.settled, result.settled_download = trial.packages, trial.download_size
    result.supplier_changes = changes
    if changes:
        settle = [] if trial is result else [SETTLE]
        result.vendor_change = _from_and_to(changes, [*solver_args, *settle])
    result.replaced = list(trial.replaced)
    result.still_wanted = wanted
    result.commands = {
        name: commands
        for name in going
        if (commands := unneeded._commands(files.get(name, [])))
    }
    if result.unasked:
        result.packages, result.download_size, result.space_diff = [], 0, 0
    if result.at_stake:
        extra = _from_extra(named.union(result.at_stake))
        result.suppliers = _switched_on(extra.values())
        answer = keep(result.at_stake, solver_args)
        if answer is not None:
            result.kept = answer[0].packages
            result.kept_download = answer[0].download_size
