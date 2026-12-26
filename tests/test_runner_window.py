"""An update run for the window's own screen: the runner answers what the user
settled beforehand and hands every other question to the window. A shell script
stands in for the helper, printing what zypper prints."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from tumbleweed_updater import runner as runner_module
from tumbleweed_updater.follow import Stage, State
from tumbleweed_updater.questions import Kind
from tumbleweed_updater.runner import Step, UpdateRunner
from tumbleweed_updater.sources import Action, Package, ZypperResult
from tumbleweed_updater.statusfile import CHANGED, GO, Plan
from tumbleweed_updater.terminal import TerminalWidget

HEADING = "echo '==> zypper --no-refresh dup'\n"
CONTINUE = "printf 'Continue? [y/n/v/...? shows all options] (y): '; read a; echo \"got <$a>\"\n"
OTHER = Package("other", Action.UPGRADE, "2-1", "1-1", "noarch")
LIB = Package("lib", Action.UPGRADE, "2-1", "1-1", "noarch")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _quick(monkeypatch):
    monkeypatch.setattr(runner_module, "_QUIET_MS", 60)
    monkeypatch.setattr(runner_module, "_QUIET_LONGER_MS", 120)
    monkeypatch.setattr(runner_module, "package_lists", lambda: "oss 1")


def _wait(pred, timeout=5000):
    loop, poll = QEventLoop(), QTimer()
    poll.setInterval(10)
    poll.timeout.connect(lambda: loop.quit() if pred() else None)
    poll.start()
    QTimer.singleShot(timeout, loop.quit)
    loop.exec()
    poll.stop()
    return pred()


class Run:
    def __init__(self, monkeypatch, script, *, kind="zypper", plan=GO, more=(), lists="oss 1",
                 error=None, **options):
        self.term = TerminalWidget()
        self.runner = UpdateRunner(self.term)
        self.questions, self.answered, self.plans, self.results = [], [], [], []
        self.runner.asked.connect(self.questions.append)
        self.runner.answered.connect(lambda: self.answered.append(True))
        self.runner.planned.connect(self.plans.append)
        self.runner.finished.connect(lambda ok, text: self.results.append((ok, text)))
        zypper = ZypperResult(packages=[OTHER, LIB], error=error)
        found = Plan(plan, zypper, "5", lists)
        monkeypatch.setattr(
            runner_module, "read_plan", lambda run: found if run == "5" else None
        )
        step = Step(
            "Updating", ["/bin/sh", "-c", script], "The system update",
            counts_packages=kind == "zypper", kind=kind,
        )
        self.runner.start([step, *more], **{"window": "5", **options})

    def end(self):
        assert _wait(lambda: self.results)
        return self.results[0]


def test_continue_is_answered_for_a_user_who_does_not_want_to_be_asked(app, monkeypatch):
    run = Run(monkeypatch, HEADING + CONTINUE, agree=True)
    assert run.end()[0] and not run.questions
    assert "got <>" in run.term.buffer_text()  # Enter alone: zypper's default
    assert [p.outcome for p in run.plans] == [GO]
    assert run.runner.packages == [OTHER, LIB]


def test_continue_waits_for_the_user_otherwise(app, monkeypatch):
    run = Run(monkeypatch, HEADING + CONTINUE)
    assert _wait(lambda: run.questions)
    assert run.questions[0].kind is Kind.CONTINUE
    assert run.runner.stage is Stage.CONFIRM and run.plans
    run.runner.answer("")
    assert run.runner.stage is Stage.DOWNLOAD
    assert run.end()[0] and run.answered == [True]


def test_an_answer_typed_in_the_terminal_counts_too(app, monkeypatch):
    run = Run(monkeypatch, HEADING + CONTINUE + "sleep 1")
    assert _wait(lambda: run.questions)
    run.runner._session.write(b"y")
    assert not _wait(lambda: run.answered, 150)
    run.runner._session.write(b"\n")
    assert _wait(lambda: run.answered)
    assert run.runner.question is None


def test_a_package_that_fails_can_be_left_out(app, monkeypatch):
    fails = (
        "while :; do printf '(1/2) Installing: other-2-1.noarch ...[error]\\n"
        "Installation of other-2-1.noarch failed:\\nAbort, retry, ignore? [a/r/i] (a): '; read a; [ \"$a\" = '#3' ] && break; done\n"
        "echo '(2/2) Installing: lib-2-1.noarch ...[done]'; exit 107"
    )
    run = Run(monkeypatch, HEADING + CONTINUE + fails, agree=True)
    assert _wait(lambda: len(run.questions) == 1)
    assert run.questions[0].kind is Kind.INSTALL and run.runner.times_asked() == 1
    run.runner.answer("#2")
    assert _wait(lambda: len(run.questions) == 2)
    assert run.runner.times_asked() == 2 and run.runner.stage is Stage.INSTALL
    run.runner.answer("#3")
    ok, text = run.end()
    assert ok and "except other, which stays" in text
    # 107 is about the package that was left out, not about a set-up script.
    assert run.runner.skipped == ["other"] and not run.runner.script_failed
    assert run.runner.follower.states == [State.SKIPPED, State.DONE]


def test_a_set_up_script_that_failed_is_mentioned(app, monkeypatch):
    run = Run(monkeypatch, HEADING + CONTINUE + "exit 107", agree=True)
    assert run.end()[0] and run.runner.script_failed
    assert run.runner.succeeded == {"zypper"}


def test_notes_from_packages_are_shown_in_the_terminal(app, monkeypatch):
    notes = (
        "echo '(1/1) Installing: other-2-1.noarch ...[done]'\n"
        "printf 'View the notifications now? [y/n] (n): '; read a; echo \"got <$a>\""
    )
    run = Run(monkeypatch, HEADING + CONTINUE + notes, agree=True)
    assert run.end()[0] and run.runner.notes and not run.questions
    assert "got <#1>" in run.term.buffer_text()


def test_other_package_lists_than_the_plan_s_stop_it(app, monkeypatch):
    """A scheduled check may fetch new ones just before zypper starts."""
    for agree in (True, False):
        run = Run(monkeypatch, HEADING + CONTINUE + "exit 4", agree=agree, lists="oss 0")
        ok, text = run.end()
        assert not ok and "have changed" in text and not run.questions
        assert run.runner.changed and "got <#2>" in run.term.buffer_text()


def test_nothing_is_agreed_to_when_the_plan_could_not_be_worked_out(app, monkeypatch):
    run = Run(monkeypatch, HEADING + CONTINUE, agree=True, error="zypper timed out")
    assert _wait(lambda: run.questions)
    assert run.questions[0].kind is Kind.CONTINUE and not run.runner.plan_holds
    run.runner.answer("y")
    assert run.end()[0]


def test_nothing_is_agreed_to_once_zypper_has_asked_about_a_clash(app, monkeypatch):
    clash = "printf 'Choose [1/2/c/d/?] (c): '; read a; echo \"chose <$a>\"\n"
    run = Run(monkeypatch, HEADING + clash + CONTINUE, agree=True)
    assert _wait(lambda: len(run.questions) == 1)
    assert run.questions[0].kind is Kind.CLASH
    # Half an answer in the terminal is not sent along with the window's.
    run.runner._session.write(b"1")
    assert _wait(lambda: "(c): 1" in run.term.buffer_text())
    run.runner.answer("", stops=True)
    assert _wait(lambda: len(run.questions) == 2)
    assert "chose <>" in run.term.buffer_text()
    assert run.questions[1].kind is Kind.CONTINUE and not run.runner.plan_holds


def test_a_download_that_fails_between_packages_is_left_to_the_terminal(app, monkeypatch):
    fails = (
        "echo '(1/2) Installing: other-2-1.noarch ...[done]'\n"
        "printf 'File lib-2-1.noarch.rpm not found\\nAbort, retry, ignore? [a/r/i] (a): '; read a"
    )
    run = Run(monkeypatch, HEADING + CONTINUE + fails, agree=True)
    assert _wait(lambda: run.questions)
    assert run.questions[0].kind is Kind.OTHER
    run.runner.answer("#3")
    assert run.end()[0] and run.runner.skipped == []


def test_an_update_that_changed_is_not_a_failure_of_zypper(app, monkeypatch):
    run = Run(monkeypatch, "echo '==> Not started: …'; exit 4", plan=CHANGED)
    ok, text = run.end()
    assert not ok and run.runner.changed and run.runner.nothing_installed
    assert "have changed" in text and not run.plans


def test_stopping_at_the_confirm_step_installs_nothing(app, monkeypatch):
    run = Run(monkeypatch, HEADING + CONTINUE)
    assert _wait(lambda: run.questions)
    assert run.runner.cancel()
    ok, text = run.end()
    assert not ok and run.runner.was_stopped and run.runner.nothing_installed
    assert text == "The system update was stopped before it installed anything."


def test_an_answer_that_stops_the_update_is_reported_as_a_stop(app, monkeypatch):
    fails = (
        "echo 'Retrieving: other-2-1.noarch (1/1),  6 KiB'\n"
        "printf 'Abort, retry, ignore? [a/r/i] (a): '; read a; exit 8"
    )
    run = Run(monkeypatch, HEADING + CONTINUE + fails, agree=True)
    assert _wait(lambda: run.questions)
    assert run.questions[0].kind is Kind.DOWNLOAD
    run.runner.answer("#1", stops=True)
    ok, text = run.end()
    assert not ok and "stopped before it installed anything" in text


def test_something_that_only_looks_like_a_question_has_to_last(app, monkeypatch):
    run = Run(monkeypatch, "printf 'User Name: '; sleep 0.09; echo; sleep 0.3")
    assert run.end()[0] and not run.questions
    run = Run(monkeypatch, "printf 'User Name: '; read a")
    assert _wait(lambda: run.questions)
    assert run.questions[0].kind is Kind.OTHER
    run.runner.answer("me")
    assert run.end()[0]


def test_flatpak_and_firmware_ask_the_user_every_time(app, monkeypatch):
    firmware = Step(
        "Firmware", ["/bin/sh", "-c", "printf 'Perform operation? [Y|n]: '; read a"],
        kind="firmware", can_stop=False,
    )
    script = "printf 'Proceed with these changes? [Y/n]: '; read a; [ \"$a\" = y ]"
    run = Run(monkeypatch, script, kind="flatpak-user", more=[firmware], agree=True)
    assert _wait(lambda: len(run.questions) == 1)
    assert run.questions[0].kind is Kind.FLATPAK and run.runner.stage is Stage.FLATPAK
    run.runner.answer("y")
    assert _wait(lambda: len(run.questions) == 2)
    assert run.questions[1].kind is Kind.FIRMWARE and run.runner.stage is Stage.FIRMWARE
    run.runner.answer("n")
    assert run.end()[0] and run.runner.stage is None


def test_a_run_for_the_terminal_is_answered_by_nobody_but_the_user(app, monkeypatch):
    run = Run(monkeypatch, HEADING + CONTINUE, window="", agree=True)
    assert _wait(lambda: run.questions)
    assert not run.plans and not run.runner.for_the_window
    run.runner.answer("y")
    assert run.end()[0]


def test_the_time_each_stage_took(app, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(runner_module.time, "monotonic", lambda: clock[0])
    runner = UpdateRunner(TerminalWidget())
    runner._stages = [(Stage.READY, 0.0), (Stage.CONFIRM, 14.0), (Stage.DOWNLOAD, 60.0)]
    clock[0] = 65.0
    assert runner.seconds(Stage.READY) == 14 and runner.seconds(Stage.DOWNLOAD) == 5
    assert runner.seconds(Stage.INSTALL) == 0


def test_the_answer_goes_to_the_helper_before_zypper_s_own_options(app):
    runner = UpdateRunner(TerminalWidget())
    steps = runner.build_queue(
        do_zypper=True,
        dup_args=["--no-recommends"],
        cleanup=True,
        allow_slow_mirrors=True,
        window="5",
        answer=["--keep=a,b"],
    )
    assert steps[0].argv[2:] == [
        "--allow-slow-mirrors", "--cleanup", "--window=5", "--keep=a,b", "--no-recommends",
    ]
