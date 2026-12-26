# Tumbleweed Updater

A system-tray update manager for openSUSE Tumbleweed on KDE Plasma.

Features:

1. Lives in the system tray. The icon follows the Plasma light/dark theme while
   the system is up to date and turns orange when updates are waiting. A red
   dot means the last check failed.
2. Shows a window listing the pending system, Flatpak and firmware updates,
   with the installed and the new version of each. Each group can be left out
   of an update.
3. Shows an update as a list of steps beside a list of the packages, which is
   ticked off as they are installed. `zypper`'s questions come up with a button for
   each answer and a suggestion. When there is a package conflict, the window shows
   what each answer does before anything starts: remove the packages and install all
   updates, or hold them at the currently installed version and install the other
   updates. It says whether you installed them or another package needs them. After
   Hold, you are not asked about the same conflict for a week.
4. Has the terminal behind it. Show terminal brings up `zypper`'s own output at any
   time. With "Show the terminal while updating" on in Settings, every update runs
   there, and you answer `zypper`'s prompts as if you had run `zypper dup` yourself.
5. Stops between packages. Stop update lets `zypper` finish the package it is
   installing and then stops it. If the app quits during a system update, the
   update continues without it, and stops only if it needs an answer.
6. Takes Btrfs snapshots through `zypper` itself via `snapper-zypp-plugin`, the
   same pre/post snapshots a manual `sudo zypper dup` produces. The app warns if
   that plugin is missing.
7. Installs firmware updates through `fwupd`, and always asks before it does.
   A firmware update has no snapshot and cannot be stopped part way.
8. Checks for updates in the background with a systemd timer. The schedule
   (hourly to weekly, or never) is set from the app's settings. On a laptop
   the scheduled check is skipped while running on battery.
9. Lets you browse the Btrfs snapshots snapper has taken, see what changed
   in a pre/post pair, roll back to one, or delete one (Menu → Snapshots…).
10. Finds packages that were installed for other software and that nothing needs
    any more, and removes the ones you tick (Menu → Clean up…). Packages you may
    be using yourself are listed separately, with the reason, and so are packages
    that none of your software sources has any more. Selecting a package shows
    its description and its commands. `zypper` takes the same snapshots as for an
    update.
11. Keeps a log of each update. Closing the window to the tray clears the
    terminal, or you can clear it yourself with Clear log. The log of a failed
    update stays until you clear it or start another update. The last 20 logs
    are also saved as files (Menu → Saved logs). The same folder has
    `removed-packages.log`, which lists the packages each clean-up removed.
12. Keeps a reminder in the window and the tray tooltip while an installed
    update is waiting for a restart.
13. Skips openSUSE download servers that are far slower than the rest. The app
    downloads a small test file from each server before every update, and about
    once a day for the checks.
14. Waits for PackageKit, which holds the system package lock while it runs and
    makes `zypper` fail with "System management is locked". The app also offers
    to turn off Plasma's own update notifier, which is what keeps waking
    PackageKit. Discover is not affected either way.
15. Updates the rest of the system when a software source cannot be reached.
    `zypper dup` refuses to run if a source fails during its own run, so the app
    checks every source first and then runs the update with `--no-refresh`. The
    details already saved on this computer are used for the missing source.
    Nothing is disabled. The window names the source and offers Remind me
    tomorrow and Remind me in a week. If the source stays away until the saved
    details are no use either, the window says how long it has been gone and
    that it needs replacing or removing.

## PackageKit and Plasma's update notifier

`zypper` needs the libzypp lock, and only one process may hold it. On a stock
Plasma install the usual holder is `packagekitd`, which nothing starts
deliberately: `packagekit.service` is D-Bus activated, so anything at all asking
PackageKit a question launches it as root. It takes the lock when a job starts
and releases it the moment that job finishes. Checking the software sources has
been measured here at anything from 15 seconds to over two minutes, depending on
how much it downloads. The app handles this in two ways.

