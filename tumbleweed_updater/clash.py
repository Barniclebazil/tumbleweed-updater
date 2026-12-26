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
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Iterator

from . import leftovers, mirrorspeed, unneeded
from .sources import SETTLE, Action, Package, ZypperResult, dry_run, removals

# How often keep() may find something more that has to stay. Two rounds settled
# the clash it was written for, which held 31 packages back.
MOST_ROUNDS = 20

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


def keep(
    names: list[str], solver_args: list[str] | None = None
) -> tuple[ZypperResult, list[str]] | None:
    """What an update does if *names* stay, and all it has to pin for that.

    None if there is no such update. In the one returned nothing is removed,
    except what is replaced under another name.
    """
    pinned = set(names)
    for _ in range(MOST_ROUNDS):
        try:
            with pins(sorted(pinned)) as env:
                trial, xml_text = dry_run(solver_args, env={**env, "LC_ALL": "C"})
        except OSError:
            return None  # no room for the temporary files
        if trial.error:
            return None
        if trial.needs_decision:
            more = _what_has_to_stay(xml_text) - pinned
        else:
            trial.replaced = replaced(trial)
            more = set(removals(trial.packages)) - set(trial.replaced) - pinned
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


def replaced(result: ZypperResult) -> list[str]:
    """Those of the removals in *result* that something going in replaces."""
    going = [p for p in result.packages if p.action is Action.REMOVE]
    coming = {(p.name, p.new_version) for p in result.packages if p.new_version}
    if not going or not coming or not _obsoleting(going) & coming:
        return []
    staying = {p.name for p in going if not _obsoleting([p]) & coming}
    return [name for name in removals(going) if name not in staying]


def _files(names: list[str]) -> dict[str, list[str]]:
    listing = leftovers._rpm("-q", "--qf", r"[%{=NAME}\t%{FILENAMES}\n]", *names)
    files: dict[str, list[str]] = {}
    for line in (listing or "").splitlines():
        name, tab, path = line.partition("\t")
        if tab:
            files.setdefault(name, []).append(path)
    return files


def _wanted(going: list[str], files: dict[str, list[str]]) -> list[str]:
    """Those of *going* that are still in use. A service runs unseen, so a
    package with one counts whoever installed it."""
    wanted = set(leftovers.still_wanted(going))
    return [
        name
        for name in going
        if name in wanted or any(map(unneeded._SERVICE.match, files.get(name, [])))
    ]


def explain(result: ZypperResult, solver_args: list[str] | None = None) -> None:
    """Fill in what each answer to the question in *result* comes to.

    Also turns a removal that zypper would not ask about into a question, if the
    package is still wanted. If a dry run fails, *result* is left as it was, and
    the window says only that there is a question. The clash measured on
    26/12/2026 took about 3s.
    """
    if result.needs_decision:
        trial, _ = dry_run([*(solver_args or []), SETTLE])
        if trial.error or trial.needs_decision:
            return
        trial.replaced = replaced(trial)
        going = [n for n in removals(trial.packages) if n not in trial.replaced]
        files = _files(going) if going else {}
        wanted = _wanted(going, files) if going else []
    else:
        trial = result
        if not removals(result.packages):
            return
        result.replaced = replaced(result)
        going = [n for n in removals(result.packages) if n not in result.replaced]
        files = _files(going) if going else {}
        wanted = _wanted(going, files) if going else []
        if not wanted:
            return
        result.needs_decision = result.unasked = True
        # Only a real question is about suppliers: this one was allowed.
        result.supplier_changes = []

    result.settled, result.settled_download = trial.packages, trial.download_size
    if "--allow-vendor-change" in (solver_args or []):
        # The user lets packages switch supplier, so that is no question.
        result.supplier_changes = []
    else:
        result.supplier_changes = list(trial.supplier_changes)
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
        answer = keep(result.at_stake, solver_args)
        if answer is not None:
            result.kept = answer[0].packages
            result.kept_download = answer[0].download_size
