# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A system-tray update manager for openSUSE Tumbleweed on KDE Plasma (a
`mintupdate`-style tool). Python 3 + PySide6 (Qt 6) for the GUI, `pyte` for the
embedded terminal emulator. No compiled code.

## Commands

```sh
make test                       # full pytest suite (headless, offscreen Qt)
python3 -m pytest -q tests/test_terminal.py::test_pty_runs_and_reports_exit   # one test
python3 -m tumbleweed_updater   # run from the checkout  (== make run)
make install / make uninstall   # install to PREFIX (default /usr); needs root
sudo sh packaging/install.sh    # same, for systems without make (DESTDIR= to stage)
make lint                       # pyflakes
```

Tests set `QT_QPA_PLATFORM=offscreen` via `tests/conftest.py`. There is no
network in tests; the zypper/flatpak parsers are exercised with fixtures.

### Running against a pip-installed PySide6

The system package is `python3-pyside6`; a venv should be created with
`--system-site-packages` so it is picked up. If PySide6 is installed from pip
instead, its wheel expects a standalone `libgthread-2.0.so.0` which modern glib
(≥ 2.80) has folded into `libglib`. Work around it with a symlink on
`LD_LIBRARY_PATH`:

```sh
ln -s /usr/lib64/libglib-2.0.so.0 /some/dir/libgthread-2.0.so.0
LD_LIBRARY_PATH=/some/dir python3 -m pytest -q
```

## Architecture

Two cooperating halves that talk through **one JSON file**, not D-Bus:

```
GUI (user)                          privileged helpers (root, via pkexec)
─────────────────────────────       ─────────────────────────────────────
tray.py   TrayIcon                  helper/check       zypper refresh + dry-run
mainwindow.py  window + list        helper/run-update  interactive `zypper dup`
terminal.py + pty_session.py        helper/set-interval systemd timer drop-in
runner.py  command queue            helper/snapshots   list/compare via snapper
                    │                           helper/snapshots-manage
                    │                              rollback/delete via snapper
                    │                           helper/repos       switch a source
                    │                              on/off (old button's way back)
                    │  writes                    │
                    └── reads ── /run/tumbleweed-updater/status.json ──┘
```

* **`statusfile.py`** is the schema/contract between the two halves. The root
  `helper/check` writes it; `app.py` watches it with `QFileSystemWatcher` and
  feeds it to the window via `MainWindow.apply_zypper_status()`.
* **`sources.py`** is pure/stdlib-only (no Qt) so the root helpers can import it.
  `parse_zypper_dup_xml()` parses `zypper --xmlout dup --dry-run` per
  `/usr/share/zypper/xml/xmlout.rnc`; the solvable element uses `kind=` (not
  `type=`) and `edition`/`edition-old`.
* **`intervals.py`** is likewise Qt-free — the label→`OnCalendar=` map shared by
  `settings.py` and `helper/set-interval`. **`dupargs.py`** is the same idea for
  the other direction: the allow-list of `zypper dup` options that
  `helper/run-update` will accept, shared with `settingsdialog.py` so the dialog
  can reject an option before it is saved rather than at update time.
* **`icons.py`** renders each tray/window icon from one monochrome SVG in
  `data/icons/styles/<name>.svg` (`currentColor` stroke). **Tray**: idle →
  palette text colour so it follows the theme, `UPDATES` and `INSTALLING` →
  `#f67400`, which is Breeze's orange and not openSUSE's, chosen to stand out
  in a panel (`updates_icon()`, the same mark the window shows beside its
  headline). **Only the colour changes, with no dot**: the user's decision on
  03/12/2026. An orange dot in the corner had been added so the state differed
  from idle by shape too, for colour-blind users and monochrome panels; the
  tooltip and the menu's heading still say it in words. Do not put it back
  without asking. `ERROR` is the idle mark with a red `#da4453` dot
  (`error_icon()`): red, never orange, since a failed check must not look like
  "all is well" nor like "there are updates". The dot is cut out of the mark
  after supersampling (`_add_badge()`), never drawn in the SVG, where the
  deepening would fatten it. Orange means one thing, there are updates, so `TrayState.CHECKING`
  has **no icon of its own**: `TrayIcon.set_state()` takes the tooltip and the
  state of the menu's "Update now…" from it and then returns, leaving the mark
  saying whatever it knew a moment ago. A check turning the panel orange every
  few hours was attention asked for with nothing to say. The menu item is still
  greyed for `CHECKING`, since that is what stops the tray starting an update
  while a check holds zypper's lock. The menu opens with a disabled heading
  (`act_state`) carrying the first line of the tooltip, so the state is
  readable without hovering.
  **Window, task manager, task switcher** (`window_icon(style)`):
  the same thing the tray shows when idle, so it is white on a dark theme and
  dark on a light one. That is only true because `App._refresh_app_icon()`
  rebuilds it on `styleHints().colorSchemeChanged`, as `tray.py` does for
  itself — a palette read once at startup is a colour, not a theme. Verified on
  this machine that the title bar follows it: the session is Wayland, KWin
  advertises `xdg_toplevel_icon_manager_v1` and Qt 6.11 implements it, so
  `setWindowIcon()` is what the decoration draws rather than the desktop file.
  **The title bar gets a partly transparent pixel's colour wrong.** Measured
  on 28/11/2026 (KWin 6.8.3, Qt 6.12.0, Breeze) with test windows whose icon
  is an alpha ramp in four colours, pixels dumped from the screenshot: a pixel
  of colour C at alpha a comes back, per channel, as
  `(C + background × (1 − a))` wrapped past 255. Its colour arrives
  un-premultiplied and is then blended as premultiplied, so white wraps to
  near black: the "dark smudge" behind every earlier attempt at this icon.
  Ruled out: Qt's own painting (the same blend in-process is right), the
  screenshot (a full-screen capture matches), and this machine's translucent
  title bar (Breeze Dark's opaque one, set on the test window alone through
  `KDE_COLOR_SCHEME_PATH`, does the same). It happens to alpha already in the
  pixmap, whether the pixmaps are ours or a theme icon KWin loads by name
  (KWin prefers the name, `set_name`, over the buffers when it can resolve
  it); a pixmap KWin scales on the way in blends correctly. The probe also
  established the size: the decoration asks for **14px**, so `_SIZES` starts
  at 12, and without a 14 in it Qt handed over the 16 scaled down.
  The fix is `_premultiply_again()`: every window-icon pixmap up to
  `_CORRECT_UPTO` (24) has its colour multiplied by its alpha once more, which
  the faulty step divides back out; verified on the same ramps. If KWin is
  ever fixed, an edge pixel shows a²·C instead of a·C, a slightly finer line
  rather than a black one. Above 24 nothing is corrected, for the task manager
  and switcher. This replaced a 1-bit "hardened" rendering and a separate
  two-ring `tumbleweed-window.svg`, which were the workaround before the cause
  was known and looked pixelated. The window icon is now the tray's own
  drawing in every style (`_render(..., title_bar=True)`), deepened by
  `_DEEPEN` (supersample, then lay the result over itself once or twice at
  24px and below), which keeps line art from going grey at small sizes. With
  the colour right, the full Tumbleweed mark reads cleanly at 14px. The title
  bar, the task manager and the task switcher share the one QIcon from
  `setWindowIcon()`, so they cannot differ.
  The **launcher entry** is the exception, `data/icons/tumbleweed-updater.svg`,
  which carries a literal `#73ba25` rather than `currentColor`: the launcher is
  handed that file as it is, there is no runtime to tint it in, and
  `currentColor` with nothing to inherit from resolves to black, which is what
  once put a black mark in Kickoff. Style list is `settings.ICON_STYLES`.
  Changing it in the dialog → `MainWindow.settingsApplied` → `app` →
  `tray.reload()` + `MainWindow.reload_icon()`.
