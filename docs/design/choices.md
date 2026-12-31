# Choices during an update

Read this before changing `clash.py`, `choices.py`, `questions.py`, or the `--window`,
`--remove`, `--switch` and `--keep` options of `helper/run-update`. It lists what an update
can ask, how the window recognises each question, what it recommends and on what basis. The
screen that shows it all is in [window.md](window.md), section 3.

The user decided on 26 December 2026 that a conflict is answered in the window, that the
app says what it recommends, and that the terminal stays available at any time.

## 1 Rules for a recommendation

The answers are compared in this order, and the first rule that separates them decides:

1. An answer that takes away something still in use is never recommended.
2. An answer that can be undone comes before one that cannot. Keeping a package can be
   undone at the next update. A removal can be undone with a snapshot, if there is one.
3. An answer that leaves the computer partly updated is recommended only when it leaves
   fewer packages behind than the others.
4. An answer that lowers a security check is never recommended.
5. Of the answers that remain, the one that installs the most updates is recommended.

An answer that takes away what the computer needs to start or to be updated, or what this
app needs to run, is not offered at all (`clash.ESSENTIAL`, `clash.OWN`). `run-update`
refuses it as well. Only holding it or waiting is left then.

The recommended answer is selected when the screen opens. If nothing is recommended,
nothing is selected, and Update now stays grey until the user selects an answer. Nothing
is installed or removed until the user presses the button. Where no rule separates the
answers, or the decision belongs to the user, as with a licence, nothing is marked
"Suggested".

### 1.1 Terms

The user chose these terms on 26 December 2026 so that the window is technically correct.
Most are zypper's own. They are used in every window, in the terminal's introduction and
in this note:

| Term | Meaning | Not used |
|---|---|---|
| conflict | Packages that cannot be installed together | clash |
| hold | Leave a package at the currently installed version for now. The app does it with a temporary lock, for a week. zypper says "keep obsolete" and "locked", but a lock of zypper's own lasts until it is removed | keep, stay behind |
| currently installed version | – | the version you have |
| remove | – | go, cannot stay |
| all updates, the other updates | Everything the check found, and the updates that can be installed while packages are on hold | everything, the rest |
| vendor | Whoever built a package. Explained where it first matters | supplier |
| dependency | A package installed because another one needs it | added to go with other software |

The code still says `clash`, `keep`, `supplier_changes` and `--keep`, since these names are
in the status file and in the helper's options.

### 1.2 Waiting first

The user decided on 26 December 2026 that the screen gives the reason for a conflict, says
that it is usually best to wait a few days, and then says to choose an option to proceed now
(`choices._advice()`). "Suggested" marks the better option for somebody who does not wait.

| Situation | What the text says |
|---|---|
| Most conflicts | Some packages have been updated before others that depend on them. Wait a few days and check again |
| Packman or VideoLAN is behind | The same, until that vendor has caught up |
| No software source has the package any more, or the vendor's source is switched off, or both vendors' sources are switched on | Nothing about waiting, since time does not resolve it |
| There is no option to offer | Wait, and choose when to be reminded |

## 2 Choices found by the check

The check finds these before anything starts, so the window can show both outcomes in
full. `clash.explain()` works them out with further dry runs, which change nothing.

| Situation | What zypper does | Recommended | Rule |
|---|---|---|---|
| Installing all updates removes packages that nothing uses | Asks | Remove them | 5 |
| Installing all updates removes a package that is in use | Asks | Hold it, install the other updates | 1 |
| The same, but no active software source has the package | Removes it without asking | Hold it, install the other updates | 1 |
| A package can only be updated from another vendor | Asks | Hold it, install the other updates | 2 |
| A source offers a new version whose library it does not have yet | Asks | Hold it, install the other updates | 1 |
| A software source was switched off | Asks about each of its packages | Hold them. The card says to switch the source back on instead | 1 |
| Packman or VideoLAN is behind openSUSE | Asks. With "Allow packages to change vendor" on, replaces their packages without asking | Hold them, install the other updates (section 2.6) | 1, 2 |
| Installing all updates removes something from `clash.ESSENTIAL` or `clash.OWN` | Asks | Hold it, install the other updates. Removing is not offered | 1 |
| A software source is unreachable | Asks about each of its packages | No choice is shown. The banner says to wait ([checking.md](checking.md), section 9) | 1 |
| A package is replaced by one with another name | Removes the old one without asking | No choice is needed | – |
| A package goes back to an older version | Does it without asking | No choice is needed. It is in the list | – |

