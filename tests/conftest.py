import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402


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
