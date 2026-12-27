"""The update screen: the steps on the left, and beside them what the current
one is about - the choice, a question, or the packages as they go in.

It draws what runscreen.py and choices.py say and reports what the user pressed.
Everything it paints itself uses the theme's own colours, so it follows a dark
or a light desktop and the user's accent colour.
"""

from __future__ import annotations

import itertools
import time
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .choices import SUGGESTED, Card, Choice, Option, Pick
from .follow import State
from .runscreen import STATE_WORDS, Group, Mark, Now, Row, Step

_MARK = 22  # pixels
_RAIL_WIDTH = 176
_MOST_WORDS_HEIGHT = 260
_COLUMN_GAP = 6  # between the columns of the list
_FRAME_MS = 60  # the spinning marks and the moving bar
_FRAMES_PER_TICK = 4  # how often the text and the list are looked at again

# --------------------------------------------------------------------------- #
# colours
# --------------------------------------------------------------------------- #


def _mix(a: QColor, b: QColor, share: float) -> QColor:
    """*share* of *a*, the rest *b*."""
    return QColor(
        *(round(x * share + y * (1 - share)) for x, y in zip(a.getRgb()[:3], b.getRgb()[:3]))
    )


@dataclass(frozen=True)
class _Colours:
    text: QColor
    quiet: QColor
    line: QColor
    window: QColor
    card: QColor
    accent: QColor
    done: QColor
    bad: QColor

    @classmethod
    def of(cls, palette: QPalette) -> "_Colours":
        window, text = palette.color(QPalette.Window), palette.color(QPalette.WindowText)
        dark = window.lightness() < 128
        return cls(
            text=text,
            quiet=palette.color(QPalette.PlaceholderText),
            line=_mix(text, window, 0.22),
            window=window,
            card=_mix(text, window, 0.05) if dark else palette.color(QPalette.Base),
            # The active window's accent, always. Breeze dims it in a window that is
            # in the background, where an update is usually watched, and a dimmed
            # orange or red reads as a step that failed.
            accent=palette.color(QPalette.Active, QPalette.Highlight),
            # openSUSE's green, darker on a light window so that it can be seen.
            done=QColor("#73ba25" if dark else "#4f8f12"),
            bad=QColor("#ed5565" if dark else "#c0392b"),
        )


def done_colour(palette: QPalette) -> QColor:
    """The green of what is finished, for the mark beside the headline."""
    return _Colours.of(palette).done


# --------------------------------------------------------------------------- #
# marks
# --------------------------------------------------------------------------- #


def _paint_mark(p: QPainter, box: QRectF, mark: Mark | State, c: _Colours, turn: float) -> None:
    """A circle that is empty, turning, asking, ticked or crossed out."""
    unit = box.width() / 18
    ring = box.adjusted(2 * unit, 2 * unit, -2 * unit, -2 * unit)

    def pen(colour: QColor, width: float) -> None:
        p.setPen(QPen(colour, width * unit, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))

    def line(*points: tuple[float, float]) -> None:
        p.drawPolyline([box.topLeft() + QPointF(x * unit, y * unit) for x, y in points])

    p.setBrush(Qt.NoBrush)
    if mark in (Mark.DONE, State.DONE):
        pen(c.done, 2.2)
        line((3.8, 9.4), (7.2, 12.8), (14.2, 5.4))
    elif mark is Mark.STOPPED:
        pen(c.bad, 2.2)
        line((4.5, 4.5), (13.5, 13.5))
        line((13.5, 4.5), (4.5, 13.5))
    elif mark is State.SKIPPED:
        pen(c.quiet, 2.2)
        line((4.5, 9), (13.5, 9))
    elif mark in (Mark.BUSY, State.BUSY):
        pen(c.line, 1.6)
        p.drawEllipse(ring)
        pen(c.accent, 2.2)
        p.drawArc(ring, round(-turn * 360 * 16), 115 * 16)
    elif mark is Mark.ASKING:
        pen(c.accent, 2.2)
        p.drawEllipse(ring)
        p.setPen(Qt.NoPen)
        p.setBrush(c.accent)
        p.drawEllipse(box.center(), 3 * unit, 3 * unit)
    else:
        pen(c.line, 1.6)
        p.drawEllipse(ring)
        if mark is State.DOWNLOADED:
            p.setPen(Qt.NoPen)
            p.setBrush(c.quiet)
            p.drawEllipse(box.center(), 3 * unit, 3 * unit)