1. It waits rather than failing. Before each check and each upgrade it looks at
   `/run/zypp.pid`, and if PackageKit is the holder it waits for it to finish.
   This turns many failures into delays, though not all of them: a long refresh
   can outlast the wait, and the check then reports the lock as it did before.
   Nothing is cancelled, stopped or killed: PackageKit is left alone to complete
   its job. It also waits for this app's own background check, which takes the
   same lock through `zypper` and is the other thing likely to be holding it.
   It does not wait for anybody else: if your own `zypper` in a terminal has the
   lock the app says so straight away rather than sitting behind something that
   may run for an hour. There is no setting for this.
2. The first time the app runs it offers to switch off Plasma's own update
   notifier, which is the only thing on a stock install that keeps waking
   PackageKit. This app already reports the same `zypper` and Flatpak updates.
   The setting is under Settings → Checking → "Turn off Plasma's own update
   notifier" and writes
   `~/.config/autostart/org.kde.discover.notifier.desktop` with `Hidden=true`,
   so to undo it by hand:

   ```sh
   rm ~/.config/autostart/org.kde.discover.notifier.desktop
   ```

   That takes effect at the next login. Discover itself is not affected: it can
   still install and remove software and manage software sources. What stops is
   Plasma's passive notification that updates exist.

Asking PackageKit to quit is deliberately not attempted, because it does not
work. `org.freedesktop.PackageKit.SuggestDaemonQuit` reports success but is
ignored while any job is running, which is exactly and only when the lock is
held. Cancelling the job outright would work, but needs an admin password every
time. That is why item 2 above, and not item 1, is the real fix.

## Screenshots

1. The update list, with the installed and the new version of each package.

   ![Update list](screenshots/update-list.png)

2. The choice shown when installing all updates requires removing a program you
   use. The (i) beside each answer explains what it does.

   ![Choice between holding and removing a program](screenshots/update-choice.png)

3. An update in progress, as steps and a list. "Show terminal" switches to
   what `zypper` prints.

   ![Update in progress](screenshots/update-steps.png)

4. Settings, in three tabs: Checking, Updating and Appearance.

   ![Settings](screenshots/settings.png)

5. The embedded terminal running `zypper dup`, where you can answer its
   prompts directly.

   ![Terminal](screenshots/terminal.png)

## Requirements

`python3-pyside6`, `python3-pyte`, `zypper`, `polkit` and `pkexec`. The RPM
installed below requires these, so `zypper` installs them with it.

It also recommends a polkit agent (`polkit-kde-agent-6`), `flatpak`, and
`snapper-zypp-plugin` for the snapshots. Firmware updates need `fwupd`.

## Install

Bring the system up to date first. Tumbleweed's servers only carry the newest
version of each package, so installing on a system that is behind pulls in a
newer Qt than the desktop was built with, and `zypper` stops with a conflict.

```sh
sudo zypper dup
sudo zypper addrepo -f \
  https://barniclebazil.github.io/tumbleweed-updater/tumbleweed-updater.repo
sudo zypper install tumbleweed-updater
```

Once installed, the background-check timer is enabled. Launch "Tumbleweed
Updater" from the application menu the first time. To have it start in the
system tray at every login, tick "Start automatically at login (in the tray)"
under Settings → Checking.

## Run

```sh
tumbleweed-updater          # open the window
tumbleweed-updater --tray   # start hidden in the tray (used for autostart)
tumbleweed-updater --update # open the window and start the update
```

## Icon credits

The "Tumbleweed" and "openSUSE" tray icon styles are the openSUSE project's own
logos, recoloured to a single `currentColor` so they follow the Plasma theme:

1. `data/icons/styles/tumbleweed.svg`, from the openSUSE wiki,
   [File:Tumbleweed-logo.svg](https://en.opensuse.org/File:Tumbleweed-logo.svg).
2. `data/icons/styles/opensuse.svg`, from the openSUSE artwork repository,
   [logos/buttons/button-colour-transparent.svg](https://github.com/openSUSE/artwork/blob/master/logos/buttons/button-colour-transparent.svg).

Both marks are trademarks of SUSE LLC and are used here only to identify the
distribution this tool updates.