"In use" is decided by `leftovers.still_wanted()`: the user installed the package, or a
package that stays requires or recommends it in the version it has after the update, or it
has a menu entry, or this app or the computer cannot do without it (`clash.vital()`). A
package that includes a system service also counts, because a service runs without anybody
opening it. Section 2.7 lists what does not count.

A command does not count as use, but the window names it. The Clean up window lists such a
package under "You may be using these" and recommends nothing, because removing it there
gains only disk space. Here the package holds other updates back, so removing it is
recommended, and the card for that answer names the command.

### 2.1 Removals zypper does not ask about

Measured on zypper 1.14.101 with test packages: `left` needed version 1 of a library and
was in no software source. The update of that library removed `left` without a question.
With `-y` it would have gone unseen. The same package asked a question when a source still
offered it. This affects programs installed from a downloaded file.

The check therefore treats such a removal as a choice (`ZypperResult.unasked`) if the
package is still in use. The choice is then shown even to a user who prefers the terminal,
because the terminal would not ask. The text says that no software source has the package
any more, so the question returns with later updates until the package is removed.

The same applies to packages that would lose their extra codecs because Settings lets
packages change vendor (section 2.6).

A package that is replaced is left out. So is one that comes in under the same name in the
same update, as a driver for the next kernel does.
`zypper search --details --obsoletes --match-exact "NAME = VERSION"` names what replaces
it, and that package is among those going in. The version is part of the question on
purpose. By name alone, zypper lists xorg-x11-server for every version of
xorg-x11-driver-video, although it replaces only versions below 7.6_1 (measured, zypper
1.14.103). One search takes 0.4s.

### 2.2 Working out "hold"

`clash.keep()` pins packages, which is what zypper calls a lock, in a temporary file:

1. The first pins are the packages that would be removed or change vendor.
2. A dry run follows. If zypper reports a conflict, the names in the first solution that
   consists only of "keep obsolete …" lines are pinned as well, and the dry run is
   repeated.
3. After two rounds, or where no solution only keeps, every installed package that zypper
   names in its list of problems is pinned too. zypper asks about the first problem only,
   but its XML output lists them all as messages.
4. The attempt ends after 20 rounds.
5. The result counts only if nothing is removed and nothing changes vendor.

Step 3 is for programs that need the previous version of Qt. The packages that use Qt are
then held back one or two per round. With the lists of 26 December 2026 and Qt altered to a
newer version, the attempt had not ended after 20 rounds (9.9s), and the window offered
only the removal. Without step 3 it took 58 rounds (29.8s), with it 12 (6.7s). In both
cases 15 packages were updated and 102 stayed.

Sometimes every update can be installed with the package on hold. That is so when the
installed version is newer than the one its source has now, as with wine-mono in section
2.6. The text then says that the updates conflict with the package, and does not say that
installing them requires removing it (`ZypperResult.holds_nothing_back`).

If no such result is found, the window offers no "Hold" card and recommends waiting.
Measured on 26 December 2026 with `ghc-pandoc` and `ghc-skylighting`: two rounds, 1.3s,
31 further packages pinned and 7 updated. The 7 passed `rpm -U --test`, and the number of
unmet requirements on the copy was the same before and after.

The pins are never written to `/etc/zypp/locks`. `ZYPP_CONF` points to a temporary copy
of the configuration whose `locksfile.path` names the temporary file, which also holds
the user's own locks. It is the same copy that carries the minimum download speed.

The solutions are read in English (`LC_ALL=C`), in a dry run that nobody sees.

### 2.3 Carrying out the answer

With `--window=N`, `run-update` makes its own dry run after the refresh and before the
update. N is a number that the window gives each update, so that the plan of an earlier
one is never taken for this one's.

1. `--remove=NAMES`: the packages that `--force-resolution` removes must be exactly
   NAMES, apart from replaced ones. `--remove=` with nothing after it means that nothing is
   removed.
2. `--switch=NAMES`: with the above, the packages that change vendor must be exactly
   NAMES, unless the user allows vendor changes in Settings.
