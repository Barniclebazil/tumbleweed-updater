"""Tray/window icons.

Each icon *style* is a single monochrome SVG that paints itself in
``currentColor`` - the stroke for the line-art styles, the fill for the two
openSUSE logos.
In the tray, the idle state takes the current palette's text colour so it
follows a light or dark Plasma theme, and "updates available" takes an orange
that stands out regardless of theme.

The window, task manager and task switcher show the same idle icon as the tray,
so the app looks the same wherever it appears. See window_icon(). The title
bar asks for it at 14px and gets the colour of a partly transparent pixel
wrong, which is what _CORRECT_UPTO is about.

The launcher entry is the exception: data/icons/tumbleweed-updater.svg carries
a literal colour, because the launcher is handed that file as it is and has no
runtime to tint it in.
"""

from __future__ import annotations

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QGuiApplication, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from .resources import style_icon_file
from .settings import DEFAULT_ICON_STYLE

# Every size the desktop is likely to ask for. The small end matters more
# than it looks: measured by dumping the pixels of a screenshot, the Breeze
# title bar draws the icon at **14**, and with no 14 in this list Qt handed it
# the 16 scaled down, which softened every drawing that has been tried here.
# The rest of the small sizes are for whatever asks in between, so that
# nothing is ever scaled up from a smaller rendering; 128 is on the end so
# that a size nobody anticipated is scaled *down* from a large one.
_SIZES = (12, 14, 16, 18, 20, 22, 24, 32, 48, 64, 128)

# Each size is drawn this many times too large and then scaled back down,
# rather than straight into the final pixmap, so that the SVG's sub-pixel
# detail is averaged evenly instead of being left to the rasteriser.
_SUPERSAMPLE = 4

# How many extra times the finished rendering is laid over itself, by size.
# The line art in data/icons/styles/ is about five units wide in a 128-unit
# box, which is well under a pixel at title-bar size, so antialiasing spreads
# it into a half-transparent grey and the mark reads as a smudge rather than
# as the shape the tray shows at its larger size. Each pass takes a pixel's
# alpha from a to 1-(1-a)^n, which fills a thin line in towards opaque without
# moving the geometry or changing the colour. Above 24 the strokes already
# cover whole pixels, and deepening there would only harden the edges.
_DEEPEN = ((20, 2), (24, 1))

# The title bar gets the colour of a partly transparent pixel wrong, and this
# is how far up the window icon's pixmaps are corrected for it. Measured on
# 28/11/2026 (KWin 6.8.3, Qt 6.12.0, Breeze) by giving test windows an icon
# whose alpha climbs from nothing to all across its width, in white, red,
# green and blue, and dumping the screenshot's pixels: a pixel of colour C at
# alpha a came back, channel by channel, as (C + background * (1 - a)) wrapped
# round past 255. Its colour reaches the title bar un-premultiplied and is
# then blended as if it were premultiplied, so white wraps round to near
# black, which is the dark smudge every earlier attempt at this icon ran into.
# Pixels at alpha 0 and 255 come through exactly. It is not in Qt's own
# painting (the same blend done in-process is right), the screenshot is not
# lying (a full-screen capture matches), and it is not the translucent title
# bar of this machine's colour scheme (Breeze Dark's opaque one does the
# same). It happens wherever the icon comes from, our pixmaps or a theme icon
# KWin loads by name, but only to alpha already in the pixmap: a pixmap
# KWin scales on the way in blends correctly.
# _premultiply_again() is the correction: the faulty step divides by alpha,
# so multiplying by it once more beforehand leaves exactly the right value,
# measured on the same ramps. Should KWin be fixed, an edge pixel shows
# a*a*C instead of a*C: a slightly finer line, never a black one. Above this
# size nothing is corrected, since the decoration asks for 14 and the task
# manager and switcher, which ask for more, were seen to draw correctly.
_CORRECT_UPTO = 24

# Breeze's orange, not openSUSE's - picked to stand out in a Plasma panel
# whatever the theme, which is the tray's whole job here.
_ATTENTION = "#f67400"
# Breeze's negative red, for the tray's badge when a check failed. Orange keeps
# meaning one thing, there are updates, so a failure needs a colour of its own.
# The failure is the only state with a badge: updates are the orange mark alone.
_FAILURE = "#da4453"
# The badge is this fraction of the icon's width across, and sits in the
# top-right corner. A third is the smallest that still reads as a dot at the
# panel's 22px, where the mark's own arrows have already merged into the line.
_BADGE_SHARE = 1 / 3
# The ring cut out of the mark around the badge, as a fraction of the icon's
# width, but never less than one whole pixel: a thinner gap fills in at 16px
# and the dot merges with the strokes it sits beside.
_BADGE_GAP_SHARE = 1 / 16
# openSUSE green, as used by openSUSE-distributor-logo.svg, the Welcome app and
# the YaST icons. Nothing here paints with it: data/icons/tumbleweed-updater.svg
# carries the value itself, since the launcher is handed that file as it is and
# there is no runtime to tint it in. Kept as the one place the number is
# written down and explained.
APP_COLOR = "#73ba25"


def _read(path: str | None) -> str | None:
    if not path:
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None


def _style_svg(style: str) -> str | None:
    return _read(style_icon_file(style)) or _read(style_icon_file(DEFAULT_ICON_STYLE))


