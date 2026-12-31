# Window

Read this before changing `mainwindow.py`, `updatescreen.py`, `runscreen.py`,
`runview.py`, `updatelist.py`, `banner.py`, `bannerbox.py`, `wording.py`,
`settingsdialog.py`, `termthemes.py` or `konsole.py`.

## 1 Module split

`mainwindow.py` holds the window and its behaviour. These parts are kept out of
it:

1. `wording.py` (Qt-free) holds the headlines, the banner's sentences and the
   terminal's introduction, so the wording can be read and tested by itself.
2. `updatelist.py` holds the rows of the update list and the tickbox on each
   group.
3. `banner.py` decides what the banner says and which buttons it offers:
   `decide(Facts)` returns a `Banner` or None, and each rule can be tested
   without a window.
4. `bannerbox.py` draws a `Banner` and reports which button was pressed.
5. `runscreen.py` (Qt-free) says what the update screen shows: its steps, its list, its
   headlines and the line about what is happening now.
6. `runview.py` draws the update screen and holds no rules.
7. `updatescreen.py` follows the runner and keeps the two in step (section 3).

## 2 Layout

The update list (`mainwindow.py`) has columns Package / Installed
/ New; `updatelist.package_label()` adds the architecture only when it is
unusual, and `updatelist.add_package_rows()` adds kind headings
(`updatelist.KIND_TITLES`), removals first, unless every package is an update. A
list of one other kind had no heading until 0.18.2, and an empty New column was the
only sign that its packages were to be removed (the user chose the heading over the word
"Removed" in that column, 31 December 2026). The System and Flatpak tickboxes sit on
the group rows (`updatelist.GroupToggle`, as is the firmware one), which keeps
`_chk_system`/`_chk_flatpak` behaving like the QCheckBoxes they replaced.

An empty list is replaced by the mark and one line (`_list_stack`,
`_empty_list_text()`). `_arrange()` decides which of the list, the update screen and the
terminal is shown, and which buttons. Only one of the three is shown at a time, at the full
height (section 3.5). It hides before it shows, because the window grows
at once to hold whatever is visible together and does not shrink back. There is no menu bar or status bar: a hamburger
`QToolButton` (`_menu_btn`, Alt+M opens it) holds the menu, and `_statusbar()`
writes to `_note`, a label beside the buttons, cleared after 8 s. The label is cut short
to the room there is, so a long message does not widen the window either.

`_state_mark` (`_MARK_SIZE`) shows the app's mark beside the headline, drawn by
`_refresh_marks()` from the state that `_summary()` returns. The headline, the
mark and the tray (`_tray_state()`, `_emit_state()`) all come from that one
answer, so window and tray cannot disagree.

The headline with nothing to install is `wording.UP_TO_DATE`, but
`wording.NOT_CHECKED_YET` before the first check since the computer started (the
status file is in `/run`), `wording.PARTLY_CHECKED` when the Flatpak check
failed and `wording.RESTART_TO_FINISH` when a restart is waiting.

## 3 Update screen

### 3.1 Design

The user chose the "Steps and list" layout on 26 December 2026 from a set of mock-ups: the
steps of the update on the left, and on the right what is happening now above the list of
packages. The user also decided that a conflict is answered here, that each answer has an (i)
that explains what it does, and that the terminal can be shown at any time.

`runscreen.Mode` has four states:

1. CHOICE: nothing has started. The cards of [choices.md](choices.md), section 2, with
   the list of what the selected answer changes.
2. RUNNING: progress, or a question of the running update. With "Install without asking me
   to confirm" off, zypper's "Continue?" is the Confirm step, with an Install button.
3. FINISHED: what was installed and what was left out. It stays until Done, until the next
   check that has news, or as "Clear the update log" in Settings says.
4. STOPPED: how far the update got. "Update in the terminal…" is offered if nothing was
   installed and the updates can still be started. It is left out while packages are being
   kept, and when zypper would remove a program there without asking (`unasked`).
   Each render decides this again (`_terminal_is_another_way()`), since a check follows.

With no state (`UpdateScreen.mode` is None) the window shows the list of updates.

### 3.2 Two kinds of update

An update is started either for the screen or for the terminal
(`MainWindow._start_update()`). The one for the terminal has the arguments that every
update had before the screen existed, and the user answers zypper there. It is used when:

1. the user presses "Choose in the terminal…", or has "Show the terminal while updating"
   on in Settings;
2. the check could not work out what the answers to a conflict come to;
3. a typed option such as `--dry-run` means that nothing is installed. The choice is not
   shown then either, because the answer would not be carried out.

