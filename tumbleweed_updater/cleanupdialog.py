"""Clean up window: unneeded and orphaned packages, for the user to remove.

unneeded.find() makes the list and says why a package is doubtful; this shows
it. Nothing is ticked to begin with. A package can only go together with the
ones that use it, so ticking one ticks those too, and unticking one unticks
what it uses. A package that is doubtful only because of another one sits below
that one, and is ticked along with the last package it was there for. Below the
list is what the selected package is and which commands it has. Every removal is
added to the list in runlog.py. See docs/design/cleanup.md.
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from . import dialogs, runlog
from .privileged import is_plain
from .sources import human_bytes
from .unneeded import Found, Item, Why
from .wording import day, names_text

INTRODUCTION = (
    "Open a group to see its packages, and tick the ones to remove. They were "
    "installed automatically as dependencies, and no other installed package "
    "needs them any more."
)
LEFTOVERS = "No sign that anything uses these"
DOUBTFUL = "You may be using these"
ORPHANED = "No longer updated"
ORPHANED_WHY = (
    "Packages under “No longer updated” are listed because none of your active "
    "software sources has them. They get no updates. You may have installed "
    "them yourself."
)
ORPHANED_NO_SNAPSHOT = (
    "To get a package under “No longer updated” back, you would need the file "
    "you installed it from."
)
ORPHANED_WARNING = (
    "To get a package under “No longer updated” back, you would need the "
    "snapshot or the file you installed it from."
)
SEARCHING = "Looking for packages that are no longer needed…"
NOTHING_FOUND = "There is nothing to clean up."
COULD_NOT_LOOK = "Could not look for packages that are no longer needed."
SELECT_ONE = "Select a package to read what it is and which commands it has."
REMOVING = "Removing packages. This can take a few minutes…"
NOT_FINISHED = "The clean-up did not finish."
SAVED = "The list is saved under Saved logs in the menu."
NOT_KNOWN = "It is not known which of these packages were removed."
BUSY = "Wait until the current check or update has finished, then try again."
WITH_SNAPSHOT = (
    "A snapshot is taken first, so you can roll back if something stops working "
    "(Menu, then Snapshots…). The disk space becomes free only when the "
    "snapshots that still contain these packages have been deleted, which "
    "normally happens by itself over time."
)
NO_SNAPSHOT = (
    "No snapshot will be taken, because the snapper-zypp-plugin package is not "
    "installed. You will not be able to undo this with a snapshot."
)


_DETAILS = Qt.UserRole + 1  # what the box below the list says about a row
_BECAUSE_OF_ANOTHER = (Why.NEEDED_BY, Why.ADDED_TO)


def why_text(item: Item) -> str:
    """Why a package is in the second group, for its row."""
    return {
        None: "",
        Why.IN_MENU: "Is in the application menu",
        Why.COMMAND: f"Includes the command {item.detail}",
        Why.SERVICE: "Includes a program that runs in the background",
        Why.GOES_WITH: f"Belongs to {item.detail}, which stays installed",
        Why.ADDED_FOR: "Was added for a device or another package",
        Why.OTHER_FILES: "Includes files that other programs may use",
        Why.NEEDED_BY: f"Needed by {item.detail}, also in this list",
        Why.ADDED_TO: f"Belongs to {item.detail}, also in this list",
        Why.NO_SOURCE: "No active software source has it",
        Why.IN_USE: f"Cannot be removed here: needed by {item.detail}",
        Why.SEVERAL: "Cannot be removed here: has several versions",
    }[item.why]


def _packages(count: int) -> str:
    return f"{count} package{'' if count == 1 else 's'}"


def _unwrapped(text: str) -> str:
    """A description without the line breaks its packager put in to fit a
    terminal. A list item starts a line, and a short line ends one."""
    lines: list[str] = []
    joins = False
    for raw in text.splitlines():
        line = raw.strip()
        if joins and line and not line.startswith(("- ", "* ", "• ")):
            lines[-1] += f" {line}"
        else:
            lines.append(line)
        joins = len(raw) >= 50
    return "\n".join(lines)


def details_text(item: Item) -> str:
    """What the window shows about the selected package.

    The commands come first: a long description would push them out of view."""
    return (
        f"{item.name} {item.version}".strip()
        + f"\nCommands: {', '.join(item.commands) or 'none'}\n\n"
        + (_unwrapped(item.description) or item.summary or "It has no description.")
    )


def _record_text(now: datetime, groups: list[tuple[str, list[Item]]]) -> str:
    """The start of an entry in the list of removals. The result comes later."""
    items = [item for _title, group in groups for item in group]
    size = human_bytes(sum(item.size for item in items))
    lines = ["", f"{day(now)} {now:%H:%M}: removing {_packages(len(items))} ({size})"]
    for title, group in groups:
        if group:
            lines.append(f"  {title}:")
            lines += [
                f"    {item.name} {item.version} ({human_bytes(item.size)}): "
                f"{item.summary}"
                for item in group
            ]
    return "\n".join(lines) + "\n"


class CleanUpDialog(QDialog):
    """*privileged* removes, *finder* (workers.UnneededFinder) searches.

    Both outlive the dialog. *busy* says whether the package system is in use
    by another job of ours, and is asked again at the moment of removal.
    """

    def __init__(self, privileged, finder, busy, snapshots_ok: bool, parent=None):
        super().__init__(parent)
        # Qt adds the app name itself; see settingsdialog.py.
        self.setWindowTitle("Clean up")
        # See snapshotsdialog.py: results must not reach a closed dialog.
        self.setAttribute(Qt.WA_DeleteOnClose)
        self._privileged = privileged
        self._finder = finder
        self._package_system_busy = busy
        self._snapshots_ok = snapshots_ok
        self._removing: list[str] = []
        self._recorded = False  # whether the removal could be written down
        self._ticking = False
        # Whether anything was removed, so the caller can check for updates.
        self.changed = False
        self._items: dict[str, Item] = {}
        # What each package keeps on the computer: what it uses, and what is
        # only there for it.
        self._keeps: dict[str, set[str]] = {}
        self._ticked: set[str] = set()
        self._rows: dict[str, QTreeWidgetItem] = {}
        self._groups: list[tuple[QTreeWidgetItem, set[str]]] = []
        # What the last removal did, kept in view above the new list. After a
        # failure only the new list can tell, so the names wait here for it.
        self._outcome = ""
        self._unfinished: list[str] = []

        layout = QVBoxLayout(self)
        self._hint = QLabel()
        self._hint.setWordWrap(True)
        layout.addWidget(self._hint)

        self._tree = QTreeWidget()
        self._tree.setHeaderLabels(["Package", "Size", "What it is", "Reason"])
        self._tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self._tree.setAlternatingRowColors(True)
        header = self._tree.header()
        header.setStretchLastSection(True)
        header.setSectionResizeMode(QHeaderView.Interactive)
        # Fixed, not fitted: the groups start folded, and Qt fits a column to
        # the rows it can see. The window is as wide as the columns need in the
        # user's font, so that the reasons, which come last, are in view.
        unit = self.fontMetrics().averageCharWidth()
        columns = (36, 10, 30, 40)
        for column, characters in enumerate(columns[:-1]):
            self._tree.setColumnWidth(column, characters * unit)
        room = self.screen().availableSize()
        self.resize(
            min(sum(columns) * unit + 60, room.width() * 9 // 10),
            min(42 * self.fontMetrics().lineSpacing(), room.height() * 9 // 10),
        )
        self._tree.itemChanged.connect(self._on_ticked)
        self._tree.itemSelectionChanged.connect(self._on_selected)

        self._details = QPlainTextEdit()
        self._details.setReadOnly(True)
        self._details.setPlaceholderText(SELECT_ONE)
        # Tab leaves it, as it does the list.
        self._details.setTabChangesFocus(True)
        splitter = QSplitter(Qt.Vertical)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._tree)
        splitter.addWidget(self._details)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter, 1)

        self._chosen = QLabel()
        layout.addWidget(self._chosen)

        self._box = QDialogButtonBox(QDialogButtonBox.Close)
        self._btn_remove = self._box.addButton("Remove…", QDialogButtonBox.ActionRole)
        self._btn_remove.clicked.connect(self._on_remove)
        self._btn_close = self._box.button(QDialogButtonBox.Close)
        self._btn_close.setDefault(True)
        self._box.rejected.connect(self.reject)
        layout.addWidget(self._box)

        self._finder.finished.connect(self._on_found)
        self._privileged.removalFinished.connect(self._on_removed)
        self.finished.connect(self._on_closed)
        self._search()

    def _on_closed(self, _result: int = 0) -> None:
        if self._unfinished:
            # Closed before the new list could tell.
            runlog.add_removal(f"  {NOT_KNOWN}\n")
        for signal, slot in (
            (self._finder.finished, self._on_found),
            (self._privileged.removalFinished, self._on_removed),
        ):
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass  # already gone

    def reject(self) -> None:
        # Escape, Close and the title bar all come here. While packages are
        # being removed this is the only place that will say how it went.
        if not self._removing:
            super().reject()

    # -- the list ----------------------------------------------------------- #

    def _search(self) -> None:
        self._show(Found())
        self._hint.setText(f"{self._outcome} {SEARCHING}".strip())
        # Already searching for a dialog closed a moment ago: that result does.
        self._finder.start()

    def _on_found(self, found: Found) -> None:
        self._show(found)
        self._hint.setToolTip("")
        if self._unfinished and not found.error:
            gone = [name for name in self._unfinished if name not in found.names]
            self._outcome = (
                f"Removed {len(gone)} of {_packages(len(self._unfinished))}."
                if gone
                else "Nothing was removed."
            )
            which = f" Removed: {', '.join(gone)}." if gone else ""
            runlog.add_removal(f"  {self._outcome}{which}\n")
        elif self._unfinished:
            runlog.add_removal(f"  {NOT_KNOWN}\n")
        self._unfinished = []
        if found.error:
            plain = is_plain(found.error)
            self._hint.setText(
                f"{COULD_NOT_LOOK} {found.error}" if plain else COULD_NOT_LOOK
            )
            if not plain:
                self._hint.setToolTip(f"Technical details:\n{found.error}")
        else:
            unneeded = found.leftovers or found.doubtful
            text = "\n\n".join(
                [INTRODUCTION] * bool(unneeded) + [ORPHANED_WHY] * bool(found.orphaned)
            ) or NOTHING_FOUND
            self._hint.setText(f"{self._outcome}\n\n{text}" if self._outcome else text)

    def _show(self, found: Found) -> None:
        self._ticking = True
        self._tree.clear()
        self._groups = []
        self._rows = {}
        self._items = {item.name: item for item in found.removable}
        self._ticked = set()
        self._keeps = {name: set() for name in self._items}
        for item in self._items.values():
            for keeper in item.used_by | item.kept_by:
                self._keeps[keeper].add(item.name)
        self._add_group(LEFTOVERS, found.leftovers)
        self._add_group(DOUBTFUL, found.doubtful)
        self._add_group(ORPHANED, found.orphaned)
        self._ticking = False
        self._update_chosen()

    def _add_group(self, title: str, items: list[Item]) -> None:
        if not items:
            return
        group = QTreeWidgetItem(
            [f"{title} ({len(items)})", human_bytes(sum(i.size for i in items))]
        )
        self._tree.addTopLevelItem(group)
        # A package that is here only because of another one comes second, so
        # that the row it belongs under exists.
        by_name = {item.name: item for item in items}
        for item in sorted(items, key=lambda i: i.why in _BECAUSE_OF_ANOTHER):
            above = item
            while above.why in _BECAUSE_OF_ANOTHER:
                above = by_name[above.detail]
            why = why_text(item)
            row = QTreeWidgetItem([item.name, human_bytes(item.size), item.summary, why])
            for column, text in ((0, f"{item.name} {item.version}"), (2, item.summary), (3, why)):
                row.setToolTip(column, text)
            row.setData(0, _DETAILS, details_text(item))
            (group if above is item else self._rows[above.name]).addChild(row)
            if item.name in self._items:
                row.setData(0, Qt.UserRole, item.name)
                row.setCheckState(0, Qt.Unchecked)
                self._rows[item.name] = row
        removable = by_name.keys() & self._items.keys()
        if removable:
            group.setCheckState(0, Qt.Unchecked)
            self._groups.append((group, removable))

    def _on_selected(self) -> None:
        rows = self._tree.selectedItems()
        # A group has no details, and then the box says what it is for.
        self._details.setPlainText(rows[0].data(0, _DETAILS) or "" if rows else "")

    # -- ticking ------------------------------------------------------------ #

    def ticked(self) -> list[str]:
        return [name for name in self._items if name in self._ticked]

    def _on_ticked(self, row: QTreeWidgetItem, column: int) -> None:
        if self._ticking or column != 0:
            return
        name = row.data(0, Qt.UserRole)
        names = {name} if name else next(n for g, n in self._groups if g is row)
        self._tick(names, row.checkState(0) == Qt.Checked)

    def _tick(self, names: set[str], on: bool) -> None:
        """Tick *names* and all that use them, or untick them and all they keep."""
        reached, waiting = set(names), list(names)
        while waiting:
            name = waiting.pop()
            linked = self._items[name].used_by if on else self._keeps[name]
            waiting.extend(linked - reached)
            reached |= linked
        if on:
            # Then whatever was only there for these. Only for these: a package
            # the user has unticked must not come back with an unrelated tick.
            new = reached - self._ticked
            self._ticked |= reached
            while new:
                new = {
                    name
                    for name, item in self._items.items()
                    if name not in self._ticked
                    and item.kept_by & new
                    and item.kept_by | item.used_by <= self._ticked
                }
                self._ticked |= new
        else:
            self._ticked -= reached
        self._ticking = True
        for name, row in self._rows.items():
            row.setCheckState(0, Qt.Checked if name in self._ticked else Qt.Unchecked)
        for group, names in self._groups:
            some = names & self._ticked
            group.setCheckState(
                0,
                Qt.Checked
                if some == names
                else Qt.PartiallyChecked
                if some
                else Qt.Unchecked,
            )
        self._ticking = False
        self._update_chosen()

    def _update_chosen(self) -> None:
        names = self.ticked()
        size = human_bytes(sum(self._items[name].size for name in names))
        self._chosen.setText(f"{_packages(len(names))} ticked, {size}" if names else "")
        self._btn_remove.setEnabled(bool(names) and not self._removing)

    # -- removing ------------------------------------------------------------ #

    def _on_remove(self) -> None:
        names = self.ticked()
        if not names or self._removing:
            return
        if self._package_system_busy():
            dialogs.show_failure(self, "Could not remove", BUSY)
            return
        size = human_bytes(sum(self._items[name].size for name in names))
        orphans = [n for n in names if self._items[n].why is Why.NO_SOURCE]
        doubtful = [n for n in names if self._items[n].why and n not in orphans]
        parts = [f"{_packages(len(names))} ({size}) will be removed."]
        for group, title in ((doubtful, DOUBTFUL), (orphans, ORPHANED)):
            if group:
                parts.append(
                    f"Listed under “{title}”: {names_text(group)}."
                )
        parts.append(WITH_SNAPSHOT if self._snapshots_ok else NO_SNAPSHOT)
        if orphans:
            parts.append(ORPHANED_WARNING if self._snapshots_ok else ORPHANED_NO_SNAPSHOT)
        if not dialogs.ask(
            self,
            f"Remove {_packages(len(names))}?",
            "\n\n".join(parts),
            "Remove",
            "Cancel",
        ):
            return
        # The question above ran an event loop: a check may have started.
        if self._package_system_busy() or not self._privileged.remove_unneeded(names):
            dialogs.show_failure(self, "Could not remove", BUSY)
            return
        self._removing = names
        # Written now, so that it is there even if the app does not get to the
        # end of this.
        plain = [n for n in names if not self._items[n].why]
        titled = ((LEFTOVERS, plain), (DOUBTFUL, doubtful), (ORPHANED, orphans))
        self._recorded = runlog.add_removal(
            _record_text(
                datetime.now(),
                [(title, [self._items[n] for n in group]) for title, group in titled],
            )
        )
        self._hint.setText(REMOVING)
        self._tree.setEnabled(False)
        self._btn_close.setEnabled(False)
        self._update_chosen()

    def _on_removed(self, ok: bool, message: str) -> None:
        if not self._removing:
            return  # a removal somebody else started
        names, self._removing = self._removing, []
        self._tree.setEnabled(True)
        self._btn_close.setEnabled(True)
        # Also after a failure: some may have gone before it.
        self.changed = True
        self._outcome = f"Removed {_packages(len(names))}." if ok else ""
        if ok:
            runlog.add_removal(f"  {self._outcome}\n")
            if self._recorded:
                self._outcome += f" {SAVED}"
        else:
            runlog.add_removal(f"  {NOT_FINISHED} {message}\n")
            self._unfinished = names
            dialogs.show_failure(self, "Could not remove", NOT_FINISHED, message)
        self._search()
