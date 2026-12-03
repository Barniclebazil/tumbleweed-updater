"""What the status-area icon says, and when it says nothing.

Orange means exactly one thing: there are updates. A check used to turn it
orange too, which put a bright mark in the panel every few hours to announce
that the app was looking - attention asked for with nothing to say.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from tumbleweed_updater.settings import SettingsStore
from tumbleweed_updater.tray import TrayIcon, TrayState


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def tray(app, tmp_path, monkeypatch):
    # Both variables: Qt resolves QSettings through XDG_CONFIG_HOME first, so
    # patching HOME alone leaves this reading the real user's config.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    return TrayIcon(SettingsStore())


def _mark(tray) -> bytes:
    """The rendered icon, as something two states can be compared on."""
    image = tray.icon().pixmap(22, 22).toImage()
    return bytes(image.constBits())


def test_checking_does_not_change_a_quiet_icon(tray):
    tray.set_state(TrayState.IDLE, "Up to date")
    before = _mark(tray)

    tray.set_state(TrayState.CHECKING, "Checking for updates…")

    assert _mark(tray) == before


def test_checking_does_not_change_an_orange_icon_either(tray):
    """It keeps saying what it knew a moment ago, rather than resetting to
    "nothing to see" while the app confirms what it already found."""
    tray.set_state(TrayState.UPDATES, "42 update(s) available")
    before = _mark(tray)

    tray.set_state(TrayState.CHECKING, "Checking for updates…")

    assert _mark(tray) == before


def test_checking_still_says_so_in_the_tooltip(tray):
    tray.set_state(TrayState.UPDATES, "42 update(s) available")
    tray.set_state(TrayState.CHECKING, "Checking for updates…")

    assert "Checking for updates" in tray.toolTip()


def test_updates_and_installing_look_the_same(tray):
    """There are updates either way; during an install they are going in."""
    tray.set_state(TrayState.UPDATES, "42 update(s) available")
    orange = _mark(tray)

    tray.set_state(TrayState.INSTALLING, "Installing updates…")

    assert _mark(tray) == orange


def test_idle_does_not_look_like_updates(tray):
    tray.set_state(TrayState.UPDATES, "42 update(s) available")
    orange = _mark(tray)

    tray.set_state(TrayState.IDLE, "Up to date")

    assert _mark(tray) != orange


def test_the_menus_update_entry_is_dead_while_checking(tray):
    """It is what stops the tray menu starting an update while a check has
    zypper's lock - two of our own jobs reaching for it at once."""
    tray.set_state(TrayState.UPDATES, "42 update(s) available")
    assert tray.act_update.isEnabled()

    tray.set_state(TrayState.CHECKING, "Checking for updates…")
    assert not tray.act_update.isEnabled()

    # The window emits the real state when the check ends, which brings it back.
    tray.set_state(TrayState.UPDATES, "42 update(s) available")
    assert tray.act_update.isEnabled()


def test_the_menus_update_entry_is_dead_while_installing(tray):
    tray.set_state(TrayState.INSTALLING, "Installing updates…")
    assert not tray.act_update.isEnabled()


def _alpha(tray) -> list[int]:
    image = tray.icon().pixmap(22, 22).toImage()
    return [image.pixelColor(x, y).alpha() for x in range(22) for y in range(22)]


def test_updates_icon_is_the_idle_mark_in_orange_with_no_dot(tray):
    """Only the colour changes. A dot used to sit in the top-right corner."""
    tray.set_state(TrayState.IDLE, "Up to date")
    idle_shape = _alpha(tray)

    tray.set_state(TrayState.UPDATES, "42 update(s) available")
    image = tray.icon().pixmap(22, 22).toImage()
    solid = [image.pixelColor(x, y) for x in range(22) for y in range(22)
             if image.pixelColor(x, y).alpha() == 255]

    assert _alpha(tray) == idle_shape
    # Within a step of Breeze's orange: the deepening rounds some edges to
    # #f57300.
    assert solid
    assert all(abs(c.red() - 0xf6) <= 1 and abs(c.green() - 0x74) <= 1
               and c.blue() <= 1 for c in solid)


def test_error_does_not_look_like_idle(tray):
    """A failed check used to show the same mark as "nothing to do"."""
    tray.set_state(TrayState.IDLE, "Up to date")
    idle = _mark(tray)

    tray.set_state(TrayState.ERROR, "Could not check for updates")

    assert _mark(tray) != idle


def test_error_dot_is_red_and_never_orange(tray):
    tray.set_state(TrayState.ERROR, "Could not check for updates")
    image = tray.icon().pixmap(22, 22).toImage()
    corner = {image.pixelColor(x, y).name() for x in range(15, 22) for y in range(0, 7)
              if image.pixelColor(x, y).alpha() == 255}

    assert "#da4453" in corner
    assert "#f67400" not in corner


def test_the_menu_opens_with_the_state_as_a_disabled_heading(tray):
    first = tray.contextMenu().actions()[0]
    assert not first.isEnabled()
    assert first.text()  # the app name, before any state has arrived

    tray.set_state(TrayState.UPDATES, "8 updates available\nmore detail")

    assert first is tray.act_state
    assert not first.isEnabled()
    assert first.text() == "8 updates available"
    assert tray.contextMenu().actions()[1].isSeparator()


def test_the_open_entry_has_no_ellipsis(tray):
    """It opens the window and asks for nothing first."""
    assert tray.act_open.text() == "Open Tumbleweed Updater"
