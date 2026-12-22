"""The banner under the window's headline: a message and up to three buttons.

It draws a banner.Banner and reports which button was pressed. What to say is
decided in banner.py.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from .banner import Banner

# Two looks for the one banner, and the rule for choosing is whether something
# is wrong with this computer. Orange says so. Everything else - a statement of
# fact like "VLC is switched off", and a source that cannot be reached at the
# moment - is written in the window's own text, because an orange bar tells a
# user their machine is in trouble when it is not.
#
# The warning rules are scoped by object name because a plain "background: ..."
# on the banner cascades into the button inside it, which then loses every
# trace of being a button and reads as a line of text. The plain variant wants
# exactly that cascade to stay out of the way, so it sets nothing but the
# background and lets the button keep the theme's own look.
_STYLES = {
    # Dark text, not white: white on this orange measures 2.8:1, under the
    # 4.5:1 that normal-sized text needs to be read comfortably, and #232629
    # (Breeze's own dark grey) measures 5.4:1. The orange stays, because the
    # orange is what says something is wrong.
    "warning": """
        #banner { background: #f67400; color: #232629; border-radius: 4px; }
        #banner QLabel { color: #232629; }
        #banner QPushButton {
            background: rgba(255, 255, 255, 0.28);
            color: #232629;
            border: 1px solid rgba(35, 38, 41, 0.6);
            border-radius: 3px;
            padding: 4px 12px;
        }
        #banner QPushButton:hover { background: rgba(255, 255, 255, 0.45); }
        #banner QPushButton:disabled {
            color: rgba(35, 38, 41, 0.5);
            border-color: rgba(35, 38, 41, 0.3);
        }
    """,
    # No box, no colour, nothing overridden: the text sits in the window like
    # any other sentence and the button keeps the theme's own look. This is
    # what a software source being briefly unreachable gets. It is somebody
    # else's server having a bad day, the update has a way round it, and
    # dressing that up as an alert is what made a routine problem look like a
    # broken computer.
    "plain": """
        #banner { background: transparent; color: palette(text); }
    """,
}

# Room around the orange box; the plain text lines up with the headline above
# it instead.
_MARGINS = {"warning": (8, 6, 8, 6), "plain": (0, 2, 0, 2)}


class BannerBox(QWidget):
    pressed = Signal(object)  # the Banner on show, for its main button
    putOff = Signal(int, str)  # days, and the reason to store with them

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._shown: Banner | None = None
        self.setObjectName("banner")  # the style rules select on this
        self.setAttribute(Qt.WA_StyledBackground, True)
        # Stacked, not side by side: these messages are a few sentences long,
        # and a button at the end of a wrapped paragraph reads as part of the
        # sentence rather than as something to press.
        self._layout = QVBoxLayout(self)
        self._layout.setSpacing(6)
        self.label = QLabel()
        self.label.setWordWrap(True)
        # It can carry a source's name, which QLabel would otherwise sniff for
        # markup and render.
        self.label.setTextFormat(Qt.PlainText)
        self._layout.addWidget(self.label)
        # The two that put things off sit to the left of the main one, the way
        # a dialog puts its lesser choices there. They always appear and
        # disappear together.
        self.tomorrow = QPushButton("Remind me tomorrow")
        self.tomorrow.clicked.connect(lambda: self._on_put_off(1))
        self.week = QPushButton("Remind me in a week")
        self.week.clicked.connect(lambda: self._on_put_off(7))
        self.button = QPushButton()
        self.button.clicked.connect(self._on_pressed)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)
        for button in (self.tomorrow, self.week, self.button):
            button.hide()
            row.addWidget(button)
        self._layout.addLayout(row)
        self.hide()

    def show_banner(self, banner: Banner | None) -> None:
        """Show *banner*, or nothing at all for None."""
        self._shown = banner
        if banner is None:
            self.label.setToolTip("")
            self.hide()
            return
        self.label.setText(banner.text)
        self.label.setToolTip(
            f"Technical details:\n{banner.details}" if banner.details else ""
        )
        tone = "warning" if banner.problem else "plain"
        self.setStyleSheet(_STYLES[tone])
        self._layout.setContentsMargins(*_MARGINS[tone])
        self.button.setText(banner.button)
        self.button.setVisible(bool(banner.button))
        self.tomorrow.setVisible(banner.put_off is not None)
        self.week.setVisible(banner.put_off is not None)
        self.show()

    def _on_pressed(self) -> None:
        if self._shown is not None:
            self.pressed.emit(self._shown)

    def _on_put_off(self, days: int) -> None:
        if self._shown is not None and self._shown.put_off is not None:
            self.putOff.emit(days, self._shown.put_off)
