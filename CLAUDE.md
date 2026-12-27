# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Read the design note first

The reasons, measurements and user decisions are in `docs/design/`. Before
changing a part, read its note. When the change alters something a note or this
file says, update it in the same piece of work.

| Note | Subjects |
|---|---|
| [icons.md](docs/design/icons.md) | tray, window and launcher icons, the KWin transparency fault |
| [updating.md](docs/design/updating.md) | `zypper dup` options, solver questions in the terminal, stopping, PAGER, Flatpak and firmware steps, restart, terminal, saved logs, progress bar |
| [checking.md](docs/design/checking.md) | status file, package lock, slow servers, unreachable sources, deferral, notifications |
| [choices.md](docs/design/choices.md) | conflicts between packages, every question an update can ask, what is recommended and why |
| [window.md](docs/design/window.md) | module split, layout, update screen, banner, Settings, terminal themes |
| [privileges.md](docs/design/privileges.md) | polkit actions, pkexec, snapshots |
| [cleanup.md](docs/design/cleanup.md) | the Clean up window: finding, sorting and removing unneeded and orphaned packages |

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

Two halves that talk through one JSON file, not D-Bus:

```
GUI (user)                          privileged helpers (root, via pkexec)
─────────────────────────────       ─────────────────────────────────────
tray.py   TrayIcon                  helper/check       zypper refresh + dry-run
mainwindow.py  window + list        helper/run-update  dup, system Flatpaks, firmware
terminal.py + pty_session.py        helper/set-interval systemd timer drop-in
runner.py  command queue            helper/snapshots   list/compare via snapper
updatescreen.py  steps, choices     helper/snapshots-manage
                    │                              rollback/delete via snapper
                    │                           helper/repos       switch a source
                    │                              on/off (old button's way back)
                    │                           helper/remove-unneeded  zypper rm
                    │  writes                    │
                    └── reads ── /run/tumbleweed-updater/status.json ──┘
                                 plan.json: what the update about to run will do
```

| Module | What it does | Note |
|---|---|---|
| `app.py` | Owns the `QApplication`, single-instance `QLocalServer`, tray, window and `PrivilegedRunner`; `MainWindow.stateChanged` drives the tray; decides notifications. | [checking](docs/design/checking.md) |
| `mainwindow.py` | The window and its behaviour. | [window](docs/design/window.md) |
| `wording.py` | Headlines, banner sentences and the terminal's introduction. | [window](docs/design/window.md) |
| `banner.py`, `bannerbox.py` | `decide(Facts)` returns a `Banner`; `BannerBox` draws it. | [window](docs/design/window.md) |
| `updatelist.py` | Rows of the update list and the group tickboxes. | [window](docs/design/window.md) |
| `updatescreen.py` | The update screen: follows the runner, keeps the state and the user's answer. | [window](docs/design/window.md) |
| `runscreen.py`, `runview.py` | What that screen shows (steps, list, headlines), and the widgets that draw it. | [window](docs/design/window.md) |
| `clash.py` | Works out both answers to a conflict, remove or keep, with dry runs. | [choices](docs/design/choices.md) |
| `choices.py` | The recommended answer to a conflict or a question, and the words for it. | [choices](docs/design/choices.md) |
| `questions.py` | Recognises a question of zypper, Flatpak or fwupdmgr by its shape, in any language. | [choices](docs/design/choices.md) |
| `settings.py`, `settingsdialog.py` | `Prefs` and `QSettings`; the dialog has Checking, Updating and Appearance tabs. | [window](docs/design/window.md) |
| `termthemes.py`, `konsole.py` | Terminal themes, including "Same as Konsole". | [window](docs/design/window.md) |
| `tray.py`, `icons.py` | Tray icon and menu; renders every icon from one SVG per style. | [icons](docs/design/icons.md) |
| `runner.py` | Queue of update steps: zypper, Flatpak (system, user, unused runtimes), firmware. | [updating](docs/design/updating.md) |
| `terminal.py`, `pty_session.py` | A real terminal (`pyte`) running each step on a PTY. | [updating](docs/design/updating.md) |
| `runlog.py` | Saves each update run to a file, the last 20 of which are kept, and adds each clean-up to `removed-packages.log`. | [updating](docs/design/updating.md), [cleanup](docs/design/cleanup.md) |
| `progress.py`, `follow.py` | Read zypper's package counters for the progress bar, and the state of each package. | [updating](docs/design/updating.md) |
| `restart.py` | Whether a restart is waiting: `/run/reboot-needed`, or the boot id for firmware. | [updating](docs/design/updating.md) |
| `dupargs.py` | Allow-list of `zypper dup` options; `SOLVER_FLAGS` are those the check also takes. | [updating](docs/design/updating.md) |
| `sources.py` | Parsers and checks for zypper, Flatpak and firmware. | [checking](docs/design/checking.md) |
| `leftovers.py` | Which packages a conflict would remove are still wanted. | [updating](docs/design/updating.md) |
| `statusfile.py` | The schema between the two halves, including `solver_args`. | [checking](docs/design/checking.md) |
| `intervals.py` | Label to `OnCalendar=` map for the timer. | [checking](docs/design/checking.md) |
| `packagekit.py`, `workers.py` | Waits for zypper's lock; background checks off the UI thread. | [checking](docs/design/checking.md) |
| `mirrorspeed.py` | "Skip slow download servers". | [checking](docs/design/checking.md) |
| `repos.py` | zypper's software sources. | [checking](docs/design/checking.md) |
| `autostart.py` | The app's autostart entry and the switch for Plasma's update notifier. | [checking](docs/design/checking.md) |
| `privileged.py` | Runs the helpers through `pkexec` and explains its failures. | [privileges](docs/design/privileges.md) |
| `snapshots.py`, `snapshotsdialog.py` | List, compare, roll back and delete snapper snapshots. | [privileges](docs/design/privileges.md) |
| `unneeded.py`, `cleanupdialog.py` | Find, sort and remove unneeded and orphaned packages. | [cleanup](docs/design/cleanup.md) |

