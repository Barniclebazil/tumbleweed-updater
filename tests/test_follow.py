"""Lines as zypper prints them, from the app's own logs and from a container."""

import pytest

from tumbleweed_updater.follow import FlatpakFollower, PackageFollower, State
from tumbleweed_updater.progress import ZypperProgress
from tumbleweed_updater.sources import Action, Package

W, D, B, OK, SKIP = State.WAITING, State.DOWNLOADED, State.BUSY, State.DONE, State.SKIPPED
LEFT = Package("left", Action.REMOVE, "", "1-1", "noarch")
OTHER = Package("other", Action.UPGRADE, "2-1", "1-1", "noarch")
LIB = Package("lib", Action.UPGRADE, "1:2-1", "1-1", "x86_64")


def _states(text, packages=(LEFT, OTHER, LIB), chunk=None):
    follower = PackageFollower(list(packages))
    data = text.encode()
    for i in range(0, len(data), chunk or len(data) or 1):
        follower.feed(data[i : i + (chunk or len(data))])
    return follower


def test_the_whole_way_through():
    text = "Preloading: other-2-1.noarch.rpm [done]\r\n"
    assert _states(text).states == [W, D, W]
    text += "Retrieving: lib-2-1.x86_64 (Test source)\r\n   (2/2),   6.0 KiB\r\n"
    assert _states(text).states == [W, D, D]
    text += "\x1b[2K\r(1/3) Removing: left-1-1.noarch ----[|]"
    assert _states(text).states == [B, D, D]
    text += "\r(1/3) Removing: left-1-1.noarch ......<100%>[/]"
    assert _states(text).states == [B, D, D]
    text += "\r(1/3) Removing: left-1-1.noarch ....[done]\r\n"
    assert _states(text).states == [OK, D, D]
    text += "(2/3) Installing: other-2-1.noarch ...[\\]"
    assert _states(text).states == [OK, B, D]
    text += "\r\n(3/3) Installing: lib-2-1.x86_64 ...[done]\r\nRunning scripts [-]"
    assert _states(text).states == _states(text, chunk=1).states == [OK, OK, OK]


def test_the_words_and_their_order_do_not_matter():
    """German, measured on zypper 1.14.101."""
    text = "(1/2) left-1-1.noarch wird entfernt ....[fertig]\r\n(2/2) Installieren: other-2-1.noarch ---[|]"
    assert _states(text).states == [OK, B, W]


def test_an_attempt_that_failed_is_not_a_download():
    text = (
        'Preloading: other-2-1.noarch.rpm [Error: "The requested URL returned '
        'error: 429", trying next mirror.]\r\n'
    )
    assert _states(text).states == [W, W, W]
    assert _states(text + "Preloading: other-2-1.noarch.rpm [done]\r\n").states[1] is D


def test_a_name_that_was_cut_short():
    long = [
        Package("python313-pytest-asyncio", Action.UPGRADE, "1.2-1.1", "1.1-1.1", "noarch"),
        Package("python313-pytest-aiohttp", Action.UPGRADE, "1.2-1.1", "1.1-1.1", "noarch"),
    ]
    assert _states("( 1/2) Installing: python313-pytest-as ..[/]", long).states == [B, W]
    # It could be either, so it is neither.
    assert _states("( 1/2) Installing: python313-pytest-a ..[/]", long).states == [W, W]


def test_a_real_name_that_was_cut_short_with_the_result_against_it():
    """From an update on 24/12/2026."""
    p = Package(
        "sdbootutil-dracut-measure-pcr",
        Action.UPGRADE,
        "1+git20261222.ba7c1eb-1.1",
        "1+git20261210.1a2b3c4-1.1",
        "noarch",
    )
    line = "( 86/114) Installing: sdbootutil-dracut-measure-pcr-1+git20261222.ba7c1eb-1.1.noar"
    assert _states(line + "[|]", [p]).states == [B]
    assert _states(line + "[done]", [p]).states == [OK]


def test_a_failed_package_that_is_left_out():
    follower = _states("(1/3) Installing: other-2-1.noarch ....[error]\r\n")
    follower.skip_current()
    follower.feed(b"(2/3) Installing: lib-2-1.x86_64 ...[|]")
    assert follower.states == [W, SKIP, B] and follower.busy


def test_the_bytes_of_the_download():
    line = "Preloading Packages: [ ({} MiB / 33.6 MiB) (29.2 MiB/s)] ..<87%>==[|]\r"
    follower = _states(line.format("29.2"))
    assert follower.got == int(29.2 * 1024**2) and follower.need == int(33.6 * 1024**2)
    assert follower.speed == int(29.2 * 1024**2)
    follower.feed(line.format("3.0").encode())  # a second attempt does not go back
    assert follower.got == int(29.2 * 1024**2)


def test_flatpak_s_share():
    f = FlatpakFollower()
    f.feed("Looking for updates…\n 1. app 4/5 stable".encode())
    assert f.share is None
    f.feed("\rUpdating 1/2… ██ 50%\x1b]9;4;1;50\x1b\\".encode())
    assert f.share == pytest.approx(0.25)
    f.feed(b"\rUpdating 2/2")
    f.feed("… 20%\x1b]9;4;1;2".encode())
    f.feed(b"0\x1b\\")
    assert f.share == pytest.approx(0.6)
    one = FlatpakFollower()
    one.feed("Updating… 45%\x1b]9;4;1;45\x07".encode())
    assert one.share == pytest.approx(0.45)


def test_flatpak_s_percentage_is_not_left_in_the_log():
    from tumbleweed_updater.runlog import _line_text

    assert _line_text(b"\x1b]9;4;1;45\x1b\\Updating") == "Updating"
    # And it is no line of zypper's either.
    assert ZypperProgress().feed(b"\x1b]9;4;1;45\x1b\\x") is False
