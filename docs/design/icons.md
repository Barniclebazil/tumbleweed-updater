# Icons

Read this before changing `icons.py`, `tray.py`'s icon handling or any SVG under
`data/icons/`.

## 1 Tray icon

`icons.py` renders each tray/window icon from one monochrome SVG in
`data/icons/styles/<name>.svg` (`currentColor` stroke). Tray: idle → palette
text colour so it follows the theme, `UPDATES` and `INSTALLING` → `#f67400`,
which is Breeze's orange and not openSUSE's, chosen to stand out in a panel
(`updates_icon()`, the same mark the window shows beside its headline). Only the
colour changes, with no dot: the user's decision on 03/12/2026. An orange dot in
the corner had been added so the state differed from idle by shape too, for
colour-blind users and monochrome panels; the tooltip and the menu's heading
still say it in words. Do not put it back without asking. `ERROR` is the idle
mark with a red `#da4453` dot (`error_icon()`): red, never orange, since a
failed check must not look like "all is well" nor like "there are updates". The
dot is cut out of the mark after supersampling (`_add_badge()`), never drawn in
the SVG, where the deepening would fatten it. Orange means one thing, there are
updates, so `TrayState.CHECKING` has no icon of its own: `TrayIcon.set_state()`
takes the tooltip and the state of the menu's "Update now…" from it and then
returns, leaving the mark saying whatever it knew a moment ago. A check turning
the panel orange every few hours was attention asked for with nothing to say.
The menu item is still greyed for `CHECKING`, since that is what stops the tray
starting an update while a check holds zypper's lock. The menu opens with a
disabled heading (`act_state`) carrying the first line of the tooltip, so the
state is readable without hovering.

## 2 Window, task manager and task switcher icon

`window_icon(style)` draws the same thing the tray shows when idle, so it is
white on a dark theme and dark on a light one. That is only true because
`Application._refresh_app_icon()` rebuilds it on
`styleHints().colorSchemeChanged`, as `tray.py` does for itself. A palette read
once at startup is a colour, not a theme. Verified on this machine that the
title bar follows it: the session is Wayland, KWin advertises
`xdg_toplevel_icon_manager_v1` and Qt 6.11 implements it, so `setWindowIcon()`
is what the decoration draws rather than the desktop file.

## 3 Title-bar transparency fault in KWin

The title bar gets a partly transparent pixel's colour wrong. Measured on
28/11/2026 (KWin 6.8.3, Qt 6.12.0, Breeze) with test windows whose icon is an
alpha ramp in four colours, pixels dumped from the screenshot: a pixel of colour
C at alpha a comes back, per channel, as `(C + background × (1 − a))` wrapped
past 255. Its colour arrives un-premultiplied and is then blended as
premultiplied, so white wraps to near black: the "dark smudge" behind every
earlier attempt at this icon. Ruled out: Qt's own painting (the same blend
in-process is right), the screenshot (a full-screen capture matches), and this
machine's translucent title bar (Breeze Dark's opaque one, set on the test
window alone through `KDE_COLOR_SCHEME_PATH`, does the same). It happens to
alpha already in the pixmap, whether the pixmaps are ours or a theme icon KWin
loads by name (KWin prefers the name, `set_name`, over the buffers when it can
resolve it); a pixmap KWin scales on the way in blends correctly. The probe also
established the size: the decoration asks for 14px, so `_SIZES` starts at 12,
and without a 14 in it Qt handed over the 16 scaled down.

The fix is `_premultiply_again()`: every window-icon pixmap up to
`_CORRECT_UPTO` (24) has its colour multiplied by its alpha once more, which the
faulty step divides back out; verified on the same ramps. If KWin is ever fixed,
an edge pixel shows a²·C instead of a·C, a slightly finer line rather than a
black one. Above 24 nothing is corrected, for the task manager and switcher.
This replaced a 1-bit "hardened" rendering and a separate two-ring
`tumbleweed-window.svg`, which were the workaround before the cause was known
and looked pixelated. The window icon is now the tray's own drawing in every
style (`_render(..., title_bar=True)`), deepened by `_DEEPEN` (supersample, then
lay the result over itself once or twice at 24px and below), which keeps line
art from going grey at small sizes. With the colour right, the full Tumbleweed
mark reads cleanly at 14px. The title bar, the task manager and the task
switcher share the one QIcon from `setWindowIcon()`, so they cannot differ.

## 4 Launcher entry and icon styles

The launcher entry is the exception, `data/icons/tumbleweed-updater.svg`, which
carries a literal `#73ba25` rather than `currentColor`: the launcher is handed
that file as it is, there is no runtime to tint it in, and `currentColor` with
nothing to inherit from resolves to black, which is what once put a black mark
in Kickoff. Style list is `settings.ICON_STYLES`. Changing it in the dialog →
`MainWindow.settingsApplied` → `app` → `tray.reload()` +
`MainWindow.reload_icon()`.