* **Update options** — `settings.dup_args_from_prefs()` turns the "Update
  behaviour" toggles into `zypper dup` args (`-y --auto-agree-with-licenses`,
  `--allow-vendor-change`) plus the free-text field, de-duplicated. There is
  **no "download everything first" toggle** any more: libzypp 17.38 already
  does that on its own. With no mode given, `TargetImpl::commit` picks
  `DownloadInHeaps` for `/`, and every mode except `DownloadAsNeeded` runs
  `CommitPackagePreloader` first ("in heaps" means "pre-loading all packages"
  until it is finished). So the old tickbox's `--download in-advance` changed
  nothing, and `SettingsStore.save()` removes its `zypper/downloadInAdvance`
  key. Typed `--download …` options are still allowed. `helper/run-update [--cleanup] <args…>` checks every option
  against `dupargs.py` first (polkit matches only the helper's path, never its
  arguments, and the update action's authorisation stays cached for minutes),
  runs `zypper clean` after on `--cleanup`, and maps zypper exit **102/103**
  (reboot/restart needed) to success. `runner.py` also treats 0/102/103 as OK.
  `MainWindow._on_update_clicked()` prints the exact argv into the terminal
  before starting, since the free-text options field lives in the user's config.
  The same preference, `dup_non_interactive`, also gives both Flatpak steps
  `-y` (`UpdateRunner.build_queue(flatpak_yes=…)`, passed from
  `_on_update_clicked()`), so Flatpak stops asking "Proceed with these
  changes?". The solver-question override above does not touch it, since that
  question is about zypper's solver only.
  `-y` is zypper's non-interactive mode, and on a clash between packages its
  answer is **cancel** (`(c): c`, exit 4), not the first solution; that would be
  `--force-resolution`, which is not on the allow-list.
  **A question from the solver is a state, not an error.** The check's dry run
  is `--non-interactive`, so a clash (or programs whose source has gone) stops
  it at "Choose from above solutions" with nothing listed.
  `parse_zypper_dup_xml()` sets `ZypperResult.needs_decision` for that (a
  `<prompt>` with no `<install-summary>`), carried through `statusfile`, and
  `MainWindow._system_update_possible()` (`count > 0 or needs_decision`) keeps
  the update button, the system tickbox and the tray's "Update now…"
  (`TrayState.UPDATES`) live, because an interactive `zypper dup` in the
  terminal is the only place the user can answer — which is what `sudo zypper
  dup` offers at a shell. That run goes through
  `settings.interactive_dup_args()`, dropping `-y`/`--no-confirm` whatever
  Settings says, and the terminal intro tells the user to type a number. The
  banner is `sources.NEEDS_A_DECISION`, plain, and names no cause, since the
  terminal is about to name it in zypper's own words.
  **`PAGER` must be at least four characters**, which is why it is
  `/usr/bin/cat` in both `helper/run-update` and `pty_session.py`
  (`PAGER` constants, `tests/test_pager.py`). zypper checks for `less` by
  taking the last four characters of `$PAGER`; with `PAGER=cat` it aborted
  with `std::out_of_range`, exit 250, at "View the notifications now? y" —
  after every package had installed, so the run was reported as failed and the
  Flatpak steps skipped. Measured on zypper 1.14.101. A user's own shell has
  `less`, which is why `sudo zypper dup` never showed it.
* **`mirrorspeed.py`** (Qt-free) is "Skip slow download servers" (Settings →
  Update behaviour, `Prefs.skip_slow_mirrors`, on by default). openSUSE sends
  each download to one of a few mirrors, and libzypp moves on only when a
  download *fails*. A mirror that trickles never fails. Measured 28/11/2026:
  `mirror.waft.cc` sent 3-30 KB/s while the others managed 7-26 MB/s, and held
  a check for the full 10 minutes of `helper/check`'s refresh timeout and the
  last file of an update for as long again. libzypp 17.38 can drop a slow
  transfer, through `download.min_download_speed` +
  `download.min_download_speed_time`, which are off by default. Measured: the
  refresh and the dup's parallel preloader both obey them and try the next
  mirror ("Operation too slow ... trying next mirror"). **If every server is
  under the minimum**, the refresh fails and the commit aborts with "Some
  packages could not be provided", having installed nothing; a
  `--download-only` run even exited 0. Hence a minimum worked out each time,
  never a fixed one. Both helpers call `run_speed_test()` first. It reads the
  first 2 MB of the Tumbleweed `primary` list from each mirror in `?mirrorlist`
  (at most `MAX_SERVERS`), all at once in daemon threads under one 2.5 s
  deadline, so a stalled server is left behind rather than waited for, and
  never raises. The minimum is fastest/25 (five parallel downloads share the
  line), capped at `CEILING` = 256 KB/s, and is not set at all below
  `SLOW_CONNECTION` (512 KB/s), or for a sample under `MIN_SAMPLE`, which keeps
  a sign-in page from looking fast. The cap is low because the minimum applies
  to **every** source, and one without mirrors (VLC, Packman) has nothing to
  move on to. There is no environment variable for these options; `ZYPP_CONF`
  is the only per-run route and it **replaces** libzypp's own config parsing,
  so `zypp_config()` concatenates what libzypp would read (zypp.conf(5), FILES:
  `/etc/zypp/zypp.conf` else `/usr/etc/zypp/zypp.conf`, then both
  `zypp.conf.d/*.conf` with `/etc` winning a name, in name order) and appends
  the minimum. Verified through zypper's log that `multiversion.kernels` is
  kept. An administrator's own `download.min_download_speed` wins, and the
  terminal says so (`summary(applied=False)`). **The overnight timer always
  does this**, since it passes no arguments and cannot read preferences (the
  user's decision); the GUI passes `--allow-slow-mirrors` (`ALLOW_SLOW_MIRRORS`,
  stripped by `run-update`'s `_split_own_options()`) when the tickbox is off.
  The refresh cannot tell "every mirror was under the minimum" from "a server
  never answered" (both end in `Curl error (28)`, and nothing per mirror is
  printed), so on any timeout with a minimum in force each helper refreshes
  once more without it (`timed_out()`). A dead server therefore costs a second
  try. The dup's output goes straight to the terminal and is not read, so a
  failed dup with a minimum only prints `_SLOW_SERVERS_HINT`. The test goes
  direct, not through zypper's proxy: behind a mandatory proxy it fails, which
  means no minimum. `tests/conftest.py` stubs `run_speed_test` for every test
  but `test_mirrorspeed.py`, which would otherwise time real mirrors.
* **Firmware** (idea from OneUp) goes through fwupd and follows the Flatpak
  path exactly: checked by the GUI as the user, not by `helper/check`, so the
  overnight timer does not cover it and the status file never carries it
  (`UpdateStatus.firmware` exists in memory only). `sources.check_firmware()`
  (Qt-free, never raises) runs `fwupdmgr refresh` and then
  `get-updates --json`, both with `--no-authenticate` and stdin closed, so a
  check can never put up a password window, for instance while another
  user's session is the active one. Measured on fwupd 2.1.10, 28/11/2026:
  openSUSE ships `fwupd-refresh.timer` disabled, and this app switches off
  Discover's notifier, so without the refresh nothing keeps the list current;
  the refresh downloads only when its copy is over a day old (the LVFS's
  `RefreshInterval`) and otherwise answers FwupdError 9 ("Metadata is up to
  date") with exit 2, so running it at the package check's cadence costs
  nothing. Never `--force`. Code 9 from `get-updates` means nothing to do; no
  `fwupdmgr` means `available=False` and no group. `refresh-remote` is
  `auth_admin:auth_admin_keep:yes` in polkit-default-privs, which is why the
  active session never needed a password anyway. A failed firmware check
  shows nothing: the group just stays empty. The window starts
  `workers.FirmwareChecker` beside the Flatpak one from `_start_check()`, and
  not at all while `Prefs.include_firmware` is off (no LVFS traffic for
  someone who said no); switching it on in Settings starts one at once. The
  group is `_FIRMWARE_GROUP`, "Firmware (the built-in software for your
  computer's hardware)", the user's own wording and the one place the word is
  explained, with no count after it; rows are device / installed / new, and
  the tooltip says when one needs mains power (`require-ac`) or a restart
  (`needs-reboot`). Counted in `_visible_total()`, so the headline, the tray
  and the desktop notification include it (see `app.py` below). The run's last step is `pkexec run-update --firmware`
  (`build_queue(do_firmware=)`), last so a refusal on battery holds up none of
  the software, and as root so the zypper step's password covers it instead
  of fwupd's own `update-internal` (`auth_admin_keep`). The helper takes
  `--firmware` only first and alone and runs `FWUPDMGR_UPDATE`: **never
  `-y`**, whatever "Install without asking me to confirm" says, because `-y`
  also answers yes to sending a hardware report to the LVFS. That is about the
  user's privacy, not a safeguard: a local caller riding a cached
  `auth_admin_keep` controls stdin and can answer fwupdmgr's questions, so
  the update action now also covers flashing what the LVFS offers, about the
  same power `zypper dup` already gives (its polkit message says so).
  `--no-reboot-check`, because the window's restart offer is used instead;
  exit 2 (nothing left to install) maps to 0. There is no snapshot of
  firmware, and the run's intro says so. **Stop is greyed out for the
  firmware step** (`Step.can_stop=False`, `UpdateRunner.can_stop`,
  `MainWindow._on_step_started()`): Ctrl-C would kill fwupdmgr while the
  daemon went on flashing, and the window would report a cancel.
  **The restart offer goes by the steps that finished**, from
  `UpdateRunner.succeeded` (`Step.kind`), not by the run as a whole, so a
  firmware refusal on battery at the end keeps the offer a finished system
  update earned. For firmware it uses `_run_firmware_reboot`, taken from the
  list when the run started; `needs-shutdown` counts as `needs-reboot`.
  Accepted: if fwupdmgr installed nothing (the user answered "n", or exit 2)
  the offer still appears, and it is not yet measured whether `get-updates`
  keeps listing a device whose new firmware waits for the restart. A failed
  firmware check keeps the list an earlier one found.
* **`terminal.py`** is a real terminal: `pty_session.py` runs the child on a PTY
  wired to a `QSocketNotifier`; `_Screen` subclasses `pyte.Screen` to keep a
  scrollback deque. `runner.py` drives a queue of steps (zypper dup → flatpak
  system → flatpak user) through a single `TerminalWidget`, stopping on the
  first non-zero exit.
* **`progress.py`** (Qt-free) reads zypper's package counters out of the
  update's terminal output for the progress row under the window's buttons
  (`MainWindow._run_box`, fed by `UpdateRunner.progressChanged`). Downloads put
  `(12/345),` at the right of the line (`src/callbacks/repo.h`, `fillsRhs`; it
  can wrap onto a line of its own), installs and removals start the line with
  `( 12/345) ` (`rpm.h`, the untranslated `"(%*u/%u) "`). Only the counters
  are read, never the translated words around them. Before both, libzypp 17.38
  downloads every package in parallel and draws **one preload bar**
  (`CommitPreloadReportReceiver`, `src/callbacks/media.h`):
  `Preloading Packages: [ (29.2 MiB / 33.6 MiB) (29.2 MiB/s)] ....<87%>===[|]`,
  then lists the packages again as `Retrieving: … (n/N),`, all at once, from
  what it fetched. `_PRELOAD` reads it by the pair of sizes either side of a
  slash, not by its words and not by `<87%>`, which a narrow line drops; the
  preload fills the download half of the bar and the text says "downloading
  packages". Missing that pair is what left a 12-second moving bar at the start
  of every update in the 2026-10-05 screencast. Downloads and installs count
  together, an installed package counts as downloaded (one already on disk
  prints no download line), and the bar never goes backwards. **The zypper
  step is one bar, never a moving one**: empty while getting ready, counted
  work fills it to `COUNTED_UPTO` (95%), and after the last package
  ("finishing off": scripts, the closing snapshot, `zypper clean`, none of
  them counted) `finishing_permille()` moves it on by the clock towards
  `CREEP_TO` (99%), slowing as it goes, driven by `UpdateRunner._creep`. That
  creep is time, not measurement, chosen because a still bar for half a minute
  looked stuck. Only the zypper step is read (`Step.counts_packages`); Flatpak
  steps keep a moving bar and their label, and so does Stop update ("Stopping the
  update"). Checks keep the small bar beside "Check now". The formats come
  from zypper's source for 1.14.101, not from a captured run, and
  `tests/test_progress.py` says so: the first real update is the test of them.
* **Window layout** (`mainwindow.py`). The update list has columns Package /
  Installed / New; `_package_label()` adds the architecture only when it is
  unusual, and `_add_package_rows()` adds kind headings (`_KIND_TITLES`) only
  when kinds are mixed, removals first. The System and Flatpak tickboxes sit on
  the group rows (`_GroupToggle`), which keeps `_chk_system`/`_chk_flatpak`
  behaving like the QCheckBoxes they replaced. An empty list is replaced by the
  mark and one line (`_list_stack`, `_empty_list_text()`), and the list is
  hidden during a run (`_set_running`) so the terminal has the window. There is
  no menu bar or status bar: a hamburger `QToolButton` (`_menu_btn`, Alt+M opens
  it) holds the menu, and `_statusbar()` writes to `_note`, a label beside the
  buttons, cleared after 8 s. `_state_mark` (`_MARK_SIZE`) shows the app's mark
  beside the headline, drawn by `_refresh_marks()` from `_tray_state()`, which
  `_emit_state()` also uses, so window and tray cannot disagree. The orange
  banner's text is `#232629` (5.4:1 against the orange; white measured 2.8:1),
  set with an explicit `#banner QLabel` rule because the `#banner` rule did not
  reach the label; the new-version notice is `#1d63d1`.
* **`app.py`** owns the `QApplication`, single-instance `QLocalServer`, tray,
  window, and `PrivilegedRunner`. `MainWindow.stateChanged` → `TrayIcon`.
  **The desktop notification counts every kind of update.** It used to be
  decided from the status file alone, which carries only the system's
  packages, so Flatpak updates never notified, and the scheduled check
  refreshed neither Flatpak nor firmware. Now `_reload_status()` applies the
  file and calls `MainWindow.refresh_extras()`, which re-runs the Flatpak and
  firmware checks unless they started within `_EXTRAS_FRESH_FOR` (300 s), the
  case for every check the window started itself; and the window emits
  `updatesCounted(total)` from `_report_count()` only once every part is back
  (no check, Flatpak or firmware job running, Flatpak checked at least once,
  firmware too unless it is switched off). `_on_updates_counted()` applies
  `_should_notify()` to that, so one check gives one notification with the
  whole count. The first count after start-up is the baseline
  (`_last_total` = -1), so nothing pops up at login for updates already
  known; when the launch check lands after the first Flatpak and firmware
  answers, packages it newly finds still notify, otherwise they become part
  of the baseline.
* **`packagekit.py`** (Qt-free) reads `/run/zypp.pid` and waits on it. Measured
  behaviour, not assumed: packagekitd takes the lock when a transaction starts
  and releases it the instant that transaction ends (15-30s for a refresh); an
  idle daemon does **not** hold it, even though it lives on for
  `ShutdownTimeout`. So **asking it to quit is useless and is not implemented**
  — `SuggestDaemonQuit` returns success immediately but is ignored while any
  transaction is listed, which is exactly when the lock is held; and
  `Transaction.Cancel` needs `cancel-foreign`, which is `auth_admin_keep` even
  for an active session, so it would raise a password prompt to save seconds.
  `wait_for_lock()` waits for two holders and no others. PackageKit, per above;
  and **our own helpers**, via `holder_is_ours()`. That second one exists
  because both helpers shell out, so what lands in the pid file is a plain
  `zypper` and there is nothing in it to say whose — the answer is only in the
  ancestry, so `holder_is_ours()` walks `PPid` (from `/proc/<pid>/status`, not
  `stat`, whose second field can contain spaces) up to four hops looking for a
  helper path as a **whole token** of an ancestor's `cmdline`; a shebang gives
  `/usr/bin/python3\0/usr/libexec/tumbleweed-updater/check\0`, and pkexec and
  the systemd unit both leave the helper as zypper's direct parent, so one hop
  is the real case. A stranger's `zypper` still returns at once, because it can
  hold the lock for many minutes. `describe_holder()` knows the same thing, so
  the terminal says "this application's own update check is using the package
  system" instead of naming a pid that turns out to be ours.
  libzypp **truncates** the pid file rather than unlinking it, so "free" means
  missing, empty, unparseable, or a pid with no `/proc` entry. Match on
  `/proc/<pid>/cmdline`, never `comm`: libzypp renames packagekitd's main
  thread to `Zypp-main`, so `pgrep packagekitd` finds nothing. **Both helpers
  always wait**, and neither takes an option saying otherwise. It used to be a
  Settings toggle and a `--no-wait-for-packagekit` flag on each; there was
  never a case for switching it off (PackageKit's transactions are short, the
  alternative is a hard failure, and nothing is cancelled or killed), and the
  scheduled check could not read the preference anyway, running as root from a
  timer with no session. `helper/check` refuses every argument except
  `--allow-slow-mirrors` (see `mirrorspeed.py`), alone.
  `helper/check` puts `still_locked` into `ZypperResult.locked`, which
  `statusfile` carries to the GUI so `MainWindow._render()` can give the orange
  banner its "Wait for it and retry" button (`workers.LockWaiter` keeps the poll
  off the UI thread, and passes `workers.our_helpers()` as `ours=` so a lock
  held by the timer's own check is waited for rather than reported as
  "held by zypper (pid N)"). The retry loop (5 attempts, 10s apart) is the real fix for
  the failure this was built for; not running the notifier at all is the better
  one.
  **Two of our own jobs must never race for the lock**, which they used to.
  Pressing "Update now" during a check started a second job wanting the same
  lock; the check lost, spent 40s on its retries, and replaced the window's
  list of updates with an orange bar naming our own zypper's pid. Three things
  now stop it, one per direction plus one for the damage.
  `MainWindow._update_buttons()` greys the update button on
  `_busy_with_the_package_system()` (check, repos **or** runner) rather than on
  the runner alone, `_set_busy()` calls it so the state changes the moment a
  check starts, and `_on_update_clicked()` asks the same question again on the
  way in, because the button is not the only route (the tray menu, and a click
  already in flight). `helper/run-update` passes the check helper's path as
  `wait_for_lock(ours=…)`, since the systemd timer's check is invisible to the
  GUI. And `helper/check` **exits without writing** when `holder_is_ours()`
  says our own upgrade has the lock: a check during a `dup` tells the user
  nothing, and `MainWindow._on_run_finished()` starts a fresh one the moment
  the upgrade ends. Both helpers list the installed path *and* the bare
  `paths.HELPER_*` constant, since one side may be running from a checkout.
  Residual, accepted: an upgrade asking for the lock while a check is between
  retries still takes it, and that check still fails — which is what the next
  paragraph is for.
  A check that failed **on the lock** no longer throws away the list it could
  not replace. `MainWindow._lost_the_lock()` spots `locked` + an error + no
  packages arriving over a list the window already has, and
  `apply_zypper_status()` keeps the old result with only the error and the flag
  taken from the new one — `generated` deliberately untouched, so "Last checked"
  keeps pointing at the check that produced the list. `_render()` and
  `_emit_state()` therefore say "Could not check for updates" / emit
  `TrayState.ERROR` only when `z.error and not z.count`. Any other failed check
  still clears the window, because then the app genuinely does not know. The
  banner's wording for a lock is `_locked_text()`, not `z.error`: zypper's own
  sentence is "System management is locked by the application with pid 38917
  (zypper). Close this application before trying again", which breaks every
  house rule at once and names a pid that is usually ours.
* **`autostart.py`** (Qt-free) owns both this app's own XDG autostart entry and
  the `Hidden=true` override that switches off Plasma's Discover update notifier
  — the only thing on a stock Plasma install that wakes PackageKit. `app.py`
  asks about it once (`_should_ask_about_notifier`, gated on
  `MainWindow.firstShown` so a `--tray` start does not pop a modal over an empty
  desktop) and `settingsdialog.py` exposes it; the tickbox reads the override
  **from disk**, not `QSettings`, since the user can also flip it in System
  Settings. `notifier_pids()` matches the basename of `argv[0]` for our own uid
  only: `pgrep -f` would match an editor with the source open, and
  `/proc/<pid>/comm` truncates to 15 characters. SIGTERM only — Plasma's
  generated unit has `Restart=no`, and the override covers the next login anyway.
  Masking `packagekit.service` was considered and rejected: it breaks Discover's
  install/remove/repositories and `packagekit-offline-update.service`.
* **`repos.py`** (Qt-free) is zypper's software sources: `list_repos()` parses
  `zypper --xmlout repos --details` (which needs **no root**, so the GUI calls it
  directly), `set_enabled()` wraps `zypper modifyrepo --disable/--enable`, and
  `failed_aliases()` mines a failed `zypper refresh` for the sources it could
  not reach. There is no machine-readable refresh output, so that last one
  matches the `[alias|url]` token zypper prints, which is the same in every
  language — the "Skipping repository 'VLC'" line carries the translated
  *display name*, not the alias. Every alias it yields is checked against the
  real source list before anything acts on it.
  **A source that cannot be reached is got past by the order of two commands,
  not by changing anything.** Measured on this machine against a VLC repo that
  had been down for days: `zypper dup` refuses to run when a repository fails
  to refresh **during its own run** — "dist-upgrade … must not continue if
  enabled repositories fail to refresh … If a failing repository is actually
  not needed, it must be disabled", exit 4 — and it prints that paragraph even
  though the metadata for the missing source is still on disk and perfectly
  usable. So `helper/run-update` refreshes first itself and then, if anything
  came back unreachable, runs `zypper --no-refresh dup` (`_upgrade(...,
  no_refresh=True)`; `--no-refresh` is global, so it goes before `dup`).
  Everything reachable was refreshed seconds earlier, the missing source is
  covered by what is on disk, and there is no failed refresh in the dup's own
  run for it to refuse over. `helper/check` has been proving this works all
  along: `_refresh()` then `sources.check_zypper()`, which is `--no-refresh`,
  is where the window's package list comes from while VLC is unreachable.
  **Switching the unreachable source off is never the answer**, and two
  versions of that idea have now been removed. A source zypper has no usable
  details for is already equivalent to a disabled one, so disabling it cannot
  be what unblocks anything — it can only orphan what was installed from it.
  Measured: switching off the VLC source orphaned all 18 of its packages,
  including VideoLAN's own `libavcodec62`/`libavutil60`/`libswscale9`, which
  openSUSE also ships under a different vendor; the solver then raised a
  question per orphan, `--non-interactive` answered none, and nothing at all
  was computed. That is what `sources.parse_zypper_dup_xml()` turns into
  `needs_decision` (triggered by a `<prompt>` with no `<install-summary>`:
  the element name is not translated, its text is; see Update options for
  what the window does with it). So neither
  `run-update --without-unreachable` nor the older "switch it off for good"
  button exists any more, and nothing writes to
  `SettingsStore.disabled_sources()` — that list and
  `_on_switch_source_back_on()` are kept only as the way back for anyone who
  pressed the old button. `_split_own_options()` strips this helper's own flags
  off the front, and only off the front, so a later `--cleanup` is still
  refused by `dupargs`; `--without-unreachable` now fails that allow-list like
  any other unknown option.
  `_stopped_by()` covers the one case left: the dup failed even with
  `--no-refresh`, which means the details on disk have gone stale too and no
  button will fix it, so it names the source and says it needs replacing or
  removing.
  `helper/check` records the failures in `ZypperResult.failed_repos` even when
  the dry run still found packages.
  `MainWindow._render_banner()` turns the failures into plain
  language: "software source", never "repository", and the display name, never
  the alias. **For an unreachable source it offers nothing to press** beyond the
  deferral, because there is nothing left to decide. `SettingsStore.note_unreachable_sources()` /
  `unreachable_since()` remember the day each source first failed (written from
  `apply_zypper_status()`, forgotten the moment a check reaches it again), and
  past `_STALE_SOURCE_DAYS` = 3 the last sentence of `_missing_sources_text()`
  stops saying "try again tomorrow" and starts saying how long the source has
  been gone and that it wants a working address, or removing, in YaST →
  Software Repositories. When the check worked nothing out *and* a source was
  unreachable *and* the lock was not the problem (`stuck` in `_render_banner()`),
  `_stuck_sources_text()` replaces the raw error with the same advice — that is
  the situation the update genuinely cannot get itself past.
  **Putting the check off** (`_banner_btn_alt`, "Remind me tomorrow", and
  `_banner_btn_week`, "Remind me in a week"). The banner has no other button
  for either case below, because there is nothing left to decide: the source
  is usually somebody else's server having a bad afternoon, and the solver's
  question can only be answered in the terminal. The two buttons are shown and
  hidden together by `_show_banner(put_off=<reason>)`, and `_put_off(days,
  reason)` stores the date through `SettingsStore.set_deferred_until()`. The
  **reason** is stored beside it, in `check/deferredFor`, and there are two:
  `DEFER_SOURCES` (a source is unreachable; offered with
  `_missing_sources_text()`) and `DEFER_QUESTION` (the check stopped at the
  solver's question, `needs_decision`, and is not `_is_stuck()`; offered with
  `NEEDS_A_DECISION` plus `_PUT_OFF_A_QUESTION`). `deferred_for()` reads a
  config from before reasons existed as `DEFER_SOURCES`, since that was the
  only thing that could be put off; clearing or expiring the date removes both
  keys. While a deferral is in force the headline reads "Next reminder on
  dd/mm/yyyy", `_emit_state()` emits `TrayState.IDLE` so the icon stops
  looking like there is something to attend to, `app._should_notify()` stays
  quiet, and the banner shrinks to one line with no buttons
  (`_deferred_sources_text()`, or `_DEFERRED_QUESTION`). **A question is hidden
  only by a deferral made for a question** (`_question_put_off()`): one made
  for a source says nothing about a question that has turned up since. The
  stuck case and a failed check are never hidden, and neither is the Update
  button, which stays live (`_system_update_possible()`), so a question put off
  is a choice not to be nagged, not a way to lose the only place it can be
  answered. This exists for 2026-10-23, when Tumbleweed published Qt 6.12
  before the rebuilt Kdenlive and FreeCAD: the dry run stopped at a question
  that only time would answer, and nothing could quieten it.
  **Lifting is per reason**, in `apply_zypper_status()`. A check with no error
  ends a `DEFER_QUESTION` deferral when `needs_decision` is false, and a
  `DEFER_SOURCES` one when `failed_repos` is empty; a check that failed
  outright learnt nothing and ends nothing. It is per reason because a week
  put off for a question must not go on hiding real updates because some
  other source failed one night, nor a day put off for a source end because a
  question turned up. A lifted deferral gets the normal notification, because
  `app._reload_status()` applies the status before `_should_notify()` reads the
  deferral. Two more things end it. Every route that **asks** for a check
  clears it through `_on_check_clicked()` → `_start_check(clear_deferral=True)`:
  "Check now" in the window and the tray, the re-check after a run, the lock
  wait and a source change. The check when the app starts does not, because
  nobody asked for it: `app.py` calls `MainWindow.trigger_launch_check()` →
  `_start_check(clear_deferral=False)`, since the app starts at every login and
  would otherwise undo a week put off the next morning. Last, the date
  arriving, which `deferred_until()` notices and tidies away on the next read.
  Everything else the banner says is unaffected: a failed check, a held lock
  and a missing snapshot plugin are real problems, not what was put off.
  The pair is what `_update_banner_button()` does **not** grey out while the
  package system is busy, since all they write is a date in this user's
  preferences.
  The banner itself is **not orange** for an unreachable source
  (`_BANNER_STYLES["plain"]`): one rule, orange for something wrong with this
  computer, the window's own text for everything else. `_render_banner()` sets
  `problem` for a failed check (including the stuck case above), a held lock
  and a missing snapshot plugin, and deliberately not for an unreachable source
  the update can get past, or a source the user switched off themselves.
  **Failures of our own jobs are state, not a one-off banner.** Because
  `_render_banner()` rebuilds the whole banner from the status on every
  render, a message set directly with `_show_banner()` is wiped by the next
  render — which is how a failed pkexec check lost its message on the very next
  line, and a failed run lost its own when the re-check after it came back.
  So `_check_failure` (cleared by the next successful check) and `_run_failure`
  (cleared when a run starts or the log is reset) live on the window and
  `_render_banner()` puts them first, orange. `_run_failure` also stops
  `closeEvent()` clearing the log on "on_close", since a failed run keeps its
  log whatever `RESET_AFTER_UPDATE` says.
  The primary banner button — "Wait for it and retry", "Switch X back on", and,
  for `needs_decision`, "Update now…" (`_on_update_clicked`, since the terminal
  is where the question is answered) — is greyed out (`MainWindow._update_banner_button()`) while a
  check, an update or another source change is running: a check starts by
  itself as soon as an update finishes and holds zypp's lock for half a minute,
  and `zypper modifyrepo` arriving in that window came back with zypper's own
  "Close this application before trying again", which reads as the app being
  broken. `repos.set_enabled()` replaces that message for exit 7 anyway, since
  the systemd timer's check can hold the lock without the GUI knowing.
  `run-update` captures the refresh output through a **PTY**, not a pipe: on a
  pipe zypper drops its colour and a prompt with no trailing newline (the GPG
  key question) would sit unseen while the app looked hung.
* **`snapshots.py`** is pure/stdlib-only (no Qt), parsing `snapper --jsonout
  list` (which nests snapshots under the config name, e.g. `{"root": [...]}`,
  and uses hyphenated keys like `pre-number`) and `snapper status <n1>..<n2>`
  (plain `"<code> <path>"` lines — `status` has no JSON mode). The helpers are
  the only way to reach it: even listing needs root, since `snapper list`
  refuses to run as a normal user. Reading (`helper/snapshots`: list, status)
  and changing (`helper/snapshots-manage`: rollback, delete) are deliberately
  **two helpers under two polkit actions** — see the privilege model below.
  `snapshotsdialog.py` (Menu → Snapshots…) drives both on demand via
  `PrivilegedRunner.run_snapshots()`/`snapshotsFinished`, which routes to the
  right helper by the action word — there is no background polling or
  status-file entry for this, unlike `check`.

### Privilege model (important)

* `zypper dup --dry-run` **requires root even for a dry run**, so the GUI can
  never compute the update list itself — that is `helper/check`'s job.
* Elevation is `pkexec <helper>` matched to a **custom polkit action** by the
  `org.freedesktop.policykit.exec.path` annotation in
  `data/org.opensuse.tumbleweedupdater.policy`. `check` is passwordless for an
  active local session (`<allow_active>yes</allow_active>`, it changes nothing);
  `run-update`, `set-interval` and `snapshots` need admin auth
  (`auth_admin_keep`) — `snapshots` needs it even just to list, since
  `snapper list` itself refuses to run as a normal user. `snapshots-manage`
  (rollback/delete) is plain `auth_admin` on purpose: `_keep` caches the
  authorisation for minutes, and the cached listing must not be reusable to
  destroy a snapshot. For the same reason the helpers validate their own
  arguments (`set-interval` against `intervals.py`, `run-update` against
  `dupargs.py`, both snapshot helpers against `int()`): the
  `exec.path` annotation pins the program, never its argv. `check` used to be
  the one helper that changed a source without its own polkit action, putting
  back one an interrupted `run-update` had left off; no helper switches a
  source off any more, so nothing changes a source outside `helper/repos`.
* `snapshots-manage` and `repos` are both plain `auth_admin`. For `repos` the
  reason is the `check` action above: it costs an active local session no
  authentication at all, so a source change must not be able to ride anything
  cached. Reading the source list is not a helper at all — `zypper repos` works
  unprivileged.
* `pkexec` refuses to run a helper that is not **root-owned and not
  world-writable**. That means the `pkexec` paths only work after
  `make install`; from a bare checkout the UI runs but "Check now" / "Update
  now" / "Snapshots…" will fail. `paths.resolve_helper()` prefers the
  installed copy and falls back to `helper/` for the UI-only case.
* **pkexec's exit code does not say what went wrong.** It exits 126 only for a
  dismissed password window and 127 for everything else: a wrong password or
  a password window that crashed ("Not authorized"), no agent in the session
  ("No authentication agent found"), polkitd not running ("Error getting
  authority"), and a program that is not there ("Cannot run program"). Only
  the last one is a missing part of this app, and treating every 127 as one
  sent a user on a half-upgraded laptop off to reinstall a package that was
  fine. `privileged._explain_exit()` matches those stderr lines
  (`_PKEXEC_LINES`; pkexec prints them untranslated, checked in polkit 127's
  binary), only for exit 126/127, and anything unmatched goes under details
  rather than defaulting to `HELPER_MISSING`. **pkexec is its own package** on
  Tumbleweed, apart from `polkit`, and nothing else requires it (only
  `gvfs-backends` recommends it), hence `Requires: pkexec` in the spec and
  `PKEXEC_MISSING` when `QProcess` reports `FailedToStart`.
* **The system-wide Flatpak step goes through `run-update --flatpak`, not
  through Flatpak's own polkit.** Measured on 25/10/2026: openSUSE's
  `polkit-default-privs` (`/usr/etc/polkit-default-privs/profiles/standard`)
  makes every Flatpak update action `auth_admin_keep` (update-remote,
  metadata-update, appstream-update, runtime-update, app-update), each is a
  separate polkit action, and a plain `flatpak update` as the user brought up
  one password window per action. Flatpak's own
  `/usr/share/polkit-1/rules.d/60-org.freedesktop.Flatpak.rules` lets only
  `wheel` in without a password, and openSUSE leaves `wheel` empty (sudo has
  `Defaults targetpw`, and polkit's `50-default.rules` has
  `_suse_admin_groups = []`). So the step runs `pkexec
  /usr/libexec/tumbleweed-updater/run-update --flatpak [-y]`, and as root
  there is one polkit check, under the app's own `update` action. pkexec's
  subject is its parent process, the GUI (`pty_session` does `pty.fork()` and
  then execs), so the password typed for the zypper step covers the Flatpak
  step. Not yet measured: a zypper step that outlasts polkit's keep period may
  ask once more. The helper takes `--flatpak` only as the very first argument
  (`--cleanup --flatpak` is refused by `dupargs`), allows `--cleanup` then
  `-y`, in that order, and nothing else, passes `--system` explicitly because root's plain `flatpak update`
  would also update root's own per-user installation, defaults `XDG_DATA_DIRS`
  because pkexec clears it and Flatpak warns otherwise, and does not wait for
  zypp's lock in this mode, since Flatpak does not use it.
  **"Free up disk space after updating" covers Flatpak too** (idea from
  OneUp): with `Prefs.cleanup_after_update` the system step gets
  `--flatpak --cleanup` and the helper follows a successful update with
  `flatpak uninstall --system --unused`, and `build_queue()` adds a last step,
  `flatpak --user uninstall --unused`. Both are tidying, like `zypper clean`,
  so neither decides whether the run worked: the helper returns 0 whatever
  the uninstall says, and the user's step is `Step.best_effort`, whose failure
  `_step_done()` notes in the terminal and passes over (a Stop still stops
  the run, whatever exit code the step picks on Ctrl-C: the guard is
  `_cancelling`, not the sign of the code). Flatpak keeps runtimes installed on purpose (it pins them), and
  with nothing to remove prints "Nothing unused to uninstall" and exits 0
  (measured, Flatpak 1.18.6).
* The pre/post Btrfs snapshots around `zypper dup` itself are **not** taken
  here — `zypper dup` triggers `snapper-zypp-plugin` for those. `helper/check`
  only reports whether that plugin is installed; the window shows a warning
  banner if it is not. Browsing/rolling back/deleting the resulting snapshots
  *is* handled here, via `helper/snapshots` (see `snapshots.py` above).

### Packaging

`packaging/install.sh` is the single source of truth for install layout;
`Makefile` mirrors it and `packaging/tumbleweed-updater.spec`'s `%install`
just calls it (`DESTDIR=… PREFIX=… SITELIB=… sh packaging/install.sh`). All
three plus `paths.py` must agree on every location. `packaging/build-rpm.sh`
rolls the `.tar.xz`, runs `rpmbuild -bb`, and copies the result to `dist/`;
`packaging/make-repo.sh` (called by `release.yml`) turns `dist/*.rpm` into the
zypper repository published on GitHub Pages, signed when `GPG_PRIVATE_KEY` is set.
`packaging/release.sh <version> <note>` bumps the version in all three places
(`__init__.py`, `pyproject.toml`, spec `Version:`) + changelog, then commits,
tags `v<version>` and pushes — the `release.yml` workflow does the rest. Layout: Python package →
`%{python3_sitelib}`; helpers → `/usr/libexec/tumbleweed-updater/`; plus the
polkit policy, the systemd `check` service/timer + `system-preset` (enables the
timer on install), hicolor SVG icons, a second icon copy under
`/usr/share/tumbleweed-updater/` (found by `resources.py`), and the `.desktop`
file. Dependencies (`python3-pyside6`, `python3-pyte`, `polkit`, …) are declared
as RPM `Requires:` — they are not auto-detected since nothing ships dist-info.

### Promo video

`promo/` is a 45 s promotional video, not part of the app: a web page
(`promo/scene/`) whose every frame is a function of time, rendered by
`node promo/render.mjs` through headless Chromium and ffmpeg (no npm
packages). `scene/timeline.js` is the one clock both the picture and the
Web Audio score read. It reads the mark from `data/icons/styles/tumbleweed.svg`
and mirrors the app's real strings, so check it if those change. Output goes
to `promo/out/` (gitignored) and `build-rpm.sh` excludes the whole folder from
the source tarball. See `promo/README.md`.

## Conventions

* GUI modules may import Qt freely; `sources.py`, `statusfile.py`,
  `intervals.py`, `dupargs.py`, `paths.py`, `snapshots.py`, `packagekit.py`,
  `autostart.py`, `repos.py`, `progress.py`, `mirrorspeed.py`,
  `termthemes.py`, `konsole.py` must stay Qt-free (imported by the root helpers, by both the dialog and
  `app.py`, or kept so to be testable without a display).
* Anything the user reads about a failure is written for someone who has never
  heard of a repository: no "repository", "metadata", "refresh" or exit codes
  in a banner or a dialog. zypper's own words stay untouched in the terminal
  underneath, which is the record of what actually happened. Where there is no
  terminal, the window shows a plain sentence of its own and keeps the other
  program's words as details: `dialogs.show_failure()` puts them under "Show
  Details…", and the banner puts them in its tooltip. `privileged.is_plain()`
  decides which messages are already plain enough to show as they are (the
  `privileged` constants, `repos.LOCKED_MESSAGE`, `intervals.FAILURES`).
  Questions go through `dialogs.ask()`, whose buttons are named for what they
  do rather than Yes and No. The `plain-words` skill checks new wording.
* User preferences → `settings.py` (`Prefs` dataclass + `QSettings`). Anything
  system-wide (the timer cadence) is applied by a helper, never written directly
  by the GUI. `MainWindow.open_settings()` re-reads `Prefs` after the dialog
  closes, turns them into one `termthemes.Appearance` with
  `settings.appearance_from_prefs()`, and pushes that into
  `TerminalWidget.apply_appearance()` (which reflows the pyte grid for the new
  font metrics). The update list does not take it: it uses the system theme and
  fonts, and only the terminal follows the user's terminal appearance.
* **Terminal themes** (`termthemes.py`, `konsole.py`). A theme is a
  background, a text colour and the 16 ANSI colours, by pyte's names
  (`ANSI_NAMES`; "brown" is yellow); `TerminalWidget` looks them up per widget
  rather than in a module-wide table. `THEMES` is the list order after "Same
  as Konsole": Tumbleweed (the default, and what Reset gives), Ubuntu (the
  terminal Ubuntu 24.04 ships: Yaru's `#300A24` background and white text,
  GNOME Terminal's default 16 colours, which Ubuntu does not patch), Breeze (the 16
  colours the terminal had before themes), Gruvbox, Nord, Solarized Light.
  `Prefs.term_theme` is one of those, `konsole` or `custom`; for `custom`,
  `term_bg`/`term_fg` are the user's and `term_palette` names whose other 16
  colours go with them. Changing a colour button in Settings turns the theme
  into Custom. A config from before themes migrates in
  `SettingsStore._load_theme()`: the old default colours become Tumbleweed,
  anything else becomes Custom on Breeze, so it looks exactly as it did.
  **"Same as Konsole"** copies colours *and* font from Konsole's default
  profile: `konsolerc` → `DefaultProfile` → the `.profile` in
  `$XDG_DATA_HOME/konsole` then `$XDG_DATA_DIRS/konsole` (following `Parent`)
  → `ColorScheme` → `<name>.colorscheme`. KDE files are read by
  `konsole._read_ini()`, not configparser, which refuses this machine's
  `konsolerc` because it starts with a key before any section. Konsole
  26.08's own schemes are compiled into `libkonsoleprivate`, not installed as
  files, so a profile naming one cannot be read: Breeze and SolarizedLight map
  to the themes here, anything else shows Breeze and says so (`note`, in the
  theme list's tooltip). While Konsole is chosen the font rows show Konsole's
  font, greyed, and Save keeps the user's own. The window follows Konsole while
  it runs: `MainWindow._watch_konsole()` watches the folders (Konsole saves by
  rename, so files would be missed) only while the theme or palette is
  Konsole, and `_follow_konsole()` re-reads a second after a change settles.
