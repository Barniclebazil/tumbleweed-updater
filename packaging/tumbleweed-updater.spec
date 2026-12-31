#
# spec file for package tumbleweed-updater
#

Name:           tumbleweed-updater
Version:        0.18.2
Release:        0
Summary:        Tray-based update manager for openSUSE Tumbleweed on KDE
License:        GPL-3.0-or-later
URL:            https://github.com/Barniclebazil/tumbleweed-updater
Source0:        %{name}-%{version}.tar.xz
BuildArch:      noarch

BuildRequires:  python-rpm-macros
BuildRequires:  systemd-rpm-macros
BuildRequires:  hicolor-icon-theme

Requires:       python3-base
Requires:       python3-pyside6
Requires:       python3-pyte
Requires:       zypper
Requires:       polkit
Requires:       pkexec
Recommends:     polkit-kde-agent-6
Recommends:     flatpak
Recommends:     snapper-zypp-plugin
%{?systemd_ordering}

%description
Tumbleweed Updater lives in the system tray and follows the Plasma theme while
the system is current, turning orange when system, Flatpak or firmware updates
are available. It runs "zypper dup" and shows its progress, its questions and
any package conflict in the window, with the terminal available at any time. It
relies on snapper-zypp-plugin for the pre/post Btrfs snapshots. A systemd timer
checks for updates in the background; the cadence is configurable from the app.

%prep
%autosetup -n %{name}-%{version}

%build
# Pure Python plus data files - nothing to compile.

%install
DESTDIR=%{buildroot} PREFIX=%{_prefix} SITELIB=%{python3_sitelib} \
    sh packaging/install.sh
%py3_compile %{buildroot}%{python3_sitelib}/tumbleweed_updater

%pre
%service_add_pre tumbleweed-updater-check.timer tumbleweed-updater-check.service

%post
%service_add_post tumbleweed-updater-check.timer tumbleweed-updater-check.service

%preun
%service_del_preun tumbleweed-updater-check.timer tumbleweed-updater-check.service

%postun
%service_del_postun tumbleweed-updater-check.timer tumbleweed-updater-check.service

%files
%license LICENSE
%doc README.md
%{_bindir}/tumbleweed-updater
%{_libexecdir}/tumbleweed-updater/
%{python3_sitelib}/tumbleweed_updater/
%{_datadir}/polkit-1/actions/org.opensuse.tumbleweedupdater.policy
%{_unitdir}/tumbleweed-updater-check.service
%{_unitdir}/tumbleweed-updater-check.timer
%{_prefix}/lib/systemd/system-preset/50-tumbleweed-updater.preset
%{_datadir}/icons/hicolor/scalable/apps/tumbleweed-updater.svg
%{_datadir}/tumbleweed-updater/
%{_datadir}/applications/org.opensuse.TumbleweedUpdater.desktop

%changelog
* Thu Dec 31 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.18.2
- An update that removes a package no other software needs any more, such as the old version of a library, is no longer shown as a conflict. A conflict you answered with Hold is no longer raised again because of such a package. A list that contains only removals now says so.

* Sun Dec 27 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.18.1
- The list of packages no longer scrolls by itself during an update, and the terminal no longer opens or closes by itself. If a question can only be answered in the terminal, the window shows it and asks you to press Show terminal. After an update in the terminal, Done replaces the Clear log button.

* Sat Dec 26 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.18.0
- Updates are now shown as a list of steps beside the list of packages, and questions during an update have a button for each answer. The terminal can still be opened at any time. When packages conflict, the window shows what each option does before anything starts: remove the packages in conflict and install all updates, or hold them for up to a week and install the other updates. The new Clean up window lists packages that no other software needs any more and removes the ones you tick.

* Tue Dec 22 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.17.0
- Stop update now lets the package being installed finish first, and closing the app no longer interrupts system packages that are being installed. A log of each update is saved, and the window says when a restart is still needed. Settings are now in tabs.

* Thu Dec 03 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.16.1
- When updates are waiting, the tray icon now turns orange without a dot in the corner. A failed check still shows a red dot.

