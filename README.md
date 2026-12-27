# Tumbleweed Updater

A system-tray update manager for openSUSE Tumbleweed on KDE Plasma. It checks for
system, Flatpak and firmware updates in the background, shows what an update changes
before it starts, and installs it with `zypper dup`.

![The update window: steps on the left, the packages being installed on the right](screenshots/update-steps.png)

Figure 1: An update in progress

## Installation

Bring the system up to date first. Tumbleweed's servers only carry the newest version
of each package. On a system that is behind, installing the app brings in a newer Qt
than the desktop was built with, and `zypper` stops with a conflict.

```sh
sudo zypper dup
sudo zypper addrepo -f \
  https://barniclebazil.github.io/tumbleweed-updater/tumbleweed-updater.repo
sudo zypper install tumbleweed-updater
```

Start "Tumbleweed Updater" from the application menu the first time. To have it start
in the system tray at every login, tick "Start automatically at login (in the tray)"
under Settings → Checking.

New versions of the app arrive with the other system updates.

## Checking for updates

The tray icon follows the Plasma light or dark theme while the system is up to date,
and turns orange when updates are available. A red dot means that the last check failed.
The window lists each update with the installed and the new version (Figure 2). Untick a
group to leave it out of the next update.

![The list of available system, Flatpak and firmware updates](screenshots/update-list.png)

Figure 2: The update list

1. A systemd timer checks every 3 hours, whether or not the app is running. The
   schedule can be changed to hourly, daily, weekly or never. The scheduled check is
   skipped while a laptop runs on battery.
2. The scheduled check covers system packages. Flatpak and firmware updates are checked
   by the app itself.
3. If a software source cannot be reached, the window names it, and the updates from
   the other sources can still be installed. No source is switched off.

## Package conflicts

Sometimes an update cannot be installed without removing a package or leaving some
packages at the currently installed version. The window then shows the conflict before
anything starts, with the result of each option (Figure 3). There are usually two:

1. Remove the packages in conflict and install all updates.
2. Hold those packages at the currently installed version and install the other updates.

![A package conflict with two options, Hold and Remove](screenshots/update-choice.png)

Figure 3: A package conflict

The window says whether you installed the packages yourself or another package needs
them. Where one option is the better one, it is marked "Suggested". The (i) beside an
option explains what it does and what else it affects. An option that would remove
something the computer needs to start or to be updated is not offered.

Many conflicts occur because some packages have been updated before others that depend
on them. It is usually best to wait a few days and check again. "Remind me tomorrow" and
"Remind me in a week" put the update off.

A hold lasts for up to a week. It ends as soon as a check finds that the conflict is
resolved, and the update is then offered as usual.

While the Packman or VideoLAN software source is switched on, the app also asks before
its packages are replaced by openSUSE's versions, which do not have the same codecs.

## Installing updates

An update is shown as a list of steps beside a list of packages, which are ticked off as
they are installed. `zypper`'s questions appear in the window with a button for each
answer. If a question can only be answered in the terminal, the window shows it and asks
you to press "Show terminal".

"Show terminal" brings up `zypper`'s own output at any time (Figure 4). Tick "Show the
terminal while updating" in Settings to run every update there and to answer `zypper`'s
prompts yourself.

![zypper dup running in the terminal inside the window](screenshots/terminal.png)

Figure 4: The terminal

1. "Stop update" lets `zypper` finish the package it is installing and then stops it. A
   firmware update cannot be stopped.
2. If the app quits during a system update, the update continues without it. It stops
   only if it needs an answer.
3. Firmware updates are installed through `fwupd`. The app always asks before it
   installs one, because there is no snapshot to roll back to.
4. openSUSE download servers that are far slower than the rest are skipped. To find
   them, the app downloads a small test file from each server before every update, and
   about once a day for the checks.
5. The last 20 update logs are saved as files (Menu → Saved logs).
6. If an update needs a restart to take effect, the window and the tray icon's tooltip
   say so until the computer has restarted.

