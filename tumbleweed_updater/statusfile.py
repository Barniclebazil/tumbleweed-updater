"""Serialising :class:`~tumbleweed_updater.sources.UpdateStatus` to and from the
JSON file that the privileged checker and the GUI use to communicate.

The checker (running as root) writes :data:`~tumbleweed_updater.paths.STATUS_FILE`;
the GUI reads it and watches it for changes. Keeping the schema in one module
means the two processes cannot drift apart.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone

from .paths import PLAN_FILE, STATUS_DIR, STATUS_FILE
from .sources import (
    Action,
    FlatpakRef,
    FlatpakResult,
    Package,
    UpdateStatus,
    ZypperResult,
)

SCHEMA = 1


def to_dict(status: UpdateStatus) -> dict:
    return {
        "schema": SCHEMA,
        "generated": status.generated
        or datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "snapshots_ok": status.snapshots_ok,
        # Added after SCHEMA 1 and read back with .get: an older file reads as
        # "no options", which is what it was made with.
        "solver_args": list(status.solver_args),
        "zypper": _zypper_out(status.zypper),
        "flatpak": {
            "error": status.flatpak.error,
            "refs": [
                {
                    "id": r.ref_id,
                    "version": r.version,
                    "branch": r.branch,
                    "origin": r.origin,
                    "installation": r.installation,
                }
                for r in status.flatpak.refs
            ],
        },
    }


def from_dict(data: dict) -> UpdateStatus:
    f = data.get("flatpak", {}) or {}
    fres = FlatpakResult(
        error=f.get("error"),
        refs=[
            FlatpakRef(
                ref_id=r.get("id", "?"),
                version=r.get("version", ""),
                branch=r.get("branch", ""),
                origin=r.get("origin", ""),
                installation=r.get("installation", "system"),
            )
            for r in f.get("refs", [])
        ],
    )
    return UpdateStatus(
        zypper=_zypper_in(data.get("zypper") or {}),
        flatpak=fres,
        generated=data.get("generated", ""),
        snapshots_ok=bool(data.get("snapshots_ok", True)),
        solver_args=[str(a) for a in data.get("solver_args") or []],
    )


def _zypper_out(z: ZypperResult) -> dict:
    return {
        "error": z.error,
        # Added after SCHEMA 1 shipped, like everything below that says so.
        # _zypper_in() reads it with .get, so an older status file simply reads
        # back as "not locked" and an older reader ignores the key: no schema
        # bump is needed.
        "locked": z.locked,
        # Added later. JSON has no tuples, so each pair travels as a two-element
        # list and is turned back into one on the way in.
        "failed_repos": [[alias, name] for alias, name in z.failed_repos],
        # Added later: an older file reads as "no decision needed", and the
        # next check rewrites it.
        "needs_decision": z.needs_decision,
        "download_size": z.download_size,
        "space_diff": z.space_diff,
        "need_reboot": z.need_reboot,
        "need_restart": z.need_restart,
        "packages": _packages_out(z.packages),
        # Added later, both answers to the question (clash.explain): an older
        # file reads as "could not be worked out".
        "settled": _packages_out(z.settled),
        "settled_download": z.settled_download,
        "still_wanted": list(z.still_wanted),
        "unasked": z.unasked,
        "kept": None if z.kept is None else _packages_out(z.kept),
        "kept_download": z.kept_download,
        "supplier_changes": list(z.supplier_changes),
        "vendor_change": list(z.vendor_change),
        "suppliers": dict(z.suppliers),
        "replaced": list(z.replaced),
        "commands": {name: list(found) for name, found in z.commands.items()},
    }


def _zypper_in(z: dict) -> ZypperResult:
    kept = z.get("kept")
    return ZypperResult(
        error=z.get("error"),
        locked=bool(z.get("locked", False)),
        failed_repos=_repo_pairs(z.get("failed_repos")),
        needs_decision=bool(z.get("needs_decision", False)),
        download_size=int(z.get("download_size", 0) or 0),
        space_diff=int(z.get("space_diff", 0) or 0),
        need_reboot=bool(z.get("need_reboot", False)),
        need_restart=bool(z.get("need_restart", False)),
        packages=_packages_in(z.get("packages")),
        settled=_packages_in(z.get("settled")),
        settled_download=int(z.get("settled_download", 0) or 0),
        still_wanted=_names(z.get("still_wanted")),
        unasked=bool(z.get("unasked", False)),
        kept=None if kept is None else _packages_in(kept),
        kept_download=int(z.get("kept_download", 0) or 0),
        supplier_changes=_names(z.get("supplier_changes")),
        vendor_change=_names(z.get("vendor_change")),
        suppliers={
            str(name): bool(on) for name, on in (z.get("suppliers") or {}).items()
        },
        replaced=_names(z.get("replaced")),
        commands={
            str(name): _names(found)
            for name, found in (z.get("commands") or {}).items()
        },
    )


def _names(value: list | None) -> list[str]:
    return [str(name) for name in value or []]


def _packages_out(packages: list[Package]) -> list[dict]:
    return [
        {
            "name": p.name,
            "action": p.action.value,
            "new": p.new_version,
            "old": p.old_version,
            "arch": p.arch,
        }
        for p in packages
    ]


def _packages_in(value: list[dict] | None) -> list[Package]:
    return [
        Package(
            name=p.get("name", "?"),
            action=_action(p.get("action")),
            new_version=p.get("new", ""),
            old_version=p.get("old", ""),
            arch=p.get("arch", ""),
        )
        for p in value or []
    ]


def _repo_pairs(value: object) -> list[tuple[str, str]]:
    """Read back the failed-source list, skipping anything malformed.

    read() below folds every failure into None, so a status file written by a
    newer version with a different shape here must not raise on the way in.
    """
    pairs: list[tuple[str, str]] = []
    if not isinstance(value, list):
        return pairs
    for item in value:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            pairs.append((str(item[0]), str(item[1])))
    return pairs


def _action(value: str | None) -> Action:
    try:
        return Action(value)
    except ValueError:
        return Action.UPGRADE


def read(path: str = STATUS_FILE) -> UpdateStatus | None:
    """Parse the status file, or return None if it is missing or unusable.

    Every failure mode is folded into None on purpose: this is called from a
    QFileSystemWatcher slot, where an escaping exception aborts the process.
    The wrong shape (a string where a mapping is expected, say) raises
    TypeError or AttributeError rather than ValueError, so catch broadly.
    """
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return from_dict(json.load(fh))
    except Exception:
        return None


def write(status: UpdateStatus, path: str = STATUS_FILE) -> None:
    """Atomically replace *path*. Called by the root checker."""
    _write(to_dict(status), path)


# What helper/run-update found just before it started zypper, for the window.
GO = "go"  # zypper has been started on this plan
CHANGED = "changed"  # not started: this is not what the user agreed to


@dataclass
class Plan:
    outcome: str
    zypper: ZypperResult
    # The update it is for, as the window numbered it (run-update --window=N),
    # so that an old file is never taken for this run's.
    run: str = ""
    # The package lists it was worked out from (sources.package_lists).
    lists: str = ""


def write_plan(plan: Plan, path: str = PLAN_FILE) -> None:
    """Called by the root helper. Never raises: the update goes on without."""
    data = {
        "schema": SCHEMA,
        "run": plan.run,
        "outcome": plan.outcome,
        "lists": plan.lists,
        "zypper": _zypper_out(plan.zypper),
    }
    try:
        _write(data, path)
    except OSError:
        pass


def read_plan(run: str, path: str = PLAN_FILE) -> Plan | None:
    """The plan of the update numbered *run*, or None. See read()."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if data["run"] != run:
            return None
        zypper = _zypper_in(data["zypper"])
        return Plan(str(data["outcome"]), zypper, run, str(data.get("lists", "")))
    except Exception:
        return None


def _write(data: dict, path: str) -> None:
    directory = os.path.dirname(path) or STATUS_DIR
    os.makedirs(directory, exist_ok=True)
    # pkexec does not reset the umask, so when the GUI triggers the check the
    # directory would inherit the user's: 0700 leaves the GUI unable to read
    # its own status file ever again, 0777 leaves a world-writable directory
    # in /run. makedirs(mode=...) is masked too, hence the explicit chmod.
    try:
        os.chmod(directory, 0o755)
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
