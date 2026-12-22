"""run-update's Flatpak mode: one allow-listed command, no zypper, no lock wait."""

import importlib.machinery
import importlib.util
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
_loader = importlib.machinery.SourceFileLoader(
    "helper_run_update", str(REPO_ROOT / "helper" / "run-update")
)
_spec = importlib.util.spec_from_loader("helper_run_update", _loader)
helper_run_update = importlib.util.module_from_spec(_spec)
_loader.exec_module(helper_run_update)


@pytest.fixture
def ran(monkeypatch):
    """Record every command; fail if zypper's lock or refresh is touched."""
    calls = []
    monkeypatch.setattr(helper_run_update, "_run", lambda argv: calls.append(argv) or 7)

    monkeypatch.setattr(
        helper_run_update, "_run_firmware", lambda argv: calls.append(argv) or 7
    )

    def forbidden(*_a, **_k):
        raise AssertionError("not for Flatpak mode")

    monkeypatch.setattr(helper_run_update, "_run_zypper", forbidden)
    monkeypatch.setattr(helper_run_update.packagekit, "lock_holder", forbidden)
    monkeypatch.setattr(helper_run_update.packagekit, "wait_for_lock", forbidden)
    # main() writes to os.environ directly; give it a copy to scribble on.
    monkeypatch.setattr(helper_run_update.os, "environ", dict(helper_run_update.os.environ))
    return calls


def _main(monkeypatch, *args):
    monkeypatch.setattr(helper_run_update.sys, "argv", ["run-update", *args])
    return helper_run_update.main()


def test_flatpak_runs_the_system_update(monkeypatch, ran):
    assert _main(monkeypatch, "--flatpak") == 7
    assert ran == [["flatpak", "update", "--system"]]


def test_flatpak_passes_yes(monkeypatch, ran):
    assert _main(monkeypatch, "--flatpak", "-y") == 7
    assert ran == [["flatpak", "update", "--system", "-y"]]


@pytest.mark.parametrize("extra", [["--foo"], ["-y", "extra"], ["-y", "--cleanup"],
                                   ["--cleanup", "--cleanup"]])
def test_flatpak_refuses_other_options(monkeypatch, ran, capsys, extra):
    assert _main(monkeypatch, "--flatpak", *extra) == 2
    assert ran == []
    assert "refusing unrecognised flatpak option(s)" in capsys.readouterr().err


def test_cleanup_before_flatpak_is_not_flatpak_mode(monkeypatch, ran):
    assert _main(monkeypatch, "--cleanup", "--flatpak") == 2
    assert ran == []


def test_flatpak_sets_the_data_dirs_when_unset(monkeypatch, ran):
    helper_run_update.os.environ.pop("XDG_DATA_DIRS", None)
    _main(monkeypatch, "--flatpak")
    assert "/var/lib/flatpak/exports/share" in helper_run_update.os.environ["XDG_DATA_DIRS"]


def test_flatpak_keeps_an_existing_data_dirs(monkeypatch, ran):
    helper_run_update.os.environ["XDG_DATA_DIRS"] = "/somewhere"
    _main(monkeypatch, "--flatpak")
    assert helper_run_update.os.environ["XDG_DATA_DIRS"] == "/somewhere"


def test_flatpak_cleanup_removes_unused_runtimes_after_a_good_update(monkeypatch):
    calls = []
    monkeypatch.setattr(helper_run_update, "_run", lambda argv: calls.append(argv) or 0)
    monkeypatch.setattr(helper_run_update.os, "environ", dict(helper_run_update.os.environ))
    assert _main(monkeypatch, "--flatpak", "--cleanup", "-y") == 0
    assert calls == [
        ["flatpak", "update", "--system", "-y"],
        ["flatpak", "uninstall", "--system", "--unused", "-y"],
    ]


def test_flatpak_cleanup_is_skipped_when_the_update_failed(monkeypatch, ran):
    # `ran` answers 7 for every command: the update failed, so no tidying.
    assert _main(monkeypatch, "--flatpak", "--cleanup") == 7
    assert ran == [["flatpak", "update", "--system"]]


def test_a_failed_flatpak_cleanup_does_not_fail_the_update(monkeypatch):
    codes = iter([0, 1])
    calls = []
    monkeypatch.setattr(
        helper_run_update, "_run", lambda argv: calls.append(argv) or next(codes)
    )
    monkeypatch.setattr(helper_run_update.os, "environ", dict(helper_run_update.os.environ))
    assert _main(monkeypatch, "--flatpak", "--cleanup") == 0
    assert calls[1] == ["flatpak", "uninstall", "--system", "--unused"]


def test_firmware_runs_fwupdmgr_update_and_never_yes(monkeypatch, ran):
    assert _main(monkeypatch, "--firmware") == 7
    assert ran == [helper_run_update.FWUPDMGR_UPDATE]
    argv = ran[0]
    assert argv[:2] == ["fwupdmgr", "update"]
    # -y would also say yes to sending a hardware report to the LVFS.
    assert "-y" not in argv and "--assume-yes" not in argv
    # The window offers the restart itself.
    assert "--no-reboot-check" in argv


@pytest.mark.parametrize("extra", [["-y"], ["--force"], ["--allow-older"]])
def test_firmware_takes_nothing_from_the_caller(monkeypatch, ran, capsys, extra):
    assert _main(monkeypatch, "--firmware", *extra) == 2
    assert ran == []
    assert "refusing option(s) for --firmware" in capsys.readouterr().err


def test_firmware_with_nothing_left_to_install_is_not_a_failure(monkeypatch, ran):
    monkeypatch.setattr(
        helper_run_update, "_run_firmware", lambda argv: ran.append(argv) or 2
    )
    assert _main(monkeypatch, "--firmware") == 0


def test_firmware_later_in_the_arguments_is_not_firmware_mode(monkeypatch, ran):
    assert _main(monkeypatch, "--cleanup", "--firmware") == 2
    assert ran == []


def test_firmware_without_fwupdmgr_says_so(monkeypatch, capsys):
    # What _relay() answers for a program that is not there.
    monkeypatch.setattr(helper_run_update, "_run_firmware", lambda argv: 127)
    monkeypatch.setattr(helper_run_update.os, "environ", dict(helper_run_update.os.environ))
    assert _main(monkeypatch, "--firmware") == 127
    assert "fwupdmgr is not installed" in capsys.readouterr().err


def test_a_failed_system_flatpak_tidy_up_says_so(monkeypatch, capsys):
    codes = iter([0, 1])
    monkeypatch.setattr(helper_run_update, "_run", lambda argv: next(codes))
    monkeypatch.setattr(helper_run_update.os, "environ", dict(helper_run_update.os.environ))
    assert _main(monkeypatch, "--flatpak", "--cleanup") == 0
    assert "did not work" in capsys.readouterr().out
