# Updating

Read this before changing `runner.py`, `helper/run-update`, `terminal.py`,
`pty_session.py`, `progress.py`, `runlog.py`, `restart.py`, `dupargs.py` or
anything about what an update runs. Privileges and polkit are in
[privileges.md](privileges.md), mirror speed and unreachable sources in
[checking.md](checking.md), the questions an update can ask in
[choices.md](choices.md), and the screen that shows it in [window.md](window.md).

## 1 Update options

`settings.dup_args_from_prefs()` turns the update toggles (the Updating tab in
Settings) into `zypper dup` args (`-y --auto-agree-with-licenses`,
`--allow-vendor-change`) plus the free-text field, de-duplicated. There is no
"download everything first" toggle any more: libzypp 17.38 already does that on
its own. With no mode given, `TargetImpl::commit` picks `DownloadInHeaps` for
`/`, and every mode except `DownloadAsNeeded` runs `CommitPackagePreloader`
first ("in heaps" means "pre-loading all packages" until it is finished). So the
old tickbox's `--download in-advance` changed nothing, and
`SettingsStore.save()` removes its `zypper/downloadInAdvance` key. Typed
`--download …` options are still allowed.

`helper/run-update [--cleanup] <args…>` checks every option against `dupargs.py`
first (polkit matches only the helper's path, never its arguments, and the
update action's authorisation stays cached for minutes), runs `zypper clean`
after on `--cleanup`, and maps zypper exit 102/103 (reboot/restart needed) to
success. `runner.py` also treats 0/102/103 as OK. The exit code does not decide
the restart offer (section 7). `wording.introduction()` ends with the exact
command, and the window writes it to the terminal before starting, since the
free-text options field lives in the user's config. The window clears the
terminal itself, before writing the introduction. `UpdateRunner.start()` no
longer does, because that wiped the introduction before anyone could read it.

The same preference, `dup_non_interactive`, also gives both Flatpak steps `-y`
(`UpdateRunner.build_queue(flatpak_yes=…)`, passed from
`MainWindow._start_update()`), so Flatpak stops asking "Proceed with these
changes?". The solver-question override above does not touch it, since that
question is about zypper's solver only. `-y` is zypper's non-interactive mode,
and on a conflict between packages its answer is cancel (`(c): c`, exit 4), not the
first solution; that would be `--force-resolution`, which is not on the
allow-list.

The check works the list out with the options that change which packages zypper
picks (`dupargs.SOLVER_FLAGS`: `--allow-vendor-change`,
`--no-allow-vendor-change`, `--recommends`, `--no-recommends`), so the list in
the window is the update that would really run. The GUI passes them to
`helper/check` (`settings.solver_args_from_prefs()`), which refuses anything
else and any option given twice. A dry run changes nothing, which is why a check
without a password may have them. The status file records them
(`UpdateStatus.solver_args`). The scheduled check cannot read the user's
settings and uses none, so `MainWindow._recheck_with_own_options()` checks
again, once per list, when the recorded options differ from the user's, and only
if this user's session is the active one (`privileged.session_is_active()`).
Changing those options in Settings starts a check at once.

## 2 Questions from the solver

A question from the solver is a state, not an error. The check's dry run is
`--non-interactive`, so a conflict (or programs whose source has gone) stops it at
"Choose from above solutions" with nothing listed.
`sources.parse_zypper_dup_xml()` sets `ZypperResult.needs_decision` for that (a
`<prompt>` with no `<install-summary>`), carried through `statusfile`, and
`MainWindow._system_update_possible()` (`count > 0 or needs_decision`) keeps the
update button, the system tickbox and the tray's "Update now…"
(`TrayState.UPDATES`) live.

The user answers on the update screen ([choices.md](choices.md), section 2). The rest of
this section is about the update that is followed in the terminal, where zypper asks. It
is used for someone who prefers the terminal, and when the answers could not be worked
out. That run goes through `settings.interactive_dup_args()`, dropping
`-y`/`--no-confirm` whatever Settings says, and the terminal intro tells the
user to type a number.

`clash.explain()` works out what the question comes to. It repeats
the dry run with `--force-resolution`, which lets zypper settle the conflict
itself, and stores the resulting list in `ZypperResult.settled`. The list of updates
shows it under "System packages (waiting for your decision)" and does not
count it, since it depends on the answer. `helper/check` does this only when
every software source answered: with one missing, zypper would remove whatever
came from it.

`--force-resolution` is not in `dupargs.py`, because it settles a conflict by removing
programs without asking. A real update gets it only from `run-update --remove=`, after the
user has seen which packages go and a dry run has removed exactly those.

`leftovers.still_wanted()` sorts the packages that would go. A package is a
leftover when all of these are true:

1. It is listed in `/var/lib/zypp/AutoInstalled`, so nobody asked for it by name.
2. No package that stays requires or recommends it. A package that is updated at the
   same time is judged by its new version ([choices.md](choices.md), section 2.7).
3. It was not added to go with another package that stays, as a translation is. Of the 265
   translation packages measured, 262 say so with a `locale(…)` provide, 4 have
   a supplement and 3 have neither, so names ending in `-lang` count as well. A
   translation is a leftover only together with what it translates.
4. It has no entry in the application menu.

Everything else, and everything when rpm gives no answer, counts as wanted.
`wording.question_text()` then has four notices: leftovers only (the banner
offers Update now), something still wanted (the banner advises waiting and
offers only the reminders), a conflict that removes nothing, and
`sources.NEEDS_A_DECISION` when the second dry run failed. The notice says that no
other software uses a leftover and does not call the removal safe, because
ghc-skylighting, for example, also has a command that somebody could use.

Measured on 26 December 2026 with zypper 1.14.103, on copies of the package
database:

1. Snapshot 20261224 had a newer ghc-skylighting-core than the one
   ghc-skylighting and ghc-pandoc were built for. The second dry run removed
   those two, as the "deinstallation of" answers did. It took 0.8s, and the
   rpm queries another 0.8s.
2. With the non-OSS source switched off as well, it also removed Steam, which
   the user had installed.
3. With the openh264 source switched off, it removed mozilla-openh264 and
   downgraded libopenh264-8.
4. Answering "c" at the question and "n" at "Continue?" both gave exit code 4.
   `runner.py` therefore reports exit 4 with no package installed
   (`ZypperProgress.installed_any`) as an update that ended before it installed
   anything (`UpdateRunner.nothing_installed`). After an update that asked the
   question, the banner shows that without orange (`Facts.run_declined`).

`wording._how_to_answer()` explains zypper's solutions in the terminal by how
they begin, and never by number, because zypper numbers them itself and the
order changes. It gives every package name in full, since the window's list is
hidden during an update. The first solution of the conflict above ran to 31 lines,
which pushes that explanation out of sight, so while the question is asked the
banner says why the packages are there, that nothing uses them, and which
solution to choose (`Facts.answering`, `wording.answering_text()`). The user
asked for the reason to be repeated there, since that is where the choice is
made.

Waiting does not help when the user switched the source off, because that is
not a failed refresh and the question is explained as usual. The notice about
something still wanted therefore also says to switch the source back on.

## 3 PAGER

`PAGER` must be at least four characters, which is why it is `/usr/bin/cat` in
both `helper/run-update` and `pty_session.py` (`PAGER` constants,
`tests/test_pager.py`). zypper checks for `less` by taking the last four
characters of `$PAGER`; with `PAGER=cat` it aborted with `std::out_of_range`,
exit 250, at "View the notifications now? y", after every package had installed,
so the run was reported as failed and the Flatpak steps skipped. Measured on
zypper 1.14.101. A user's own shell has `less`, which is why `sudo zypper dup`
never showed it.

## 4 Stopping, and losing the app

`helper/run-update` never kills what it started. zypper runs on a terminal of
its own (`_run_zypper()`, which replaced `_run_teed`), relayed to the GUI's
terminal. The window's Stop button sends Ctrl-C, and the helper passes that one
Ctrl-C to zypper only, so the package being installed finishes; the helper then
starts nothing more. SIGHUP is ignored in the helper and in everything it
starts, so an install outlives the app. Firmware is the exception. fwupdmgr
takes the default answer when its input closes (`fu_console_input_bool()`, read
in fwupd 2.1.10), so left at "Perform operation? [Y|n]" by an app that quit it
would install the firmware. `_run_firmware()` gives it a terminal of its own too
and kills it before that terminal closes. Restoring SIGHUP was tried and does
not work: the kernel sends the hang-up to the session's leader, which is the
helper. Flatpak answers "no" to a closed terminal (`flatpak_yes_no_prompt()`,
read in 1.18.6). SIGTERM is not passed on, since a
shutdown sends every process its own. With nothing running (waiting for the
package lock, say) the helper leaves at once with exit 130. Do not go back to
`subprocess.call()`: it killed zypper 0.25 s after Ctrl-C. The dry runs of `--window` are
the exception. They change nothing, so Ctrl-C may end them, and the helper then starts no
update.

The app's end of a terminal is not inheritable (`pty_session.py`). `pty.fork()`
leaves it so, and "Restart the app" replaces the process in place
(`os.execv`): the new one held the terminal without reading it, there was no
hang-up, and the update froze once its output filled the buffer (measured on
22/12/2026 with a stand-in: after about 18 KB).

The relay ends when zypper ends, not when its terminal closes, because a
service started during an install can hold that terminal open.

The separate terminal has three reasons. First, a terminal sends Ctrl-C to every
process attached, including the rpm that zypper has unpacking a package: with
the terminal shared, the same Ctrl-C also reached rpm and killed it part way
through glibc-locale. Second, the output is needed twice (the refresh output is
read for unreachable sources), and on a plain pipe zypper drops its colour and
progress lines, and a question that ends without a newline (the GPG key
question) would sit unseen while the app looked hung. Third, zypper opens
`/dev/tty` to ask its questions.

Measured on 22/12/2026 in a Tumbleweed container (zypper 1.14.101, libzypp
17.38.16):

1. Ctrl-C during an install: the current package ends with "[done]", zypper
   exits 8 and the rpm database check is clean.
2. The app going away during an install: all 104 packages installed, exit 0.
3. The app going away at a question: exit 4, nothing installed.
4. Ctrl-C at a question or while downloading: exit 105, nothing installed.

A second Ctrl-C makes zypper leave at once, wherever it has got to, so the
window greys Stop after one press (`UpdateRunner.cancel()`,
`MainWindow._runner_cancel()`). Anyone who wants the second one can still press
Ctrl-C in the terminal. `cancel()` also drops the steps still queued. A step
that was too far along to stop and finished is reported as such, and the message
says that the updates after it did not run. Exit codes 105 and 130 are reported
as stopped. `pty_session.py` sets SIGINT back to its default in the child,
because an app started from a script's background job has Ctrl-C ignored and
Stop then did nothing.

The pkexec'd helper runs in its own logind session scope, not the app's cgroup.
Quitting or restarting the app during a run asks first
(`Application._confirm_leaving()`). The system update is the only step measured
to carry on without the app (`UpdateRunner.outlives_the_app`), so nothing is
promised for the others. Closing the window only hides it to the tray.

## 5 Flatpak steps

The system-wide Flatpak step goes through `run-update --flatpak`, not through
Flatpak's own polkit. Measured on 25/10/2026: openSUSE's `polkit-default-privs`
(`/usr/etc/polkit-default-privs/profiles/standard`) makes every Flatpak update
action `auth_admin_keep` (update-remote, metadata-update, appstream-update,
runtime-update, app-update), each is a separate polkit action, and a plain
`flatpak update` as the user brought up one password window per action.
Flatpak's own `/usr/share/polkit-1/rules.d/60-org.freedesktop.Flatpak.rules`
lets only `wheel` in without a password, and openSUSE leaves `wheel` empty (sudo
has `Defaults targetpw`, and polkit's `50-default.rules` has `_suse_admin_groups
= []`). So the step runs `pkexec /usr/libexec/tumbleweed-updater/run-update
--flatpak [-y]`, and as root there is one polkit check, under the app's own
`update` action. pkexec's subject is its parent process, the GUI (`pty_session`
does `pty.fork()` and then execs), so the password typed for the zypper step
covers the Flatpak step. Not yet measured: a zypper step that outlasts polkit's
keep period may ask once more. The helper takes `--flatpak` only as the very
first argument (`--cleanup --flatpak` is refused by `dupargs`), allows
`--cleanup` then `-y`, in that order, and nothing else, passes `--system`
explicitly because root's plain `flatpak update` would also update root's own
per-user installation, defaults `XDG_DATA_DIRS` because pkexec clears it and
Flatpak warns otherwise, and does not wait for zypp's lock in this mode, since
Flatpak does not use it.

"Free up disk space after updating" covers Flatpak too (idea from OneUp): with
`Prefs.cleanup_after_update` the system step gets `--flatpak --cleanup` and the
helper follows a successful update with `flatpak uninstall --system --unused`,
and `build_queue()` adds a last step, `flatpak --user uninstall --unused`. Both
are tidying, like `zypper clean`, so neither decides whether the run worked: the
helper returns 0 whatever the uninstall says, and the user's step is
`Step.best_effort`, whose failure `_step_done()` notes in the terminal and
passes over (a Stop still stops the run, whatever exit code the step picks on
Ctrl-C: the guard is `_cancelling`, not the sign of the code). Flatpak keeps
runtimes installed on purpose (it pins them), and with nothing to remove prints
"Nothing unused to uninstall" and exits 0 (measured, Flatpak 1.18.6).

## 6 Firmware

Firmware (idea from OneUp) goes through fwupd and follows the Flatpak path
exactly: checked by the GUI as the user, not by `helper/check`, so the overnight
timer does not cover it and the status file never carries it
(`UpdateStatus.firmware` exists in memory only). `sources.check_firmware()`
(Qt-free, never raises) runs `fwupdmgr refresh` and then `get-updates --json`,
both with `--no-authenticate` and stdin closed, so a check can never put up a
password window, for instance while another user's session is the active one.
Measured on fwupd 2.1.10, 28/11/2026: openSUSE ships `fwupd-refresh.timer`
disabled, and this app switches off Discover's notifier, so without the refresh
nothing keeps the list current; the refresh downloads only when its copy is over
a day old (the LVFS's `RefreshInterval`) and otherwise answers FwupdError 9
("Metadata is up to date") with exit 2, so running it at the package check's
cadence costs nothing. Never `--force`. Code 9 from `get-updates` means nothing
to do; no `fwupdmgr` means `available=False` and no group. `refresh-remote` is
`auth_admin:auth_admin_keep:yes` in polkit-default-privs, which is why the
active session never needed a password anyway. A failed firmware check shows
nothing: the group just stays empty. The window starts `workers.FirmwareChecker`
beside the Flatpak one from `_start_check()`, and not at all while
`Prefs.include_firmware` is off (no LVFS traffic for someone who said no);
switching it on in Settings starts one at once.

The group is `updatelist.FIRMWARE_GROUP`, "Firmware (the built-in software for
your computer's hardware)", the user's own wording and the one place the word is
explained, with no count after it; rows are device / installed / new, and the
tooltip says when one needs mains power (`require-ac`) or a restart
(`needs-reboot`). Counted in `_visible_total()`, so the headline, the tray and
the desktop notification include it (see [checking.md](checking.md)).

The run's last step is `pkexec run-update --firmware`
(`build_queue(do_firmware=)`), last so a refusal on battery holds up none of the
software, and as root so the zypper step's password covers it instead of fwupd's
own `update-internal` (`auth_admin_keep`). The helper takes `--firmware` only
first and alone and runs `FWUPDMGR_UPDATE`: never `-y`, whatever "Install
without asking me to confirm" says, because `-y` also answers yes to sending a
hardware report to the LVFS. That is about the user's privacy, not a safeguard:
a local caller riding a cached `auth_admin_keep` controls stdin and can answer
fwupdmgr's questions, so the update action now also covers flashing what the
LVFS offers, about the same power `zypper dup` already gives (its polkit message
says so). `--no-reboot-check`, because the window's restart offer is used
instead; exit 2 (nothing left to install) maps to 0. There is no snapshot of
firmware, and the run's introduction says so.

Stop is greyed out for the firmware step (`Step.can_stop=False`,
`UpdateRunner.can_stop`, `MainWindow._on_step_started()`): Ctrl-C would kill
fwupdmgr while the daemon went on flashing, and the window would report a
cancel.

## 7 Restart offer

The restart offer and the restart note do not use zypper's exit code or the dry
run. zypper leaves `/run/reboot-needed` when something it installed needs a
restart (`restart.zypper_wants_restart()`; solve-commit.cc, bsc#1217873). In the
container zypper exited 0, not 102, after installing a kernel, and the file was
there. `/run` is emptied at every start, and the file also covers an update run
in a terminal. Firmware leaves nothing like it, so the app stores the kernel's
boot id in the settings (`SettingsStore.note_restart_needed()`,
`restart_needed()`, `restart.boot_id()`), and the note goes away at the next
start. While a restart is waiting and no run is in progress, the banner and the
tray tooltip say so. Settings chooses between offering the restart and only
mentioning it.

The offer goes by the steps that finished, from `UpdateRunner.succeeded`
(`Step.kind`), not by the run as a whole, so a firmware refusal on battery at
the end keeps the offer a finished system update earned. For firmware it uses
`_run_firmware_reboot`, taken from the list when the run started;
`needs-shutdown` counts as `needs-reboot`. There is no offer if every firmware
question was answered with "n" on the update screen (`UpdateRunner.replies`).
Accepted: after an "n" typed in the terminal, or exit 2, fwupdmgr installed
nothing and the offer still appears. It is not yet measured whether
`get-updates` keeps listing a device whose new firmware waits for the restart.
A failed firmware check keeps the list an earlier one found.

## 8 Terminal and saved logs

`terminal.py` is a real terminal: `pty_session.py` runs the child on a PTY wired
to a `QSocketNotifier`; `_Screen` subclasses `pyte.Screen` to keep a scrollback
deque. `runner.py` drives a queue of steps (zypper dup, system Flatpaks, the
user's Flatpaks, removal of unused user runtimes, firmware) through a single
`TerminalWidget`, stopping on the first failed step unless it is marked
`best_effort`.

`_Screen.resize()` keeps the lines that pyte would drop. pyte removes surplus
lines from the top even when the bottom of the screen is empty. The terminal gets
shorter when a banner appears above it or the window is made smaller, so that
lost the lines around a failure. Empty lines go from the bottom first, and
only what still does not fit moves into the scrollback.

The terminal takes part in every update, shown or not: the screen's answers go through
it, and its log has the whole output. A terminal that has never been shown is 80 columns by
24 lines.

Each run is also saved to a file by `runlog.py` (`TerminalWidget.log`, a
`runlog.RunLog`), written as the output arrives, so it survives Done, a
quit, a restart and the app stopping part way. The files are in
`~/.local/state/tumbleweed-updater/logs` (or under `$XDG_STATE_HOME`), the last
20 are kept (`runlog.KEEP`), and Menu, then "Saved logs", opens the folder. The
list of what clean-ups removed is in the same folder (see
[cleanup.md](cleanup.md)). Only what a redrawn line said last is kept, and colours and cursor
movements are dropped. A full disk loses the log, not the update.

On screen, the log of a failed run stays until Done or the next run,
whatever the "Clear the update log" setting says: `MainWindow.closeEvent()` does
not clear it while `_run_failure` is set.

## 9 Progress bar

`progress.py` (Qt-free) reads zypper's package counters out of the update's
terminal output for the progress row above the terminal
(`MainWindow._run_box`, fed by `UpdateRunner.progressChanged`). Downloads put
`(12/345),` at the right of the line (`src/callbacks/repo.h`, `fillsRhs`; it can
wrap onto a line of its own), installs and removals start the line with `(
12/345) ` (`rpm.h`, the untranslated `"(%*u/%u) "`). Only the counters are read,
never the translated words around them.

Before both, libzypp 17.38 downloads every package in parallel and draws one
preload bar (`CommitPreloadReportReceiver`, `src/callbacks/media.h`):
`Preloading Packages: [ (29.2 MiB / 33.6 MiB) (29.2 MiB/s)] ....<87%>===[|]`,
then lists the packages again as `Retrieving: … (n/N),`, all at once, from what
it fetched. `_PRELOAD` reads it by the pair of sizes either side of a slash, not
by its words and not by `<87%>`, which a narrow line drops; the preload fills
the download half of the bar and the text says "downloading packages". Missing
that pair is what left a 12-second moving bar at the start of every update in
the 2026-10-05 screencast.

`follow.PackageFollower` reads the same lines for the update screen, for the state of each
package, the sizes and the speed. It goes by the name in the line, since zypper shortens a
long one and may put the result straight after it, as in
`Installing: sdbootutil-dracut-measure-pcr-1+git20261222.ba7c1eb-1.1.noar[done]`.

Downloads and installs count together, an installed package counts as downloaded
(one already on disk prints no download line), and the bar never goes backwards.

The zypper step is one bar, never a moving one: empty while getting ready,
counted work fills it to `COUNTED_UPTO` (95%), and after the last package
("finishing off": scripts, the closing snapshot, `zypper clean`, none of them
counted) `finishing_permille()` moves it on by the clock towards `CREEP_TO`
(99%), slowing as it goes, driven by `UpdateRunner._creep`. That creep is time,
not measurement, chosen because a still bar for half a minute looked stuck. Only
the zypper step is read (`Step.counts_packages`); Flatpak steps keep a moving
bar and their label, and so does Stop update (`runner.STOPPING`, or
`runner.STOPPING_ZYPPER` for the zypper step, which adds that the package being
installed finishes first). Checks keep the small bar beside "Check now". The
formats come from zypper's source for 1.14.101, not from a captured run, and
`tests/test_progress.py` says so: the first real update is the test of them.
