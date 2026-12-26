import gc
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402


@pytest.fixture(scope="module", autouse=True)
def _collect_garbage_only_between_files():
    """Keep Python's cycle collector out of Qt's event loop.

    An object that has no Qt parent and is part of a reference cycle is freed by
    the collector, whenever that happens to run. If a child of it is waiting in
    Qt's deferred-delete queue, the child can be deleted twice, and the suite
    crashes at random in whichever test runs the event loop next (CI, 05/10 and
    03/12/2026). Here the queue is emptied first, then the garbage is collected.

    This did not cover a child whose signal holds the last reference to its
    parent (CI, 23/12 and 26/12/2026): see
    test_a_runner_is_not_kept_alive_by_its_own_session."""
    gc.disable()
    yield
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()
    gc.enable()


@pytest.fixture(autouse=True)
def _no_speed_test_on_the_network(request, monkeypatch):
    """Both helpers time openSUSE's mirrors before touching zypper, and any
    test that runs their main() would otherwise do it for real, three seconds
    of network each. The stand-in found nothing, which means no minimum, so
    those tests see zypper run exactly as before. test_mirrorspeed tests the
    real function with stand-ins of its own."""
    if request.module.__name__.endswith("test_mirrorspeed"):
        return
    from tumbleweed_updater import mirrorspeed

    monkeypatch.setattr(mirrorspeed, "run_speed_test", lambda: mirrorspeed.SpeedTest())


@pytest.fixture(autouse=True)
def _no_real_fwupdmgr(request, monkeypatch):
    """The window starts a firmware check alongside every update check, and
    the real one runs fwupdmgr, which may download from the LVFS. The stand-in
    says fwupd is not installed, so the window shows no firmware group unless
    a test gives it one. test_firmware tests the real function with stand-ins
    for subprocess."""
    if request.module.__name__.endswith("test_firmware"):
        return
    from tumbleweed_updater import sources

    monkeypatch.setattr(
        sources, "check_firmware", lambda: sources.FirmwareResult(available=False)
    )


@pytest.fixture(autouse=True)
def _nothing_left_on_this_computer(tmp_path, monkeypatch):
    """Keep tests away from what the app and its helpers leave on disk: the
    remembered speed test, the saved update logs, and zypper's mark for a
    waiting restart, which may well be there on the machine running the tests.
    A test that wants the mark creates restart.REBOOT_FLAG."""
    from tumbleweed_updater import mainwindow, mirrorspeed, restart

    monkeypatch.setattr(mirrorspeed, "RESULT_FILE", str(tmp_path / "speed.json"))
    monkeypatch.setattr(mirrorspeed, "network_id", lambda: "test-network")
    monkeypatch.setattr(restart, "REBOOT_FLAG", str(tmp_path / "reboot-needed"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(mainwindow, "session_is_active", lambda: True)


@pytest.fixture(autouse=True)
def _no_real_package_tools(tmp_path_factory, monkeypatch):
    """No test may reach the real zypper, flatpak, fwupdmgr or pkexec: one whose
    stand-in misses would otherwise update the machine the tests run on. A test
    that puts its own stand-in first on PATH still gets that one."""
    folder = tmp_path_factory.mktemp("no-real-tools")
    for name in ("zypper", "flatpak", "fwupdmgr", "pkexec", "snapper", "systemctl"):
        tool = folder / name
        tool.write_text(f"#!/bin/sh\necho 'test reached the real {name}' >&2\nexit 99\n")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
