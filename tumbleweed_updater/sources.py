"""Discovering what can be updated.

Two update sources are supported:

* **zypper** - Tumbleweed is a rolling release, so the meaningful operation is
  ``zypper dup`` (distribution upgrade), not ``zypper update``. We ask zypper
  for a machine-readable dry run and parse the ``<install-summary>`` block.
* **flatpak** - both the system-wide and per-user installations.
* **firmware** - through fwupd (``fwupdmgr``), for the parts of the computer
  that carry software of their own: an SSD, a graphics card, the BIOS.

The zypper half needs root: ``zypper dup --dry-run`` refuses to run as a normal
user even though it changes nothing, so :func:`check_zypper` is only ever called
from the privileged ``helper/check``, which refreshes first and then runs it
against that metadata (``--no-refresh``). The Flatpak and firmware halves run
as the user, from the GUI.
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from enum import Enum



def _int(value: str | None) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


class Action(str, Enum):
    UPGRADE = "upgrade"
    DOWNGRADE = "downgrade"
    INSTALL = "install"
    REINSTALL = "reinstall"
    REMOVE = "remove"
    CHANGE_ARCH = "change-arch"


# Maps the zypper <install-summary> child element to our Action enum. Element
# names come from /usr/share/zypper/xml/xmlout.rnc.
_SUMMARY_TAGS = {
    "to-upgrade": Action.UPGRADE,
    "to-upgrade-change-arch": Action.UPGRADE,
    "to-downgrade": Action.DOWNGRADE,
    "to-downgrade-change-arch": Action.DOWNGRADE,
    "to-install": Action.INSTALL,
    "to-reinstall": Action.REINSTALL,
    "to-remove": Action.REMOVE,
    "to-change-arch": Action.CHANGE_ARCH,
}


@dataclass(frozen=True)
class Package:
    name: str
    action: Action
    new_version: str = ""
    old_version: str = ""
    arch: str = ""

    @property
    def summary_line(self) -> str:
        if self.old_version and self.new_version:
            return f"{self.old_version} → {self.new_version}"
        return self.new_version or self.old_version


@dataclass(frozen=True)
class FlatpakRef:
    ref_id: str
    version: str = ""
    branch: str = ""
    origin: str = ""
    installation: str = "system"  # "system" or "user"


@dataclass
class ZypperResult:
    packages: list[Package] = field(default_factory=list)
    download_size: int = 0  # bytes
    space_diff: int = 0  # bytes, may be negative
    need_reboot: bool = False
    need_restart: bool = False
    error: str | None = None
    locked: bool = False
    # Sources zypper could not reach during the refresh, as (alias, display
    # name) pairs. Not an error: the dry run below still succeeds from the
    # metadata already on disk, and the upgrade still runs. The window turns
    # these into the "couldn't reach" warning; only the alias is ever passed
    # back to a helper.
    failed_repos: list[tuple[str, str]] = field(default_factory=list)
    # The dry run stopped at a question from the solver - a clash between
    # packages, or programs whose source has gone - so no list could be worked
    # out. Not an error: the upgrade can still run, interactively, and the user
    # answers the question in the terminal. See NEEDS_A_DECISION.
    needs_decision: bool = False
    # With needs_decision, what the update would change if zypper settled the
    # question by itself, and which of the removals among it are still wanted.
    # See clash.explain(). Not part of count: it is not what will happen
    # until the user has answered. Empty when it could not be worked out.
    settled: list[Package] = field(default_factory=list)
    settled_download: int = 0
    still_wanted: list[str] = field(default_factory=list)
    # zypper would not ask: it removes a package that no software source has
    # as soon as an update breaks what that package needs (measured, 1.14.101).
    # The check asks instead, if the package is still wanted. It also asks when
    # packages would lose their extra codecs, see clash.explain().
    unasked: bool = False
    # The other answer: what the update installs if those packages stay. See
    # clash.keep(). None when it could not be worked out.
    kept: list[Package] | None = None
    kept_download: int = 0
    # Packages that would come from another supplier (vendor) than now.
    supplier_changes: list[str] = field(default_factory=list)
    # From which vendor to which, by name, where all of them change alike and
    # both have a name the window can show.
    vendor_change: list[str] = field(default_factory=list)
    # The suppliers of extra codecs that the question is about, such as Packman,
    # and whether a software source of theirs is switched on (clash.explain).
    suppliers: dict[str, bool] = field(default_factory=dict)
    # Removed only because something going in takes their place.
    replaced: list[str] = field(default_factory=list)
    # The commands in the packages that would go, by package.
    commands: dict[str, list[str]] = field(default_factory=dict)
    # The user has chosen to keep these, and has not been asked again since.
    # Set by the window (choices.apply_pause), never by the check.
    keeping: list[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.packages)

    @property
    def would_remove(self) -> list[str]:
        """The packages that would go if zypper settled the question itself."""
        return [n for n in removals(self.settled) if n not in self.replaced]

    @property
    def at_stake(self) -> list[str]:
        """The packages the question is about: they go, or change supplier."""
        return list(dict.fromkeys([*self.would_remove, *self.supplier_changes]))

    @property
    def holds_nothing_back(self) -> bool:
        """Whether every update can be installed with the packages at stake kept.

        So with a package that is newer than the one its source has now: zypper
        would remove it, but nothing needs that (measured, 1.14.101)."""
        updates = {p.name for p in self.settled if p.action is not Action.REMOVE}
        return bool(self.kept) and updates <= {p.name for p in self.kept}

    @property
    def all_held(self) -> list[Package]:
        """Every package that stays at its version for that, by name: the ones at
        stake and the ones held back with them."""
        stake = {p.name: p for p in self.settled if p.name in self.at_stake}
        return sorted([*stake.values(), *self.held], key=lambda p: p.name)

    @property
    def held(self) -> list[Package]:
        """What stays at its version if the packages at stake are kept."""
        if self.kept is None:
            return []
        going_in = {p.name for p in self.kept}
        return [
            p
            for p in self.settled
            if p.old_version
            and p.action is not Action.REMOVE
            and p.name not in going_in
            and p.name not in self.at_stake
        ]


def removals(packages: list[Package]) -> list[str]:
    """The names to be removed, each once: two versions are two entries."""
    return list(dict.fromkeys(p.name for p in packages if p.action is Action.REMOVE))


def human_bytes(n: int) -> str:
    """A size the way a file manager writes one: "412 MB", "1.2 GB".

    Decimal units (1 MB is 1,000,000 bytes), whole numbers below a gigabyte,
    since "392.9 MiB" is more unit and more precision than anyone reads. Only
    the window uses this; zypper's own lines in the terminal keep its KiB/MiB.
    """
    sign = "-" if n < 0 else ""
    value = float(abs(n))
    if value < 1000:
        return f"{sign}{value:.0f} B"
    for unit in ("kB", "MB", "GB", "TB"):
        value /= 1000
        whole = unit in ("kB", "MB")
        # Compared after rounding, so 999,600 bytes is "1 MB", not "1000 kB".
        if round(value, 0 if whole else 1) < 1000 or unit == "TB":
            return f"{sign}{value:.0f} {unit}" if whole else f"{sign}{value:.1f} {unit}"
    return f"{n} B"  # not reached


@dataclass
class FlatpakResult:
    refs: list[FlatpakRef] = field(default_factory=list)
    error: str | None = None
    # The installations ("system", "user") that could not be checked. Their
    # updates are unknown, which is not the same as there being none.
    failed: tuple[str, ...] = ()
    # False when Flatpak is not installed: nothing to check, and no error.
    available: bool = True

    @property
    def count(self) -> int:
        return len(self.refs)


@dataclass
class FirmwareUpdate:
    """One device with newer firmware on offer, as fwupd describes it."""

    device: str
    device_id: str = ""
    installed: str = ""
    version: str = ""
    vendor: str = ""
    summary: str = ""
    # fwupd's device flags. "needs-reboot" or "needs-shutdown": the new
    # firmware takes effect only after a restart (graphics cards, the BIOS).
    # "require-ac": fwupd refuses to install it on battery.
    needs_reboot: bool = False
    needs_power: bool = False


@dataclass
class FirmwareResult:
    updates: list[FirmwareUpdate] = field(default_factory=list)
    error: str | None = None
    # False when fwupd is not installed: there is nothing to check, which is
    # not an error, and the window shows no firmware group at all.
    available: bool = True

    @property
    def count(self) -> int:
        return len(self.updates)

    @property
    def needs_reboot(self) -> bool:
        return any(u.needs_reboot for u in self.updates)


@dataclass
class UpdateStatus:
    zypper: ZypperResult = field(default_factory=ZypperResult)
    flatpak: FlatpakResult = field(default_factory=FlatpakResult)
    # Not in the status file: like Flatpak, firmware is checked by the GUI as
    # the user, so helper/check never writes it.
    firmware: FirmwareResult = field(default_factory=FirmwareResult)
    generated: str = ""
    snapshots_ok: bool = True
    # The options the list was worked out with (dupargs.solver_args). The
    # scheduled check cannot read this user's settings and uses none, so the
    # window compares these with its own and checks again if they differ.
    solver_args: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.zypper.count + self.flatpak.count + self.firmware.count

    @property
    def has_updates(self) -> bool:
        return self.total > 0


# --------------------------------------------------------------------------- #
# zypper
# --------------------------------------------------------------------------- #

# What the window says when ZypperResult.needs_decision is set and
# clash.explain() found nothing out; wording.question_text() has the rest.
# Read by someone who has never heard of a repository, like everything else
# that reaches the window. It names no cause: two packages that clash and programs
# left behind by a source that went away look the same from here (a question
# the solver could not ask), and zypper's own description of which it is goes
# into the terminal as soon as the update starts. That terminal is the way out,
# exactly as it would be for someone running "sudo zypper dup" themselves.
NEEDS_A_DECISION = (
    "A package conflict needs your decision. Press Update now and the terminal "
    "will list numbered solutions: type the number of the one you want and "
    "press Enter."
)


def parse_zypper_dup_xml(xml_text: str) -> ZypperResult:
    """Parse ``zypper --xmlout dup --dry-run`` output.

    zypper emits a stream of elements; we only care about the final
    ``<install-summary>`` and any ``<message type="error">``. The attribute
    names on ``<solvable>`` have drifted between zypper releases, so we probe a
    few spellings for each field.
    """
    result = ZypperResult()

    # zypper wraps everything in a <stream> root, but the leading
    # "<?xml ... ?>" declaration can repeat and the stream may be unterminated
    # if zypper was killed. Wrap defensively.
    text = xml_text.strip()
    if not text:
        result.error = "zypper produced no output"
        return result
    if not text.startswith("<?xml") and not text.startswith("<stream"):
        text = f"<stream>{text}</stream>"
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        # Retry after forcing a wrapper - handles the unterminated-stream case.
        try:
            root = ET.fromstring(f"<stream>{text}</stream>")
        except ET.ParseError as exc:
            result.error = f"could not parse zypper output: {exc}"
            return result

    errors = [
        (m.text or "").strip()
        for m in root.iter("message")
        if m.get("type") == "error" and (m.text or "").strip()
    ]

    summary = root.find(".//install-summary")
    if summary is None:
        # No summary at all: either nothing to do, or zypper failed before
        # computing one.
        if errors:
            result.error = "; ".join(errors)
        elif root.find(".//prompt") is not None:
            # zypper stopped to ask a question and, being non-interactive, took
            # its own default and gave up. Measured: switch off a source that
            # some installed packages came from, and the solver raises one of
            # these per orphaned package ("does not belong to a distupgrade
            # repository and must be replaced"), so nothing at all is computed
            # and the exit code is a bare 4. Two packages that clash raise the
            # same kind of question. Everything it printed is
            # <message type="info"> and a <prompt>, which is why this looks at
            # the element rather than the words: the words are translated, the
            # element name is not.
            #
            # Not an error. The check worked; the answer is that the user has
            # to choose, and an interactive `zypper dup` is where they can.
            result.needs_decision = True
        return result

    result.download_size = _int(summary.get("download-size"))
    result.space_diff = _int(summary.get("space-usage-diff"))
    result.need_reboot = summary.get("need-reboot") == "true"
    result.need_restart = summary.get("need-restart") == "true"

    for group in summary:
        if group.tag == "to-change-vendor":
            # Listed a second time here, on top of being an upgrade.
            result.supplier_changes = [
                sol.get("name", "?")
                for sol in group.findall("solvable")
                if sol.get("type", sol.get("kind", "package")) == "package"
            ]
        action = _SUMMARY_TAGS.get(group.tag)
        if action is None:
            continue
        for sol in group.findall("solvable"):
            # xmlout.rnc says "kind"; zypper 1.14.103 writes "type". Read as
            # "kind" alone, the openSUSE product counted as a package.
            if sol.get("type", sol.get("kind", "package")) != "package":
                continue
            new, old = sol.get("edition", ""), sol.get("edition-old", "")
            if action is Action.REMOVE:
                # The only version it gives is the one that is installed.
                new, old = "", old or new
            result.packages.append(
                Package(
                    name=sol.get("name", "?"),
                    action=action,
                    new_version=new,
                    old_version=old,
                    arch=sol.get("arch", ""),
                )
            )

    result.packages.sort(key=lambda p: (p.action.value, p.name))
    # Surface errors only if they left us with nothing usable.
    if errors and not result.packages:
        result.error = "; ".join(errors)
    return result


# Where zypper keeps the package lists of the software sources, ready to use.
SOLV_CACHE = "/var/cache/zypp/solv"

# zypper's documented exit code for "another process holds the zypp lock"
# (e.g. PackageKit refreshing after NetworkManager reconnects post-resume).
# Locale-independent — used only to decide whether to retry, never for
# matching the (possibly translated) message text.
ZYPPER_EXIT_ZYPP_LOCKED = 7


def dry_run(
    solver_args: list[str] | None = None,
    timeout: int = 120,
    env: dict[str, str] | None = None,
) -> tuple[ZypperResult, str]:
    """A dry-run dup against already-refreshed metadata, and its XML.

    *solver_args* come from dupargs.SOLVER_FLAGS, plus SETTLE, and nowhere
    else. *env* is added to ours."""
    argv = ["zypper", "--non-interactive", "--no-refresh", "--xmlout"]
    argv += ["dup", "--dry-run", "--details", *(solver_args or [])]
    try:
        # A second time only if zypper crashed: 1.14.101 did in 6 of 240 dry runs
        # of one clash, at random (docs/design/choices.md, section 5).
        for _ in range(2):
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=timeout,
                env={**os.environ, **env} if env else None,
            )
            if proc.returncode >= 0:
                break
    except FileNotFoundError:
        return ZypperResult(error="zypper is not installed"), ""
    except subprocess.TimeoutExpired:
        return ZypperResult(error="zypper timed out"), ""

    res = parse_zypper_dup_xml(proc.stdout)
    res.locked = proc.returncode == ZYPPER_EXIT_ZYPP_LOCKED
    # Exit codes: 0 ok, 100/101 updates available (for `lu`), 7 zypp locked
    # (see ZYPPER_EXIT_ZYPP_LOCKED), 106 repo issue... For `dup --dry-run` a
    # non-zero code with no parsed packages is a real failure worth showing.
    # A question the solver could not ask is its own state, not a failure, and
    # its exit code (a bare 4) is what it looks like when it is not caught here.
    if (
        res.error is None
        and not res.needs_decision
        and proc.returncode not in (0, 100, 101)
        and not res.packages
    ):
        stderr = proc.stderr.strip().splitlines()
        res.error = stderr[-1] if stderr else f"zypper exited {proc.returncode}"
    return res, proc.stdout


def check_zypper(solver_args: list[str] | None = None, timeout: int = 120) -> ZypperResult:
    """What an update would do now. See dry_run()."""
    return dry_run(solver_args, timeout)[0]


def package_lists(folder: str = SOLV_CACHE) -> str:
    """Which package lists zypper is working from, one line per source.

    zypper keeps a "cookie" next to each, which is a checksum and a time that
    change when the list does. The installed packages ("@System") are left out,
    because any zypper run by root may write that one again.
    """
    lines = []
    for path in sorted(glob.glob(os.path.join(folder, "*", "cookie"))):
        source = os.path.basename(os.path.dirname(path))
        if source.startswith("@"):
            continue
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines.append(f"{source} {fh.read().strip()}")
        except OSError:
            lines.append(source)
    return "\n".join(lines)


# Lets zypper answer its own questions. Kept out of dupargs, so that no option
# typed in Settings can have it: with a source switched off it answered "remove
# Steam" (measured, zypper 1.14.103). A real update gets it only from
# helper/run-update, for the exact packages the user chose to remove.
SETTLE = "--force-resolution"


# --------------------------------------------------------------------------- #
# flatpak
# --------------------------------------------------------------------------- #

def parse_flatpak_updates(text: str, installation: str) -> list[FlatpakRef]:
    """Parse ``flatpak remote-ls --updates --columns=...`` (tab separated)."""
    refs: list[FlatpakRef] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        cols = [c.strip() for c in line.split("\t")]
        # We request: application, version, branch, origin
        ref_id = cols[0] if cols else ""
        if not ref_id or ref_id.lower() == "application":
            continue
        refs.append(
            FlatpakRef(
                ref_id=ref_id,
                version=cols[1] if len(cols) > 1 else "",
                branch=cols[2] if len(cols) > 2 else "",
                origin=cols[3] if len(cols) > 3 else "",
                installation=installation,
            )
        )
    return refs


def check_flatpak(timeout: int = 60) -> FlatpakResult:
    """What Flatpak has updates for, system-wide and for this user.

    A computer with no per-user installation answers with nothing and exits 0,
    and so does one with no remotes. With no network, a remote that is needed
    exits 1 ("Unable to load summary from remote"). All measured on Flatpak
    1.18.6. So a non-zero exit is always a check that did not happen.
    """
    result = FlatpakResult()
    columns = "--columns=application,version,branch,origin"
    scopes = [
        ("system", ["flatpak", "--system"]),
        ("user", ["flatpak", "--user"]),
    ]
    for installation, base in scopes:
        try:
            proc = subprocess.run(
                [*base, "remote-ls", "--updates", columns],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except FileNotFoundError:
            return FlatpakResult(available=False)
        except subprocess.TimeoutExpired:
            result.error = "flatpak timed out"
            result.failed += (installation,)
            continue
        if proc.returncode != 0:
            detail = (proc.stderr or "").strip().splitlines()
            result.error = (
                detail[-1] if detail else f"flatpak exited {proc.returncode}"
            )
            result.failed += (installation,)
            continue
        result.refs.extend(parse_flatpak_updates(proc.stdout, installation))
    return result


# fwupd's FwupdError code for "nothing to do". Measured on fwupd 2.1.10: what
# `refresh --json` answers when the list is less than a day old ("Metadata is
# up to date"), and what `get-releases` answers for a device with none. The
# exit code that goes with it is 2.
_FWUPD_NOTHING_TO_DO = 9

# Every fwupdmgr call in the check takes these. --json turns every prompt off
# (fwupdmgr's own help says so); --no-authenticate stops it asking polkit for
# anything, so a check that runs while this session is not the active one
# (another user's at the screen) can never put up a password window. The rest
# skip the questions fwupdmgr would otherwise ask first.
_FWUPDMGR_QUIET = ("--json", "--no-authenticate")


def parse_fwupd_updates(text: str) -> list[FirmwareUpdate]:
    """The devices in `fwupdmgr get-updates --json` output, one update each.

    Each device lists only releases newer than what it runs, newest first, so
    the first is the one `fwupdmgr update` installs. Raises ValueError for
    output that is not the JSON fwupdmgr writes.
    """
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    updates = []
    for dev in data.get("Devices") or []:
        releases = dev.get("Releases") or []
        if not releases:
            continue
        flags = dev.get("Flags") or []
        updates.append(
            FirmwareUpdate(
                device=str(dev.get("Name") or dev.get("DeviceId") or "Unknown device"),
                device_id=str(dev.get("DeviceId") or ""),
                installed=str(dev.get("Version") or ""),
                version=str(releases[0].get("Version") or ""),
                vendor=str(dev.get("Vendor") or ""),
                summary=str(releases[0].get("Summary") or ""),
                needs_reboot="needs-reboot" in flags or "needs-shutdown" in flags,
                needs_power="require-ac" in flags,
            )
        )
    return updates


def check_firmware(timeout: int = 60) -> FirmwareResult:
    """Ask fwupd which devices have newer firmware. Never raises.

    First `fwupdmgr refresh`, because nothing else keeps the list of available
    firmware current: openSUSE ships fwupd-refresh.timer switched off, and this
    app switches off Discover's notifier, which would otherwise do it. The
    refresh downloads only when its copy is more than a day old (the LVFS's
    own RefreshInterval) and otherwise answers "Metadata is up to date", so
    checking as often as the package check costs nothing. Its result is not
    looked at: with no network the copy already here still answers the
    question below. `get-updates` itself reads only what is on this computer.
    """
    if shutil.which("fwupdmgr") is None:
        return FirmwareResult(available=False)
    try:
        subprocess.run(
            ["fwupdmgr", "refresh", *_FWUPDMGR_QUIET],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )
        proc = subprocess.run(
            [
                "fwupdmgr", "get-updates", *_FWUPDMGR_QUIET,
                "--no-unreported-check", "--no-metadata-check", "--no-remote-check",
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout,
        )
    except FileNotFoundError:
        return FirmwareResult(available=False)
    except subprocess.TimeoutExpired:
        return FirmwareResult(error="fwupdmgr timed out")
    try:
        data = json.loads(proc.stdout or "{}")
    except ValueError:
        data = None
    if isinstance(data, dict) and isinstance(data.get("Error"), dict):
        err = data["Error"]
        if err.get("Code") == _FWUPD_NOTHING_TO_DO:
            return FirmwareResult()
        return FirmwareResult(error=str(err.get("Message") or "fwupdmgr failed"))
    try:
        return FirmwareResult(updates=parse_fwupd_updates(proc.stdout))
    except (ValueError, AttributeError, TypeError):
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        return FirmwareResult(
            error=detail[-1] if detail else f"fwupdmgr exited {proc.returncode}"
        )
