"""Which packages of an update are done, read from zypper's own output.

Qt-free. progress.py has the counters; this has the names behind them, for the
list that ticks itself off while an update runs, and the bytes of the download.
runner.py feeds it the same output.

A line is recognised by the package named in it, "NAME-VERSION-RELEASE.ARCH",
because the words around it are translated and their order changes: a removal
reads "( 3/41) Removing: left-1-1.noarch" in English and "( 3/41)
left-1-1.noarch wird entfernt" in German (measured on zypper 1.14.101). zypper
shortens a name that does not fit the line, so the beginning of one will do.
"""

from __future__ import annotations

import re
from enum import Enum

from .progress import _ESCAPE, _INSTALL, _LINE_BREAK, _PRELOAD, _TAIL_LIMIT, _UNITS, _SIZE
from .sources import Action, Package


class Stage(Enum):
    """Where an update has got to, as the window's list of steps names it."""

    READY = "ready"  # speed test, refresh, working out
    CONFIRM = "confirm"  # waiting at zypper's "Continue?"
    DOWNLOAD = "download"
    INSTALL = "install"
    FINISH = "finish"  # scripts, the closing snapshot, clean-up
    FLATPAK = "flatpak"
    FIRMWARE = "firmware"


class State(Enum):
    WAITING = "waiting"
    DOWNLOADED = "downloaded"
    BUSY = "busy"  # going in or out now
    DONE = "done"
    SKIPPED = "skipped"  # could not be installed, and left out


_SPEED = re.compile(rb"\(\s*" + _SIZE + rb"/s\s*\)")
# What a line ends with. One character is the turning wheel of something under
# way; words are its result, "[done]" or an error in quotation marks.
_RESULT = re.compile(rb"\[([^\[\]]{2,})\]\s*$")
# The end of the line, which follows a shortened name without a space.
_END = re.compile(rb"\[[^\[\]]*\]\s*$")
_WORD = re.compile(rb"\S+")
# Shorter beginnings of a name would fit too many packages.
_SHORTEST = 6


def _number(value: bytes, unit: bytes) -> int:
    if unit not in _UNITS:
        return 0
    return int(float(value.replace(b",", b".")) * 1024 ** _UNITS[unit])


def _full_name(p: Package) -> str:
    version = p.old_version if p.action is Action.REMOVE else p.new_version
    # An epoch ("1:2.3-1") is not in the name of the file.
    return f"{p.name}-{version.rpartition(':')[2]}.{p.arch}"


class PackageFollower:
    """Follows one zypper update through a known list of packages."""

    def __init__(self, packages: list[Package]) -> None:
        self.states = [State.WAITING] * len(packages)
        # The package going in or out now, or the last one that did.
        self.current: int | None = None
        # Bytes, as the download counts them. 0 while that is not known.
        self.got = self.need = self.speed = 0
        self._names = [_full_name(p) for p in packages]
        self._places = {name.encode(): i for i, name in enumerate(self._names)}
        self._tail = b""

    def feed(self, data: bytes) -> None:
        pieces = _LINE_BREAK.split(self._tail + data)
        self._tail = pieces[-1][-_TAIL_LIMIT:]
        # The last piece is read again with what follows it, which is safe: a
        # package's state only ever moves on.
        for piece in pieces:
            self._read_line(_ESCAPE.sub(b"", piece))

    def failed(self, words: str) -> bool:
        """Whether *words*, up to a question, say that the current package could
        not go in or out: they name it after its own line. A download that fails
        between two packages names another."""
        if self.current is None:
            return False
        after = []
        for line in words.splitlines():
            after = [] if _INSTALL.match(line.encode()) else [*after, line]
        return self._names[self.current] in "\n".join(after)

    def skip_current(self) -> None:
        """The package that failed is being left out, as the user chose."""
        if self.current is not None:
            self.states[self.current] = State.SKIPPED

    @property
    def busy(self) -> bool:
        return self.current is not None and self.states[self.current] is State.BUSY

    def _read_line(self, line: bytes) -> None:
        found = _PRELOAD.findall(line)
        if found:
            got, got_unit, need, need_unit = found[-1]
            self.need = _number(need, need_unit)
            self.got = min(max(self.got, _number(got, got_unit)), self.need)
            speed = _SPEED.search(line)
            self.speed = _number(speed[1], speed[2]) if speed else 0
            return
        result = _RESULT.search(line)
        if _INSTALL.match(line):
            place = self._find(line, shortened=True)
            if place is None:
                return
            if self.current != place:
                self._finish_current()
                self.current = place
                if self.states[place] is not State.SKIPPED:
                    self.states[place] = State.BUSY
            if result:
                self._finish_current()
            return
        place = self._find(line, shortened=False)
        if place is None or self.states[place] is not State.WAITING:
            return
        # An error says so in quotation marks and is tried again elsewhere.
        if not (result and b'"' in result[1]):
            self.states[place] = State.DOWNLOADED

    def _finish_current(self) -> None:
        if self.busy:
            self.states[self.current] = State.DONE

    def _find(self, line: bytes, *, shortened: bool) -> int | None:
        words = [w.removesuffix(b".rpm") for w in _WORD.findall(_END.sub(b" ", line))]
        for word in words:
            if word in self._places:
                return self._places[word]
        if not shortened:
            return None
        for word in sorted(words, key=len, reverse=True):
            word = word.rstrip(b".")
            if len(word) < _SHORTEST:
                return None
            fits = [i for full, i in self._places.items() if full.startswith(word)]
            if len(fits) == 1:
                return fits[0]
        return None


# Flatpak 1.18: "ESC ]9;4;1;45 ESC \" is the percentage of the app it is on
# (flatpak_pty_set_progress), and "Updating 2/3…" says which one that is. The
# "2/3" is the same in every language; with one app it is left out.
_FLATPAK = re.compile(
    rb"\x1b\]9;4;1;(?P<percent>\d{1,3})(?:\x1b\\|\x07)"
    + r"|(?<![\d/.])(?P<n>\d+)/(?P<of>\d+)…".encode()
)


class FlatpakFollower:
    """The share of a Flatpak update that is done, or None before it is known."""

    def __init__(self) -> None:
        self.share: float | None = None
        self._tail = b""
        self._n, self._of = 1, 1

    def feed(self, data: bytes) -> None:
        text, read_to = self._tail + data, 0
        for found in _FLATPAK.finditer(text):
            read_to = found.end()
            if found["percent"] is None:
                n, of = int(found["n"]), int(found["of"])
                if 0 < n <= of:
                    self._n, self._of = n, of
                continue
            share = (self._n - 1 + min(int(found["percent"]), 100) / 100) / self._of
            self.share = max(self.share or 0.0, share)
        self._tail = text[read_to:][-64:]