def _passes(size: int) -> int:
    """How many extra passes a pixmap of *size* gets. See _DEEPEN."""
    for limit, passes in _DEEPEN:
        if size <= limit:
            return passes
    return 0


def _premultiply_again(image: QImage) -> QImage:
    """Multiply every pixel's colour by its alpha a second time.

    The premultiplied bytes are relabelled as straight colour and converted
    back, which is that multiplication done by Qt. See _CORRECT_UPTO for why
    the title bar needs it. Pixels at alpha 0 and 255 are unchanged.
    """
    image = image.convertToFormat(QImage.Format_ARGB32_Premultiplied)
    image.reinterpretAsFormat(QImage.Format_ARGB32)
    return image.convertToFormat(QImage.Format_ARGB32_Premultiplied)


def _add_badge(image: QImage, size: int, color: QColor) -> None:
    """Paint a filled dot in the top-right corner of *image*, in place.

    A slightly larger circle is cleared first, so a thin ring of the mark is
    cut away around the dot and the two stay apart at 16-22px. This runs after
    the mark has been supersampled and deepened, never inside the SVG: the
    deepening would otherwise fatten the dot and fill in the gap.
    """
    radius = size * _BADGE_SHARE / 2
    gap = max(1.0, size * _BADGE_GAP_SHARE)
    # Centred so the knocked-out ring just touches the corner of the icon.
    centre = QPointF(size - radius - gap, radius + gap)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setCompositionMode(QPainter.CompositionMode_Clear)
    painter.drawEllipse(centre, radius + gap, radius + gap)
    painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
    painter.setBrush(color)
    painter.drawEllipse(centre, radius, radius)
    painter.end()


def _one_size(
    renderer: QSvgRenderer,
    size: int,
    title_bar: bool = False,
    badge: QColor | None = None,
) -> QPixmap:
    """One pixmap: supersampled, scaled down, then deepened.

    *title_bar* corrects the colour of a small pixmap for the window icon, see
    _CORRECT_UPTO. *badge*, if given, is the colour of a dot added last. See
    _add_badge().
    """
    big = size * _SUPERSAMPLE
    image = QImage(big, big, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.Antialiasing)
    renderer.render(painter, QRectF(0, 0, big, big))
    painter.end()

    image = image.scaled(size, size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    passes = _passes(size)
    if passes:
        # A real copy, not a reference: Qt cannot use an image as the source
        # while painting on it.
        source = image.copy()
        painter = QPainter(image)
        for _ in range(passes):
            painter.drawImage(0, 0, source)
        painter.end()
    if badge is not None:
        _add_badge(image, size, badge)
    if title_bar and size <= _CORRECT_UPTO:
        image = _premultiply_again(image)
    return QPixmap.fromImage(image)


def _render(
    svg_text: str,
    color: QColor,
    title_bar: bool = False,
    badge: QColor | None = None,
) -> QIcon:
    """Rasterise *svg_text* at every size the desktop is likely to ask for.

    *color* substitutes the SVG's currentColor, which is how both the tray and
    the window icon follow the Plasma theme. *title_bar* is for the window
    icon, whose small sizes are corrected for the title bar (see
    _CORRECT_UPTO). *badge* adds a dot in that colour to every size, for the
    tray's failed check (see _add_badge).
    """
    data = QByteArray(svg_text.replace("currentColor", color.name()).encode("utf-8"))
    renderer = QSvgRenderer(data)
    icon = QIcon()
    for size in _SIZES:
        icon.addPixmap(
            _one_size(renderer, size, title_bar=title_bar, badge=badge)
        )
    return icon


def _fallback() -> QIcon:
    return QIcon.fromTheme("system-software-update")


def idle_icon(style: str, color: QColor) -> QIcon:
    svg = _style_svg(style)
    return _render(svg, color) if svg else _fallback()


def updates_icon(style: str) -> QIcon:
    """The tray's "updates waiting", and the window's mark beside the headline.

    Only the colour changes, with no dot: the user's choice. The dot was
    added so that the state differed from idle by shape too, for a
    colour-blind user or a monochrome panel theme; the tooltip and the menu's
    heading still say it in words.
    """
    svg = _style_svg(style)
    return _render(svg, QColor(_ATTENTION)) if svg else _fallback()


def error_icon(style: str, color: QColor) -> QIcon:
    """The tray's "the check failed": the idle mark plus a red dot.

    Red, never orange: orange means there are updates and nothing else.
    """
    svg = _style_svg(style)
    return _render(svg, color, badge=QColor(_FAILURE)) if svg else _fallback()


def window_icon(style: str = DEFAULT_ICON_STYLE) -> QIcon:
    """The title bar, the task manager and the task switcher.

    The chosen style in the palette's text colour, so it is dark on a light
    theme and white on a dark one. That only stays true if it is rebuilt when
    the colour scheme changes, which is App._refresh_app_icon()'s job - a
    palette read once at startup is not theme-following, it is just a colour.

    The drawing is the tray's, deepened the same way, with its small sizes
    corrected for the title bar (see _CORRECT_UPTO). These three places share
    a single QIcon, the one handed to setWindowIcon(), so they cannot differ
    from each other.
    """
    svg = _style_svg(style)
    if not svg:
        return _fallback()
    return _render(svg, text_color(), title_bar=True)


def text_color() -> QColor:
    return QGuiApplication.palette().windowText().color()