def _turn() -> float:
    """How far round the turning marks are, the same for all of them."""
    return time.monotonic() / 1.1 % 1


class _StepRow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        grid = QGridLayout(self)
        grid.setContentsMargins(_MARK + 12, 1, 0, 0)
        grid.setVerticalSpacing(1)
        self.name, self.note = QLabel(), QLabel()
        for label in (self.name, self.note):
            label.setTextFormat(Qt.PlainText)
        small = self.note.font()
        small.setPointSizeF(small.pointSizeF() * 0.9)
        self.note.setFont(small)
        grid.addWidget(self.name, 0, 0)
        grid.addWidget(self.note, 1, 0)
        grid.setRowStretch(2, 1)
        self.setMinimumHeight(44)
        self.setMaximumHeight(62)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def show_step(self, step: Step) -> None:
        self.name.setText(step.name)
        metrics = self.note.fontMetrics()
        room = _RAIL_WIDTH - _MARK - 14
        self.note.setText(metrics.elidedText(step.note, Qt.ElideRight, room))
        self.note.setToolTip(step.note if metrics.horizontalAdvance(step.note) > room else "")
        current = step.mark in (Mark.BUSY, Mark.ASKING, Mark.STOPPED)
        font = self.name.font()
        font.setBold(current)
        self.name.setFont(font)
        waiting = step.mark is Mark.WAITING
        self.name.setForegroundRole(QPalette.PlaceholderText if waiting else QPalette.WindowText)
        self.note.setForegroundRole(QPalette.PlaceholderText)
        states = {
            Mark.DONE: "done",
            Mark.BUSY: "under way",
            Mark.ASKING: "waiting for you",
            Mark.STOPPED: "stopped",
        }
        self.setAccessibleName(f"{step.name}, {states.get(step.mark, 'still to come')}")


