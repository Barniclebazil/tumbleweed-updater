"""Background workers for things that would otherwise block the UI thread.

The Flatpak and firmware queries and the wait for the package lock run here;
the latter polls the lock file for up to twenty seconds. The zypper dry-run
needs root and is done by the privileged ``check`` helper, which writes the
status file the GUI watches.
"""

from __future__ import annotations

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from .packagekit import wait_for_lock
from .paths import (
    HELPER_CHECK,
    HELPER_REMOVE_UNNEEDED,
    HELPER_RUN_UPDATE,
    resolve_helper,
)
from . import sources, unneeded
from .sources import FirmwareResult, FlatpakResult


class _Signals(QObject):
    done = Signal(object)  # FlatpakResult or FirmwareResult


class _CheckTask(QRunnable):
    def __init__(self, signals: _Signals, check, on_error) -> None:
        super().__init__()
        self._signals = signals
        self._check = check
        self._on_error = on_error

    def run(self) -> None:  # noqa: D401 - QRunnable entry point
        try:
            result = self._check()
        except Exception as exc:  # pragma: no cover - defensive
            result = self._on_error(str(exc))
        self._signals.done.emit(result)


class _BackgroundCheck(QObject):
    """One query run off the UI thread, at most one at a time."""

    finished = Signal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._signals = _Signals()
        self._signals.done.connect(self._on_done)
        self._busy = False

    @property
    def is_running(self) -> bool:
        return self._busy

    def _check(self):
        raise NotImplementedError

    def _error(self, message: str):
        raise NotImplementedError

    def start(self) -> None:
        if self._busy:
            return
        self._busy = True
        QThreadPool.globalInstance().start(
            _CheckTask(self._signals, self._check, self._error)
        )

    def _on_done(self, result) -> None:
        self._busy = False
        self.finished.emit(result)


class FlatpakChecker(_BackgroundCheck):
    def _check(self):
        return sources.check_flatpak()

    def _error(self, message: str):
        return FlatpakResult(error=message)


class FirmwareChecker(_BackgroundCheck):
    def _check(self):
        # Looked up on the module each time, so tests can stand in for it.
        return sources.check_firmware()

    def _error(self, message: str):
        return FirmwareResult(error=message)


class UnneededFinder(_BackgroundCheck):
    """The search behind the Clean up window: about two seconds."""

    def _check(self):
        return unneeded.find()

    def _error(self, message: str):
        return unneeded.Found(error=message)


def our_helpers() -> tuple[str, ...]:
    """Paths whose zypper is ours, for packagekit.holder_is_ours().

    Both spellings of each, the way the helpers list them: the GUI may run from
    a checkout while the helper that holds the lock is the installed copy, or
    the other way round. In practice the holder is the systemd timer's check,
    which the window cannot see starting.
    """
    return tuple(
        {
            resolve_helper(HELPER_CHECK),
            HELPER_CHECK,
            resolve_helper(HELPER_RUN_UPDATE),
            HELPER_RUN_UPDATE,
            resolve_helper(HELPER_REMOVE_UNNEEDED),
            HELPER_REMOVE_UNNEEDED,
        }
    )


class _LockWaitSignals(QObject):
    done = Signal(bool, str)


class _LockWaitTask(QRunnable):
    def __init__(self, signals: _LockWaitSignals) -> None:
        super().__init__()
        self._signals = signals

    def run(self) -> None:  # noqa: D401 - QRunnable entry point
        try:
            # Our own check counts as well as PackageKit. Without it, a lock
            # held by the timer's check came back at once as "held by zypper
            # (pid N)", naming a process that was ours.
            free, detail = wait_for_lock(ours=our_helpers())
        except Exception as exc:  # pragma: no cover - defensive
            free, detail = False, str(exc)
        self._signals.done.emit(free, detail)


class LockWaiter(QObject):
    """Waits for PackageKit, or our own check, to let go of the zypp lock, off
    the UI thread.

    Reading /run/zypp.pid and /proc needs no privileges, and nothing here
    changes any state - it only watches.
    """

    finished = Signal(bool, str)  # free, detail

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._signals = _LockWaitSignals()
        self._signals.done.connect(self._on_done)
        self._busy = False

    @property
    def is_running(self) -> bool:
        return self._busy

    def start(self) -> None:
        if self._busy:
            return
        self._busy = True
        QThreadPool.globalInstance().start(_LockWaitTask(self._signals))

    def _on_done(self, free: bool, detail: str) -> None:
        self._busy = False
        self.finished.emit(free, detail)
