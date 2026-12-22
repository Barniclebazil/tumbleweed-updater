"""Snapshot manager dialog: list Btrfs snapshots and show changes, roll back,
or delete one, via ``helper/snapshots``.
"""

from __future__ import annotations

import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from . import dialogs
from .privileged import is_plain

_TYPE_LABELS = {"single": "Single", "pre": "Before", "post": "After"}


def _change_word(code: str) -> str:
    """snapper's status code ("+....", "-....", "c....") in a word.

    The first character says what happened to the file: "+" created, "-"
    deleted, anything else ("c" content, "t" type, or "." with only the
    permissions, owner or attributes changed) is a change.
    """
    first = code[:1]
    if first == "+":
        return "Added"
    if first == "-":
        return "Removed"
    return "Changed"


class SnapshotsDialog(QDialog):
    def __init__(self, privileged, parent=None) -> None:
        super().__init__(parent)
        # Qt adds the app name itself; see settingsdialog.py.
        self.setWindowTitle("Snapshots")
        self.resize(640, 460)
        # The runner outlives this dialog, so a dialog left alive after it is
        # closed keeps receiving results meant for its replacement (and used
        # to crash in _show_status with a _status_pair of None). Die on close,
        # and drop the connection the moment the dialog is done either way.
        self.setAttribute(Qt.WA_DeleteOnClose)
        self._privileged = privileged
        self._busy = False
        self._pending_action: str | None = None
        # The snapshot a rollback or delete is about, for its failure message.
        self._pending_number = ""
        self._status_pair: tuple[int, int] | None = None
        self._snapshots: list[dict] = []

        layout = QVBoxLayout(self)

        self._hint = QLabel("Loading snapshots…")
        self._hint.setStyleSheet("color: palette(placeholder-text);")
        layout.addWidget(self._hint)

        self._tree = QTreeWidget()
        self._tree.setHeaderLabels(["#", "Type", "Date", "Description"])
        self._tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self._tree.setRootIsDecorated(False)
        self._tree.setAlternatingRowColors(True)
        self._tree.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self._tree, 1)

        buttons = QHBoxLayout()
        self._btn_refresh = QPushButton("Refresh")
        self._btn_refresh.clicked.connect(self._load)
        self._btn_status = QPushButton("Show changes…")
        self._btn_status.clicked.connect(self._on_status)
        self._btn_rollback = QPushButton("Roll back to this snapshot…")
        self._btn_rollback.clicked.connect(self._on_rollback)
        self._btn_delete = QPushButton("Delete…")
        self._btn_delete.clicked.connect(self._on_delete)
        buttons.addWidget(self._btn_refresh)
        buttons.addStretch(1)
        buttons.addWidget(self._btn_status)
        buttons.addWidget(self._btn_rollback)
        buttons.addWidget(self._btn_delete)
        layout.addLayout(buttons)

        box = QDialogButtonBox(QDialogButtonBox.Close)
        box.rejected.connect(self.reject)
        box.accepted.connect(self.accept)
        layout.addWidget(box)

        self._privileged.snapshotsFinished.connect(self._on_finished)
        self.finished.connect(self._disconnect_runner)
        self._update_buttons()
        self._load()

    def _disconnect_runner(self, _result: int = 0) -> None:
        try:
            self._privileged.snapshotsFinished.disconnect(self._on_finished)
        except (RuntimeError, TypeError):
            pass  # already gone

    # -- running the helper -------------------------------------------------- #

    def _load(self) -> None:
        self._run(["list"])

    def _run(self, args: list[str]) -> None:
        if self._busy:
            return
        self._pending_action = args[0]
        self._pending_number = args[1] if len(args) > 1 else ""
        self._hint.setText("Working…")
        self._set_controls_enabled(False)
        if not self._privileged.run_snapshots(args):
            # Another snapshot operation is still running (a leftover from a
            # previous dialog, say): stay usable instead of hanging on a
            # result that will never be ours.
            self._pending_action = None
            self._hint.setText("Another snapshot operation is still running.")
            self._set_controls_enabled(True)
            return
        self._busy = True

    def _set_controls_enabled(self, enabled: bool) -> None:
        self._btn_refresh.setEnabled(enabled)
        if enabled:
            self._update_buttons()
        else:
            for btn in (self._btn_status, self._btn_rollback, self._btn_delete):
                btn.setEnabled(False)

    def _on_finished(self, ok: bool, message: str, stdout: str) -> None:
        self._busy = False
        self._set_controls_enabled(True)
        action, self._pending_action = self._pending_action, None

        if action == "list":
            self._apply_list(ok, message, stdout)
        elif action == "status":
            self._show_status(ok, message, stdout)
        elif action in ("rollback", "delete"):
            self._after_mutation(action, ok, message)

    # -- list ------------------------------------------------------------ #

    def _could_not_list(self, message: str) -> None:
        # A plain reason (a cancelled password prompt) is said; snapper's or a
        # helper's own words go in the tooltip instead.
        if message and is_plain(message):
            self._hint.setText(f"Could not list snapshots. {message}")
            self._hint.setToolTip("")
        else:
            self._hint.setText("Could not list snapshots.")
            self._hint.setToolTip(
                f"Technical details:\n{message}" if message else ""
            )

    def _apply_list(self, ok: bool, message: str, stdout: str) -> None:
        if not ok:
            self._could_not_list(message)
            return
        try:
            data = json.loads(stdout) if stdout else {}
        except json.JSONDecodeError:
            data = {}
        error = data.get("error")
        if error:
            self._could_not_list(error)
            return
        self._hint.setToolTip("")

        self._snapshots = data.get("snapshots", [])
        self._tree.clear()
        for s in sorted(self._snapshots, key=lambda s: s["number"], reverse=True):
            item = QTreeWidgetItem(
                [
                    str(s["number"]),
                    _TYPE_LABELS.get(s["type"], s["type"]),
                    s["date"] or "",
                    s["description"] or "",
                ]
            )
            item.setData(0, Qt.UserRole, s)
            self._tree.addTopLevelItem(item)
        for i in range(4):
            self._tree.resizeColumnToContents(i)

        count = len(self._snapshots)
        self._hint.setText(
            f"{count} snapshot{'' if count == 1 else 's'}."
            if count
            else "No snapshots found."
        )

    def _selected(self) -> dict | None:
        items = self._tree.selectedItems()
        if not items:
            return None
        return items[0].data(0, Qt.UserRole)

    def _find_pre_post_partner(self, s: dict | None) -> tuple[int, int] | None:
        """Given a selected snapshot, return (pre, post) if it is one half of
        a pre/post pair - the only case "Show changes" makes sense for."""
        if s is None:
            return None
        if s["type"] == "post" and s.get("pre_number") is not None:
            return s["pre_number"], s["number"]
        if s["type"] == "pre":
            for other in self._snapshots:
                if other["type"] == "post" and other.get("pre_number") == s["number"]:
                    return s["number"], other["number"]
        return None

    def _update_buttons(self) -> None:
        s = self._selected()
        # Snapshot 0 is snapper's name for the running system, not a snapshot:
        # it cannot be rolled back to or deleted, and snapper refuses both.
        changeable = s is not None and s.get("number") != 0
        self._btn_rollback.setEnabled(changeable)
        self._btn_delete.setEnabled(changeable)
        self._btn_status.setEnabled(self._find_pre_post_partner(s) is not None)

    # -- show changes ------------------------------------------------------ #

    def _on_status(self) -> None:
        pair = self._find_pre_post_partner(self._selected())
        if pair is None:
            return
        self._status_pair = pair
        self._run(["status", str(pair[0]), str(pair[1])])

    def _show_status(self, ok: bool, message: str, stdout: str) -> None:
        if not ok:
            dialogs.show_failure(
                self,
                "Could not compare snapshots",
                "Could not compare the snapshots.",
                message,
            )
            return
        try:
            data = json.loads(stdout) if stdout else {}
        except json.JSONDecodeError:
            data = {}
        error = data.get("error")
        if error:
            dialogs.show_failure(
                self,
                "Could not compare snapshots",
                "Could not compare the snapshots.",
                error,
            )
            return

        changes = data.get("changes", [])
        text = (
            "\n".join(f"{_change_word(c['status'])}\t{c['path']}" for c in changes)
            or "No file changes."
        )
        pre, post = self._status_pair

        dlg = QDialog(self)
        dlg.setWindowTitle(f"Changes between snapshots {pre} and {post}")
        dlg.resize(560, 420)
        lay = QVBoxLayout(dlg)
        view = QPlainTextEdit(text)
        view.setReadOnly(True)
        view.setFont(self._tree.font())
        lay.addWidget(view)
        box = QDialogButtonBox(QDialogButtonBox.Close)
        box.rejected.connect(dlg.reject)
        box.accepted.connect(dlg.accept)
        lay.addWidget(box)
        dlg.exec()

    # -- rollback / delete -------------------------------------------------- #

    def _on_rollback(self) -> None:
        s = self._selected()
        if s is None:
            return
        # snapper rollback saves the running system as a snapshot of its own
        # before it switches, and the switch happens at the next boot.
        if not dialogs.ask(
            self,
            f"Roll back to snapshot {s['number']}?",
            f"After the next restart, the computer will start from a copy of "
            f"snapshot {s['number']}. The current system is saved as a snapshot "
            "first, so you can come back to it. Nothing changes until you "
            "restart.",
            "Roll back",
            "Cancel",
        ):
            return
        self._run(["rollback", str(s["number"])])

    def _on_delete(self) -> None:
        s = self._selected()
        if s is None:
            return
        if not dialogs.ask(
            self,
            "Delete snapshot?",
            f"Snapshot {s['number']} ({s['description'] or 'no description'}) "
            "will be permanently deleted.",
            "Delete",
            "Cancel",
        ):
            return
        self._run(["delete", str(s["number"])])

    def _after_mutation(self, action: str, ok: bool, message: str) -> None:
        if not ok:
            number = self._pending_number
            if action == "rollback":
                title, lead = "Could not roll back", f"Could not roll back to snapshot {number}."
            else:
                title, lead = "Could not delete", f"Could not delete snapshot {number}."
            dialogs.show_failure(self, title, lead, message)
        self._load()