In an update for the screen, "Show terminal" shows the same update in the terminal, and
nothing else changes. With packages being kept, the update is always for the screen,
because only `run-update --keep` holds them back.

An update for the terminal ends with its log, because the user answered zypper there and
the window cannot tell what was installed. The log stays where it is until Done
(`MainWindow._log_kept`). If the user has hidden the terminal, the list is shown, and "Show
terminal" brings the log back. The buttons are the same in both cases: Show or Hide
terminal, Update now and Done. Update now is there because the banner can ask the user to
press it, for example after Stop. The headline is "The update has ended" until the check
that follows is back, since the count from before is out of date.

The choice waits until Done. Until then the banner gives the reason for it, and its Update
now opens it (`Facts.why_choose`). A later check that finds updates ends the log of an
update that worked, as it ends the finished screen. The log of one that failed stays.

### 3.3 After an update

The check that follows an update takes about half a minute. A list from before the update
would be wrong for that long if the user pressed Done, so
`_forget_what_is_installed()` empties it, except for packages that were skipped.

The headline says "Your system is up to date" only if nothing was left out. Packages that
are held back count as left out, and so does a part that could not be checked
(`_not_included()`) or that Stop dropped (`UpdateScreen._left_out()`).

The finished screen carries the restart offer. The dialog appears instead when the window
is hidden, or when Settings clears the log as soon as the update finishes.

### 3.4 Drawing

The steps, marks and cards are painted from the palette of the desktop, so they follow a
light or dark theme and the user's accent colour. The spinner runs at 60ms a frame, only
while the screen is visible and something turns. Every fourth frame asks the runner for
its state (`RunView.tick`), and parts that have not changed are left alone, so that a
selection or a scroll position survives.

The list does not scroll by itself. Up to 0.18.0 it moved to the package being worked on,
and the user reported on 27 December 2026 that it jumped during an update. The saved log of
that update (26 December 2026, 80 downloads and 82 installs and removals) gave the cause:

1. The list is in the order of its groups, and by name within each. zypper downloads and
   installs in two other orders. No package had the same place in both.
2. The next package downloaded was the next in the list 3 times out of 79. The next one
   installed was the next in the list 8 times out of 81.
3. Replayed through the window, the list scrolled by 438 rows during the download and by
   835 rows during the installation. The longest single jump was 66 rows. With the list
   still, the same replay scrolls by 0 rows.

zypper gives the order of the installation only when the download is complete, so the list
cannot be sorted by it beforehand. The line above the list names the package being
installed and counts them. It stays on one line, because a name that wrapped onto a second
one moved the list down and up again. The two columns on the right have a fixed width
(`RunList._fit_columns()`), with room for every word in `runscreen.STATE_WORDS`. The last
one is hidden on the choice screen only, and empty at the Confirm step. A list
rebuilt with the same packages, as at the end of an update, keeps its scroll position.

### 3.5 Changes of view

The user asked on 27 December 2026 for a window without sudden changes between the
terminal and the steps. The terminal therefore comes and goes only when the user presses
something: Show terminal, Hide terminal, "Choose in the terminal…", Update now, Check now
or Done, or closes the window. There are two exceptions. A later check that finds updates
puts away an update that worked, and "As soon as the update finishes" in Settings does what
it says.

1. A question that only the terminal can take does not open it. The screen shows the
   question and says what to press, and Show terminal has the keyboard focus
   (`UpdateScreen.needsTerminal`). The terminal then stays until the user hides it.
2. The headline is the same over the steps and over the terminal. A timer keeps its
   "Started … min ago" up to date in both (`UpdateScreen._clock`).
3. The progress row (`_run_box`) is above the terminal. Under the buttons, where it was, it
   moved them up by its own height each time the terminal was shown.
4. `MainWindow._in_one_go()` holds back painting while an update starts or ends. A
   QProgressBar repaints the window as soon as its value is set, and that showed one frame
   of the window with neither the list nor the steps in it.

## 4 Banner

More than one thing can be true at once, so `decide()` joins the messages rather
than letting one hide another. The main button belongs to the first message that
wants one, and `Banner.action` (`banner.Do`) says what it does. The "Remind me"
buttons only ever offer the deferral.

The orange banner's text is `#232629` (5.4:1 against the orange; white measured
2.8:1), set in `bannerbox.py` with an explicit `#banner QLabel` rule because the
`#banner` rule did not reach the label; the new-version notice is `#1d63d1`.

The banner itself is not orange for an unreachable source
(`bannerbox._STYLES["plain"]`): one rule, orange for something wrong with this
computer, the window's own text for everything else. `banner.decide()` sets
`Banner.problem` for a failed check (including the stuck case above), a held
lock and a missing snapshot plugin, and deliberately not for an unreachable
source the update can get past, or a source the user switched off themselves.

