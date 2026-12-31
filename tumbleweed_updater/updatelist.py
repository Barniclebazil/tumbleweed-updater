"""The rows of the window's update list, and the tickbox on each group."""

from __future__ import annotations

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QTreeWidgetItem

from .sources import Action

# The kinds of change, in the order their groups are listed. Removals come
# first: a package going away is the one thing in the list worth stopping for.
KIND_TITLES = (
    (Action.REMOVE, "To be removed"),
    (Action.DOWNGRADE, "To be downgraded"),
    (Action.CHANGE_ARCH, "Changing architecture"),
    (Action.INSTALL, "To be installed"),  # not "New", which is a column
    (Action.REINSTALL, "To be reinstalled"),
    (Action.UPGRADE, "To be updated"),
)
# Architectures that go without saying, on top of whichever one most of the
# list is for (x86_64 here).
USUAL_ARCHES = {"noarch", ""}


def package_label(p, usual_arch: str) -> str:
    if p.arch in USUAL_ARCHES or p.arch == usual_arch:
        return p.name
    return f"{p.name} ({p.arch})"


def versions(p) -> tuple[str, str]:
    """The Installed and New columns for one package."""
    if p.action is Action.INSTALL:
        return "", p.new_version
    if p.action is Action.REMOVE:
        return p.old_version, ""
    return p.old_version, p.new_version


def add_package_rows(group: QTreeWidgetItem, packages) -> None:
    """Add *packages* under *group*, with a heading per kind.

    Only a list that is all updates stays flat. In any other, a removal must not
    be one line among hundreds of updates, nor look like an update itself.
    """
    arches = [p.arch for p in packages if p.arch not in USUAL_ARCHES]
    usual_arch = max(set(arches), key=arches.count) if arches else ""
    kinds = {p.action for p in packages}
    for action, title in KIND_TITLES:
        rows = [p for p in packages if p.action is action]
        if not rows:
            continue
        parent = group
        if kinds != {Action.UPGRADE}:
            parent = QTreeWidgetItem([f"{title} ({len(rows)})"])
            group.addChild(parent)
            parent.setFirstColumnSpanned(True)
        for p in rows:
            parent.addChild(QTreeWidgetItem([package_label(p, usual_arch), *versions(p)]))


# The firmware group's name in the list. The one place the word is explained,
# in the user's own wording.
FIRMWARE_GROUP = "Firmware (the built-in software for your computer's hardware)"


def firmware_tooltip(u) -> str:
    """A firmware row's tooltip: whose it is and what installing it involves."""
    lines = [", ".join(x for x in (u.vendor, u.summary) if x)]
    if u.needs_power:
        lines.append("Installs only while the computer is plugged in.")
    if u.needs_reboot:
        lines.append("Takes effect after the computer restarts.")
    return "\n".join(line for line in lines if line)


class GroupToggle(QObject):
    """The tickbox on a group row, with the part of QCheckBox the window uses.

    The rows are rebuilt on every render, so the choice lives here and is put
    back on each new row by bind(). An explicit untick is kept for as long as
    the group stays in the list (see _render()).
    """

    toggled = Signal(bool)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._checked = True
        self._enabled = False
        self.item: QTreeWidgetItem | None = None

    def isChecked(self) -> bool:  # noqa: N802 (QCheckBox's name)
        return self._checked

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        checked = bool(checked)
        changed = checked != self._checked
        self._checked = checked
        self._sync()
        if changed:
            self.toggled.emit(checked)

    def isEnabled(self) -> bool:  # noqa: N802
        return self._enabled

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        self._enabled = bool(enabled)
        self._sync()

    def bind(self, item: QTreeWidgetItem) -> None:
        self.item = item
        self._sync()

    def unbind(self) -> None:
        self.item = None

    def _sync(self) -> None:
        if self.item is None:
            return
        tree = self.item.treeWidget()
        blocked = tree.blockSignals(True) if tree else False
        flags = self.item.flags() | Qt.ItemIsUserCheckable
        if self._enabled:
            flags |= Qt.ItemIsEnabled
        else:
            flags &= ~Qt.ItemIsEnabled
        self.item.setFlags(flags)
        self.item.setCheckState(0, Qt.Checked if self._checked else Qt.Unchecked)
        if tree:
            tree.blockSignals(blocked)
