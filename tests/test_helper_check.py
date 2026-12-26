"""Tests for helper/check's zypp-lock retry loop.

helper/check is an extensionless script (not a package module), so it is
loaded directly via importlib rather than a normal import.
"""

import importlib.machinery
import importlib.util
import subprocess
from pathlib import Path

import pytest

from tumbleweed_updater import sources

REPO_ROOT = Path(__file__).resolve().parent.parent
_loader = importlib.machinery.SourceFileLoader(
    "helper_check", str(REPO_ROOT / "helper" / "check")
)
_spec = importlib.util.spec_from_loader("helper_check", _loader)
helper_check = importlib.util.module_from_spec(_spec)
_loader.exec_module(helper_check)


@pytest.fixture
def main_env(monkeypatch):
    """Isolate main(): no real argv, no real PackageKit, no real status file."""
    monkeypatch.setattr(helper_check.sys, "argv", ["check"])
    # An update may be running on this computer while the tests do.
    monkeypatch.setattr(helper_check.packagekit, "lock_holder", lambda *a, **k: None)
    wait_calls = {"n": 0}

    def fake_wait(*args, **kwargs):
        wait_calls["n"] += 1
        return True, "the package lock is free"

    monkeypatch.setattr(helper_check.packagekit, "wait_for_lock", fake_wait)
    monkeypatch.setattr(helper_check, "_snapshots_ok", lambda: True)
    # Would otherwise shell out to `zypper repos`. The tests that care about it
    # override this again.
    monkeypatch.setattr(helper_check, "_failed_sources", lambda output: [])
    monkeypatch.setattr(helper_check.time, "sleep", lambda s: None)
    # No network in tests: a speed test that found nothing sets no minimum.
    speed_tests = {"n": 0}

    def fake_speed_test():
        speed_tests["n"] += 1
        return helper_check.mirrorspeed.SpeedTest()

    monkeypatch.setattr(
        helper_check.mirrorspeed, "run_speed_test", fake_speed_test
    )
    written = {}
    monkeypatch.setattr(
        helper_check.statusfile,
        "write",
        lambda status: written.__setitem__("status", status),
    )
    return {"written": written, "waits": wait_calls, "speed_tests": speed_tests}


def test_refresh_reports_locked_on_exit_code_7(monkeypatch):
    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args,
            returncode=sources.ZYPPER_EXIT_ZYPP_LOCKED,
            stdout="",
            stderr="System management is locked by the application with pid 5899.",
        )

    monkeypatch.setattr(helper_check.subprocess, "run", fake_run)
    error, locked, _output = helper_check._refresh()
    assert locked is True
    assert "locked" in error.lower()


def test_refresh_preserves_multiline_message(monkeypatch):
    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(
            args, returncode=6, stdout="", stderr="line one\nline two"
        )

    monkeypatch.setattr(helper_check.subprocess, "run", fake_run)
    error, locked, _output = helper_check._refresh()
    assert locked is False
    assert "line one" in error and "line two" in error


def test_main_retries_then_succeeds(monkeypatch, main_env):
    calls = {"n": 0}

    def fake_refresh(env=None):
        calls["n"] += 1
        if calls["n"] < 2:
            return "System management is locked...", True, ""
        return None, False, ""

    results = iter(
        [
            sources.ZypperResult(error="System management is locked...", locked=True),
            sources.ZypperResult(),
        ]
    )

    monkeypatch.setattr(helper_check, "_refresh", fake_refresh)
    monkeypatch.setattr(helper_check.sources, "check_zypper", lambda _options: next(results))

    assert helper_check.main() == 0
    status = main_env["written"]["status"]
    assert status.zypper.error is None
    assert status.zypper.locked is False
    # Once per attempt, not once overall: PackageKit can be woken again in
    # between by whatever woke it the first time.
    assert main_env["waits"]["n"] == 2


def _always_locked(monkeypatch):
    monkeypatch.setattr(helper_check, "_refresh", lambda env=None: ("locked", True, ""))
    monkeypatch.setattr(
        helper_check.sources,
        "check_zypper",
        lambda _options: sources.ZypperResult(
            error="System management is locked by pid 5899", locked=True
        ),
    )


def test_main_gives_up_after_max_attempts(monkeypatch, main_env):
    _always_locked(monkeypatch)

    assert helper_check.main() == 0
    status = main_env["written"]["status"]
    assert "5 automatic" in status.zypper.error
    assert "pid 5899" in status.zypper.error
    # The GUI needs this to know it may offer to free the lock.
    assert status.zypper.locked is True
    assert main_env["waits"]["n"] == helper_check._LOCK_MAX_ATTEMPTS


