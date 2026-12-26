"""A copy on disk of what the terminal showed during each update, and a list
of what each clean-up removed.

Qt-free. The terminal's own transcript is in memory: Clear log empties it, and
it is gone when the app quits or the computer restarts, which is when someone
wants to look back. Written as the output arrives, so a log also survives the
app stopping half way through.

zypper redraws a progress line by returning to its start (``\\r``) and writing
over it, thousands of times in one download. Only what such a line said last is
kept, and colours and cursor movements are dropped, so the file reads as text.

A clean-up has no terminal. All of them go in one file that is never cut short:
somebody may miss a package months later, and an entry is a few kilobytes.
"""

from __future__ import annotations

import os
import re
from datetime import datetime

from .progress import _ESCAPE

KEEP = 20  # logs; older ones are deleted when a new one starts
REMOVALS = "removed-packages.log"
_REMOVALS_HEADING = (
    "Packages removed with Clean up in Tumbleweed Updater, oldest first.\n"
    "If an entry does not end with a result, the app was closed before the "
    "removal had finished.\n"
)
_NAME = re.compile(r"^update-\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}\.log$")
_CONTROL = re.compile(rb"[\x00-\x08\x0b-\x1f\x7f]")
# An unfinished line longer than this is cut back to its latest redraw.
_PENDING_LIMIT = 65536


def log_dir() -> str:
    state = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(state, "tumbleweed-updater", "logs")


def _line_text(raw: bytes) -> str:
    """The last thing written on a line that may have been redrawn."""
    parts = [_CONTROL.sub(b"", _ESCAPE.sub(b"", p)) for p in raw.split(b"\r")]
    shown = [p for p in parts if p.strip()]
    return shown[-1].decode("utf-8", "replace").rstrip() if shown else ""


def _delete_old(directory: str, keep: int) -> None:
    # Only names this module writes, so nothing else in the folder is touched.
    names = sorted(n for n in os.listdir(directory) if _NAME.match(n))
    for name in names[: max(0, len(names) - keep)]:
        try:
            os.unlink(os.path.join(directory, name))
        except OSError:
            pass


def add_removal(text: str) -> bool:
    """Add *text* to the list of what clean-ups removed. False if it cannot be."""
    directory = log_dir()
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        fd = os.open(
            os.path.join(directory, REMOVALS),
            os.O_WRONLY | os.O_CREAT | os.O_APPEND,
            0o600,
        )
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            if os.fstat(fd).st_size == 0:
                fh.write(_REMOVALS_HEADING)
            fh.write(text)
    except OSError:
        return False
    return True


class RunLog:
    """One update's log file. Never raises: a full disk loses the log, not
    the update."""

    def __init__(self, path: str, fh) -> None:
        self.path = path
        self._fh = fh
        self._pending = b""

    @classmethod
    def start(cls, now: datetime | None = None, keep: int = KEEP) -> "RunLog | None":
        """Open a new log and delete the oldest ones. None if it cannot be."""
        now = now or datetime.now()
        directory = log_dir()
        path = os.path.join(directory, f"update-{now:%Y-%m-%d_%H-%M-%S}.log")
        try:
            os.makedirs(directory, mode=0o700, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            log = cls(path, os.fdopen(fd, "w", encoding="utf-8"))
            _delete_old(directory, keep)
        except OSError:
            return None
        return log

    def feed(self, data: bytes) -> None:
        *lines, self._pending = (self._pending + data).split(b"\n")
        if len(self._pending) > _PENDING_LIMIT:
            self._pending = self._pending[self._pending.rfind(b"\r") + 1 :][
                -_PENDING_LIMIT:
            ]
        self._write([_line_text(line) for line in lines])

    def _write(self, lines: list[str]) -> None:
        if not lines or self._fh is None:
            return
        try:
            self._fh.write("\n".join(lines) + "\n")
            self._fh.flush()
        except (OSError, ValueError):
            self._fh = None

    def close(self) -> None:
        if self._pending:
            last, self._pending = _line_text(self._pending), b""
            self._write([last])
        if self._fh is not None:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None
