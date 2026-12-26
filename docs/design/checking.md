# Checking

Read this before changing `helper/check`, `statusfile.py`, `sources.py`,
`packagekit.py`, `mirrorspeed.py`, `repos.py`, `autostart.py`, deferral or
notifications. How the banner is drawn is in [window.md](window.md).

## 1 Status file, parsers and check arguments

`statusfile.py` is the schema/contract between the two halves. The root
`helper/check` writes it; `app.py` watches it with `QFileSystemWatcher` and
feeds it to the window via `MainWindow.apply_zypper_status()`. It also records
the solver options the list was worked out with (`solver_args`, see
[updating.md](updating.md)), and for a conflict both answers (`settled`, `kept` and the
fields beside them, see [choices.md](choices.md), section 2). `run-update --window` writes
a second file, `plan.json`, in the same form.

`sources.py` is pure/stdlib-only (no Qt) so the root helpers can import it.
`parse_zypper_dup_xml()` parses `zypper --xmlout dup --dry-run` per
`/usr/share/zypper/xml/xmlout.rnc`; the solvable element uses `kind=` (not
`type=`) and `edition`/`edition-old`.

`intervals.py` is Qt-free. It holds the label to `OnCalendar=` map shared by
`settings.py` and `helper/set-interval`. `dupargs.py` is the same idea for the
other direction and holds the allow-list of `zypper dup` options that
`helper/run-update` will accept, shared with `settingsdialog.py` so the dialog
can reject an option before it is saved rather than at update time.

`helper/check` takes `--allow-slow-mirrors` first, if at all, and then the
options in `dupargs.SOLVER_FLAGS`, each at most once. It refuses anything else.
The window starts a check that nobody asked for (the recheck with the user's own
options) only while this user's session is active
(`privileged.session_is_active()`), because another user's check would bring up
a password window.

## 2 Waiting for the package lock

`packagekit.py` (Qt-free) reads `/run/zypp.pid` and waits on it. Measured
behaviour, not assumed: packagekitd takes the lock when a transaction starts and
releases it the instant that transaction ends (15-30s for a refresh); an idle
daemon does not hold it, even though it lives on for `ShutdownTimeout`. So
asking it to quit is useless and is not implemented. `SuggestDaemonQuit` returns
success immediately but is ignored while any transaction is listed, which is
exactly when the lock is held; and `Transaction.Cancel` needs `cancel-foreign`,
which is `auth_admin_keep` even for an active session, so it would raise a
password prompt to save seconds.

`wait_for_lock()` waits for two holders and no others. PackageKit, per above;
and our own helpers, via `holder_is_ours()`. That second one exists because both
helpers shell out, so what lands in the pid file is a plain `zypper` and there
is nothing in it to say whose. The answer is only in the ancestry, so
`holder_is_ours()` walks `PPid` (from `/proc/<pid>/status`, not `stat`, whose
second field can contain spaces) up to four hops looking for a helper path as a
whole token of an ancestor's `cmdline`; a shebang gives
`/usr/bin/python3\0/usr/libexec/tumbleweed-updater/check\0`, and pkexec and the
systemd unit both leave the helper as zypper's direct parent, so one hop is the
real case. A stranger's `zypper` still returns at once, because it can hold the
lock for many minutes. `describe_holder()` knows the same thing, so the terminal
says "this app's own update check is using the package system" instead of naming
a pid that turns out to be ours.

libzypp truncates the pid file rather than unlinking it, so "free" means
missing, empty, unparseable, or a pid with no `/proc` entry. Match on
`/proc/<pid>/cmdline`, never `comm`: libzypp renames packagekitd's main thread
to `Zypp-main`, so `pgrep packagekitd` finds nothing.

Both helpers always wait, and neither takes an option saying otherwise. It used
to be a Settings toggle and a `--no-wait-for-packagekit` flag on each; there was
never a case for switching it off (PackageKit's transactions are short, the
alternative is a hard failure, and nothing is cancelled or killed), and the
scheduled check could not read the preference anyway, running as root from a
timer with no session. `helper/check` refuses every argument except
`--allow-slow-mirrors` first and then the solver options (section 1).

