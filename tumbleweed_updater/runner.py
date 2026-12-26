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

An update is run for the terminal or for the window's own screen. For the
window, zypper gets no "-y" and helper/run-update works out first what it will
do. The runner then answers "Continue?" itself if the user did not want to be
asked, and reports every other question (``asked``). Both kinds run in the same
terminal, which can be looked at and typed in at any time.

A step marked ``best_effort`` is the exception to stopping on a failure: it is
tidying after the real work, so its failure is noted in the terminal and
nothing more. A step marked ``can_stop=False`` (firmware) greys out Stop while
it runs.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, replace

from PySide6.QtCore import QObject, QTimer, Signal

from .follow import FlatpakFollower, PackageFollower, Stage
from .paths import HELPER_RUN_UPDATE, resolve_helper
from .mirrorspeed import ALLOW_SLOW_MIRRORS
from .progress import Phase, ZypperProgress, describe, finishing_permille
from .pty_session import PtySession
from .questions import Kind, Listener, Question, by_number
from .sources import Package, package_lists
from .statusfile import CHANGED, GO, Plan, read_plan
from .wording import names_text


# How a step that was interrupted says so: zypper's own code for "stopped by a
# signal" (measured on 1.14.101: Ctrl-C at a question and while downloading),
# and the shell's code for Ctrl-C, which helper/run-update uses.
_STOPPED_EXITS = (105, 130)
# zypper's code for "c" at a question and for "n" at "Continue?" (measured,
# 1.14.103), but also for other ways of not getting started.
_ZYPPER_GAVE_UP = 4

# Everything is installed, but a package's own set-up script reported an error
# (measured, 1.14.101).
_SCRIPT_FAILED = 107

# Ctrl-U: takes back what has been typed on the line so far.
_ERASE_LINE = b"\x15"

# How long the output has to rest at a question before it counts as one. zypper
# writes a question in one go, so this only has to outlast a slow moment.
_QUIET_MS = 400
# The same for a line that only looks like a question, "User Name: " say.
_QUIET_LONGER_MS = 1600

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