def test_the_flag_that_used_to_skip_the_wait_is_now_refused(monkeypatch, main_env):
    """Waiting is what this helper does; there is no option that says
    otherwise, and polkit pins the path and not the argv, so anything at all
    is refused rather than parsed."""
    _always_locked(monkeypatch)
    monkeypatch.setattr(
        helper_check.sys, "argv", ["check", "--no-wait-for-packagekit"]
    )

    assert helper_check.main() == 2
    assert main_env["written"] == {}


def test_main_refuses_an_unknown_argument(monkeypatch, main_env, capsys):
    # polkit pins the path of this helper but never its argv, so anything
    # unrecognised is rejected rather than passed on.
    monkeypatch.setattr(helper_check.sys, "argv", ["check", "--sneaky"])

    assert helper_check.main() == 2
    assert "--sneaky" in capsys.readouterr().err
    assert "status" not in main_env["written"]


def test_main_does_not_retry_non_lock_errors(monkeypatch, main_env):
    calls = {"n": 0}

    def fake_refresh(env=None):
        calls["n"] += 1
        return None, False, ""

    monkeypatch.setattr(helper_check, "_refresh", fake_refresh)
    monkeypatch.setattr(
        helper_check.sources,
        "check_zypper",
        lambda _options: sources.ZypperResult(error="Repository 'foo' is invalid.", locked=False),
    )
    monkeypatch.setattr(
        helper_check.time, "sleep", lambda s: pytest.fail("should not sleep/retry")
    )

    helper_check.main()
    assert calls["n"] == 1
    assert main_env["written"]["status"].zypper.locked is False


# --------------------------------------------------------------------------- #
# Software sources that could not be reached.
#
# The refresh error used to be thrown away whenever the dry run still found
# packages, which is exactly the case the window most needs to warn about: 43
# updates listed, and no hint that one source was missing from them.
# --------------------------------------------------------------------------- #


def test_a_source_that_could_not_be_reached_is_recorded(monkeypatch, main_env):
    monkeypatch.setattr(
        helper_check, "_refresh", lambda env=None: ("Repository 'VLC' is invalid.", False, "out")
    )
    monkeypatch.setattr(helper_check, "_failed_sources", lambda output: [("vlc", "VLC")])
    monkeypatch.setattr(
        helper_check.sources,
        "check_zypper",
        lambda _options: sources.ZypperResult(
            packages=[sources.Package(name="bash", action=sources.Action.UPGRADE)]
        ),
    )

    assert helper_check.main() == 0
    status = main_env["written"]["status"]
    assert status.zypper.failed_repos == [("vlc", "VLC")]
    # Not an error: the upgrade can still go ahead without that source, and the
    # window says so in its own words.
    assert status.zypper.error is None


def test_a_question_from_the_solver_is_not_turned_into_a_failed_check(
    monkeypatch, main_env
):
    """An unreachable source and a question together: the window names the
    source and offers the terminal, which a "refresh failed" error would
    replace with zypper's own words."""
    monkeypatch.setattr(
        helper_check, "_refresh", lambda env=None: ("Repository 'VLC' is invalid.", False, "out")
    )
    monkeypatch.setattr(helper_check, "_failed_sources", lambda output: [("vlc", "VLC")])
    monkeypatch.setattr(
        helper_check.sources,
        "check_zypper",
        lambda _options: sources.ZypperResult(needs_decision=True),
    )

    assert helper_check.main() == 0
    status = main_env["written"]["status"]
    assert status.zypper.needs_decision
    assert status.zypper.error is None
    assert status.zypper.failed_repos == [("vlc", "VLC")]


def test_nothing_is_recorded_when_the_refresh_worked(monkeypatch, main_env):
    monkeypatch.setattr(helper_check, "_refresh", lambda env=None: (None, False, "all fine"))
    monkeypatch.setattr(
        helper_check.sources, "check_zypper", lambda _options: sources.ZypperResult()
    )

    assert helper_check.main() == 0
    assert main_env["written"]["status"].zypper.failed_repos == []


def test_a_lock_is_not_reported_as_an_unreachable_source(monkeypatch, main_env):
    """A held lock fails the refresh too, but nothing was unreachable and the
    window has its own retry button for that case."""
    _always_locked(monkeypatch)
    monkeypatch.setattr(
        helper_check,
        "_failed_sources",
        lambda output: pytest.fail("should not look for sources while locked"),
    )

    assert helper_check.main() == 0
    status = main_env["written"]["status"]
    assert status.zypper.locked is True
    assert status.zypper.failed_repos == []


