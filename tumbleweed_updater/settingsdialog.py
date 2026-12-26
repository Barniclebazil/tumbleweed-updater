"""Preferences dialog."""

from __future__ import annotations

import html

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFontComboBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import autostart, dialogs
from .dupargs import FLAGS, VALUED, unknown_args
from .icons import idle_icon, text_color
from .intervals import INTERVALS, LABELS
from .konsole import read_konsole
from .settings import (
    DEFAULT_TERM_BG,
    DEFAULT_TERM_FG,
    DEFAULT_TERM_FONT_SIZE,
    ICON_STYLES,
    REBOOT_ACTIONS,
    RESET_AFTER_UPDATE,
    Prefs,
    SettingsStore,
)
from .termthemes import ANSI_NAMES, CUSTOM, DEFAULT_THEME, KONSOLE, THEMES


class _ColorButton(QPushButton):
    """A button that shows its colour and opens a colour picker when clicked."""

    colorChanged = Signal()

    def __init__(self, color: str, parent=None) -> None:
        super().__init__(parent)
        self._color = QColor(color)
        self.setMinimumWidth(96)
        self.clicked.connect(self._pick)
        self._refresh()

    def color_name(self) -> str:
        return self._color.name()

    def set_color(self, color: str) -> None:
        self._color = QColor(color)
        self._refresh()
        self.colorChanged.emit()

    def _pick(self) -> None:
        chosen = QColorDialog.getColor(self._color, self, "Choose colour")
        if chosen.isValid():
            self._color = chosen
            self._refresh()
            self.colorChanged.emit()

    def _refresh(self) -> None:
        text_col = "#000" if self._color.lightnessF() > 0.5 else "#fff"
        self.setText(self._color.name())
        self.setStyleSheet(
            f"background:{self._color.name()}; color:{text_col};"
            "padding:4px; border:1px solid palette(mid); border-radius:3px;"
        )


