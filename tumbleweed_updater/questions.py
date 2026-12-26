"""Recognises what zypper, Flatpak and fwupdmgr ask while an update runs.

Qt-free. The words of a question are translated, so they are never read. Two
things are the same in every language, and together they say which question it
is (docs/design/choices.md, section 3.1):

1. its shape. zypper ends every question with "[options] (default): ", Flatpak
   with "[Y/n]: " and fwupdmgr with "[Y|n]: ", and none of them ends the line;
2. how far the update has got, from the helper's own English headings and
   zypper's package counters.

Whatever is not recognised is Kind.OTHER, which the window sends to the terminal.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum, auto

from .progress import _ESCAPE, Phase, ZypperProgress


class Kind(Enum):
    CONTINUE = auto()  # zypper's summary: go ahead?
    CLASH = auto()  # numbered solutions
    KEY = auto()  # trust the key a source is signed with?
    UNVERIFIED = auto()  # use something with no valid signature?
    LICENCE = auto()
    DOWNLOAD = auto()  # failed: abort, retry, ignore?
    DAMAGED = auto()  # a download that does not match: unblock or discard?
    SAME_FILE = auto()  # two packages with one file: continue?
    INSTALL = auto()  # failed: abort, retry, ignore?
    NOTES = auto()  # read what packages have to say?
    FLATPAK = auto()
    FIRMWARE = auto()
    OTHER = auto()


@dataclass(frozen=True)
class Question:
    kind: Kind
    # What the program printed before it stopped to ask, question included.
    words: str = ""
    # How many answers it shows, which is where "trust always" sits: last.
    answers: int = 0


# zypper takes "#1" for its first answer, "#2" for its second, whatever the
# letters are in the user's language. Measured in English, German and French.
def by_number(n: int) -> str:
    return f"#{n}"


_ZYPPER = re.compile(r"\[([^\[\]]+)\] \(([^()]+)\): ?$")
# The same with the answer after it, once Enter has been pressed.
_ANSWERED = re.compile(r"\[([^\[\]]+)\] \(([^()]+)\): ?(\S*)$")
_YES_NO = {
    "flatpak": (Kind.FLATPAK, re.compile(r"\[Y/n\]: ?$")),
    "firmware": (Kind.FIRMWARE, re.compile(r"\[(Y\|n|y\|N)\]: ?$")),
}
_YES_NO_ANSWERED = re.compile(r"\[[Yy][/|][Nn]\]: ?\S*$")
# A line that waits for text, such as "User Name: ".
_TEXT = re.compile(r"[\w\])] ?: ?$")
_CHECKSUM = re.compile(r"[0-9a-f]{4}")
# In the list of clashing files, which is in English everywhere (measured).
_FILE = re.compile(r"^File /", re.MULTILINE)

# The headings helper/run-update prints. The second comes before the upgrade.
_HEADING = "==> "
_UPGRADE_HEADING = "==> zypper "
_CONTROL = re.compile(rb"[\x00-\x08\x0b-\x1f\x7f]")
_MOST_WORDS = 400  # lines
_PENDING_LIMIT = 65536


def _rubbed_out(part: bytes) -> bytes:
    """*part* once its backspaces, which typing in the terminal gives, are done."""
    if b"\b" not in part:
        return part
    shown: list[int] = []
    for byte in part:
        if byte != 8:
            shown.append(byte)
        elif shown:
            shown.pop()
    return bytes(shown)


def _text(raw: bytes) -> str:
    """What a line that may have been redrawn says now."""
    parts = [
        _CONTROL.sub(b"", _rubbed_out(_ESCAPE.sub(b"", p))) for p in raw.split(b"\r")
    ]
    shown = [p for p in parts if p.strip()]
    return shown[-1].decode("utf-8", "replace") if shown else ""


class Listener:
    """Follows one step's output and says what it is asking, if anything.

    Fed before *progress*, which has to be as it was when a question that has
    just been answered came up."""

    def __init__(self, step_kind: str, progress: ZypperProgress | None) -> None:
        self._step = step_kind.partition("-")[0]  # "flatpak-user" is "flatpak"
        self._progress = progress
        self._pending = b""
        self._lines: list[str] = []
        self._upgrading = False
        self._agreed = False  # to zypper's summary
        # Counts finished lines. One more than when a question came up means it
        # has been answered, by the window or in the terminal.
        self.lines_read = 0
        # The helper's heading for what it is doing now.
        self.heading = ""

    @property
    def agreed(self) -> bool:
        """Whether zypper has been told to go ahead."""
        return self._agreed

    def feed(self, data: bytes) -> None:
        *lines, self._pending = (self._pending + data).split(b"\n")
        for raw in lines:
            self.lines_read += 1
            line = _text(raw)
            if line.startswith(_HEADING):
                self.heading = line.removeprefix(_HEADING)
                self._upgrading = line.startswith(_UPGRADE_HEADING)
                self._lines.clear()
            elif self._answers(line):
                self._lines.clear()
            elif line.strip():
                self._lines.append(line)
        del self._lines[:-_MOST_WORDS]
        self._pending = self._pending[-_PENDING_LIMIT:]

    def _answers(self, line: str) -> bool:
        if self._step in _YES_NO:
            return bool(_YES_NO_ANSWERED.search(line))
        match = _ANSWERED.search(line)
        if match and self._zypper(match) is Kind.CONTINUE:
            # "v" and the like show more, and then zypper asks again.
            yes, given = _answers(match)[0], match[3]
            self._agreed = given in ("", by_number(1)) or given.lower().startswith(yes)
        return bool(match)

    def question(self) -> Question | None:
        """What is being asked, going by the unfinished line. None if nothing."""
        tail = _text(self._pending)
        words = "\n".join([*self._lines, tail]).strip("\n")
        if self._step in _YES_NO:
            kind, shape = _YES_NO[self._step]
            if shape.search(tail):
                return Question(kind, words, 2)
        elif match := _ZYPPER.search(tail):
            return Question(self._zypper(match), words, len(_answers(match)))
        # Not once packages go in: a set-up script may print half a line and
        # then work for a while.
        if _TEXT.search(tail) and not (self._progress and self._progress.installed_any):
            return Question(Kind.OTHER, words)
        return None

    def _zypper(self, match: re.Match) -> Kind:
        answers, default = _answers(match), match[2]
        more = "/" + match[1] != "".join("/" + a for a in answers)
        first = bool(answers) and default == answers[0]
        last = bool(answers) and default == answers[-1]
        if any(a.isdigit() for a in answers) and not first:
            return Kind.CLASH
        # Only the question about a key has a bare "?" among its answers. The
        # others with more to them say so in words, "...? shows all options".
        if "?" in match[1].split("/"):
            return Kind.KEY if first and len(answers) in (2, 3) else Kind.OTHER
        if not self._upgrading:
            if not more and last and len(answers) == 2:
                return Kind.UNVERIFIED
            return Kind.OTHER
        phase = self._progress.snapshot.phase if self._progress else Phase.WAITING
        installing = bool(self._progress and self._progress.installed_any)
        if len(answers) == 1 and _CHECKSUM.fullmatch(answers[0]) and not first:
            return Kind.DAMAGED
        if len(answers) == 3 and first:
            if installing:
                return Kind.INSTALL
            # A failed download has the same shape. It comes after a counter,
            # and in any case after the summary has been agreed to.
            if phase is Phase.WAITING and not self._agreed:
                return Kind.CONTINUE
            return Kind.DOWNLOAD
        if len(answers) == 2 and last and not more:
            if phase is Phase.FINISHING:
                return Kind.NOTES
            if installing or not self._agreed:
                return Kind.OTHER
            if _FILE.search("\n".join(self._lines)):
                return Kind.SAME_FILE
            return Kind.LICENCE if phase is Phase.WAITING else Kind.OTHER
        return Kind.OTHER


def _answers(match: re.Match) -> list[str]:
    """The answers a question shows, without its help ("?") and "more" signs."""
    return [a for a in match[1].split("/") if "?" not in a]