`helper/check` puts `still_locked` into `ZypperResult.locked`, which
`statusfile` carries to the GUI so `banner.decide()` can give the orange banner
its "Wait for it and retry" button (`Do.WAIT_FOR_LOCK`) (`workers.LockWaiter`
keeps the poll off the UI thread, and passes `workers.our_helpers()` as `ours=`
so a lock held by the timer's own check is waited for rather than reported as
"held by zypper (pid N)"). The retry loop (5 attempts, 10s apart) is the real
fix for the failure this was built for; not running the notifier at all is the
better one.

## 3 Two jobs wanting the lock

Two of our own jobs must never race for the lock, which they used to. Pressing
"Update now" during a check started a second job wanting the same lock; the
check lost, spent 40s on its retries, and replaced the window's list of updates
with an orange bar naming our own zypper's pid. Three things now stop it, one
per direction plus one for the damage. `MainWindow._update_buttons()` greys the
update button on `_busy_with_the_package_system()` (check, repos or runner)
rather than on the runner alone, `_set_busy()` calls it so the state changes the
moment a check starts, and `_on_update_clicked()` asks the same question again
on the way in, because the button is not the only route (the tray menu, and a
click already in flight). `helper/run-update` passes the check helper's path as
`wait_for_lock(ours=…)`, since the systemd timer's check is invisible to the
GUI. And `helper/check` exits without writing when `holder_is_ours()` says our
own upgrade has the lock: a check during a `dup` tells the user nothing, and
`MainWindow._on_run_finished()` starts a fresh one the moment the upgrade ends.
Both helpers list the installed path *and* the bare `paths.HELPER_*` constant,
since one side may be running from a checkout. Residual, accepted: an upgrade
asking for the lock while a check is between retries still takes it, and that
check still fails, which is what the next paragraph is for.

## 4 Keeping the list after a lost lock