def test_failed_sources_only_trusts_aliases_zypper_knows(monkeypatch):
    """_failed_sources maps the output back through the real source list, so a
    name scraped out of a log line can never reach helper/repos on its own."""
    monkeypatch.setattr(
        helper_check.repos,
        "list_repos",
        lambda: helper_check.repos.ReposResult(
            repos=[helper_check.repos.Repo(alias="vlc", name="VLC")]
        ),
    )
    out = "[vlc|http://example.invalid/] Failed to retrieve new repository metadata.\n"
    assert helper_check._failed_sources(out) == [("vlc", "VLC")]

    other = "[ghost|http://example.invalid/] Failed to retrieve new repository metadata.\n"
    assert helper_check._failed_sources(other) == []


def test_failed_sources_gives_up_quietly_when_the_list_is_unreadable(monkeypatch):
    monkeypatch.setattr(
        helper_check.repos,
        "list_repos",
        lambda: helper_check.repos.ReposResult(error="zypper is not installed"),
    )
    assert helper_check._failed_sources("[vlc|http://x/] Failed") == []


def test_a_check_stands_down_while_our_own_upgrade_runs(monkeypatch, main_env):
    """A check during a zypper dup can tell the user nothing they do not
    already know, and the alternative is what used to happen: the retry loop
    spent 40s losing to our own upgrade, then replaced a good status file with
    a failure and the window threw its update list away. The GUI starts a fresh
    check the moment an upgrade ends."""
    monkeypatch.setattr(
        helper_check.packagekit, "lock_holder", lambda *a, **k: (38917, "zypper")
    )
    monkeypatch.setattr(
        helper_check.packagekit, "holder_is_ours", lambda holder, paths, *a, **k: True
    )
    monkeypatch.setattr(
        helper_check, "_refresh", lambda env=None: pytest.fail("should not have refreshed")
    )

    assert helper_check.main() == 0
    assert main_env["written"] == {}


def test_a_check_runs_as_usual_for_anybody_elses_lock(monkeypatch, main_env):
    monkeypatch.setattr(
        helper_check.packagekit, "lock_holder", lambda *a, **k: (999, "zypper")
    )
    monkeypatch.setattr(
        helper_check.packagekit, "holder_is_ours", lambda holder, paths, *a, **k: False
    )
    monkeypatch.setattr(helper_check, "_refresh", lambda env=None: (None, False, ""))
    monkeypatch.setattr(
        helper_check.sources, "check_zypper", lambda _options: sources.ZypperResult()
    )

    assert helper_check.main() == 0
    assert "status" in main_env["written"]


def test_the_upgrade_helper_path_covers_installed_and_checkout():
    assert helper_check._OUR_UPGRADE
    names = {p.rsplit("/", 1)[1] for p in helper_check._OUR_UPGRADE}
    assert names == {"run-update", "remove-unneeded"}


# --- Skipping slow download servers -----------------------------------------


def _ok(*_a, **_k):
    return sources.ZypperResult()


def test_the_scheduled_check_tests_speed_once_even_across_lock_retries(
    monkeypatch, main_env
):
    """No argument is what the timer passes, so it always skips slow servers;
    the test runs once, not once per attempt at the lock."""
    attempts = iter([("locked", True, ""), (None, False, "")])
    monkeypatch.setattr(helper_check, "_refresh", lambda env=None: next(attempts))
    results = iter(
        [sources.ZypperResult(error="locked", locked=True), sources.ZypperResult()]
    )
    monkeypatch.setattr(helper_check.sources, "check_zypper", lambda _options: next(results))
    assert helper_check.main() == 0
    assert main_env["speed_tests"]["n"] == 1


def test_the_option_from_the_settings_tickbox_skips_the_test(monkeypatch, main_env):
    monkeypatch.setattr(
        helper_check.sys, "argv", ["check", helper_check.mirrorspeed.ALLOW_SLOW_MIRRORS]
    )
    envs = []
    monkeypatch.setattr(helper_check, "_refresh", lambda env=None: envs.append(env) or (None, False, ""))
    monkeypatch.setattr(helper_check.sources, "check_zypper", _ok)
    assert helper_check.main() == 0
    assert main_env["speed_tests"]["n"] == 0
    assert envs == [{}]


def test_the_option_is_only_accepted_alone(monkeypatch, main_env):
    flag = helper_check.mirrorspeed.ALLOW_SLOW_MIRRORS
    monkeypatch.setattr(helper_check.sys, "argv", ["check", flag, flag])
    assert helper_check.main() == 2
    assert "status" not in main_env["written"]


def test_the_minimum_reaches_the_refresh(monkeypatch, main_env):
    fast = helper_check.mirrorspeed.SpeedTest({"http://a/": 10_000_000})
    monkeypatch.setattr(helper_check.mirrorspeed, "run_speed_test", lambda: fast)
    monkeypatch.setattr(
        helper_check.mirrorspeed, "zypp_config", lambda minimum: f"[main]\nmin = {minimum}\n"
    )
    seen = []

    def fake_refresh(env=None):
        path = env["ZYPP_CONF"]
        with open(path) as f:
            seen.append(f.read())
        return None, False, ""

    monkeypatch.setattr(helper_check, "_refresh", fake_refresh)
    monkeypatch.setattr(helper_check.sources, "check_zypper", _ok)
    assert helper_check.main() == 0
    assert seen == [f"[main]\nmin = {helper_check.mirrorspeed.CEILING}\n"]