## Hard rules

Each of these can be broken without a test or an error showing it at once.

### Code and helpers

1. `sources.py`, `statusfile.py`, `intervals.py`, `dupargs.py`, `paths.py`,
   `snapshots.py`, `packagekit.py`, `autostart.py`, `repos.py`, `progress.py`,
   `mirrorspeed.py`, `termthemes.py`, `konsole.py`, `runlog.py`, `restart.py`,
   `leftovers.py`, `unneeded.py`, `clash.py`, `choices.py`, `questions.py`,
   `follow.py`, `runscreen.py` and `wording.py` stay Qt-free. They are
   imported by the root helpers, shared between GUI modules, or kept so to be
   testable without a display. Other GUI modules may import Qt freely.
2. Every helper validates its own arguments. polkit pins the program's path,
   never its argv, and an authorisation can stay cached for minutes.
3. Never pass `-y` to `fwupdmgr`: it also agrees to send a hardware report. It also
   takes a closed terminal for "yes", so `run-update` ends it if the app goes.
4. Never switch an unreachable software source off, or offer to. It orphans
   everything installed from it. `run-update` refreshes first, then runs
   `zypper --no-refresh dup`.
5. `run-update` never kills zypper. zypper runs on a terminal of its own, gets
   one Ctrl-C only, and SIGHUP is ignored so an install outlives the app. Do not
   use `subprocess.call()` for it, and do not offer a second Stop. Its dry runs may
   be ended: they change nothing.
6. `PAGER` is at least four characters (`/usr/bin/cat`), in `helper/run-update`
   and `pty_session.py`. A shorter value crashes zypper after an install.
7. Stop stays greyed out for the firmware step.
8. The restart offer uses `/run/reboot-needed` and the steps that finished, not
   zypper's exit code or the dry run.
9. Do not run two of our own jobs that want zypper's lock at once. Ask
   `_busy_with_the_package_system()` on every route into an update.
10. The speed-test minimum is worked out each time, never fixed.
11. The install layout must agree in four places: `packaging/install.sh`,
    `Makefile`, `packaging/tumbleweed-updater.spec` and `paths.py`.
12. The banner is rebuilt on every render. A message that must last is state on
    the window, passed to `banner.decide()`.
13. `--force-resolution` removes programs without asking. A real update gets it only
    from `run-update --remove=`: the user chose to remove the packages the window
    listed, and a dry run just before the update removes exactly those. Never add it
    to `dupargs.py`. Everything else uses it in dry runs only (`clash.explain()`).
    `clash.vital()` names what may not be removed even then.
14. `remove-unneeded` says yes to zypper only when its summary is the removal of
    exactly the packages asked for. zypper removes whatever uses a package along
    with it, unasked. Do not add `--non-interactive` there.
15. The window answers "Continue?" by itself only while `UpdateRunner.plan_holds` and
    the package lists are those of the plan. Do not read the words of a question,
    which are translated. One that is not recognised goes to the terminal.

### Appearance (the user's decisions)

1. Orange means one thing on the tray icon: there are updates. `CHECKING` has no
   icon of its own. A failed check is a red dot, never orange.
2. No dot on the updates icon. Do not put it back without asking.
3. In the banner, orange means something is wrong with this computer. An
   unreachable source is not orange.
4. An update is shown as "Steps and list", a conflict is answered there, each answer has
   an (i), and the terminal can be shown at any time. After "Hold", the same conflict is
   not raised for a week, but other updates are.
5. The window shows the list, the steps or the terminal, one at a time. The terminal comes
   and goes only when the user presses something, not for a question or at the end of an
   update. The list of packages never scrolls by itself (window.md, sections 3.4 and 3.5).

## Privilege model

