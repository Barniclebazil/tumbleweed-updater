# Cleaning up unneeded packages

Read this before changing `unneeded.py`, `cleanupdialog.py` or
`helper/remove-unneeded`. Menu → Clean up… lists packages that were installed
automatically for other software and that nothing needs now, and packages that no software source
has any more. It removes the ones the user ticks. It was added after an update conflicted over `ghc-skylighting`, which
was only there for `ghc-pandoc`, which nothing needed.

## 1 Terms

zypper keeps two lists, and they are easily confused:

1. Unneeded (`zypper packages --unneeded`): installed automatically, and no longer
   required, recommended or supplemented.
2. Orphaned (`zypper packages --orphaned`): in no active software source. The user
   may have installed such a package from a file on purpose, as with Google Earth.
   A source that is only switched off orphans its packages as well.

The user decided that nothing is removed automatically and that nothing is ticked
when the window opens. Orphaned packages were first listed without a tickbox. The
user asked for one after trying the window.

## 2 Making the list

`unneeded.find()` works without a password, since `zypper packages` and `rpm -qa`
do. `leftovers.py` answers a different question, about packages that an update
would remove, and lends this module its rpm functions.

1. zypper names only the top of each chain: `ghc-pandoc`, but not what came with
   it. `_with_what_only_they_use()` adds every package that is in
   `/var/lib/zypp/AutoInstalled` and is used by nothing but packages already on
   the list.
2. A package is dropped from the list if anything that stays requires or
   recommends it. Every name in a condition such as "(a if b)" counts as used.
3. Never listed: a package asked for by name, a package installed in several
   versions, anything that provides `multiversion(…)` such as a kernel, and what
   this app runs on (`_THIS_APP_USES`). The last rule is needed because after
   `make install` the package database does not know that the app is there.

## 3 Leftovers and doubtful packages

The computer keeps no reliable record of what a person uses. A package is
therefore a plain leftover only when it shows no sign of use. Otherwise it goes in
the second group, with the first of these reasons that applies (`Why`):

1. It has an entry in the application menu.
2. It includes a command.
3. It includes a service, a timer, an autostart entry or a scheduled job.
4. It belongs to a package that is staying, as a translation does. A package added to go
   with two others belongs to neither once one of them goes (`_System.lost_its_reason()`).
5. It was added for a device, or for a package that is no longer there.
6. It includes files other than libraries, licences, manuals and translations. This
   finds plug-ins such as `qt6-sql-mysql`, which a program looks for while it runs
   and which no package declares. A library counts as one only with a version in its
   file name. The `libnss_…` libraries do not count, because glibc loads them by
   name.
7. A doubtful package uses it.
8. It belongs to a doubtful package. Without this rule the translations of a
   doubtful program were plain leftovers.

The window shows packages with reasons 7 and 8 below the package concerned.

One limitation remains. A program that was compiled or downloaded outside zypper
may use a library that is listed as a plain leftover. The snapshot is the way back.

Orphaned packages are a group of their own ("No longer updated"). Unlike the others,
an orphan may be used by something that is staying, and removing it would take that
as well. `_sort_orphans()` therefore gives a tickbox only to an orphan that is used by
nothing but packages in the window, and that is installed in one version. The others
are listed with the reason. The question before a removal says how an orphan could be
got back, since no software source has it.

The box below the list shows the selected package's version, commands and
description, to help with a doubtful one. `find()` reads the descriptions of the
listed packages in one rpm query. The packages are not sorted by them, so a missing
answer leaves the text empty and is not an error. The commands come before the
description, because a long description pushed them out of view. `_unwrapped()` takes
out the line breaks that packagers put in to fit a terminal.

## 4 Ticking

zypper removes whatever uses a package together with it, and a run that cannot ask
does so without a question. `CleanUpDialog._tick()` therefore ticks everything that
uses a ticked package, and unticks everything that an unticked package uses. A
package with reason 7 or 8 is ticked along with the last package it was there for
(`Item.kept_by`), and only at that moment. Otherwise a package that the user had
unticked came back with the next unrelated tick.

## 5 Removing

`helper/remove-unneeded` runs under its own polkit action, which is plain
`auth_admin`: each removal asks for the password. `unneeded.remove()` then does the
following as root:

1. Makes the list again, and refuses any name that is not on it.
2. Starts `zypper rm --name --no-clean-deps`, and reads the summary it prints before
   it asks whether to continue.