class SettingsDialog(QDialog):
    def __init__(self, store: SettingsStore, privileged, parent=None) -> None:
        super().__init__(parent)
        # Qt adds " — Tumbleweed Updater" (the display name, set in app.py)
        # to every window title on Linux, so the window names only itself.
        self.setWindowTitle("Settings")
        self.setAttribute(Qt.WA_DeleteOnClose)
        self._store = store
        self._privileged = privileged
        self._prefs = store.load()
        self._interval_connected = False
        self.finished.connect(self._disconnect_runner)

        layout = QVBoxLayout(self)
        # In tabs, because one page of all this was taller than a small
        # laptop's screen.
        self._tabs = QTabWidget()
        self._tabs.addTab(self._build_checking_tab(), "Checking")
        self._tabs.addTab(self._build_updating_tab(), "Updating")
        self._tabs.addTab(self._build_appearance_tab(), "Appearance")
        layout.addWidget(self._tabs)

        buttons = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._buttons = buttons

    # -- checking ------------------------------------------------------------- #

    def _build_checking_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)

        self._interval = QComboBox()
        # The wording is LABELS; the key is what is stored and what
        # helper/set-interval accepts, so it travels as the item's data.
        for key in INTERVALS:
            self._interval.addItem(LABELS.get(key, key), key)
        idx = self._interval.findData(self._prefs.check_interval)
        self._interval.setCurrentIndex(idx if idx >= 0 else 0)
        form.addRow("Check for updates:", self._interval)

        hint = QLabel(
            "The scheduled check runs even when this app is not running, but "
            "not while the computer is on battery. "
            "Changing how often it runs asks for an administrator password."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: palette(placeholder-text); font-size: 9pt;")
        form.addRow("", hint)

        self._on_launch = QCheckBox("Also check when this app starts")
        self._on_launch.setChecked(self._prefs.check_on_launch)
        form.addRow("", self._on_launch)

        self._autostart = QCheckBox("Start automatically at login (in the tray)")
        self._autostart.setChecked(autostart.own_autostart_enabled())
        form.addRow("", self._autostart)

        # Only offered where there is something to suppress: no Plasma, no row.
        # An empty-label QFormLayout row would leave a visible gap if it were
        # merely hidden, so it is not built at all.
        self._no_notifier = None
        if autostart.is_installed():
            self._no_notifier = QCheckBox("Turn off Plasma's own update notifier")
            self._no_notifier.setChecked(autostart.is_hidden())
            self._no_notifier.setToolTip(
                f"{autostart.NOTIFIER_EXPLAINED}\n\n"
                "Discover itself is not affected. You can still use it to "
                "install and remove software and to manage software sources. "
                "Untick this to turn the notifier back on from your next login."
            )
            form.addRow("", self._no_notifier)

        self._notify = QCheckBox("Show a notification when updates appear")
        self._notify.setChecked(self._prefs.notify_on_updates)
        form.addRow("", self._notify)

        self._flatpak = QCheckBox("Include Flatpak updates")
        self._flatpak.setChecked(self._prefs.include_flatpak)
        form.addRow("", self._flatpak)

        self._firmware = QCheckBox("Include firmware updates")
        self._firmware.setChecked(self._prefs.include_firmware)
        self._firmware.setToolTip(
            "Firmware (the built-in software for your computer's hardware), "
            "such as the software inside an SSD or a graphics card. Some "
            "firmware updates take effect only after the computer restarts. "
            "There is no snapshot to roll back to, so the update always asks "
            "you before it installs firmware.\n\n"
            "Commands: fwupdmgr get-updates, fwupdmgr update"
        )
        form.addRow("", self._firmware)

        return page

    # -- updating ------------------------------------------------------------- #

    def _build_updating_tab(self) -> QWidget:
        page = QWidget()
        grid = QFormLayout(page)

        self._allow_vendor = QCheckBox("Allow packages to change vendor")
        self._allow_vendor.setChecked(self._prefs.dup_allow_vendor_change)
        # zypper keeps a package with its vendor, not with the software source
        # it came from: it can move between sources from the same vendor.
        self._allow_vendor.setToolTip(
            "The vendor is whoever built a package. Normally each package is updated "
            "only from the vendor it came from, such as openSUSE. Turn this on only "
            "if you use an extra software source "
            "such as Packman (for multimedia codecs) and want its versions to "
            "replace openSUSE's. You are still asked before openSUSE's versions "
            "take the place of Packman's again.\n\n"
            "It also lets any software source you have switched on, including "
            "one added by mistake, replace system packages.\n\n"
            "zypper option: --allow-vendor-change"
        )
        grid.addRow("", self._allow_vendor)

        self._non_interactive = QCheckBox("Install without asking me to confirm")
        self._non_interactive.setChecked(self._prefs.dup_non_interactive)
        self._non_interactive.setToolTip(
            "Installs updates without stopping to ask whether to go ahead, and "
            "accepts licence agreements automatically. Flatpak apps are "
            "updated without asking too. Firmware updates still ask.\n\n"
            "If there is a package conflict, you are still asked what to do, and "
            "nothing is installed before you decide.\n\n"
            "zypper options: -y --auto-agree-with-licenses\n"
            "flatpak option: -y"
        )
        grid.addRow("", self._non_interactive)

        self._show_terminal = QCheckBox("Show the terminal while updating")
        self._show_terminal.setChecked(self._prefs.show_terminal)
        self._show_terminal.setToolTip(
            "Shows everything the update prints, instead of a list of steps "
            "that is ticked off. If there is a package conflict, you choose a "
            "solution in the terminal.\n\n"
            "Without this, Show terminal in the window does the same for the "
            "update that is running."
        )
        grid.addRow("", self._show_terminal)

        self._skip_slow = QCheckBox("Skip slow download servers")
        self._skip_slow.setChecked(self._prefs.skip_slow_mirrors)
        self._skip_slow.setToolTip(
            "Moves on from any openSUSE download server that is far slower "
            "than the rest, instead of waiting for it. To know which those "
            "are, the app downloads a small test file from each server before "
            "every update, and about once a day for the checks. If the test "
            "fails or your connection is slow, the app waits for slow servers. "
            "Checks that run on their own schedule skip slow servers even when "
            "this is unticked."
        )
        grid.addRow("", self._skip_slow)

        self._cleanup = QCheckBox("Free up disk space after updating")
        self._cleanup.setChecked(self._prefs.cleanup_after_update)
        self._cleanup.setToolTip(
            "After a successful update, deletes the downloaded package files. "
            "They are not needed once the packages are installed. It also "
            "removes the shared Flatpak parts (runtimes) that no installed "
            "app uses any more.\n\n"
            "Commands: zypper clean, flatpak uninstall --unused"
        )
        grid.addRow("", self._cleanup)

        self._reboot_action = QComboBox()
        for key, label in REBOOT_ACTIONS.items():
            self._reboot_action.addItem(label, key)
        idx = self._reboot_action.findData(self._prefs.reboot_action)
        self._reboot_action.setCurrentIndex(idx if idx >= 0 else 0)
        self._reboot_action.setToolTip(
            "Some updates, such as a new Linux kernel, take effect only after "
            "the computer restarts."
        )
        grid.addRow("When an update needs a restart:", self._reboot_action)

        self._reset_after = QComboBox()
        for key, label in RESET_AFTER_UPDATE.items():
            self._reset_after.addItem(label, key)
        idx = self._reset_after.findData(self._prefs.reset_after_update)
        self._reset_after.setCurrentIndex(idx if idx >= 0 else 0)
        self._reset_after.setToolTip(
            "Chooses when the window goes back to the list of updates and "
            "clears the terminal after an update.\n\n"
            "After a failed update, that waits until you press Done or Clear "
            "log, or until the next update.\n\n"
            "Clearing removes it from the window only. The last 20 logs are "
            "saved as files, under Saved logs in the menu."
        )
        grid.addRow("Clear the update log:", self._reset_after)

        self._dup_args = QLineEdit(self._prefs.zypper_dup_args)
        self._dup_args.setPlaceholderText("(none)")
        self._dup_args.setToolTip(
            "Extra options added to the zypper dup command, after the ones set "
            "above. For people who use zypper at the command line. Only these "
            "options are accepted:\n"
            + ", ".join(sorted(FLAGS | set(VALUED)))
        )
        grid.addRow("Extra 'zypper dup' options:", self._dup_args)

        return page

    # -- appearance --------------------------------------------------------- #

    def _build_appearance_tab(self) -> QWidget:
        page = QWidget()
        grid = QFormLayout(page)

        self._icon_style = QComboBox()
        for key, label in ICON_STYLES.items():
            self._icon_style.addItem(label, key)
        cur = self._icon_style.findData(self._prefs.icon_style)
        self._icon_style.setCurrentIndex(cur if cur >= 0 else 0)
        self._icon_preview = QLabel()
        self._icon_preview.setFixedSize(28, 28)
        self._icon_style.currentIndexChanged.connect(lambda _i: self._preview_icon())
        icon_row = QHBoxLayout()
        icon_row.addWidget(self._icon_style, 1)
        icon_row.addWidget(self._icon_preview)
        grid.addRow("Tray icon:", icon_row)
        self._preview_icon()

        self._add_terminal_rows(grid)
        return page

    def _preview_icon(self) -> None:
        style = self._icon_style.currentData()
        self._icon_preview.setPixmap(idle_icon(style, text_color()).pixmap(24, 24))

    def _add_terminal_rows(self, grid: QFormLayout) -> None:
        # Set before any widget exists, since their signals reach _preview().
        # Whose other colours Custom keeps, and a guard so that a theme
        # filling in the colour buttons does not count as the user changing
        # them.
        self._palette = self._prefs.term_palette
        self._filling = False
        self._shown_theme = None

        # Read once: the dialog shows Konsole as it is when the dialog opens.
        self._konsole = read_konsole()
        self._theme = QComboBox()
        self._theme.addItem(f"Same as Konsole ({self._konsole.scheme})", KONSOLE)
        konsole_tip = (
            "Uses the colours and font of Konsole's default profile, and "
            "changes when they change in Konsole."
        )
        if self._konsole.note:
            konsole_tip += "\n\n" + self._konsole.note
        self._theme.setItemData(0, konsole_tip, Qt.ToolTipRole)
        for key, theme in THEMES.items():
            self._theme.addItem(theme.label, key)
        self._theme.addItem("Custom", CUSTOM)
        self._theme.setItemData(
            self._theme.count() - 1,
            "Your own background and text colours, with the other colours of "
            "the theme you started from.",
            Qt.ToolTipRole,
        )
        grid.addRow("Terminal theme:", self._theme)

        self._use_system_font = QCheckBox("Use the system fixed-width font")
        self._use_system_font.toggled.connect(self._on_font_toggle)
        grid.addRow("", self._use_system_font)

        self._font_family = QFontComboBox()
        self._font_family.setFontFilters(QFontComboBox.MonospacedFonts)
        self._font_family.currentFontChanged.connect(lambda _f: self._preview())
        grid.addRow("Font:", self._font_family)

        self._font_size = QSpinBox()
        self._font_size.setRange(6, 32)
        self._font_size.setSuffix(" pt")
        self._font_size.valueChanged.connect(lambda _v: self._preview())
        grid.addRow("Size:", self._font_size)

        self._bg_btn = _ColorButton(self._prefs.term_bg or DEFAULT_TERM_BG)
        self._fg_btn = _ColorButton(self._prefs.term_fg or DEFAULT_TERM_FG)
        for btn in (self._bg_btn, self._fg_btn):
            btn.colorChanged.connect(self._on_colour_changed)
        colors = QHBoxLayout()
        colors.addWidget(QLabel("Background:"))
        colors.addWidget(self._bg_btn)
        colors.addSpacing(12)
        colors.addWidget(QLabel("Text:"))
        colors.addWidget(self._fg_btn)
        colors.addStretch(1)
        reset = QPushButton("Reset")
        reset.setToolTip("Go back to the Tumbleweed theme and the system font at 10 pt.")
        reset.clicked.connect(self._reset_terminal)
        colors.addWidget(reset)
        grid.addRow("Colours:", colors)

        self._preview_label = QLabel()
        self._preview_label.setTextFormat(Qt.RichText)
        self._preview_label.setTextInteractionFlags(Qt.NoTextInteraction)
        grid.addRow("Preview:", self._preview_label)

        # The user's own font. While Konsole is chosen the font rows show
        # Konsole's instead, greyed out, and this is what is saved.
        self._own_font = (
            self._prefs.term_font_family,
            self._prefs.term_font_size or DEFAULT_TERM_FONT_SIZE,
        )
        self._set_font_rows(*self._own_font)
        self._theme.currentIndexChanged.connect(lambda _i: self._on_theme_chosen())
        idx = self._theme.findData(self._prefs.term_theme)
        self._theme.setCurrentIndex(idx if idx >= 0 else 1)
        self._on_theme_chosen()

    def _set_font_rows(self, family: str, size: int | None) -> None:
        self._use_system_font.setChecked(not family)
        if family:
            self._font_family.setCurrentFont(QFont(family))
        if size is None:
            system = QFontDatabase.systemFont(QFontDatabase.FixedFont).pointSize()
            size = system if system > 0 else DEFAULT_TERM_FONT_SIZE
        self._font_size.setValue(size)

    def _font_rows_editable(self) -> bool:
        return self._theme.currentData() != KONSOLE

    def _on_theme_chosen(self) -> None:
        key = self._theme.currentData()
        was = self._shown_theme
        if key == was:
            return
        self._shown_theme = key
        if was == KONSOLE:
            # Back from Konsole: the user's own font again.
            self._set_font_rows(*self._own_font)
        elif key == KONSOLE:
            self._own_font = (self._chosen_font_family(), self._font_size.value())
        if key == KONSOLE:
            k = self._konsole
            self._fill_colours(k.theme.bg, k.theme.fg)
            self._set_font_rows(k.font_family, k.font_size)
            self._palette = KONSOLE
        elif key in THEMES:
            self._fill_colours(THEMES[key].bg, THEMES[key].fg)
            self._palette = key
        # Custom keeps the colours on the buttons and the palette they came
        # with.
        editable = key != KONSOLE
        self._use_system_font.setEnabled(editable)
        self._font_size.setEnabled(editable)
        self._font_family.setEnabled(editable and not self._use_system_font.isChecked())
        for widget in (self._use_system_font, self._font_family, self._font_size):
            widget.setToolTip("" if editable else "Taken from Konsole.")
        self._preview()

    def _fill_colours(self, bg: str, fg: str) -> None:
        self._filling = True
        try:
            self._bg_btn.set_color(bg)
            self._fg_btn.set_color(fg)
        finally:
            self._filling = False

    def _on_colour_changed(self) -> None:
        if not self._filling and self._theme.currentData() != CUSTOM:
            # Changing a theme's colour makes it the user's own. The palette
            # stays the one it was, which _on_theme_chosen() leaves alone.
            self._theme.setCurrentIndex(self._theme.findData(CUSTOM))
        self._preview()

    def _on_font_toggle(self, use_system: bool) -> None:
        self._font_family.setEnabled(not use_system and self._font_rows_editable())
        self._preview()

    def _reset_terminal(self) -> None:
        self._theme.setCurrentIndex(self._theme.findData(DEFAULT_THEME))
        self._set_font_rows("", DEFAULT_TERM_FONT_SIZE)
        self._preview()

    def _chosen_font_family(self) -> str:
        if self._use_system_font.isChecked():
            return ""
        return self._font_family.currentFont().family()

    def _saved_font(self) -> tuple[str, int]:
        if self._theme.currentData() == KONSOLE:
            return self._own_font
        return self._chosen_font_family(), self._font_size.value()

    def _preview_colours(self) -> tuple[str, ...]:
        if self._palette == KONSOLE:
            return self._konsole.theme.colours
        return THEMES.get(self._palette, THEMES[DEFAULT_THEME]).colours

    def _preview(self) -> None:
        if not hasattr(self, "_preview_label"):
            return  # still being built
        family = self._chosen_font_family()
        font = QFont(family) if family else QFont()
        if not family:
            font.setStyleHint(QFont.Monospace)
            font.setFamily("monospace")
        font.setPointSize(self._font_size.value())
        self._preview_label.setFont(font)
        self._preview_label.setStyleSheet(
            f"background:{self._bg_btn.color_name()};"
            f"color:{self._fg_btn.color_name()};"
            "padding:6px; border-radius:3px;"
        )
        # A few of the colours a theme adds, the way an update uses them.
        c = dict(zip(ANSI_NAMES, self._preview_colours()))

        def span(text, colour, bold=False):
            weight = "font-weight:bold;" if bold else ""
            return f'<span style="color:{colour};{weight}">{html.escape(text)}</span>'

        lines = [
            span("*** Updating the system ***", c["brightbrown"], bold=True),
            html.escape("( 3/26) Installing: glibc-2.42-1.1 ...[")
            + span("done", c["green"])
            + "]",
            span("Problem:", c["red"], bold=True)
            + html.escape(" Choose from above [1/2/c] (c): "),
        ]
        self._preview_label.setText(
            '<div style="white-space:pre">' + "<br>".join(lines) + "</div>"
        )
        # The form gives a wrapping label too little height and cut off the
        # last line, so the label asks for what it needs.
        self._preview_label.setMinimumHeight(self._preview_label.sizeHint().height())

    # -- persistence ---------------------------------------------------------- #

    def _save(self) -> None:
        # The helper refuses anything outside its allow-list, so catch it here
        # where the user can still see which word was the problem.
        rejected = unknown_args(self._dup_args.text().split())
        if rejected:
            # Bring back the tab the options are on.
            self._tabs.setCurrentWidget(self._dup_args.parentWidget())
            self._dup_args.setFocus()
            QMessageBox.warning(
                self,
                "Option not allowed",
                "These options cannot be used:\n\n"
                + " ".join(rejected)
                + "\n\nNothing has been saved yet. Remove them, then press Save "
                "again. The options that can be used are:\n"
                + ", ".join(sorted(FLAGS | set(VALUED))),
            )
            return
        new = Prefs(
            check_interval=self._interval.currentData(),
            check_on_launch=self._on_launch.isChecked(),
            notify_on_updates=self._notify.isChecked(),
            zypper_dup_args=self._dup_args.text().strip(),
            include_flatpak=self._flatpak.isChecked(),
            include_firmware=self._firmware.isChecked(),
            term_font_family=self._saved_font()[0],
            term_font_size=self._saved_font()[1],
            term_bg=self._bg_btn.color_name(),
            term_fg=self._fg_btn.color_name(),
            term_theme=self._theme.currentData(),
            term_palette=self._palette,
            icon_style=self._icon_style.currentData(),
            dup_allow_vendor_change=self._allow_vendor.isChecked(),
            dup_non_interactive=self._non_interactive.isChecked(),
            show_terminal=self._show_terminal.isChecked(),
            skip_slow_mirrors=self._skip_slow.isChecked(),
            cleanup_after_update=self._cleanup.isChecked(),
            reboot_action=self._reboot_action.currentData(),
            reset_after_update=self._reset_after.currentData(),
            # Carried over, not defaulted: Prefs() is rebuilt field by field
            # here, so anything without a widget would silently reset.
            plasma_notifier_asked=self._prefs.plasma_notifier_asked,
        )
        self._apply_autostart(self._autostart.isChecked())

        if self._no_notifier is not None:
            want_off = self._no_notifier.isChecked()
            if want_off != autostart.is_hidden():
                ok, detail = autostart.suppress_plasma_notifier(want_off)
                if not ok:
                    QMessageBox.warning(self, "Could not change the notifier", detail)
            # Deciding it here answers the one-time question for good.
            new.plasma_notifier_asked = True

        self._store.save(new)

        if new.check_interval != self._prefs.check_interval:
            # One connection per dialog, dropped again as soon as the answer
            # arrives: the runner is shared and outlives us, so a connection
            # left behind would warn once per settings dialog ever opened.
            self._privileged.intervalFinished.connect(self._interval_done)
            self._interval_connected = True
            # Greyed out until the helper answers: a second Save would connect
            # a second time, and that connection would outlive this dialog.
            self._buttons.setEnabled(False)
            if not self._privileged.set_interval(new.check_interval):
                self._disconnect_runner()
                self._keep_old_interval()
                QMessageBox.warning(
                    self,
                    "Could not change the schedule",
                    "The schedule was not changed, because another change to it "
                    "is still in progress. The rest of your settings were saved.",
                )
                self.accept()
        else:
            self.accept()

    def _disconnect_runner(self, _result: int = 0) -> None:
        if not self._interval_connected:
            return
        self._interval_connected = False
        try:
            self._privileged.intervalFinished.disconnect(self._interval_done)
        except (RuntimeError, TypeError):
            pass  # already gone

    def _keep_old_interval(self) -> None:
        """Put the stored cadence back to what the timer is still running.

        The rest of the settings are saved before the helper is asked, so a
        refused or failed change would otherwise leave this dialog showing a
        schedule the system never adopted.
        """
        saved = self._store.load()
        saved.check_interval = self._prefs.check_interval
        self._store.save(saved)

    def _interval_done(self, ok: bool, message: str) -> None:
        self._disconnect_runner()
        if not ok:
            self._keep_old_interval()
            dialogs.show_failure(
                self,
                "Could not change the schedule",
                "The new schedule did not take full effect.",
                message,
            )
        self.accept()

    @staticmethod
    def _apply_autostart(enabled: bool) -> None:
        autostart.set_own_autostart(enabled)
