"""Keeps the update screen in step with what the update is doing.

runscreen.py and choices.py say what there is to show and runview.py draws it.
This follows the runner between them: which of the screen's states applies, what
the user has picked, and what is done with an answer. The window decides when an
update starts, and shows the terminal instead when asked to. See
docs/design/window.md.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import QObject, QTimer, Signal

from . import choices, runscreen
from .choices import Answer, Card, Choice, Option, Pick
from .follow import Stage, State
from .questions import Kind, Question
from .runner import UpdateRunner
from .runscreen import Group, Mode, Now, Row, Work
from .runview import RunView
from .sources import FirmwareUpdate, FlatpakRef, ZypperResult
from .wording import WAITING_FOR_A_CHOICE

# In place of a question that only the terminal can take. The user opens it: the
# window does not change to another view by itself (docs/design/window.md).
_IN_TERMINAL = Card(
    "The update needs an answer in the terminal",
    "The question is below. Press Show terminal, type your answer there and press "
    "Enter.",
    (),
)


_CLOCK_MS = 5000


class UpdateScreen(QObject):
    # The headline or the buttons may have to change.
    changed = Signal()
    # A question has come up that only the terminal can take.
    needsTerminal = Signal()

    def __init__(self, runner: UpdateRunner, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._runner = runner
        self.view = RunView()
        self.mode: Mode | None = None
        self.work = Work()
        self.choice: Choice | None = None
        self.pick: Pick | None = None
        self.offer_restart = False
        self._restart = False
        self._offered: Callable[[Pick | None], Work] | None = None
        self._at_stake: list[str] = []
        self._groups: list[Group] = []
        self._card: Card | None = None
        self._left = 0
        self._stopped_text = ""
        self._offer_terminal = False
        self._headline: tuple[str, str | None] | None = None
        # The headline says how long ago the update started. The view has no
        # ticks to give while the terminal is shown in its place.
        self._clock = QTimer(self)
        self._clock.setInterval(_CLOCK_MS)
        self._clock.timeout.connect(self._refresh_headline)
        self.view.picked.connect(self._on_picked)
        self.view.answered.connect(self._on_answered)
        self.view.tick.connect(self.draw)
        runner.asked.connect(self._on_asked)
        runner.answered.connect(self._on_question_gone)
        runner.planned.connect(self._on_planned)
        runner.stepStarted.connect(lambda _label: self.draw())

    # -- before an update ----------------------------------------------------- #

    @property
    def option(self) -> Option | None:
        """The answer selected on the choice screen, if there is one yet."""
        if self.mode is not Mode.CHOICE:
            return None
        return next((o for o in self.choice.options if o.pick is self.pick), None)

    def offer(
        self,
        z: ZypperResult,
        choice: Choice,
        *,
        confirm: bool,
        flatpaks: list[FlatpakRef],
        firmware: list[FirmwareUpdate],
    ) -> None:
        """Show the choice about the clash in *z*. Another check may bring the
        same one again, and then what the user has selected stays selected."""
        picks = [o.pick for o in choice.options]
        if self.pick not in picks or z.at_stake != self._at_stake:
            self.pick = choice.first
        self._at_stake = list(z.at_stake)
        self.choice = choice
        self._offered = lambda pick: runscreen.work(
            z,
            next((o for o in choice.options if o.pick is pick), None),
            system=True,
            confirm=confirm,
            flatpaks=flatpaks,
            firmware=firmware,
        )
        self.mode = Mode.CHOICE
        self._take(self._offered(self.pick))

    def _on_picked(self, pick: Pick) -> None:
        if self.mode is Mode.CHOICE:
            self.pick = pick
            self._take(self._offered(pick))
            # The button may now be Keep instead of Update now.
            self._say_changed()

    def _take(self, work: Work) -> None:
        self.work = work
        self._groups = runscreen.groups(work)
        self.draw()

    # -- an update ------------------------------------------------------------ #

    def begin(self, work: Work, left: int = 0) -> None:
        """An update of *work* starts. *left* updates on offer are not in it."""
        self.mode = Mode.RUNNING
        self._left = left
        self._card = None
        self.offer_restart = False
        self._clock.start()
        self._take(work)

    def finish(self, *, offer_restart: bool, restart: bool) -> None:
        """It worked. *restart* if the computer needs one, *offer_restart* if
        the window shows a button for it."""
        self.mode = Mode.FINISHED
        self.offer_restart = offer_restart
        self._restart = restart
        if not self._runner.skipped:
            self._groups = runscreen.groups(self.work, done=True)
        self.draw()

    def stop(self, text: str, *, offer_terminal: bool) -> None:
        """It did not. *offer_terminal* as another way to update."""
        self.mode = Mode.STOPPED
        self._stopped_text = text
        self._offer_terminal = offer_terminal
        self.draw()

    def offer_terminal(self, on: bool) -> None:
        """A check since then may have changed whether the terminal can help."""
        if self.mode is Mode.STOPPED and on is not self._offer_terminal:
            self._offer_terminal = on
            self.draw()

    def dismiss(self) -> None:
        """Back to the list."""
        self.mode = None
        self.pick = None
        self._say_changed()

    # -- questions ------------------------------------------------------------ #

    @property
    def confirming(self) -> bool:
        """Whether zypper waits at "Continue?" with the list the screen shows."""
        question = self._runner.question
        return (
            self.mode is Mode.RUNNING
            and question is not None
            and question.kind is Kind.CONTINUE
            and self._can_answer(question)
        )

    @property
    def card_stops(self) -> bool:
        """Whether an answer of the question on the screen stops the update."""
        card = self._card if self.mode is Mode.RUNNING else None
        return card is not None and any(a.stops for a in card.answers)

    @property
    def terminal_has_it(self) -> bool:
        """Whether the question that is waiting can only be answered there."""
        return self.mode is Mode.RUNNING and self._card is _IN_TERMINAL

    def _can_answer(self, question: Question) -> bool:
        """Whether the screen may answer, or the user has to in the terminal.

        An update started for the terminal is answered there. So is "Continue?"
        when what follows it is not what the screen shows."""
        if not self._runner.for_the_window:
            return False
        return question.kind is not Kind.CONTINUE or self._runner.plan_holds

    def _on_asked(self, question: Question) -> None:
        if self.mode is not Mode.RUNNING:
            return
        self._card = None
        if not self.confirming:
            if self._can_answer(question):
                self._card = choices.during(question, self._runner.times_asked())
            self._card = self._card or _IN_TERMINAL
            self.view.show_question(self._steps(), self._card, question.words)
        self.draw()
        self._say_changed()
        if self.terminal_has_it:
            self.needsTerminal.emit()

    def _on_question_gone(self) -> None:
        if self.mode is not Mode.RUNNING:
            return
        self._card = None
        self.draw()
        self._say_changed()

    def _on_answered(self, answer: Answer) -> None:
        self._runner.answer(answer.send, stops=answer.stops)

    def confirm(self) -> None:
        """Go ahead with the list on the screen."""
        if self.confirming:
            self._runner.answer("")

    def _on_planned(self, plan) -> None:
        """The helper has worked out what zypper is about to do."""
        if self.mode is Mode.RUNNING:
            z = plan.zypper
            self._take(
                replace(
                    self.work,
                    packages=z.packages,
                    replaced=z.replaced,
                    download=z.download_size,
                )
            )

    # -- drawing -------------------------------------------------------------- #

    def draw(self) -> None:
        """Show how things stand. Also called several times a second while an
        update runs, so whatever has not changed is left alone."""
        if self.mode is None:
            return
        if self.mode is Mode.CHOICE:
            # There is nothing to list until an answer is selected.
            groups = self._groups if self.pick else None
            self.view.show_choice(self.choice, self.pick, self._steps(), groups)
        elif self.mode is Mode.FINISHED:
            notes = runscreen.finished_notes(
                script_failed=self._runner.script_failed, notes=self._runner.notes
            )
            self.view.show_finished(self._steps(), notes, self._groups, self._state_of)
        elif self.mode is Mode.STOPPED:
            self.view.show_stopped(
                self._steps(),
                self._stopped_text,
                self._offer_terminal,
                self._groups,
                self._state_of,
            )
        elif self.confirming:
            text = runscreen.confirm_text(self.work)
            self.view.show_confirm(self._steps(), text, self._groups)
        elif self._card is None:
            self.view.show_running(
                self._steps(), self._now(), self._groups, self._state_of
            )
        self._refresh_headline()

    def _refresh_headline(self) -> None:
        if self.mode is not Mode.RUNNING:
            self._clock.stop()
        if self.headline() != self._headline:
            self._say_changed()

    def _say_changed(self) -> None:
        self._headline = self.headline()
        self.changed.emit()

    def _steps(self) -> list[runscreen.Step]:
        r = self._runner
        ended = self.mode in (Mode.FINISHED, Mode.STOPPED)
        return runscreen.steps(
            self.work,
            self.mode,
            r.last_stage if ended else r.stage,
            r.seconds,
            asking=r.question is not None,
            left_out=self._left_out() if ended else frozenset(),
        )

    def _left_out(self) -> frozenset[Stage]:
        """The steps that Stop dropped although the one before them finished."""
        # The apps for all users and the user's own are updated one after the
        # other, so Stop can come between them.
        wanted = {
            Stage.FLATPAK: {f"flatpak-{f.installation}" for f in self.work.flatpaks},
            Stage.FIRMWARE: {"firmware"} if self.work.firmware else set(),
        }
        done = set(self._runner.succeeded)
        return frozenset(stage for stage, kinds in wanted.items() if kinds - done)

    def _state_of(self, row: Row) -> tuple[State, str]:
        r = self._runner
        return runscreen.row_state(
            row,
            r.follower.states,
            r.step_kind,
            r.succeeded,
            r.replies,
            ended=self.mode is not Mode.RUNNING,
        )

    def _now(self) -> Now:
        r = self._runner
        if r.is_stopping:
            zypper = r.step_kind == "zypper"
            left = "The package being installed finishes first." if zypper else ""
            return Now("Stopping the update", None, left)
        follower, total = r.follower, len(self.work.packages)
        done = sum(s in (State.DONE, State.BUSY, State.SKIPPED) for s in follower.states)
        if r.stage is Stage.DOWNLOAD:
            done = sum(s is not State.WAITING for s in follower.states)
        package = None
        if follower.current is not None and follower.current < total:
            package = self.work.packages[follower.current]
        return runscreen.now(
            r.stage,
            doing=r.doing,
            got=follower.got,
            need=follower.need,
            speed=follower.speed,
            done=done,
            total=total,
            package=package,
            flatpak=r.flatpak.share,
            flatpaks=[
                f for f in self.work.flatpaks if f"flatpak-{f.installation}" == r.step_kind
            ],
        )

    def headline(self) -> tuple[str, str | None] | None:
        """The window's headline and the line under it, or None to leave them
        to the window. The line is None where the window's own fits."""
        r = self._runner
        if self.mode is Mode.CHOICE:
            return WAITING_FOR_A_CHOICE, None
        if self.mode is Mode.RUNNING:
            return runscreen.running_headline(
                r.minutes_ago,
                asking=r.question is not None,
                confirming=self.confirming,
            )
        if self.mode is Mode.FINISHED:
            said_no = any("n" in replies for replies in r.replies.values())
            return runscreen.finished_headline(
                self.work,
                seconds=r.total_seconds,
                restart=self._restart,
                left=self._left,
                skipped=r.skipped,
                declined=said_no or bool(self._left_out()),
            )
        if self.mode is Mode.STOPPED:
            return runscreen.stopped_headline(
                nothing=r.installed_nothing or r.nothing_installed,
                system_done="zypper" in r.succeeded,
                stopped=r.was_stopped,
            )
        return None