A check that failed on the lock no longer throws away the list it could not
replace. `MainWindow._lost_the_lock()` spots `locked` + an error + no packages
arriving over a list the window already has, and `apply_zypper_status()` keeps
the old result with only the error and the flag taken from the new one.
`generated` is deliberately untouched, so "Last checked" keeps pointing at the
check that produced the list. `MainWindow._summary()` therefore says "Could not
check for updates" and gives `TrayState.ERROR` only when `z.error and not
z.count`. Any other failed check still clears the window, because then the app
genuinely does not know. The banner's wording for a lock is
`wording.locked_text()`, not `z.error`: zypper's own sentence is "System
management is locked by the application with pid 38917 (zypper). Close this
application before trying again", which breaks every house rule at once and
names a pid that is usually ours.

## 5 Plasma's update notifier

`autostart.py` (Qt-free) owns both this app's own XDG autostart entry and the
`Hidden=true` override that switches off Plasma's Discover update notifier, the
only thing on a stock Plasma install that wakes PackageKit. `app.py` asks about
it once (`_should_ask_about_notifier`, gated on `MainWindow.firstShown` so a
`--tray` start does not pop a modal over an empty desktop) and
`settingsdialog.py` exposes it; the tickbox reads the override from disk, not
`QSettings`, since the user can also flip it in System Settings.
`notifier_pids()` matches the basename of `argv[0]` for our own uid only: `pgrep
-f` would match an editor with the source open, and `/proc/<pid>/comm` truncates
to 15 characters. SIGTERM only: Plasma's generated unit has `Restart=no`, and
the override covers the next login anyway. Masking `packagekit.service` was
considered and rejected: it breaks Discover's install/remove/repositories and
`packagekit-offline-update.service`.

## 6 Slow download servers

`mirrorspeed.py` (Qt-free) is "Skip slow download servers" (Settings, Updating
tab, `Prefs.skip_slow_mirrors`, on by default). openSUSE sends each download to
one of a few mirrors, and libzypp moves on only when a download *fails*. A
mirror that trickles never fails. Measured 28/11/2026: `mirror.waft.cc` sent
3-30 KB/s while the others managed 7-26 MB/s, and held a check for the full 10
minutes of `helper/check`'s refresh timeout and the last file of an update for
as long again.

libzypp 17.38 can drop a slow transfer, through `download.min_download_speed` +
`download.min_download_speed_time`, which are off by default. Measured: the
refresh and the dup's parallel preloader both obey them and try the next mirror
("Operation too slow ... trying next mirror"). If every server is under the
minimum, the refresh fails and the commit aborts with "Some packages could not
be provided", having installed nothing; a `--download-only` run even exited 0.
Hence a minimum worked out each time, never a fixed one.

`run_speed_test()` reads the first 2 MB of the Tumbleweed `primary` list from
each mirror in `?mirrorlist` (at most `MAX_SERVERS`), all at once in daemon
threads under one 2.5 s deadline, so a stalled server is left behind rather than
waited for, and never raises. An update (`helper/run-update`) always tests anew,
after the wait for the lock, and keeps the result (`remember()`). A check uses
`speed_for_a_check()`: the last result is good for a day (`RESULT_GOOD_FOR`) on
the same network, kept in `/run/tumbleweed-updater-speed.json` (`RESULT_FILE`),
where only root can write. The network is told apart by the router's MAC address
(`network_id()`), because the router's IP address is the same in half the homes
there are. A connection without one (a VPN, a mobile modem) is tested every
time, and a test that measured nothing is not kept. A check that times out with
a minimum in force drops the kept result (`forget()`).

The minimum is fastest/25 (five parallel downloads share the line), capped at
`CEILING` = 256 KB/s, and is not set at all below `SLOW_CONNECTION` (512 KB/s),
or for a sample under `MIN_SAMPLE`, which keeps a sign-in page from looking
fast. The cap is low because the minimum applies to every source, and one
without mirrors (VLC, Packman) has nothing to move on to.

There is no environment variable for these options; `ZYPP_CONF` is the only
per-run route and it replaces libzypp's own config parsing, so `zypp_config()`
concatenates what libzypp would read (zypp.conf(5), FILES: `/etc/zypp/zypp.conf`
else `/usr/etc/zypp/zypp.conf`, then both `zypp.conf.d/*.conf` with `/etc`
winning a name, in name order) and appends the minimum. Verified through
zypper's log that `multiversion.kernels` is kept. An administrator's own
`download.min_download_speed` wins, and the terminal says so
(`summary(applied=False)`).

The overnight timer always does this, since it passes no arguments and cannot
read preferences (the user's decision); the GUI passes `--allow-slow-mirrors`
(`ALLOW_SLOW_MIRRORS`, stripped by `run-update`'s `_split_own_options()`) when
the tickbox is off.

The refresh cannot tell "every mirror was under the minimum" from "a server
never answered" (both end in `Curl error (28)`, and nothing per mirror is
printed), so on any timeout with a minimum in force each helper refreshes once
more without it (`timed_out()`). A dead server therefore costs a second try. A
failed dup is not run again: with a minimum in force and a timeout in its
output, the helper prints `_SLOW_SERVERS_HINT`.

The test goes direct, not through zypper's proxy: behind a mandatory proxy it
fails, which means no minimum. `tests/conftest.py` stubs `run_speed_test` for
every test but `test_mirrorspeed.py`, which would otherwise time real mirrors.
It also points `RESULT_FILE`, `network_id`, `restart.REBOOT_FLAG` and
`XDG_STATE_HOME` away from this computer's own.

## 7 Software sources

`repos.py` (Qt-free) is zypper's software sources: `list_repos()` parses `zypper
--xmlout repos --details` (which needs no root, so the GUI calls it directly),
`set_enabled()` wraps `zypper modifyrepo --disable/--enable`, and
`failed_aliases()` mines a failed `zypper refresh` for the sources it could not
reach. There is no machine-readable refresh output, so that last one matches the
`[alias|url]` token zypper prints, which is the same in every language. The
"Skipping repository 'VLC'" line carries the translated *display name*, not the
alias. Every alias it yields is checked against the real source list before
anything acts on it.

## 8 Unreachable sources

A source that cannot be reached is got past by the order of two commands, not by
changing anything. Measured on this machine against a VLC repo that had been
down for days: `zypper dup` refuses to run when a repository fails to refresh
during its own run: "dist-upgrade … must not continue if enabled repositories
fail to refresh … If a failing repository is actually not needed, it must be
disabled", exit 4, and it prints that paragraph even though the metadata for the
missing source is still on disk and perfectly usable. So `helper/run-update`
refreshes first itself and then, if anything came back unreachable, runs `zypper
--no-refresh dup` (`_upgrade(..., no_refresh=True)`; `--no-refresh` is global,
so it goes before `dup`). Everything reachable was refreshed seconds earlier,
the missing source is covered by what is on disk, and there is no failed refresh
in the dup's own run for it to refuse over. `helper/check` has been proving this
works all along: `_refresh()` then `sources.check_zypper()`, which is
`--no-refresh`, is where the window's package list comes from while VLC is
unreachable.

Switching the unreachable source off is never the answer, and two versions of
that idea have now been removed. A source zypper has no usable details for is
already equivalent to a disabled one, so disabling it cannot be what unblocks
anything. It can only orphan what was installed from it. Measured: switching off
the VLC source orphaned all 18 of its packages, including VideoLAN's own
`libavcodec62`/`libavutil60`/`libswscale9`, which openSUSE also ships under a
different vendor; the solver then raised a question per orphan,
`--non-interactive` answered none, and nothing at all was computed. That is what
`sources.parse_zypper_dup_xml()` turns into `needs_decision` (triggered by a
`<prompt>` with no `<install-summary>`: the element name is not translated, its
text is; see [updating.md](updating.md) for what the window does with it). So
neither `run-update --without-unreachable` nor the older "switch it off for
good" button exists any more, and nothing writes to
`SettingsStore.disabled_sources()`. That list and `_on_switch_source_back_on()`
are kept only as the way back for anyone who pressed the old button.
`_split_own_options()` strips this helper's own flags off the front, and only
off the front, so a later `--cleanup` is still refused by `dupargs`;
`--without-unreachable` now fails that allow-list like any other unknown option.

`_stopped_by()` covers the one case left: the dup failed even with
`--no-refresh`, which means the details on disk have gone stale too and no
button will fix it, so it names the source and says it needs replacing or
removing.

`helper/check` records the failures in `ZypperResult.failed_repos` even when the
dry run still found packages.

## 9 Wording for unreachable sources

`banner.decide()` turns the failures into plain language (the sentences are in
`wording.py`): "software source", never "repository", and the display name,
never the alias. For an unreachable source it offers nothing to press beyond the
deferral, because there is nothing left to decide.
`SettingsStore.note_unreachable_sources()` / `unreachable_since()` remember the
day each source first failed (written from `apply_zypper_status()`, forgotten
the moment a check reaches it again), and past `wording.STALE_SOURCE_DAYS` = 3
the last sentence of `wording.missing_sources_text()` (`wording.closing()`)
stops saying "try again tomorrow" and starts saying how long the source has been
gone and that it wants a working address, or removing, in YaST → Software
Repositories. When the check worked nothing out *and* a source was unreachable
*and* the lock was not the problem (`banner.is_stuck()`),
`wording.stuck_sources_text()` replaces the raw error with the same advice. That
is the situation the update genuinely cannot get itself past.

## 10 Putting the check off

The two buttons are "Remind me tomorrow" and "Remind me in a week"
(`BannerBox.tomorrow` and `BannerBox.week`). The banner has no other button for
either case below, because there is nothing left to decide: the source is
usually somebody else's server having a bad afternoon, and the solver's question
is answered on the update screen, which has the same two buttons. The two buttons are shown and hidden
together by `Banner.put_off` (the reason, or None), and
`MainWindow._put_off(days, reason)` stores the date through
`SettingsStore.set_deferred_until()`. The reason is stored beside it, in
`check/deferredFor`, and there are two: `DEFER_SOURCES` (a source is
unreachable; offered with `wording.missing_sources_text()`) and `DEFER_QUESTION`
(the check stopped at the solver's question, `needs_decision`, and is not
`banner.is_stuck()`; offered with `wording.question_text()`, see section 2 of
[updating.md](updating.md)). `deferred_for()` reads a config from before
reasons existed as `DEFER_SOURCES`, since that was the only thing that could be
put off; clearing or expiring the date removes both keys.

While a deferral is in force the headline reads "Next reminder on dd/mm/yyyy",
`MainWindow._summary()` gives `TrayState.IDLE` so the icon stops looking like
there is something to attend to, `app._should_notify()` stays quiet, and the
banner shrinks to one line with no buttons (`wording.deferred_sources_text()`,
or `wording.DEFERRED_QUESTION`). A question is hidden only by a deferral made
for a question (`banner.question_put_off()`): one made for a source says nothing
about a question that has turned up since. The stuck case and a failed check are
never hidden, and neither is the Update button, which stays live
(`_system_update_possible()`), so a question put off is a choice not to be
nagged, not a way to lose the only place it can be answered.

"Hold" on the update screen is not a deferral. It quietens one conflict for a week, and the
other updates are shown and counted as usual ([choices.md](choices.md), section 2.5).

This exists for 2026-10-23, when Tumbleweed published Qt 6.12 before the rebuilt
Kdenlive and FreeCAD: the dry run stopped at a question that only time would
answer, and nothing could quieten it.

Lifting is per reason, in `apply_zypper_status()`. A check made with other
options than the user's (`solver_args`) never lifts a question. A check with no
error ends a `DEFER_QUESTION` deferral when `needs_decision` is false, and a `DEFER_SOURCES`
one when `failed_repos` is empty; a check that failed outright learnt nothing
and ends nothing. It is per reason because a week put off for a question must
not go on hiding real updates because some other source failed one night, nor a
day put off for a source end because a question turned up. A lifted deferral
gets the normal notification, because `app._reload_status()` applies the status
before `_should_notify()` reads the deferral.

Two more things end it. Every route that asks for a check clears it through
`_on_check_clicked()` → `_start_check(clear_deferral=True)`: "Check now" in the
window and the tray, the re-check after a run, the lock wait and a source
change. The check when the app starts does not, because nobody asked for it:
`app.py` calls `MainWindow.trigger_launch_check()` →
`_start_check(clear_deferral=False)`, since the app starts at every login and
would otherwise undo a week put off the next morning. Last, the date arriving,
which `deferred_until()` notices and tidies away on the next read.

Everything else the banner says is unaffected: a failed check, a held lock and a
missing snapshot plugin are real problems, not what was put off. The pair is
what `_update_banner_button()` does not grey out while the package system is
busy, since all they write is a date in this user's preferences.

## 11 Flatpak check

`sources.check_flatpak()` runs as the user, for the system (`--system`) and user
installations. A non-zero exit or a timeout is always a check that did not
happen (measured, Flatpak 1.18.6: no per-user installation and no remotes both
answer with nothing and exit 0; with no network, a remote that is needed exits
1). The installation goes in `FlatpakResult.failed`, the window keeps the
updates an earlier check found there (`MainWindow._on_flatpak_result()`), and it
shows the failure: `wording.FLATPAK_NOT_CHECKED` in the banner, or the headline
`wording.PARTLY_CHECKED` when nothing else was found. No `flatpak` at all is
`available=False` and no error. Updates installed by a finished Flatpak step are
dropped from the list, so a later failed check does not keep them.

## 12 Desktop notifications

The desktop notification counts every kind of update. It used to be decided from
the status file alone, which carries only the system's packages, so Flatpak
updates never notified, and the scheduled check refreshed neither Flatpak nor
firmware.

Now `_reload_status()` applies the file and calls `MainWindow.refresh_extras()`,
which re-runs the Flatpak and firmware checks unless they started within
`_EXTRAS_FRESH_FOR` (300 s), the case for every check the window started itself;
and the window emits `updatesCounted(total, waiting)` (`updatesCounted(int,
bool)`) from `_report_count()` only once every part is back (no check, Flatpak
or firmware job running, Flatpak checked at least once, firmware too unless it
is switched off). Nothing is emitted when the package check failed and left no
list, since a count of 0 would make the same updates look new at the next check.

`_on_updates_counted()` applies `_should_notify()` to that, so one check gives
one notification with the whole count. It notifies only for something new: a
count higher than last time, or updates that have started waiting for the user
to answer a question (the list is empty then, so the count says nothing). Fewer
updates than last time means some were installed elsewhere. While a deferral is
in force nothing counts as seen, so the first count after it ends is the
reminder the user asked for. The first count after start-up is the baseline
(`_last_total` = -1), so nothing pops up at login for updates already known;
when the launch check lands after the first Flatpak and firmware answers,
packages it newly finds still notify, otherwise they become part of the
baseline.
