import os
from datetime import date, timedelta

import pytest

from tumbleweed_updater.app import (
    _relaunch_argv,
    _should_ask_about_notifier,
    _should_notify,
    _socket_path,
)
from tumbleweed_updater.settings import Prefs


def test_relaunch_argv_checkout_module_run(monkeypatch):
    # `python3 -m tumbleweed_updater` sets sys.argv[0] to __main__.py's path;
    # re-executing that path directly would lose the package context its
    # relative import needs, so -m must be re-added.
    monkeypatch.setattr(
        "sys.argv", ["/repo/tumbleweed_updater/__main__.py", "--tray"]
    )
    monkeypatch.setattr("sys.executable", "/usr/bin/python3")
    assert _relaunch_argv() == [
        "/usr/bin/python3",
        "-m",
        "tumbleweed_updater",
        "--tray",
    ]


def test_relaunch_argv_installed_launcher(monkeypatch):
    # The installed launcher script uses an absolute import, so it can be
    # re-run by path as-is.
    monkeypatch.setattr("sys.argv", ["/usr/bin/tumbleweed-updater", "--tray"])
    monkeypatch.setattr("sys.executable", "/usr/bin/python3")
    assert _relaunch_argv() == ["/usr/bin/python3", "/usr/bin/tumbleweed-updater", "--tray"]


def test_socket_lives_in_the_per_user_runtime_dir(monkeypatch, tmp_path):
    """Never /tmp: a predictable path there is connectable by any local user,
    who could then trigger an update prompt on this desktop, and squattable so
    that the real app mistakes it for a running instance and exits."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    path = _socket_path()
    assert path == str(tmp_path / "tumbleweed-updater.instance")
    assert os.path.isabs(path)


def test_notifier_question_is_asked_once_when_there_is_something_to_ask_about():
    assert _should_ask_about_notifier(
        Prefs(), system_entry=True, already_off=False
    ) is True


def test_notifier_question_is_not_repeated():
    assert _should_ask_about_notifier(
        Prefs(plasma_notifier_asked=True), system_entry=True, already_off=False
    ) is False


def test_notifier_question_is_skipped_without_a_system_entry():
    # Not Plasma, or discover6-notifier simply is not installed.
    assert _should_ask_about_notifier(
        Prefs(), system_entry=False, already_off=False
    ) is False


def test_notifier_question_is_skipped_when_it_is_already_off():
    assert _should_ask_about_notifier(
        Prefs(), system_entry=True, already_off=True
    ) is False


# --------------------------------------------------------------------------- #
# The desktop notification.
# --------------------------------------------------------------------------- #


def _notify(**kwargs):
    args = dict(
        notify=True, notify_on_updates=True, total=42, last_total=0, deferred=None
    )
    args.update(kwargs)
    return _should_notify(**args)


def test_a_new_count_is_worth_a_notification():
    assert _notify() is True


def test_the_first_status_of_the_session_is_not():
    """last_total < 0 means nothing has been seen yet, and firing on that would
    notify about the same updates on every launch."""
    assert _notify(last_total=-1) is False


def test_an_unchanged_count_is_not():
    assert _notify(total=42, last_total=42) is False


def test_fewer_updates_than_before_is_not():
    """Some were installed elsewhere. It used to pop up "10 updates available"
    after an update that left ten."""
    assert _notify(total=10, last_total=42) is False


def test_updates_that_start_waiting_for_the_user_are():
    """The list is empty then, so the count alone never said anything."""
    assert _notify(total=0, waiting=True) is True
    assert _notify(total=0, waiting=True, was_waiting=True) is False
    assert _notify(total=0, waiting=True, last_total=-1) is False


def test_nothing_to_report_is_not():
    assert _notify(total=0) is False


def test_the_preference_is_honoured():
    assert _notify(notify_on_updates=False) is False


def test_a_deferred_check_stays_quiet():
    """The user put this off: the tray has gone back to idle, and a popup
    saying there are 42 updates cannot be right at the same time."""
    assert _notify(deferred=date.today() + timedelta(days=1)) is False


class _FakeTray:
    def __init__(self):
        self.messages = []

    def showMessage(self, _title, text, *_rest):  # noqa: N802 - Qt's name
        self.messages.append(text)


def _counting_app(notify_on_updates=True, deferred=None):
    from types import SimpleNamespace

    from tumbleweed_updater.app import Application

    settings = SimpleNamespace(
        load=lambda: SimpleNamespace(notify_on_updates=notify_on_updates),
        deferred_until=lambda: deferred,
    )
    fake = SimpleNamespace(settings=settings, tray=_FakeTray(), _last_total=-1, _was_waiting=False)
    return fake, lambda total, waiting=False: Application._on_updates_counted(
        fake, total, waiting
    )


def test_the_first_whole_count_is_only_the_baseline():
    fake, counted = _counting_app()
    counted(5)
    assert fake.tray.messages == []
    counted(7)
    assert fake.tray.messages == ["7 updates available"]
    counted(7)
    assert fake.tray.messages == ["7 updates available"]


def test_a_whole_count_honours_the_preference_and_a_deferral():
    fake, counted = _counting_app(notify_on_updates=False)
    counted(1)
    counted(2)
    assert fake.tray.messages == []
    fake, counted = _counting_app(deferred=object())
    counted(1)
    counted(2)
    assert fake.tray.messages == []


def test_a_waiting_choice_is_notified_once_in_the_window_s_words():
    fake, counted = _counting_app()
    counted(3)
    counted(0, True)
    counted(0, True)
    assert fake.tray.messages == ["Updates are waiting for a choice from you"]


def test_the_first_count_after_a_deferral_is_the_reminder():
    """"Remind me tomorrow" has to remind, though the updates are the same."""
    fake, counted = _counting_app()
    counted(42)
    fake.settings.deferred_until = lambda: date.today()
    counted(42)
    assert fake.tray.messages == []
    fake.settings.deferred_until = lambda: None
    counted(42)
    assert fake.tray.messages == ["42 updates available"]


@pytest.mark.parametrize("outlives", [True, False])
def test_quitting_during_an_update_says_what_becomes_of_it(monkeypatch, outlives):
    from types import SimpleNamespace

    from tumbleweed_updater import dialogs
    from tumbleweed_updater.app import Application

    asked = []
    monkeypatch.setattr(
        dialogs, "ask", lambda _p, _t, text, *_b, **_k: asked.append(text) or False
    )
    window = SimpleNamespace(
        runner_active=True, run_outlives_the_app=outlives, removal_active=False
    )
    assert not Application._confirm_leaving(
        SimpleNamespace(window=window), "Quit", "Quit"
    )
    assert ("it carries on without the app" in asked[0]) is outlives
    window.runner_active = False
    assert Application._confirm_leaving(SimpleNamespace(window=window), "Quit", "Quit")
    assert len(asked) == 1


def test_nobody_leaves_while_packages_are_being_removed(monkeypatch):
    """The Clean up window would refuse to close, and Qt then does not quit."""
    from types import SimpleNamespace

    from tumbleweed_updater.app import Application

    said = []
    monkeypatch.setattr(
        "tumbleweed_updater.app.dialogs.show_failure",
        lambda _parent, title, lead, message="": said.append(lead),
    )
    window = SimpleNamespace(removal_active=True, runner_active=False)
    assert not Application._confirm_leaving(
        SimpleNamespace(window=window), "Quit", "Quit"
    )
    assert "Wait until the packages have been removed" in said[0]