* Sat Nov 28 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.16.0
- Firmware updates (the built-in software for your computer's hardware) are now listed and installed with the other updates. Freeing up disk space after an update now also removes shared Flatpak parts that no app uses any more. Notifications now include Flatpak and firmware updates.

* Sat Nov 28 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.15.0
- The window has been redesigned and now shows each package's installed and new version. The tray icon shows a dot when updates are waiting and a red dot when a check has failed. Download servers that are far slower than the rest are now skipped.

* Sun Oct 25 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.14.1
- Updating Flatpak apps for all users now asks for your password once instead of several times. With "Install without asking me to confirm" switched on, Flatpak updates no longer ask you to type y.

* Fri Oct 23 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.14.0
- When updates need a decision from you, or a software source cannot be reached, the reminder can now be put off until tomorrow or for a week. Logging in no longer cancels it.

* Mon Oct 05 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.13.1
- Version 0.13.0 was never published, because a check that runs before publishing crashed. This release fixes that check and is otherwise the same as 0.13.0.

* Mon Oct 05 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.13.0
- The progress bar now fills steadily through the whole system update instead of switching to a moving stripe. The terminal has colour themes, including one that copies Konsole's colours and font. The setting to download every package before installing is gone, because the package manager already does that, and the Settings and Snapshots windows no longer show the app's name twice.

* Sat Oct 03 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.12.1
- When a password request fails, the message now says why instead of saying that part of the app is missing. The package now also installs the program that asks for the administrator password, which a new Tumbleweed install may not have.

* Sat Oct 03 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.12.0
- Updates now show a progress bar with how many packages have been downloaded and installed. Messages throughout the app are rewritten in plain language, questions name their buttons after what they do, and technical details from other programs are kept out of the messages, under Show Details or in a tooltip.

* Sat Sep 26 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.11.2
- An update no longer crashes after installing when you ask to read a package's notes. When updates clash, Update now stays available and you choose a fix in the terminal, as with sudo zypper dup.

* Wed Sep 23 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.11.1
- Error messages from a failed update check or a failed update now stay on screen instead of vanishing, a failed update keeps its log when the window is closed, a schedule change that the system refuses is no longer shown as applied, and waiting for the package system now includes this app's own background check.

* Sun Sep 20 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.11.0
- Updates now install even when a software source can't be reached: the app refreshes what it can and upgrades from what is already on this computer, rather than switching that source off. The update button also waits for a check in progress instead of colliding with it, and the tray icon stays quiet while looking for updates.

* Sun Sep 20 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.10.0
- Updates no longer stall when a software source can't be reached: the app explains what happened in plain language, offers to leave that source out of one update and put it back afterwards, or to put the whole thing off until tomorrow.

* Sun Sep 20 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.9.1
- Clearer wording when a software source cannot be reached: switching one off now says plainly that it stays off until you switch it back on, that it affects the whole computer rather than just this app, and that you do not have to do it at all.

* Sun Sep 20 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.9.0
- Updates no longer stop when one software source can't be reached: the app carries on with the rest, explains in plain language which source is missing, and offers to switch it off and back on again.

* Sun Sep 20 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.8.1
- No changes to the app itself: this release only updates the project's own build and release automation to the current GitHub Actions runtime, so that packaging keeps working when GitHub retires the old one.

* Sun Sep 20 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.8.0
- Update checks no longer fail when PackageKit is using the package system: the app now waits for it to finish instead, the window offers a one-click retry while the lock is still held, and a one-time question offers to switch off Plasma's own Discover update notifier, which is the thing that keeps waking PackageKit. Discover itself is unaffected.

* Sat Sep 19 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.7.2
- The application menu icon is now the Tumbleweed logo as well, so it matches the tray icon instead of keeping the old shield.

* Sat Sep 19 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.7.1
- The Tumbleweed tray icon is now the project's own logo rather than a drawn stand-in, a second openSUSE style adds the chameleon head, and Tumbleweed replaces the shield as the default icon.

* Tue Sep 15 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.7.0
- The window now returns to a clean state after an update: closing it to the tray clears the embedded terminal and collapses it, a new setting moves that to as soon as the update finishes or turns it off, and the log can be cleared on demand with the new Hide log button or the terminal's right-click Clear entry.

* Mon Sep 14 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.6.0
- Security and reliability release: the single-instance socket moves out of /tmp, the status directory no longer inherits the caller's umask, the update helper validates its zypper options against an allow-list, snapshot rollback and delete move behind a polkit action that always prompts, Cancel can now stop a running upgrade, and Menu -> Quit no longer aborts an update without asking.

* Sun Sep 13 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.5.0
- Add Menu -> About... (shows the installed version) and a Restart App notice when the app itself has been updated. Also fixed a test-isolation bug that could silently overwrite real user settings with test data.

* Sun Sep 13 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.4.1
- Retry the update check automatically when zypper's package lock is held (e.g. by PackageKit after resuming from sleep), instead of failing until the next scheduled check.

* Fri Sep 11 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.4.0
- Add a snapshot manager (Menu -> Snapshots...) to list, compare, roll back, and delete Btrfs snapshots, and fix the update window not always refreshing after a check completes.

* Fri Sep 11 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.3.2
- Update list now follows the terminal appearance settings, and the launcher icon is now a shield.

* Fri Sep 11 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.3.1
- User-facing README rewrite, shield as the default tray icon, and a single combined update-confirmation/password prompt.

* Thu Sep 10 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.3.0
- Selectable tray icon; toggles for vendor change, unattended install, pre-download, cleanup; reboot choice

* Thu Sep 10 2026 Barrie O'Neill Williams <barrie.oneill.williams@gmail.com> - 0.2.1
- Sign published packages and repository metadata

* Thu Sep 10 2026 Barrie O'Neill Williams - 0.2.0
- Configurable embedded-terminal appearance: font, size, background and text
  colour (Settings -> Terminal appearance).
* Thu Sep 10 2026 Barrie O'Neill Williams - 0.1.0
- Initial package.