def test_a_refresh_failed_by_the_minimum_is_tried_once_without_it(monkeypatch):
    calls = []

    def fake_refresh(env=None):
        calls.append(env)
        if env:
            return "failed", False, 'Error: "Operation too slow. Less than 9 bytes/sec"'
        return None, False, "all fine"

    monkeypatch.setattr(helper_check, "_refresh", fake_refresh)
    result = helper_check._refresh_skipping_slow({"ZYPP_CONF": "/x"})
    assert calls == [{"ZYPP_CONF": "/x"}, {}]
    assert result == (None, False, "all fine")


@pytest.mark.parametrize(
    "env, output",
    [
        ({"ZYPP_CONF": "/x"}, "Repository 'VLC' is invalid."),  # not about speed
        ({}, "Operation too slow"),  # no minimum to blame
    ],
)
def test_other_failed_refreshes_are_not_repeated(monkeypatch, env, output):
    calls = []
    monkeypatch.setattr(
        helper_check, "_refresh", lambda e=None: calls.append(e) or ("failed", False, output)
    )
    helper_check._refresh_skipping_slow(env)
    assert calls == [env]


def test_the_options_that_change_the_list_reach_the_dry_run(monkeypatch, main_env):
    asked = []
    monkeypatch.setattr(helper_check, "_refresh", lambda env=None: (None, False, ""))
    monkeypatch.setattr(
        helper_check.sources,
        "check_zypper",
        lambda options: asked.append(options) or sources.ZypperResult(),
    )
    monkeypatch.setattr(
        helper_check.sys,
        "argv",
        ["check", "--allow-slow-mirrors", "--allow-vendor-change", "--no-recommends"],
    )
    assert helper_check.main() == 0
    assert asked == [["--allow-vendor-change", "--no-recommends"]]
    # Written down, so the window can tell whose options the list is for.
    assert main_env["written"]["status"].solver_args == asked[0]


@pytest.mark.parametrize(
    "args",
    [
        ["--force-resolution"],
        ["-y"],
        ["--root", "/x"],
        ["--allow-vendor-change", "--allow-vendor-change"],
        ["--allow-vendor-change", "--allow-slow-mirrors"],
    ],
)
def test_no_other_option_is_accepted(monkeypatch, main_env, args):
    """The check needs no password, so it takes a fixed list and no more."""
    monkeypatch.setattr(helper_check.sys, "argv", ["check", *args])
    assert helper_check.main() == 2
    assert "status" not in main_env["written"]


def test_a_second_check_uses_the_first_one_s_speed_test(monkeypatch, main_env):
    tests = []
    fast = helper_check.mirrorspeed.SpeedTest({"http://a/": 10_000_000})
    monkeypatch.setattr(
        helper_check.mirrorspeed, "run_speed_test", lambda: tests.append(1) or fast
    )
    monkeypatch.setattr(helper_check.mirrorspeed, "zypp_config", lambda minimum: "")
    monkeypatch.setattr(helper_check, "_refresh", lambda env=None: (None, False, ""))
    monkeypatch.setattr(helper_check.sources, "check_zypper", _ok)
    assert helper_check.main() == 0
    assert helper_check.main() == 0
    assert tests == [1]


def test_a_question_is_explained_only_when_every_source_answered(monkeypatch, main_env):
    """With a source missing, zypper would remove whatever came from it."""
    explained = []
    found = sources.ZypperResult(needs_decision=True)
    monkeypatch.setattr(helper_check.sources, "check_zypper", lambda _options: found)
    monkeypatch.setattr(
        helper_check.clash, "explain", lambda z, args: explained.append(args)
    )
    monkeypatch.setattr(helper_check, "_refresh", lambda env=None: (None, False, "fine"))
    assert helper_check.main() == 0
    assert explained == [[]]

    monkeypatch.setattr(helper_check, "_failed_sources", lambda output: [("vlc", "VLC")])
    monkeypatch.setattr(
        helper_check, "_refresh", lambda env=None: ("VLC is invalid", False, "out")
    )
    assert helper_check.main() == 0
    assert len(explained) == 1

    # An update that would go ahead by itself is looked at all the same.
    found = sources.ZypperResult(
        packages=[sources.Package("bash", sources.Action.UPGRADE, "2", "1")]
    )
    assert helper_check.main() == 0
    assert len(explained) == 2