The banner does not repeat what the update screen says (`Facts.choosing`, and
`run_failure` while the screen is in its STOPPED state). While packages are being kept it
says which and until when, with "Choose again" (`Do.CHOOSE`).

## 5 Failures of the app's own jobs

Failures of our own jobs are state, not a one-off banner. Because
`MainWindow._render_banner()` rebuilds the whole banner from the status on every
render, a message set directly on the banner is wiped by the next render, which
is how a failed pkexec check lost its message on the very next line, and a
failed run lost its own when the re-check after it came back. So
`_check_failure` (cleared by the next successful check) and `_run_failure`
(cleared when a run starts or the log is reset) live on the window and
`_render_banner()` passes them to `banner.decide()`, which puts them first,
orange. `_run_failure` also stops `closeEvent()` clearing the log on "on_close",
since a failed run keeps its log whatever `RESET_AFTER_UPDATE` says.

## 6 Greying the banner button

The primary banner button ("Wait for it and retry", "Switch X back on", "Restart
now…", and, for `needs_decision` with nothing still wanted among the packages
that would go, "Update now…", which calls `_on_update_clicked`) is
greyed out (`MainWindow._update_banner_button()`) while a check, an update or
another source change is running: a check starts by itself as soon as an update
finishes and holds zypp's lock for half a minute, and `zypper modifyrepo`
arriving in that window came back with zypper's own "Close this application
before trying again", which reads as the app being broken. `repos.set_enabled()`
replaces that message for exit 7 anyway, since the systemd timer's check can
hold the lock without the GUI knowing.

## 7 Settings and preferences

The Settings dialog has three tabs: Checking, Updating and Appearance (tray icon
and terminal). One page of all of it was taller than a small laptop's screen. A
refused `zypper dup` option brings the Updating tab back to the front.

User preferences live in `settings.py` (`Prefs` dataclass and `QSettings`).
Anything system-wide (the timer cadence) is applied by a helper, never written
directly by the GUI. `MainWindow.open_settings()` re-reads `Prefs` after the
dialog closes, turns them into one `termthemes.Appearance` with
`settings.appearance_from_prefs()`, and pushes that into
`TerminalWidget.apply_appearance()` (which reflows the pyte grid for the new
font metrics). The update list does not take it: it uses the system theme and
fonts, and only the terminal follows the user's terminal appearance.

## 8 Terminal themes

A theme (`termthemes.py`, `konsole.py`) is a background, a text colour and the
16 ANSI colours, by pyte's names (`ANSI_NAMES`; "brown" is yellow);
`TerminalWidget` looks them up per widget rather than in a module-wide table.
`THEMES` is the list order after "Same as Konsole": Tumbleweed (the default, and
what Reset gives), Ubuntu (the terminal Ubuntu 24.04 ships: Yaru's `#300A24`
background and white text, GNOME Terminal's default 16 colours, which Ubuntu
does not patch), Breeze (the 16 colours the terminal had before themes),
Gruvbox, Nord, Solarized Light. `Prefs.term_theme` is one of those, `konsole` or
`custom`; for `custom`, `term_bg`/`term_fg` are the user's and `term_palette`
names whose other 16 colours go with them. Changing a colour button in Settings
turns the theme into Custom.

A config from before themes migrates in `SettingsStore._load_theme()`: the old
default colours become Tumbleweed, anything else becomes Custom on Breeze, so it
looks exactly as it did.

"Same as Konsole" copies colours *and* font from Konsole's default profile: from
`konsolerc` to `DefaultProfile`, then the `.profile` in `$XDG_DATA_HOME/konsole`
then `$XDG_DATA_DIRS/konsole` (following `Parent`), then `ColorScheme`, then
`<name>.colorscheme`. KDE files are read by `konsole._read_ini()`, not
configparser, which refuses this machine's `konsolerc` because it starts with a
key before any section. Konsole 26.08's own schemes are compiled into
`libkonsoleprivate`, not installed as files, so a profile naming one cannot be
read: Breeze and SolarizedLight map to the themes here, anything else shows
Breeze and says so (`note`, in the theme list's tooltip). While Konsole is
chosen the font rows show Konsole's font, greyed, and Save keeps the user's own.
The window follows Konsole while it runs: `MainWindow._watch_konsole()` watches
the folders (Konsole saves by rename, so files would be missed) only while the
theme or palette is Konsole, and `_follow_konsole()` re-reads a second after a
change settles.