1. `zypper dup --dry-run` needs root, so the GUI never computes the update list:
   `helper/check` does, without a password for an active local session.
2. Elevation is `pkexec <helper>`, matched to a custom polkit action by path in
   `data/org.opensuse.tumbleweedupdater.policy`.
3. `run-update`, `set-interval` and `snapshots` are `auth_admin_keep`.
   `snapshots-manage`, `repos` and `remove-unneeded` are plain `auth_admin`, so
   that nothing cached can destroy a snapshot, change a source or remove software.
4. `pkexec` only runs root-owned helpers, so from a bare checkout "Check now",
   "Update now", "Snapshots…" and removing in "Clean up…" fail until `make install`.
5. The pre and post snapshots around an update come from `snapper-zypp-plugin`,
   not from this app.

## Packaging

`packaging/install.sh` is the single source of truth for install layout;
`Makefile` mirrors it and `packaging/tumbleweed-updater.spec`'s `%install`
just calls it (`DESTDIR=… PREFIX=… SITELIB=… sh packaging/install.sh`). All
three plus `paths.py` must agree on every location. `packaging/build-rpm.sh`
rolls the `.tar.xz`, runs `rpmbuild -bb`, and copies the result to `dist/`;
`packaging/make-repo.sh` (called by `release.yml`) turns `dist/*.rpm` into the
zypper repository published on GitHub Pages, signed when `GPG_PRIVATE_KEY` is set.
`packaging/release.sh <version> <note>` bumps the version in all three places
(`__init__.py`, `pyproject.toml`, spec `Version:`) + changelog, then commits,
tags `v<version>` and pushes; the `release.yml` workflow does the rest.
Layout: Python package →
`%{python3_sitelib}`; helpers → `/usr/libexec/tumbleweed-updater/`; plus the
polkit policy, the systemd `check` service/timer + `system-preset` (enables the
timer on install), hicolor SVG icons, a second icon copy under
`/usr/share/tumbleweed-updater/` (found by `resources.py`), and the `.desktop`
file. Dependencies (`python3-pyside6`, `python3-pyte`, `polkit`, …) are declared
as RPM `Requires:`. They are not auto-detected since nothing ships dist-info.

## Promo video

`promo/` is a 45 s promotional video, not part of the app: a web page
(`promo/scene/`) whose every frame is a function of time, rendered by
`node promo/render.mjs` through headless Chromium and ffmpeg (no npm
packages). `scene/timeline.js` is the one clock both the picture and the
Web Audio score read. It reads the mark from `data/icons/styles/tumbleweed.svg`
and mirrors the app's real strings, so check it if those change. Output goes
to `promo/out/` (gitignored) and `build-rpm.sh` excludes the whole folder from
the source tarball. See `promo/README.md`.

## Conventions

### Wording shown to the user

1. Anything the user reads about a failure is written for someone who has never
   heard of a repository: no "repository", "metadata", "refresh" or exit codes
   in a banner or a dialog. Say "software source", by its display name.
2. zypper's own words stay untouched in the terminal, which is the record of
   what happened.
3. Where there is no terminal, the window shows a plain sentence of its own and
   keeps the other program's words as details: `dialogs.show_failure()` puts
   them under "Show Details…", and the banner puts them in its tooltip.
   `privileged.is_plain()` decides which messages are already plain enough to
   show as they are (the `privileged` constants, `repos.LOCKED_MESSAGE`,
   `intervals.FAILURES`).
4. Questions go through `dialogs.ask()`, whose buttons are named for what they
   do rather than Yes and No.
5. Conflicts, holds, vendors and dependencies are called by those names, as the table in
   [choices.md](docs/design/choices.md), section 1.1, sets out. "All updates" is everything
   the check found, and "the other updates" are those left when packages are on hold.
6. The `plain-words` skill checks new wording.

### Preferences and tests

1. User preferences live in `settings.py` (`Prefs` dataclass and `QSettings`).
   Anything system-wide, such as the timer cadence, is applied by a helper,
   never written directly by the GUI.
2. Only the terminal follows the user's terminal appearance. The update list
   uses the system theme and fonts.
3. Tests have no network and must not touch this computer's own state; see the
   fixtures in `tests/conftest.py`. It puts stand-ins for zypper, flatpak,
   fwupdmgr and pkexec first on `PATH`; a test once ran the real `fwupdmgr`.
   GitHub's test container has no fonts, so text there is wider than here. A test that
   depends on the width of text has to pass with an empty fontconfig file in
   `FONTCONFIG_FILE` too.
4. `tests/conftest.py` keeps Python's cycle collector off while tests run and
   collects between files. Do not call `gc.collect()` in a test that runs an event
   loop: freeing a runner there deletes its children twice and crashes the suite.
   A lambda that uses `self`, connected to a signal of a child that is deleted with
   `deleteLater()`, does the same without the collector. Connect a method instead, or
   give the object an owner as the app does (`PrivilegedRunner`).