3. `--keep=NAMES`: the pins are worked out again. Nothing may be removed, apart from
   replaced packages, and nothing may change vendor.
4. None of these: the dry run must not stop at a conflict or remove something in use.

The helper writes the result to `/run/tumbleweed-updater/plan.json` (`statusfile.Plan`). If
a condition is not met, the outcome is "changed", the helper ends with exit code 4, and
nothing has been installed. The window then checks again and shows the new choice.

The options are compared by package name. If the same packages would go but at other
versions than those listed, the update goes ahead.

### 2.4 The list on the screen and what zypper does

zypper works the update out again after the helper's dry run, and in principle another
program could refresh the package lists in between. The window therefore answers zypper's
"Continue?" only if all of these are true (`UpdateRunner.plan_holds` and `_on_quiet()`):

1. The plan is there, belongs to this update and has no error.
2. zypper has not asked how to settle a conflict.
3. The package lists are the ones the plan was made from. `sources.package_lists()` reads
   the checksum and time of each list from `/var/cache/zypp/solv/*/cookie`. zypper has its
   lock by the time it asks, so the lists cannot change after that.

If the package lists differ, the window answers "no" and reports that the updates have
changed. If the plan does not hold, the question is left to the user, in the terminal.

### 2.5 Pause after "Hold"

The same conflict is not raised again for seven days (`choices.PAUSE_DAYS`,
`SettingsStore.keeping()`). It is the same if every package in use that it is about is
already on hold (`choices.same_clash()`). A library that nothing uses may join them, and one
of them may be resolved. If no package in use is left in it, the question is asked again.
Until 31 December 2026 the packages at stake had to be exactly the same, and the user was
asked about libcodec2 four times in four days. Other updates
are still shown, counted and installed, always with `--keep`. Without the pause, the
question would come back with every check, since holding a package does not settle the
conflict. The pause starts when the update has finished, ends early if the conflict goes away or
becomes another one, and "Choose again" in the banner ends it at any time. The checks
themselves are made without the pins, so the first check after the conflict is resolved
offers every update, those of the held packages included. When the seven
days end while the window is open, the next render shows the choice again.

### 2.6 Packman, VideoLAN and codecs

`opi codecs` adds the Packman source and installs its versions of FFmpeg, VLC, the
GStreamer plug-ins and Mesa. The VLC project has a source of its own (VideoLAN). Both
rebuild their packages after openSUSE has changed a library, so for some days the two do
not fit together. Most of the conflicts in the table below are of this kind, and the advice in
those threads is to keep what is installed and wait. The app calls that "hold".

1. `clash.EXTRA_SUPPLIERS` names the two vendors. A package belongs to one if its vendor
   contains the word. The conflict is about that vendor if a package at stake, or an
   installed package named in zypper's description of the problems, belongs to it.
2. `ZypperResult.suppliers` also records whether a source of that vendor is switched on.
   If so, the text says that such a conflict often resolves itself. If not, it says to switch the
   source on again, or to install all updates if the packages are no longer wanted.
3. If both sources are switched on, the text recommends using only one of them.
   `ZypperResult.vendor_change` has the vendor before and after, for "from Packman to
   openSUSE". Only zypper's text output with `--details` gives both, as "old -> new" on the
   last line about each package (measured, 1.14.101). They are shown if every package
   changes alike and both have a name. Many vendors have only an address.
4. With `--allow-vendor-change`, zypper replaces Packman's packages with openSUSE's while
   Packman is behind, without a question. Support for some kinds of video is lost that way.
   The check makes a choice of it if Packman's source is switched on. If it is switched off,
   the replacement is what the user wants, and there is no question.

Forum conflicts, reproduced in a container on 26 December 2026. "Hold" stands for holding the
packages at stake and installing the other updates:

| Conflict | Forum thread | Recommended |
|---|---|---|
| VLC 3.0.21 in openSUSE, 3.0.20 in Packman | [175820](https://forums.opensuse.org/t/175820), [175858](https://forums.opensuse.org/t/175858) | Hold |
| Packman's FFmpeg needs a library that no source has | [195230](https://forums.opensuse.org/t/195230) | Hold |
| `this-is-only-for-build-envs`, FFmpeg "mini-libs" | [192672](https://forums.opensuse.org/t/192672), [196477](https://forums.opensuse.org/t/196477) | Hold |
| FFmpeg missing from Packman for a time | [196489](https://forums.opensuse.org/t/196489) | Hold |
| Mesa from Packman behind openSUSE's | [173549](https://forums.opensuse.org/t/173549), [184233](https://forums.opensuse.org/t/184233) | Hold |
| VLC from VideoLAN without the matching codecs | [188163](https://forums.opensuse.org/t/188163) | Hold |
| Packman removed, its packages still installed | [192725](https://forums.opensuse.org/t/192725) | Hold. The text says to install all updates if they are no longer wanted |
| Leftover codec package owns a file of an update | [171643](https://forums.opensuse.org/t/171643) | Stop. The card names the package (section 3) |
| More than 70 problems at once | [193592](https://forums.opensuse.org/t/193592) | Hold |
| Old input method blocks the Qt update | [188952](https://forums.opensuse.org/t/188952) | Hold. The text says that this returns until the package is removed |
| cjs and gjs exclude each other | [194690](https://forums.opensuse.org/t/194690) | Hold. The other card says that it removes the GNOME desktop |
| tlp and tuned exclude each other | [175858](https://forums.opensuse.org/t/175858) | Hold |
| pipewire-aptx and wine-mono when a server is out of step | [185454](https://forums.opensuse.org/t/185454) | Hold |
| systemd would be removed | [193437](https://forums.opensuse.org/t/193437) | Hold. Removing is not offered |
| A folder is in the way of a file (httrack) | [196489](https://forums.opensuse.org/t/196489) | Retry once, then skip that package |

Not covered, because zypper reports no conflict:

1. A download server offers an older snapshot than the one installed, and thousands of
   packages go back a version ([185454](https://forums.opensuse.org/t/185454)). The list
   shows them, without a warning.
2. The openh264 package is replaced by an empty one, and H.264 video no longer plays
   ([186237](https://forums.opensuse.org/t/186237)).

### 2.7 Removals that are no conflict

On 31 December 2026 the app had held `libcodec2-1_2` for three days as a conflict. No
package used it, zypper asked nothing about it, and openSUSE lists it for removal
(`weakremover(…)` in `openSUSE-release`). According to zypper's history on the user's
computer, `zypper dup` removed 149 packages between September and December 2026, and 139 of
them were libraries. The package name of a library contains its version, so the next version
comes in as another package and the old one goes. An update of that kind must not raise a
question.

| Removal | Why it was called a conflict | Now |
|---|---|---|
| A library whose users move to the next version in the same update | The users were judged by their installed version | They are judged by the version the update installs (`leftovers._on_offer()`) |
| A copy of a library for newer processors (`…-x86-64-v3`) | It has a supplement, `(libfoo = 1.2 and patterns-glibc-hwcaps-x86_64_v3)`, and every supplement counted | It never counts by itself. Without it, programs use the ordinary library |
| A package added to go with two others, one of which goes | The same | The supplement is read as a condition (`leftovers.holds()`). It counts only while it still holds |
| A package named after "if" in a dependency, as b in "(a if b)" | Every name counted | Only what is asked for counts |
| A pattern that openSUSE has dropped | The user or the installer chose it | It contains no program, and its packages stay. In a conflict that zypper asks about it still counts |
| A driver that comes in again for the next kernel | Its old version goes | It counts as replaced |
| A package that was on hold before | zypper had forgotten that it installed the package by itself | `run-update` puts that back |

These still raise a question:

1. A package the user installed by name, a library included. A program that did not come as
   a package may use it, and rpm does not know. The libraries that `opi codecs` installs by
   name are among these.
2. A package that the new version of its user still requires. zypper never leaves a
   requirement unmet, so something else provides it then, and that may do less. FFmpeg's
   "mini-libs" are an example.
3. A package that is still recommended.
4. A package with a command that a pattern lists, also if the pattern's new version does not.
   The installer gave the program to the user, and openSUSE has now dropped it.
5. A package added for a device, whatever else it was added for. Nobody can tell from the
   package lists whether the device is there.
6. A kernel, although the next one comes in under the same name. It may be the one in use.
7. Anything about which zypper or rpm gives no answer.

The new versions are looked up with one call of `zypper info --requires --recommends`, with
the name of every package that comes in. A new package counts as well, since it may be a
part split off from one that is installed. `zypper search` is not suitable. It finds a
dependency such as "(gdm or lightdm or sddm)" by its first name only, and a draft that used
it left out packages that were still in use. For the 3 976 packages on the user's computer,
`zypper info` lists the same dependencies as rpm, apart from two kinds that make no
difference here: what a package provides itself, and older versions of glibc. It takes 2.4s
for 581 packages and about 15s for 3 900 (measured, 1.14.101 and 1.14.103). If it shows
another version than the one that comes in, the installed version counts too.

zypper keeps the packages it installed by itself in `/var/lib/zypp/AutoInstalled`. An
update in which such a package is locked takes it off that list, and it then looks as if the
user had chosen it (measured, 1.14.101, with and without a lock).
`leftovers.mark_automatic()` puts back those that were on the list before, as soon as zypper
has ended. zypper read the restored list correctly, and the marks were still there after a
further zypper transaction. A lock of the user's own in `/etc/zypp/locks` has the same
effect. The app does not correct that.

Test packages for ten removals were offered to both versions of the code in the container
on 31 December 2026. zypper asked nothing. The old code raised a question about all ten.
The new code raises it about three: a program chosen by name, a package still recommended
and a library whose place is taken by another provider.

The container itself is a Tumbleweed system of 3 October 2026 with 544 packages. It was also
offered the real package lists of 31 December 2026, in dry runs only. zypper would remove 10
packages, and it asked nothing. The old code raised a question about seven of them, all
libraries. The new code raised none.

## 3 Questions while the update runs

zypper 1.14.103 has 26 kinds of question (`src/output/prompt.h` in its source). These can
come up in `zypper refresh` and `zypper dup`. All but the last were provoked in a
container with test packages (section 5).

| Question | When | Enter alone means | Recommended | Rule |
|---|---|---|---|---|
| Continue? | Before the download | Yes | The user decides, on the Confirm screen | – |
| How to settle a conflict | Before Continue | Cancel | Stop. The window checks again and shows the choice of section 2 | – |
| Trust this signing key? | Refresh | Reject | Reject the key | 4 |
| Agree to this licence? | After Continue | No | None | – |
| A file could not be downloaded: abort, retry, ignore? | Download | Abort | Retry twice, then stop. Nothing has been installed | 3 |
| Damaged file: unblock or discard? | Download | Discard | Discard, then retry | 4 |
| Two packages contain the same file: continue? | Before the first install | No | Stop. Nothing has been installed. If one of the packages is already installed, the card names it and points to Clean up, since a leftover package would cause the same question again | 2 |
| A package could not be installed: abort, retry, ignore? | Install | Abort | Retry once, then skip that package | 3 |
| View the notifications now? | At the end | No | Answered "yes" by the app: the text goes to the terminal and the log | – |
| Unsigned or unverified source | Refresh | No | No | 4 |
| User name and password for a source | Refresh | – | None. Answered in the terminal | – |

Skipping one package is recommended over aborting because of what each leaves behind.
Aborting at package 20 of 40 leaves 20 packages at the old version beside 20 new ones.
Skipping leaves one. The finished screen then says that something was left out.

Flatpak asks "Proceed with these changes?" once for each installation, after listing any
new permissions. fwupdmgr asks "Perform operation?" for each device, and never gets `-y`
(hard rule 3). The window shows their own text with the two answers.

### 3.1 Recognising a question

The words are translated, so they are not read. Two things are the same in every language:

1. The shape. zypper ends every question with `[options] (default): `, Flatpak with
   `[Y/n]: ` and fwupdmgr with `[Y|n]: `. The line has no line break after it. It counts
   as a question once nothing has followed for 0.4s, or for 2s if the kind is not known.
2. The stage. The helper prints its own headings ("==>") in English, and
   `progress.py` knows whether anything has been downloaded or installed.

`questions.Listener` follows the output and turns the two into a kind. These details
separate questions of the same shape:

1. "Continue?" and a failed download have the same three answers. A download follows a
   counter, or at least an agreed "Continue?".
2. "v" at "Continue?" shows more and asks again. It does not count as agreement.
3. Only the question about a signing key has a bare "?" among its answers.
4. The list of conflicting files begins with "File /" in every language, so the question
   after it is not taken for a licence.
5. A failure counts as a failed package only if the words name the package that is being
   installed. A download between two packages can fail with the same shape.

Anything not recognised is answered in the terminal. The screen shows the question and asks
the user to press Show terminal, and the headline says that the update needs an answer.
That is the rule for every question added to zypper later. The terminal does not open or
close by itself ([window.md](window.md), section 3.5).

Answers are sent as `#1`, `#2` and so on, which zypper accepts in every language. Measured
in English, German and French. Flatpak and fwupdmgr take `y` and `n` in every language.
Ctrl-U goes before each answer, so that half a word typed in the terminal is not sent with
it.

### 3.2 "Install without asking me to confirm"

In the window this skips the Confirm screen only. zypper then runs without `-y`, and the
window answers "Continue?". With `-y` zypper would also answer "abort" to a failed
download, although a second attempt might have worked. Licences are agreed to
automatically, as the tooltip in Settings says. In the terminal view the option adds `-y`
as before.

Enter alone is always zypper's own default. If the window took another question for
"Continue?", the answer would be the one that `-y` gives.

## 4 Results that need no answer

1. Exit code 107: everything is installed, but the set-up script of a package reported an
   error. It counts as a finished update, with a note. zypper gives the same code when a
   package was skipped, and the finished screen then names that package instead.
2. Exit code 8 after the first install: the update stopped part way. The list shows which
   packages were installed.
3. A full disk shows up as a package that could not be installed. The check knows the space
   the update needs, so a warning before the start is possible. It is not built.

## 5 Measurements

The container `localhost/twu-ci` has zypper 1.14.101, `rpmbuild` and `createrepo_c`. It
runs with `--network=none`, and test packages of a few kilobytes provoke each question.
Nothing on the computer itself is changed. The window's runner, `run-update` and zypper ran
together there on 26 December 2026:

| Case | Language | Result |
|---|---|---|
| New version whose library is missing, hold | English, German | The package stayed, the other updates were installed |
| The same, remove | English | The package was removed, all updates were installed |
| The same, with an agreement to remove nothing | English | Refused as changed, nothing installed |
| Removal zypper would not ask about, not agreed to | English | Refused as changed, nothing installed |
| Package replaced under another name | English | Installed, not counted as a removal |
| New signing key, rejected | English | Asked. The source was left out |
| New signing key, trusted | English, German | Asked. The update was installed |
| Source with a wrong signature | English, German | Key and signature asked about, nothing installed |
| Licence, agreed and refused | English, German, French | Asked. Installed, or nothing installed |
| File missing from the source | English, German | Asked. Stopping left everything as it was |
| Damaged file | English, French | Asked. Discarded, then offered again |
| Two packages with the same file | English, German | Asked before the first install. Nothing installed |
| Set-up script that fails before the install | English, German, French | Asked. Skipping it left the old version |
| Package with a message | English, German | Answered by the window, message in the terminal |

The container has no language files, so `/usr/lib/locale` and `/usr/share/locale` of the
computer are mounted for the other languages. A licence is an `<eula>` element of the
package in the source's `primary.xml`. In the user's sources no package had one on
26 December 2026.

The forum's conflicts (section 2.6) were rebuilt twice on 26 December 2026:

1. As test packages of a few kilobytes, 13 conflicts in all. The real `run-update` and zypper
   then carried out both answers, with "Allow packages to change vendor" off and on: 52
   updates. In 51 exactly the packages on the card changed, and no package had an unmet
   requirement afterwards. In one, zypper crashed before it installed anything. A further
   conflict, in which systemd would go, offered only "Hold", and `run-update` refused the
   removal when it was asked for directly.
2. As altered copies of the real package lists, in a container with Tumbleweed, VLC and what
   `opi codecs` installs (40 packages from Packman). Eight situations, dry runs only.

The crash is a segmentation fault of zypper 1.14.101. It came in 6 of 240 dry runs of one of
the conflicts with `--force-resolution`. With packages on hold and without that option, it
came in 3 of 24 updates of another (FFmpeg missing from Packman), each time before anything
was installed. zypper 1.14.103 did not crash in 920 dry runs, 240 of them of that second
case. `sources.dry_run()` repeats a run that crashed once. An update that crashes ends with
"The update did not finish" and can be started again.

The user's own conflict was worked out on the computer itself, with dry runs only. Neither
answer has been carried out there yet.