def installs_nothing(dup_args: list[str]) -> bool:
    """Whether these options, typed in Settings, stop short of installing."""
    return _downloads_only(dup_args) or "--dry-run" in dup_args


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
    # A question that the user has to answer (questions.Question), and that it
    # has been answered, with answer() or in the terminal.
    asked = Signal(object)
    answered = Signal()
    # What zypper is about to do (statusfile.Plan), as helper/run-update found
    # just before starting it. Only for an update run for the window.
    planned = Signal(object)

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
        self._quiet = QTimer(self)
        self._quiet.setSingleShot(True)
        self._quiet.timeout.connect(self._on_quiet)
        self._reset_run("", False, [])

    def _reset_run(self, window: str, agree: bool, packages: list[Package]) -> None:
        self._window = window
        self._agree = agree
        self.plan: Plan | None = None
        self.packages = packages
        self.follower = PackageFollower(packages)
        self.flatpak = FlatpakFollower()
        self._listener: Listener | None = None
        self.question: Question | None = None
        self._asked_at = 0
        self._times: Counter = Counter()
        self._second_look = False
        self._told_to_stop = False
        self._went_ahead = False  # past zypper's "Continue?"
        self._outdated = False  # other package lists than the plan's
        self._clashed = False  # zypper asked how to settle a clash
        # For the finished screen: packages left out because they could not be
        # installed, whether a set-up script failed, and whether packages had
        # something to say, which is in the terminal.
        self.skipped: list[str] = []
        # What Flatpak and fwupdmgr were told, by step: after a "no" they end as
        # if all had gone well.
        self.replies: dict[str, set[str]] = {}
        self.script_failed = False
        self.notes = False
        # When each stage began, in order. The last entry is the current one.
        self._stages: list[tuple[Stage | None, float]] = []

    @property
    def for_the_window(self) -> bool:
        """Whether this update was started for the window's own screen."""
        return bool(self._window)

    @property
    def changed(self) -> bool:
        """Nothing was installed, because it was no longer what was shown."""
        return self._outdated or (self.plan is not None and self.plan.outcome == CHANGED)

    @property
    def plan_holds(self) -> bool:
        """Whether zypper is doing what the plan says. If not, only its own
        summary, in the terminal, tells what it will do."""
        plan = self.plan
        return (
            plan is not None
            and plan.outcome == GO
            and plan.zypper.error is None
            and not self._clashed
        )

    @property
    def was_stopped(self) -> bool:
        """The user ended the last update: Stop, or an answer that means it."""
        return self._cancelling or self._told_to_stop

    @property
    def installed_nothing(self) -> bool:
        """Whether that is certain. Only zypper's counters tell."""
        return (
            not self.succeeded
            and self._progress is not None
            and not self._progress.installed_any
        )

    @property
    def progress(self) -> ZypperProgress | None:
        return self._progress

    @property
    def step_kind(self) -> str:
        """Which step is running, or "" between updates."""
        return self._step.kind if self._step is not None and self._running else ""

    @property
    def total_seconds(self) -> int:
        """How long the whole update has taken, waiting for the user left out."""
        return sum(self.seconds(s) for s in Stage if s is not Stage.CONFIRM)

    @property
    def minutes_ago(self) -> int:
        """When it started, in whole minutes."""
        return int((time.monotonic() - self._stages[0][1]) / 60) if self._stages else 0

    @property
    def doing(self) -> str:
        """The helper's own heading for what it is doing now."""
        return self._listener.heading if self._listener else ""

    @property
    def stage(self) -> Stage | None:
        return self._stages[-1][0] if self._stages else None

    @property
    def last_stage(self) -> Stage | None:
        """Where the update is, or where it was when it ended."""
        return next((s for s, _began in reversed(self._stages) if s is not None), None)

    def seconds(self, stage: Stage) -> int:
        """How long *stage* has taken so far, over all the times it came up."""
        ends = [began for _s, began in self._stages[1:]] + [time.monotonic()]
        return round(
            sum(
                end - began
                for (which, began), end in zip(self._stages, ends)
                if which is stage
            )
        )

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
        window: str = "",
        answer: list[str] | None = None,
    ) -> list[Step]:
        """*window* is the number of an update run for the window's own screen,
        and *answer* what the user chose there (helper/run-update --keep, …)."""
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
            if window:
                argv += [f"--window={window}", *(answer or [])]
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

    def start(
        self,
        steps: list[Step],
        *,
        window: str = "",
        agree: bool = False,
        packages: list[Package] | None = None,
    ) -> None:
        """Run *steps*. *window* as for build_queue().

        *agree* answers zypper's "Continue?", for a user who does not want to
        be asked. *packages* is the list the window shows, until the helper has
        worked out its own.
        """
        if self._running or not steps:
            return
        self._reset_run(window, agree, list(packages or []))
        self._queue = list(steps)
        self._running = True
        self._failed_label = None
        self.succeeded = set()
        self.nothing_installed = False
        self._step_no = 0
        self._steps = len(steps)
        # zypper options typed in Settings that stop short of installing.
        self._installs_nothing = any(
            step.kind == "zypper" and installs_nothing(step.argv)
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
            self._quiet.stop()
            self._question_gone()
            self._stop_creeping()
            self._emit_progress()
        return asked

    # -- questions ------------------------------------------------------------ #

    def times_asked(self) -> int:
        """How often the question waiting now has come up, this time included.
        For a package that will not install, only about that package."""
        return self._times[self._question_key()] if self.question else 0

    def _question_key(self) -> tuple:
        kind = self.question.kind
        return kind, self.follower.current if kind is Kind.INSTALL else None

    def answer(self, text: str, *, stops: bool = False) -> None:
        """Answer the question that is waiting. *stops* when that ends the
        update, so that the end is not reported as a failure."""
        if self.question is None or self._session is None:
            return
        if self.question.kind is Kind.INSTALL and text == by_number(3):
            self.follower.skip_current()
            if self.follower.current is not None:
                self.skipped.append(self.packages[self.follower.current].name)
        if self.question.kind in (Kind.FLATPAK, Kind.FIRMWARE):
            self.replies.setdefault(self._step.kind, set()).add(text)
        if stops:
            self._told_to_stop = True
            self._agree = False
        self._send(text)
        self._question_gone()

    def _send(self, text: str) -> None:
        # Not together with half an answer that somebody typed in the terminal.
        self._session.write(_ERASE_LINE + text.encode() + b"\n")

    def _question_gone(self) -> None:
        if self.question is not None:
            if self.question.kind is Kind.CONTINUE:
                self._went_ahead = True
            self.question = None
            self._note_stage()
            self.answered.emit()

    def _on_quiet(self) -> None:
        """The output has rested for a moment. Is something being asked?"""
        if self._listener is None or self._cancelling or self.question is not None:
            return
        question = self._listener.question()
        if question is None:
            return
        if question.kind is Kind.OTHER and not self._second_look:
            self._second_look = True
            self._quiet.start(_QUIET_LONGER_MS)
            return
        if question.kind is Kind.INSTALL and not self.follower.failed(question.words):
            # A download between two packages ("--download as-needed"), say. The
            # answers for a package that will not install do not fit.
            question = replace(question, kind=Kind.OTHER)
        if self._window and question.kind is Kind.CONTINUE and self.plan_holds:
            if package_lists() != self.plan.lists:
                self._outdated = True
                self._send(by_number(2))  # no
                return
            if self._agree:
                # Enter alone is zypper's own default, which is what "-y" gives.
                self._send("")
                return
        self._clashed = self._clashed or question.kind is Kind.CLASH
        if self._window and question.kind is Kind.NOTES:
            self.notes = True
            self._send(by_number(1))
            return
        self.question = question
        self._asked_at = self._listener.lines_read
        self._times[self._question_key()] += 1
        self._note_stage()
        self.asked.emit(question)

    def _read_plan(self) -> None:
        if not self._window or self.plan is not None:
            return
        self.plan = read_plan(self._window)
        if self.plan is not None and not self.changed:
            self.packages = self.plan.zypper.packages
            self.follower = PackageFollower(self.packages)
            self.planned.emit(self.plan)

    # -- stages --------------------------------------------------------------- #

    def _note_stage(self) -> None:
        stage = self._stage_now()
        if stage is not self.stage:
            self._stages.append((stage, time.monotonic()))

    def _stage_now(self) -> Stage | None:
        kind = self._step.kind.partition("-")[0] if self._step and self._running else ""
        if kind != "zypper":
            return {"flatpak": Stage.FLATPAK, "firmware": Stage.FIRMWARE}.get(kind)
        if self.question is not None and self.question.kind is Kind.CONTINUE:
            return Stage.CONFIRM
        if self.question is not None and self.question.kind is Kind.INSTALL:
            return Stage.INSTALL
        if self._outdated:
            return Stage.READY
        phase = self._progress.snapshot.phase if self._progress else Phase.WAITING
        if phase is Phase.WAITING:
            agreed = self._went_ahead or (self._listener and self._listener.agreed)
            return Stage.DOWNLOAD if agreed else Stage.READY
        if phase is Phase.DOWNLOADING:
            return Stage.DOWNLOAD
        # The counter is full as soon as the last package starts.
        if phase is Phase.INSTALLING or self.follower.busy:
            return Stage.INSTALL
        return Stage.FINISH

    # -- queue pump ---------------------------------------------------------- #

    def _next(self) -> None:
        if not self._queue:
            self._running = False
            self._note_stage()
            self._terminal.detach()
            if self._installs_nothing:
                message = "Finished. No system packages were installed."
            elif self.skipped:
                message = (
                    f"The updates are installed, except {names_text(self.skipped)}, "
                    f"which {'stays' if len(self.skipped) == 1 else 'stay'} at the "
                    "currently installed version."
                )
            else:
                message = "All updates completed."
            self.finished.emit(True, message)
            return

        step = self._queue.pop(0)
        self.stepStarted.emit(step.label)
        self._terminal.append_notice(f"\x1b[1;33m*** {step.label} ***\x1b[0m")

        session = PtySession(self)
        # Not a lambda: the session would then keep this runner alive, and one
        # that nothing else holds is freed while the session is being deleted,
        # which deletes the session a second time.
        session.finished.connect(self._step_done)
        self._session = session
        self._terminal.attach(session)  # wires session.output -> terminal.feed
        self._step = step
        self._step_no += 1
        self._progress = (
            ZypperProgress(step.download_only) if step.counts_packages else None
        )
        self._listener = Listener(step.kind, self._progress)
        session.output.connect(self._on_output)
        self._note_stage()
        self._emit_progress()
        rows, cols = self._terminal.grid_size()
        session.start(step.argv, rows=rows, cols=cols)

    def _on_output(self, data: bytes) -> None:
        self._listener.feed(data)  # before the counters: see there
        self._second_look = False
        if self.question is not None and self._listener.lines_read > self._asked_at:
            self._question_gone()  # answered in the terminal
        if not self._cancelling:
            self._quiet.start(_QUIET_MS)
        if self._listener.heading.startswith(("zypper ", "Not started")):
            self._read_plan()
        if self._step.kind.startswith("flatpak"):
            self.flatpak.feed(data)
        if self._progress is None:
            return
        self.follower.feed(data)
        changed = self._progress.feed(data)
        self._note_stage()
        if changed and not self._cancelling:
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

    def _step_done(self, code: int) -> None:
        step = self._step
        self._stop_creeping()
        self._quiet.stop()
        self._question_gone()
        if step.kind == "zypper":
            self._read_plan()
        if self._session is not None:
            self._terminal.detach()
            self._session.deleteLater()
            self._session = None

        # zypper: 0 ok, 102 reboot needed, 103 restart needed - all successful.
        # So is 107 from it, which it also gives for a package that was left out.
        partly = step.kind == "zypper" and code == _SCRIPT_FAILED
        self.script_failed = partly and not self.skipped or self.script_failed
        if code in (0, 102, 103) or partly:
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
        self._note_stage()
        self._queue.clear()
        self._failed_label = step.label
        # The terminal keeps the exit code as the record of what happened; the
        # message goes to the window's banner, so it is plain words.
        if self.changed:
            self.nothing_installed = True
            record = f"“{step.label}” was not started (exit {code})."
            reason = (
                "The updates have changed since the list was made, so nothing was "
                "installed. Look at the new list, then press Update now again."
            )
        elif code < 0 or self.was_stopped or code in _STOPPED_EXITS:
            record = f"“{step.label}” was stopped" + (
                f" (exit {code})." if code > 0 else "."
            )
            if self._window and self.installed_nothing:
                self.nothing_installed = True
                reason = f"{step.what} was stopped before it installed anything."
            elif self._window:
                reason = (
                    f"{step.what} was stopped, and the list shows how far it got. "
                    "To install the remaining updates, press Done and then Update now."
                )
            else:
                reason = (
                    f"{step.what} was stopped. The terminal shows how far it got. "
                    "Press Update now when you want to install the remaining updates."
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
                "the terminal shows why."
            )
        else:
            record = f"“{step.label}” failed (exit {code})."
            reason = (
                f"{step.what} did not finish. The terminal shows what happened."
            )
        self._terminal.append_notice(f"\x1b[1;31m*** {record} ***\x1b[0m")
        self.finished.emit(False, reason)
