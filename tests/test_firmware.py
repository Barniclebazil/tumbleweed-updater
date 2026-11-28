"""Firmware through fwupd: the parser, the check, and what it never does.

The fixture is built from this machine's own fwupd 2.1.10 output, measured on
28/11/2026: the devices are `fwupdmgr get-devices --json` as printed, and the
release objects are the shape `fwupdmgr get-releases --json` printed for the
Unifying receiver. No device had an update that day, so the newer versions in
the fixture are made up; get-updates puts each device's releases in the
device's own "Releases" list, which is what is being read.
"""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tumbleweed_updater import sources
from tumbleweed_updater.sources import FirmwareResult, check_firmware, parse_fwupd_updates

FIXTURE = Path(__file__).parent / "fixtures" / "fwupd-get-updates.json"


def test_each_device_with_a_release_is_one_update_with_the_first_release():
    updates = parse_fwupd_updates(FIXTURE.read_text())
    assert [(u.device, u.installed, u.version) for u in updates] == [
        ("Unifying Receiver", "RQR12.11_B0032", "RQR12.12_B0033"),
        ("Radeon RX 9070 XT", "100", "101"),
        ("Fanxiang S500Pro 1TB", "15527", "15600"),
    ]


def test_the_device_flags_that_matter_are_read():
    receiver, gpu, ssd = parse_fwupd_updates(FIXTURE.read_text())
    assert gpu.needs_reboot and not gpu.needs_power
    assert ssd.needs_power and not ssd.needs_reboot
    assert not receiver.needs_reboot and not receiver.needs_power
    assert receiver.vendor == "Logitech"
    assert FirmwareResult(updates=[receiver, gpu]).needs_reboot
    assert not FirmwareResult(updates=[receiver, ssd]).needs_reboot


def test_no_devices_is_no_updates():
    # Measured: get-updates --json with nothing to install, exit 0.
    assert parse_fwupd_updates('{\n  "Devices": [\n  ]\n}') == []


def test_output_that_is_not_fwupds_json_is_refused():
    with pytest.raises(ValueError):
        parse_fwupd_updates("Idle\u2026 No updates available")


@pytest.fixture
def fake_fwupdmgr(monkeypatch):
    """Answer fwupdmgr calls from a table; record what was run."""
    calls = []
    answers = {}

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        out, rc = answers.get(argv[1], ("{}", 0))
        return SimpleNamespace(stdout=out, stderr="", returncode=rc)

    monkeypatch.setattr(sources.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(sources.subprocess, "run", run)
    return SimpleNamespace(calls=calls, answers=answers)


_UP_TO_DATE = json.dumps({"Error": {"Domain": "FwupdError", "Code": 9,
                                    "Message": "Metadata is up to date; use --force to refresh again."}})


def test_the_check_refreshes_then_asks_and_never_asks_for_a_password(fake_fwupdmgr):
    fake_fwupdmgr.answers["refresh"] = (_UP_TO_DATE, 2)
    fake_fwupdmgr.answers["get-updates"] = (FIXTURE.read_text(), 0)
    result = check_firmware()
    assert result.error is None and result.count == 3
    assert [argv[1] for argv, _ in fake_fwupdmgr.calls] == ["refresh", "get-updates"]
    for argv, kwargs in fake_fwupdmgr.calls:
        # No password window from a background check, and no prompt either.
        assert "--no-authenticate" in argv and "--json" in argv
        assert kwargs["stdin"] is subprocess.DEVNULL
        # --force would download every time, whatever the LVFS asks.
        assert "--force" not in argv


def test_a_refresh_that_failed_still_reads_the_list_on_this_computer(fake_fwupdmgr):
    fake_fwupdmgr.answers["refresh"] = ("", 1)
    fake_fwupdmgr.answers["get-updates"] = (FIXTURE.read_text(), 0)
    assert check_firmware().count == 3


def test_nothing_to_do_is_not_an_error(fake_fwupdmgr):
    fake_fwupdmgr.answers["get-updates"] = (json.dumps(
        {"Error": {"Domain": "FwupdError", "Code": 9, "Message": "No updatable devices"}}), 2)
    assert check_firmware() == FirmwareResult()


def test_any_other_fwupd_error_is_kept_in_its_own_words(fake_fwupdmgr):
    fake_fwupdmgr.answers["get-updates"] = (json.dumps(
        {"Error": {"Domain": "FwupdError", "Code": 0, "Message": "Failed to connect to daemon"}}), 1)
    result = check_firmware()
    assert result.count == 0 and result.error == "Failed to connect to daemon"


def test_without_fwupd_there_is_nothing_to_check(monkeypatch):
    monkeypatch.setattr(sources.shutil, "which", lambda name: None)
    ran = []
    monkeypatch.setattr(sources.subprocess, "run", lambda *a, **k: ran.append(a))
    result = check_firmware()
    assert not result.available and result.error is None and ran == []


def test_a_hung_fwupdmgr_is_an_error_not_a_crash(monkeypatch):
    monkeypatch.setattr(sources.shutil, "which", lambda name: "/usr/bin/fwupdmgr")

    def run(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

    monkeypatch.setattr(sources.subprocess, "run", run)
    assert check_firmware().error == "fwupdmgr timed out"


def test_needs_shutdown_counts_as_needing_a_restart():
    data = {"Devices": [{"Name": "BIOS", "Version": "1", "Flags": ["needs-shutdown"],
                         "Releases": [{"Version": "2"}]}]}
    (u,) = parse_fwupd_updates(json.dumps(data))
    assert u.needs_reboot