3. Answers yes only if the summary is the removal of exactly the packages asked for
   and no other change. In any other case it hangs up, and zypper changes nothing.
4. Asks rpm which of the packages are left. The exit code does not decide, because
   it is also non-zero when a package was removed but its own script complained.

This is one run of zypper, which holds the package lock from the summary to the end.
A separate dry run would leave a gap, in which another program could install
something that needs one of the packages, and zypper would then remove that as well.

zypper takes its answer from `/dev/tty` and not from standard input, so it is given a
pseudo-terminal. Its output goes through a pipe and stays XML.

SIGHUP is ignored, so a removal that has started finishes even if the helper goes
away. The window cannot be closed while it runs, and Quit asks the user to wait: Qt
does not quit while a window refuses to close. `helper/check` leaves its last result
alone during a removal, as it does during an update, and the main window checks for
updates afterwards. After a failure, the window works out from the new list how many
of the packages are gone.

The snapshots before and after come from `snapper-zypp-plugin`, as for an update.
The question before a removal says so, or says that the plug-in is missing. Disk
space becomes free only when the snapshots that contain the packages are deleted.

## 6 The list of what was removed

Each removal is added to `removed-packages.log`, beside the saved update logs. zypper
has a history of its own, but `/var/log/zypp/history` cannot be read without root. An
entry has the date and time, and the version, size and summary of each package, under
the title of the group it was in. A package that turns out to be missed is most likely
to be one from "You may be using these".

1. The packages are written down when the removal starts and the result when it ends,
   so the entry is there even if the app does not reach the end. After a failure the
   result names the packages that are gone.
2. There is one file, and it is never cut short. Somebody may miss a package months
   later, and the 20 update logs that are kept would have pushed it out by then.
3. The window writes it as the user. The helper runs as root and does not write in
   anybody's home folder. A list that cannot be written does not stop the removal, and
   the window then does not say that there is one.

## 7 Measurements

Measured on 26 December 2026 with zypper 1.14.103 and libzypp 17.38.19. Removals were
done on a copy of the package database, except for item 9.

1. zypper listed 36 unneeded packages. With what only they use there were 250, with
   an installed size of 1 015MB: 95 plain leftovers (174MB) and 155 doubtful packages
   (841MB). Making the list took 2.3 seconds.
2. A dry run for `ghc-text` alone listed 110 packages, with exit code 0 and no
   question. Of the 250 packages, 214 would have taken others with them.
3. For 315 selections made by ticking in the window (each package alone, each group,
   everything, and 60 random sequences of ticking and unticking), zypper's dry run
   matched the selection every time.
4. At the question, the answer "n" and a terminal that hangs up both gave exit code 4
   and removed nothing. So did hanging up at a question from the solver, which
   `glibc` and a package locked with `zypper addlock` both raise.
5. `unneeded.remove()` refused `ghc-text` alone, and removed the 95 plain leftovers.
   An earlier trial with two packages gave exit code 107 although both were gone,
   because the copy had no `ldconfig` for the packages' own scripts to run.
6. For the orphan `google-earth-pro-stable`, the summary was that one package. The
   removal then failed with exit code 8, because the copy had no `/bin/sh` for the
   package's uninstall script. zypper asked "Abort, retry, ignore?", the terminal hung
   up, and the package stayed. A complete removal of an orphan has not been measured.
7. A clean-up prevents an update from stopping at a question only if it includes the
   package that the question is about. The conflict of 26 December 2026 was about
   `ghc-pandoc` and `ghc-skylighting`. The second is a doubtful package, because it
   includes a command. A dry run of `zypper dup` on copies gave:

   | Removed first | Packages removed | Question from zypper |
   |---|---|---|
   | nothing | 0 | yes, about both |
   | the plain leftovers | 95 | yes, about `ghc-skylighting` |
   | `ghc-pandoc` and `ghc-skylighting` | 2 | no |
   | the plain leftovers and `ghc-skylighting` | 96 | no |

8. Reading the descriptions of all 251 listed packages took 0.04 seconds. One of them
   is not valid UTF-8. rpm does not read `\x1e` in a query as an escape, but passes
   the character itself through.
9. The user removed `libjasper7` on the real system, through the window and the password
   prompt. rpm no longer had it, the list of removals had the entry with its result, and
   the check for updates that follows ran by itself.