## Snapshots

On a Btrfs system with `snapper`, `zypper` takes a snapshot before and after each
update through `snapper-zypp-plugin`, as it does when you run `sudo zypper dup`
yourself. The app warns you if that package is missing.

Menu → Snapshots… lists the snapshots (Figure 5). You can see what changed between the
two snapshots of an update, roll back to a snapshot, or delete one.

![The list of snapshots, with buttons to show changes, roll back and delete](screenshots/snapshots.png)

Figure 5: Snapshots

## Removing packages that are no longer needed

Menu → Clean up… lists packages that you may want to remove, in three groups (Figure 6):

1. Packages that were installed automatically as dependencies, that no installed package
   needs any more, and that show no sign of use.
2. Packages of the same kind that you may be using yourself, for example because they are
   in the application menu or include a command. The reason is given for each one.
3. Packages that none of your active software sources has. They get no updates.

![The Clean up window with packages in three groups](screenshots/clean-up.png)

Figure 6: Clean up

Nothing is ticked when the window opens. Selecting a package shows its description and
its commands. Ticking one also ticks the packages in the list that need it. `zypper`
takes the same snapshots as for an update, and the packages removed are added to
`removed-packages.log`, in the same folder as the update logs.

## Settings

Settings has three tabs: Checking, Updating (Figure 7) and Appearance. Appearance has the
tray icon styles and the terminal's colours and font, which can follow Konsole's.

![The Updating tab of Settings](screenshots/settings.png)

Figure 7: The Updating tab

## PackageKit and Plasma's update notifier

Only one program at a time can use the package system. On a standard Plasma
installation, Plasma's own update notifier starts PackageKit in the background. While
PackageKit is working, `zypper` fails with "System management is locked". The app deals
with this in two ways:

1. Before each check and each update, it waits for PackageKit to finish. PackageKit is
   not stopped. If it takes longer than the wait allows, the window says so. If your own
   `zypper` is running in a terminal, the app tells you at once and does not wait.
2. The first time it runs, it offers to turn off Plasma's update notifier, since the app
   reports the same updates. Discover itself is not affected and can still install and
   remove software.

The notifier can be turned back on under Settings → Checking, or with the command below.
The change takes effect at the next login.

```sh
rm ~/.config/autostart/org.kde.discover.notifier.desktop
```

## Command line

```sh
tumbleweed-updater           # open the window
tumbleweed-updater --tray    # start hidden in the tray (used at login)
tumbleweed-updater --update  # open the window and start the update
```

## Requirements

1. `python3-pyside6`, `python3-pyte`, `zypper`, `polkit` and `pkexec` are required.
   `zypper` installs them with the app.
2. `polkit-kde-agent-6`, `flatpak` and `snapper-zypp-plugin` are recommended.
3. `fwupd` is needed for firmware updates.

## Running from the source code

With the required packages above installed:

```sh
git clone https://github.com/Barniclebazil/tumbleweed-updater.git
cd tumbleweed-updater
make venv          # add pytest and pyflakes in .venv
make test          # run the tests
make run           # run the app without installing it
sudo make install  # install it
```

Checking, updating, snapshots and removing packages work only when the app is installed,
because the programs that do this as root have to be owned by root. The design notes are
in [docs/design](docs/design).

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE).

The "Tumbleweed" and "openSUSE" tray icon styles are the openSUSE project's own logos,
recoloured to a single `currentColor` so that they follow the Plasma theme:

1. `data/icons/styles/tumbleweed.svg`, from the openSUSE wiki,
   [File:Tumbleweed-logo.svg](https://en.opensuse.org/File:Tumbleweed-logo.svg).
2. `data/icons/styles/opensuse.svg`, from the openSUSE artwork repository,
   [logos/buttons/button-colour-transparent.svg](https://github.com/openSUSE/artwork/blob/master/logos/buttons/button-colour-transparent.svg).

Both marks are trademarks of SUSE LLC and are used here only to identify the
distribution this tool updates.
