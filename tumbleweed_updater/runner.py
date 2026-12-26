"""Drives an update run through the embedded terminal.

An update is a short queue of shell commands fed one after another into a single
:class:`~tumbleweed_updater.pty_session.PtySession` attached to the terminal
widget:

1. ``pkexec run-update [extra dup args]``  - the ``zypper dup`` itself, fully
   interactive so the user answers zypper's prompts.
2. ``pkexec run-update --flatpak``        - system Flatpaks, as root, so the
   password given for the system update covers it.
3. ``flatpak --user update``               - per-user Flatpaks.
4. ``flatpak --user uninstall --unused``   - only with "Free up disk space";
   the system-wide runtimes are tidied inside step 2.
5. ``pkexec run-update --firmware``       - firmware through fwupd, as root,
   last, so that a refusal (on battery, say) holds up none of the software.

If a step exits non-zero the queue stops and the failure is reported; the user
can rerun. zypper's own snapshots (via ``snapper-zypp-plugin``) happen inside
step 1 - we do not manage snapshots ourselves.

A step marked ``best_effort`` is the exception to stopping on a failure: it is
tidying after the real work, so its failure is noted in the terminal and
nothing more. A step marked ``can_stop=False`` (firmware) greys out Stop while
it runs.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from PySide6.QtCore import QObject, QTimer, Signal

from .paths import HELPER_RUN_UPDATE, resolve_helper
from .mirrorspeed import ALLOW_SLOW_MIRRORS
from .progress import Phase, ZypperProgress, describe, finishing_permille
from .pty_session import PtySession


# How a step that was interrupted says so: zypper's own code for "stopped by a
# signal" (measured on 1.14.101: Ctrl-C at a question and while downloading),
# and the shell's code for Ctrl-C, which helper/run-update uses.
_STOPPED_EXITS = (105, 130)
# zypper's code for "c" at a question and for "n" at "Continue?" (measured,
# 1.14.103), but also for other ways of not getting started.
_ZYPPER_GAVE_UP = 4

# The progress row once Stop has been pressed.
STOPPING = "Stopping the update."
STOPPING_ZYPPER = f"{STOPPING} The package being installed finishes first."


@dataclass
class Step:
    label: str
    argv: list[str]
    # How the window names this step when it fails or is cancelled: a noun
    # phrase that starts a sentence, such as "The system update".
    what: str = "The update"
    # The zypper step. Its output carries zypper's package counters, which
    # progress.py reads for the progress bar, which then fills from start to
    # end; any other step gets a moving bar and its label.
    counts_packages: bool = False
    # "--download only" among the options: nothing is installed, so the bar is
    # full once the last package has been downloaded.
    download_only: bool = False
    # Tidying after the real work (removing unused Flatpak runtimes). A
    # failure is noted in the terminal and the queue carries on, the way the
    # helper treats zypper clean: the update itself has already worked.
    best_effort: bool = False
    # Which step this is, so the window can tell afterwards which of them
    # finished (UpdateRunner.succeeded): "zypper", "flatpak-system",
    # "flatpak-user", "flatpak-tidy" or "firmware".
    kind: str = ""
    # False for firmware: stopping a firmware install part way can leave the
    # device unusable, and Ctrl-C would only kill fwupdmgr while the fwupd
    # daemon carried on flashing, with the window reporting a cancel.
    can_stop: bool = True


def _downloads_only(args: list[str]) -> bool:
    """Whether zypper dup *args* ask for "--download only", either spelling."""
    for n, token in enumerate(args):
        if token == "--download=only":
            return True
        if token == "--download" and args[n + 1 : n + 2] == ["only"]:
            return True
    return False


class UpdateRunner(QObject):
    stepStarted = Signal(str)  # label
    finished = Signal(bool, str)  # ok, message
    # The progress bar under the window's buttons: its text, value and
    # maximum. A maximum of 0 means a moving bar with no count to show, which
    # only the Flatpak steps and a cancelled run use.
    progressChanged = Signal(str, int, int)

    def __init__(self, terminal, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._terminal = terminal
        self._queue: list[Step] = []
        self._session: PtySession | None = None
        self._running = False
        self._failed_label: str | None = None
        # The kinds of the steps that finished, for the window's restart offer:
        # a firmware refusal at the end must not lose the offer a finished
        # system update earned.
        self.succeeded: set[str] = set()
        # The system update ended at a question or before its first package.
        self.nothing_installed = False
        self._step: Step | None = None
        self._step_no = 0
        self._steps = 0
        self._installs_nothing = False
        self._progress: ZypperProgress | None = None
        # Set once Ctrl-C has gone to a step: zypper may still finish the
        # package it is on, and the bar must not carry on as if nothing
        # happened.
        self._cancelling = False
        self._dropped_steps = False  # Stop was pressed with steps still to come
        self._last_progress: tuple[str, int, int] | None = None
        # After the zypper step's last package, while its scripts, snapshot
        # and clean-up run, this moves the bar on by the clock
        # (progress.finishing_permille). None until then.
        self._finishing_since: float | None = None
        self._creep = QTimer(self)
        self._creep.setInterval(500)
        self._creep.timeout.connect(self._emit_progress)

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def can_stop(self) -> bool:
        """Whether Stop may be offered for the step running now."""
        return self._step is None or self._step.can_stop

    @property
    def is_stopping(self) -> bool:
        """Whether Stop has been pressed and the step has not ended yet."""
        return self._running and self._cancelling

    @property
    def outlives_the_app(self) -> bool:
        """Whether the running step carries on if the app goes away.

        Measured for the zypper step only (helper/run-update): it finishes
        what it is installing, or stops if it needs an answer.
        """
        return self._running and self._step is not None and self._step.kind == "zypper"

    def build_queue(
        self,
        *,
        do_zypper: bool,
        dup_args: list[str] | None = None,
        cleanup: bool = False,
        do_flatpak_system: bool = False,
        do_flatpak_user: bool = False,
        flatpak_yes: bool = False,
        allow_slow_mirrors: bool = False,
        do_firmware: bool = False,
    ) -> list[Step]:
        steps: list[Step] = []
        yes = ["-y"] if flatpak_yes else []
        if do_zypper:
            argv = ["pkexec", resolve_helper(HELPER_RUN_UPDATE)]
            # The helper strips its own options only while they lead, so this
            # and --cleanup both go before the dup args.
            if allow_slow_mirrors:
                argv.append(ALLOW_SLOW_MIRRORS)
            if cleanup:
                argv.append("--cleanup")
            argv += dup_args or []
            steps.append(
                Step(
                    "Updating the system",
                    argv,
                    "The system update",
                    counts_packages=True,
                    download_only=_downloads_only(dup_args or []),
                    kind="zypper",
                )
            )
        if do_flatpak_system:
            # The helper removes the system-wide unused runtimes itself, as
            # root, so the one password covers that too. It takes --cleanup
            # before -y and in no other order.
            steps.append(
                Step(
                    "Updating Flatpak apps for all users",
                    [
                        "pkexec",
                        resolve_helper(HELPER_RUN_UPDATE),
                        "--flatpak",
                        *(["--cleanup"] if cleanup else []),
                        *yes,
                    ],
                    "The Flatpak update for all users",
                    kind="flatpak-system",
                )
            )
        if do_flatpak_user:
            steps.append(
                Step(
                    "Updating your Flatpak apps",
                    ["flatpak", "--user", "update", *yes],
                    "The update of your Flatpak apps",
                    kind="flatpak-user",
                )
            )
            if cleanup:
                steps.append(
                    Step(
                        "Removing Flatpak runtimes your apps no longer use",
                        ["flatpak", "--user", "uninstall", "--unused", *yes],
                        "Removing unused Flatpak runtimes",
                        best_effort=True,
                        kind="flatpak-tidy",
                    )
                )
        if do_firmware:
            # Never -y: see FWUPDMGR_UPDATE in helper/run-update.
            steps.append(
                Step(
                    "Updating firmware",
                    ["pkexec", resolve_helper(HELPER_RUN_UPDATE), "--firmware"],
                    "The firmware update",
                    kind="firmware",
                    can_stop=False,
                )
            )
        return steps

    def start(self, steps: list[Step]) -> None:
        if self._running or not steps:
            return
        self._queue = list(steps)
        self._running = True
        self._failed_label = None
        self.succeeded = set()
        self.nothing_installed = False
        self._step_no = 0
        self._steps = len(steps)
        # zypper options typed in Settings that stop short of installing.
        self._installs_nothing = any(
            step.kind == "zypper" and (step.download_only or "--dry-run" in step.argv)
            for step in steps
        )
        self._cancelling = False
        self._last_progress = None
        self._stop_creeping()
        # The terminal is the caller's to clear, before it writes the
        # introduction to the run. Clearing it here wiped that introduction
        # before anyone could read it.
        self._next()

    def cancel(self) -> bool:
        """Ask the running step to stop. False if nothing could be asked.

        Ctrl-C first, because the zypper step runs as root through pkexec and a
        signal from this process would be refused; SIGTERM is only a fallback
        for the per-user Flatpak step, which runs as us.

        Once only: zypper takes a second Ctrl-C to mean "leave at once",
        wherever it has got to. Anyone who wants that can still press Ctrl-C
        in the terminal.
        """
        if self._session is None or not self._session.is_running:
            return False
        if not self.can_stop:
            return False
        if self._cancelling:
            return True
        self._dropped_steps = bool(self._queue)
        self._queue.clear()  # stop at the current step, whatever it answers
        asked = self._session.interrupt() or self._session.terminate()
        if asked:
            self._cancelling = True
            self._stop_creeping()
            self._emit_progress()
        return asked

    # -- queue pump ---------------------------------------------------------- #

    def _next(self) -> None:
        if not self._queue:
            self._running = False
            self._terminal.detach()
            self.finished.emit(
                True,
                "Finished. No system packages were installed."
                if self._installs_nothing
                else "All updates completed.",
            )
            return

        step = self._queue.pop(0)
        self.stepStarted.emit(step.label)
        self._terminal.append_notice(f"\x1b[1;33m*** {step.label} ***\x1b[0m")

        session = PtySession(self)
        session.finished.connect(lambda code, s=step: self._step_done(s, code))
        self._session = session
        self._terminal.attach(session)  # wires session.output -> terminal.feed
        self._step = step
        self._step_no += 1
        self._progress = (
            ZypperProgress(step.download_only) if step.counts_packages else None
        )
        session.output.connect(self._on_output)
        self._emit_progress()
        rows, cols = self._terminal.grid_size()
        session.start(step.argv, rows=rows, cols=cols)

    def _on_output(self, data: bytes) -> None:
        if self._progress is None or self._cancelling:
            return
        if self._progress.feed(data):
            self._emit_progress()

    def _emit_progress(self) -> None:
        if self._cancelling:
            zypper = self._step is not None and self._step.kind == "zypper"
            update = (STOPPING_ZYPPER if zypper else STOPPING, 0, 0)
        elif self._step is None:
            return
        else:
            snap = self._progress.snapshot if self._progress else None
            text = describe(self._step.label, snap, self._step_no, self._steps)
            if snap is None:
                # Not zypper: nothing to count, so the bar moves.
                update = (text, 0, 0)
            elif snap.phase is Phase.FINISHING:
                # Every package is in; scripts, the closing snapshot and the
                # clean-up are left, and zypper counts none of them.
                if self._finishing_since is None:
                    self._finishing_since = time.monotonic()
                    self._creep.start()
                elapsed = time.monotonic() - self._finishing_since
                update = (text, finishing_permille(elapsed), 1000)
            else:
                # One bar for the whole step, empty until the first count.
                update = (text, snap.permille, 1000)
        # zypper redraws its lines many times a second; only a change is sent.
        if update != self._last_progress:
            self._last_progress = update
            self.progressChanged.emit(*update)

    def _stop_creeping(self) -> None:
        self._creep.stop()
        self._finishing_since = None

    def _step_done(self, step: Step, code: int) -> None:
        self._stop_creeping()
        if self._session is not None:
            self._terminal.detach()
            self._session.deleteLater()
            self._session = None

        # zypper: 0 ok, 102 reboot needed, 103 restart needed - all successful.
        if code in (0, 102, 103):
            self.succeeded.add(step.kind)
            self._terminal.append_notice("\x1b[1;32m*** done ***\x1b[0m")
            if self._cancelling:
                # Too far along to stop. "All updates completed" would be
                # untrue if Stop dropped the steps after it.
                self._running = False
                message = f"{step.what} was too far along to stop, so it finished."
                if self._dropped_steps:
                    message += " The updates after it did not run."
                self.finished.emit(True, message)
                return
            self._next()
            return
        # A Stop still stops the run, whatever exit code the step chose on
        # Ctrl-C: the queue was cleared when it was asked for, and the run must
        # not report success.
        if step.best_effort and code > 0 and not self._cancelling:
            self._terminal.append_notice(
                f"\x1b[1;33m*** “{step.label}” did not work (exit {code}). "
                "The updates themselves are installed. ***\x1b[0m"
            )
            self._next()
            return

        self._running = False
        self._queue.clear()
        self._failed_label = step.label
        # The terminal keeps the exit code as the record of what happened; the
        # message goes to the window's banner, so it is plain words.
        if code < 0 or self._cancelling or code in _STOPPED_EXITS:
            record = f"“{step.label}” was stopped" + (
                f" (exit {code})." if code > 0 else "."
            )
            reason = (
                f"{step.what} was stopped. The terminal below shows how far "
                "it got. Press Update now when you want to install the rest."
            )
        elif (
            step.kind == "zypper"
            and code == _ZYPPER_GAVE_UP
            and self._progress is not None
            and not self._progress.installed_any
        ):
            # Saying no is not a failure, and zypper does not tell the two
            # apart. No package counter was seen, so this much is certain.
            self.nothing_installed = True
            record = f"“{step.label}” ended before installing anything (exit {code})."
            reason = (
                f"{step.what} ended before it installed anything. If you "
                "cancelled it, you can update whenever you are ready. If not, "
                "the terminal below shows why."
            )
        else:
            record = f"“{step.label}” failed (exit {code})."
            reason = (
                f"{step.what} did not finish. The terminal below shows what "
                "happened."
            )
        self._terminal.append_notice(f"\x1b[1;31m*** {record} ***\x1b[0m")
        self.finished.emit(False, reason)