class Rail(QWidget):
    """The steps, joined by a line."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedWidth(_RAIL_WIDTH)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(6, 0, 0, 0)
        self._layout.setSpacing(0)
        self._rows: list[_StepRow] = []
        self.steps: list[Step] = []
        self._layout.addStretch(1)

    def show_steps(self, steps: list[Step]) -> None:
        if steps == self.steps:
            return
        self.steps = steps
        while len(self._rows) < len(steps):
            row = _StepRow()
            self._layout.insertWidget(len(self._rows), row, 100)
            self._rows.append(row)
        for i, row in enumerate(self._rows):
            row.setVisible(i < len(steps))
            if i < len(steps):
                row.show_step(steps[i])
        self.update()

    @property
    def turning(self) -> bool:
        return any(s.mark is Mark.BUSY for s in self.steps)

    def paintEvent(self, _event) -> None:  # noqa: N802 (Qt naming)
        c = _Colours.of(self.palette())
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        tops = [row.y() + 1 for row in self._rows[: len(self.steps)]]
        x = self._layout.contentsMargins().left()
        for i, step in enumerate(self.steps):
            box = QRectF(x, tops[i], _MARK, _MARK)
            _paint_mark(p, box, step.mark, c, _turn())
            if i + 1 < len(self.steps):
                colour = _mix(c.done, c.window, 0.7) if step.mark is Mark.DONE else c.line
                p.setPen(QPen(colour, 1))
                middle = x + _MARK / 2
                p.drawLine(QPointF(middle, tops[i] + _MARK + 3), QPointF(middle, tops[i + 1] - 3))


class SlimBar(QProgressBar):
    """A thin progress bar. A maximum of 0 gives a moving one, as in Qt."""

    def __init__(self) -> None:
        super().__init__()
        self.setTextVisible(False)
        self.setFixedHeight(8)

    def show_share(self, share: float | None) -> None:
        self.setRange(0, 0 if share is None else 1000)
        if share is not None:
            self.setValue(round(min(max(share, 0.0), 1.0) * 1000))

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = _Colours.of(self.palette())
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        whole = QRectF(self.rect())
        p.setBrush(c.line)
        p.drawRoundedRect(whole, 4, 4)
        if self.maximum():
            filled = whole.width() * self.value() / self.maximum()
            part = QRectF(0, 0, filled, whole.height())
        else:
            length = whole.width() * 0.22
            place = time.monotonic() / 1.7 % 1
            part = QRectF(place * (whole.width() + length) - length, 0, length, whole.height())
        p.setClipRect(whole)
        p.setBrush(c.accent)
        if part.width() > 0:
            p.drawRoundedRect(part, 4, 4)


# --------------------------------------------------------------------------- #
# the choice
# --------------------------------------------------------------------------- #


def _text_label(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.PlainText)
    return label


class _InfoButton(QToolButton):
    """The (i) on a card, and the cross that closes what it opens."""

    def __init__(self, cross: bool = False) -> None:
        super().__init__()
        self._cross = cross
        self.setAutoRaise(True)
        self.setFixedSize(26, 26)
        self.setCheckable(not cross)

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = _Colours.of(self.palette())
        lit = self.isChecked() or self.underMouse() or self.hasFocus()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(c.accent if lit else c.quiet, 1.6, Qt.SolidLine, Qt.RoundCap))
        if self._cross:
            p.drawLine(QPointF(8.5, 8.5), QPointF(17.5, 17.5))
            p.drawLine(QPointF(17.5, 8.5), QPointF(8.5, 17.5))
            return
        p.drawEllipse(QPointF(13, 13), 7.7, 7.7)
        p.drawLine(QPointF(13, 12.4), QPointF(13, 16.8))
        p.drawPoint(QPointF(13, 9.4))


class ChoiceCard(QFrame):
    chosen = Signal(object)  # Pick
    explain = Signal(bool)

    def __init__(self, option: Option) -> None:
        super().__init__()
        self.option = option
        grid = QGridLayout(self)
        grid.setContentsMargins(12, 9, 8, 11)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(3)
        self.radio = QRadioButton(option.title)
        font = self.radio.font()
        font.setBold(True)
        self.radio.setFont(font)
        # Each card has its own frame, so the two are kept apart by hand.
        self.radio.setAutoExclusive(False)
        self.radio.clicked.connect(lambda: self.chosen.emit(option.pick))
        self.radio.toggled.connect(self.update)
        grid.addWidget(self.radio, 0, 0, 1, 2)
        grid.setColumnStretch(1, 1)
        suggested = QLabel(SUGGESTED if option.suggested else "")
        suggested.setForegroundRole(QPalette.PlaceholderText)
        grid.addWidget(suggested, 0, 2)
        self.info = _InfoButton()
        self.info.setToolTip("What happens if you choose this")
        self.info.setAccessibleName(f"What happens: {option.title}")
        self.info.toggled.connect(self.explain)
        grid.addWidget(self.info, 0, 3)
        text = _text_label(option.text)
        style = self.style()
        indent = style.pixelMetric(style.PixelMetric.PM_ExclusiveIndicatorWidth)
        indent += style.pixelMetric(style.PixelMetric.PM_RadioButtonLabelSpacing)
        text.setContentsMargins(indent, 0, 12, 0)
        self.radio.setAccessibleDescription(option.text)
        grid.addWidget(text, 1, 0, 1, 4)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.radio.setFocus()
            self.chosen.emit(self.option.pick)

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = _Colours.of(self.palette())
        on = self.radio.isChecked()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(c.accent if on else c.line, 1))
        p.setBrush(_mix(c.accent, c.card, 0.15) if on else c.card)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)


class Explainer(QFrame):
    """What an (i) opens: a box over the list, which changes nothing."""

    closed = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(14, 8, 8, 12)
        self._layout.setSpacing(6)
        top = QHBoxLayout()
        self.title = QLabel()
        self.title.setTextFormat(Qt.PlainText)
        font = self.title.font()
        font.setBold(True)
        self.title.setFont(font)
        close = _InfoButton(cross=True)
        close.setAccessibleName("Close")
        close.clicked.connect(self.closed)
        top.addWidget(self.title, 1)
        top.addWidget(close)
        self._layout.addLayout(top)
        self._lines = QGridLayout()
        self._lines.setContentsMargins(0, 0, 6, 0)
        self._lines.setHorizontalSpacing(8)
        self._lines.setVerticalSpacing(6)
        self._lines.setColumnStretch(1, 1)
        self._layout.addLayout(self._lines)
        self.hide()

    def show_option(self, option: Option) -> None:
        self.title.setText(option.info_title)
        while self._lines.count():
            self._lines.takeAt(0).widget().deleteLater()
        for i, line in enumerate(option.info):
            dot = QLabel("•")
            dot.setForegroundRole(QPalette.PlaceholderText)
            text = _text_label(line)
            self._lines.addWidget(dot, i, 0, Qt.AlignTop)
            self._lines.addWidget(text, i, 1)
            # A layout takes no notice of a label that has yet to be shown, and
            # the height is worked out before the box is.
            text.show()
        self.setAccessibleName(option.info_title)
        self.setAccessibleDescription(" ".join(option.info))

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = _Colours.of(self.palette())
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(c.accent, 1))
        p.setBrush(_mix(c.text, c.window, 0.08) if c.window.lightness() < 128 else c.card)
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 6, 6)


class ChoicePane(QWidget):
    """Why there is a choice, and a card for each answer."""

    picked = Signal(object)  # Pick
    explain = Signal(object)  # the Option to explain, or None

    def __init__(self) -> None:
        super().__init__()
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(8)
        self._why = _text_label()
        self._why.setContentsMargins(0, 0, 0, 4)
        self._layout.addWidget(self._why)
        # Takes what the list would, before an answer is selected.
        self._layout.addStretch(1)
        self.choice: Choice | None = None
        self.pick: Pick | None = None
        self.cards: list[ChoiceCard] = []

    def show_choice(self, choice: Choice, pick: Pick | None) -> None:
        if choice != self.choice:
            # The box explains a card that is about to go, and only that card
            # could close it.
            self.stop_explaining()
            self.choice = choice
            self._why.setText("\n\n".join(filter(None, (choice.why, choice.advice))))
            for card in self.cards:
                card.hide()
                card.deleteLater()
            self.cards = [ChoiceCard(option) for option in choice.options]
            for card in self.cards:
                card.chosen.connect(self._choose)
                card.explain.connect(lambda on, c=card: self._explain(c, on))
                self._layout.insertWidget(self._layout.count() - 1, card)
        self._select(pick)

    def _select(self, pick: Pick | None) -> None:
        self.pick = pick
        for card in self.cards:
            card.radio.setChecked(card.option.pick is pick)

    def _choose(self, pick: Pick) -> None:
        self.stop_explaining()
        changed = pick is not self.pick
        self._select(pick)
        if changed:
            self.picked.emit(pick)

    def _explain(self, card: ChoiceCard, on: bool) -> None:
        if on:
            for other in self.cards:
                if other is not card:
                    other.info.setChecked(False)
            self.explain.emit(card.option)
        elif not any(c.info.isChecked() for c in self.cards):
            self.explain.emit(None)

    def stop_explaining(self) -> None:
        for card in self.cards:
            card.info.setChecked(False)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        # Up and down between the answers, as in any group of radio buttons.
        moves = {Qt.Key_Up: -1, Qt.Key_Down: 1}
        if event.key() in moves and self.cards:
            picks = [card.option.pick for card in self.cards]
            place = picks.index(self.pick) + moves[event.key()] if self.pick in picks else 0
            place = min(max(place, 0), len(picks) - 1)
            self.cards[place].radio.setFocus()
            self._choose(picks[place])
            return
        super().keyPressEvent(event)


# --------------------------------------------------------------------------- #
# a question, and an update that stopped
# --------------------------------------------------------------------------- #


class _Words(QPlainTextEdit):
    """What the program printed, as high as that is, up to a limit."""

    def __init__(self) -> None:
        super().__init__()
        self.setReadOnly(True)
        self.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.setAccessibleName("The program's own words")

    def fit(self) -> None:
        # A plain text document gives its height in lines, wrapped ones counted.
        lines = max(1, round(self.document().size().height()))
        around = 2 * (self.frameWidth() + round(self.document().documentMargin()))
        # Half a line more: with any less than it needs, it scrolls by a line.
        height = round((lines + 0.5) * self.fontMetrics().lineSpacing()) + around
        self.setFixedHeight(min(height, _MOST_WORDS_HEIGHT))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.fit()


class QuestionPane(QWidget):
    """A question of the running update: what it means, and its answers."""

    answered = Signal(object)  # choices.Answer

    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.title = _Title()
        self.text = _text_label()
        self.words = _Words()
        self._buttons = QHBoxLayout()
        self._buttons.setSpacing(8)
        for widget in (self.title, self.text, self.words):
            layout.addWidget(widget)
        layout.addLayout(self._buttons)
        layout.addStretch(1)
        self.buttons: list[QPushButton] = []

    def show_card(self, card: Card, words: str) -> None:
        self.title.setText(card.title)
        self.text.setText(card.text)
        self.words.setPlainText(words)
        self.words.setVisible(card.show_words and bool(words))
        self.words.fit()
        # The question is at the end, and what it is about just before that.
        bar = self.words.verticalScrollBar()
        QTimer.singleShot(0, self, lambda: bar.setValue(bar.maximum()))
        while self._buttons.count():
            item = self._buttons.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()
        self._buttons.addStretch(1)
        self.buttons = []
        # The suggested answer last and highlighted, where "Update now" is.
        for answer in sorted(card.answers, key=lambda a: a.suggested):
            button = QPushButton(answer.label)
            button.setAutoDefault(answer.suggested)
            button.setDefault(answer.suggested)
            button.clicked.connect(lambda _c=False, a=answer: self.answered.emit(a))
            self._buttons.addWidget(button)
            self.buttons.append(button)
            if answer.suggested:
                button.setFocus()


class _Title(QLabel):
    def __init__(self) -> None:
        super().__init__()
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(True)
        font = self.font()
        font.setPointSizeF(font.pointSizeF() * 1.15)
        font.setBold(True)
        self.setFont(font)


class StoppedPane(QFrame):
    inTerminal = Signal()

    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 11, 12, 11)
        layout.setSpacing(10)
        self.text = _text_label()
        self.button = QPushButton("Update in the terminal…")
        self.button.clicked.connect(self.inTerminal)
        layout.addWidget(self.text)
        layout.addWidget(self.button, 0, Qt.AlignLeft)

    def paintEvent(self, _event) -> None:  # noqa: N802
        c = _Colours.of(self.palette())
        p = QPainter(self)
        p.setPen(QPen(c.line, 1))
        p.setBrush(c.card)
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.fillRect(0, 0, 3, self.height(), c.bad)


# --------------------------------------------------------------------------- #
# the list
# --------------------------------------------------------------------------- #


def _names(groups: list[Group]) -> list[list[str]]:
    return [[row.name for row in group.rows] for group in groups]


class RunList(QTreeWidget):
    """The packages, which tick themselves off while the update runs.

    It never scrolls by itself. The packages come down in one order and go in in
    another, neither of them the list's, so following them made it jump from end
    to end (docs/design/window.md, section 3.4). NowPane names the current one.
    """

    def __init__(self) -> None:
        super().__init__()
        self.setColumnCount(3)
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setIndentation(0)
        self.setItemsExpandable(False)
        self.setSelectionMode(QAbstractItemView.NoSelection)
        self.setFocusPolicy(Qt.TabFocus)
        self.setUniformRowHeights(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        header = self.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        # Sized in _fit_columns(). To their contents, they would move sideways
        # each time a word in the last one changes.
        header.setSectionResizeMode(1, QHeaderView.Fixed)
        header.setSectionResizeMode(2, QHeaderView.Fixed)
        self.groups: list[Group] = []
        self._rows: list[tuple[Row, QTreeWidgetItem]] = []
        self._shown: list[tuple[State | None, str] | None] = []
        self._busy: list[QTreeWidgetItem] = []
        self._icons: dict[State, QIcon] = {}

    def show_groups(self, groups: list[Group], *, running: bool) -> None:
        """*running* keeps the marks and the words of the last column."""
        if groups != self.groups:
            # When an update ends, the headings change and the packages do not.
            same = _names(groups) == _names(self.groups)
            place = self.verticalScrollBar().value() if same else 0
            self.groups = groups
            self.clear()
            self._rows, self._busy = [], []
            height = self.fontMetrics().height() + 9
            for group in groups:
                top = QTreeWidgetItem([group.title])
                font = top.font(0)
                font.setBold(True)
                top.setFont(0, font)
                top.setSizeHint(0, QSize(0, height))
                self.addTopLevelItem(top)
                top.setFirstColumnSpanned(True)
                for row in group.rows:
                    item = QTreeWidgetItem([row.name, row.version, ""])
                    item.setToolTip(0, row.tooltip)
                    item.setTextAlignment(2, Qt.AlignRight | Qt.AlignVCenter)
                    top.addChild(item)
                    self._rows.append((row, item))
            self.expandAll()
            self._shown = [None] * len(self._rows)
            self._paint_groups()
            self._fit_columns()
            self.verticalScrollBar().setValue(place)
        if not running:
            # As before the update, whatever was shown of one since.
            self._shown = [None] * len(self._rows)
            self._busy = []
            blank = self._blank()
            for _row, item in self._rows:
                item.setText(2, "")
                item.setIcon(0, blank)
                for column in range(3):
                    item.setData(column, Qt.ForegroundRole, None)
                    item.setData(column, Qt.BackgroundRole, None)

    def show_states(self, state_of) -> None:
        """*state_of* gives each Row its (State, word)."""
        c = _Colours.of(self.palette())
        self._busy = []
        for i, (row, item) in enumerate(self._rows):
            state, word = state_of(row)
            if state is State.BUSY:
                self._busy.append(item)
            if (state, word) == self._shown[i]:
                continue
            self._shown[i] = state, word
            item.setText(2, word)
            item.setIcon(0, self._icon(state, c))
            waits = state in (State.WAITING, State.DOWNLOADED, None)
            quiet = c.quiet if waits else c.text
            back = _mix(c.accent, self.palette().color(QPalette.Base), 0.24)
            for column in range(3):
                item.setForeground(column, c.quiet if column else quiet)
                if state is State.BUSY:
                    item.setForeground(column, c.text)
                item.setData(column, Qt.BackgroundRole, back if state is State.BUSY else None)

    def spin(self) -> None:
        """Turn the mark of whatever is going in now."""
        for item in self._busy:
            item.setIcon(0, self._draw(State.BUSY, _Colours.of(self.palette())))

    def _fit_columns(self) -> None:
        """Room for the longest version, and for any word an update may bring."""
        metrics, style = self.fontMetrics(), self.style()
        around = 2 * (style.pixelMetric(style.PixelMetric.PM_FocusFrameHMargin, None, self) + 1)
        versions = [row.version for row, _item in self._rows]
        for column, texts in ((1, versions), (2, STATE_WORDS)):
            widest = max(map(metrics.horizontalAdvance, texts), default=0)
            self.setColumnWidth(column, widest + around + _COLUMN_GAP)

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() in (QEvent.FontChange, QEvent.StyleChange):
            self._fit_columns()
        if event.type() == QEvent.PaletteChange:
            self._icons.clear()
            self._shown = [None] * len(self._rows)
            self._paint_groups()

    def _paint_groups(self) -> None:
        window = self.palette().color(QPalette.Window)
        for i in range(self.topLevelItemCount()):
            for column in range(3):
                self.topLevelItem(i).setBackground(column, window)

    def _icon(self, state: State | None, c: _Colours) -> QIcon:
        if state is None:
            return self._blank()
        if state is State.BUSY:
            return self._draw(state, c)
        if state not in self._icons:
            self._icons[state] = self._draw(state, c)
        return self._icons[state]

    def _canvas(self) -> QPixmap:
        size, ratio = self.iconSize(), self.devicePixelRatioF()
        side = size.width() if size.isValid() else 16
        picture = QPixmap(round(side * ratio), round(side * ratio))
        picture.setDevicePixelRatio(ratio)
        picture.fill(Qt.transparent)
        return picture

    def _blank(self) -> QIcon:
        return QIcon(self._canvas())

    def _draw(self, state: State, c: _Colours) -> QIcon:
        picture = self._canvas()
        p = QPainter(picture)
        p.setRenderHint(QPainter.Antialiasing)
        side = picture.width() / picture.devicePixelRatio()
        _paint_mark(p, QRectF(0, 0, side, side), state, c, _turn())
        p.end()
        return QIcon(picture)


# --------------------------------------------------------------------------- #
# the screen
# --------------------------------------------------------------------------- #


class NowPane(QWidget):
    def __init__(self) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 2)
        layout.setSpacing(8)
        self.title = _Title()
        self.bar = SlimBar()
        self.left, self.right = _text_label(), QLabel()
        self.right.setForegroundRole(QPalette.PlaceholderText)
        self._across = QHBoxLayout()
        self._across.addWidget(self.left, 1)
        self._across.addWidget(self.right)
        layout.addWidget(self.title)
        layout.addWidget(self.bar)
        layout.addLayout(self._across)

    def show_now(self, now: Now) -> None:
        self.title.setText(now.title)
        self.bar.show_share(now.share)
        self.right.setText(now.right)
        left = now.left
        if now.right:
            # Package after package goes by here. A long name on a second line
            # would push the list down and let it up again.
            room = self.width() - self.right.sizeHint().width() - self._across.spacing()
            left = self.left.fontMetrics().elidedText(left, Qt.ElideRight, room)
        self.left.setText(left)


class RunView(QWidget):
    """The whole screen. The window calls one of the show methods whenever
    something may have changed; what has not is left alone."""

    picked = Signal(object)  # Pick
    answered = Signal(object)  # choices.Answer
    updateInTerminal = Signal()
    # A few times a second while something turns, to call show_* again.
    tick = Signal()

    def __init__(self) -> None:
        super().__init__()
        across = QHBoxLayout(self)
        across.setContentsMargins(0, 6, 0, 0)
        across.setSpacing(16)
        self.rail = Rail()
        across.addWidget(self.rail)
        self.pane = QWidget()
        down = QVBoxLayout(self.pane)
        down.setContentsMargins(0, 0, 0, 0)
        down.setSpacing(10)
        across.addWidget(self.pane, 1)

        self.choice = ChoicePane()
        self.choice.picked.connect(self.picked)
        self.choice.explain.connect(self._explain)
        self.question = QuestionPane()
        self.question.answered.connect(self.answered)
        self.now = NowPane()
        self.stopped = StoppedPane()
        self.stopped.inTerminal.connect(self.updateInTerminal)
        self.note = _text_label()
        self.list = RunList()
        self._tops = (self.choice, self.question, self.now, self.stopped, self.note)
        self._top: QWidget | None = None
        for widget in self._tops:
            down.addWidget(widget)
            widget.hide()
        down.addWidget(self.list, 1)
        down.setStretchFactor(self.question, 1)

        self.explainer = Explainer(self.pane)
        self.explainer.closed.connect(self.choice.stop_explaining)

        self._frames = QTimer(self)
        self._frames.setInterval(_FRAME_MS)
        self._frames.timeout.connect(self._frame)
        self._frame_no = 0

    # -- what the window calls ------------------------------------------------ #

    def show_choice(
        self,
        choice: Choice,
        pick: Pick | None,
        steps: list[Step],
        groups: list[Group] | None,
    ) -> None:
        if choice != self.choice.choice:
            self.choice.show_choice(choice, pick)
            # The cards are newer than the list, which would come before them.
            chain = [self.choice]
            for card in self.choice.cards:
                chain += [card.radio, card.info]
            for before, after in itertools.pairwise([*chain, self.list]):
                self.setTabOrder(before, after)
        self.choice.show_choice(choice, pick)
        first = self._top is not self.choice
        self._show(self.choice, steps, groups, running=False)
        if first:
            self.list.scrollToTop()

    def show_running(self, steps: list[Step], now: Now, groups: list[Group], state_of) -> None:
        self.now.show_now(now)
        self._show(self.now, steps, groups, running=True)
        self.list.show_states(state_of)

    def show_confirm(self, steps: list[Step], text: str, groups: list[Group]) -> None:
        self.note.setText(text)
        self._show(self.note, steps, groups, running=False)

    def show_question(self, steps: list[Step], card: Card, words: str) -> None:
        self.question.show_card(card, words)
        self._show(self.question, steps, None, running=True)

    def show_finished(self, steps: list[Step], notes: str, groups: list[Group], state_of) -> None:
        self.note.setText(notes)
        self._show(self.note if notes else None, steps, groups, running=True)
        self.list.show_states(state_of)

    def show_stopped(
        self, steps: list[Step], text: str, offer: bool, groups: list[Group], state_of
    ) -> None:
        """*offer* the terminal as another way to update."""
        self.stopped.text.setText(text)
        self.stopped.button.setVisible(offer)
        self._show(self.stopped, steps, groups, running=True)
        self.list.show_states(state_of)

    # -- inside --------------------------------------------------------------- #

    def _show(self, top: QWidget | None, steps, groups, *, running: bool) -> None:
        self.rail.show_steps(steps)
        self._top = top
        for widget in self._tops:
            widget.setVisible(widget is top)
        if top is not self.choice:
            self.choice.stop_explaining()
        self.list.setVisible(groups is not None)
        if groups is not None:
            # Not before an update starts. From then on the column stays, so that
            # the versions beside it do too.
            self.list.setColumnHidden(2, top is self.choice)
            self.list.show_groups(groups, running=running)
        self._run_frames()

    def _run_frames(self) -> None:
        if self.isVisible() and self.rail.turning:
            if not self._frames.isActive():
                self._frames.start()
        else:
            self._frames.stop()

    def _frame(self) -> None:
        self.rail.update()
        self.now.bar.update()
        self.list.spin()
        self._frame_no += 1
        if self._frame_no % _FRAMES_PER_TICK == 0:
            self.tick.emit()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._run_frames()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._frames.stop()

    # -- the explainer -------------------------------------------------------- #

    def _explain(self, option: Option | None) -> None:
        app = QApplication.instance()
        if option is None:
            self.explainer.hide()
            app.removeEventFilter(self)
            return
        self.explainer.show_option(option)
        self._place_explainer()
        self.explainer.show()
        self.explainer.raise_()
        app.installEventFilter(self)

    def _place_explainer(self) -> None:
        width = self.pane.width()
        height = self.explainer.layout().totalHeightForWidth(width)
        if height < 0:
            height = self.explainer.sizeHint().height()
        # Over the list. In a window too low for it, over the cards as well,
        # so that all of it can be read.
        below = self.choice.y() + self.choice.height() + 10
        top = max(0, min(below, self.pane.height() - height))
        self.explainer.setGeometry(0, top, width, height)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self.explainer.isVisible():
            self._place_explainer()

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        """While something is explained, Escape or a click elsewhere closes it."""
        kind = event.type()
        if kind == QEvent.KeyPress and event.key() == Qt.Key_Escape:
            self.choice.stop_explaining()
            return True
        if kind == QEvent.MouseButtonPress and isinstance(watched, QWidget):
            inside = watched is self.explainer or self.explainer.isAncestorOf(watched)
            if not inside and not isinstance(watched, _InfoButton):
                self.choice.stop_explaining()
        return False
