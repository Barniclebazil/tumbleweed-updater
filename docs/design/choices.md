# Choices during an update

Read this before changing `clash.py`, `choices.py`, `questions.py`, or the `--window`,
`--remove`, `--switch` and `--keep` options of `helper/run-update`. It lists what an update
can ask, how the window recognises each question, what it recommends and on what basis. The
screen that shows it all is in [window.md](window.md), section 3.

The user decided on 26 December 2026 that a clash is answered in the window, that the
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

The recommended answer is selected when the screen opens. Nothing is installed or
removed until the user presses the button. Where no rule separates the answers, or the
decision belongs to the user, as with a licence, nothing is marked "Suggested".

## 2 Choices found by the check

The check finds these before anything starts, so the window can show both outcomes in
full. `clash.explain()` works them out with further dry runs, which change nothing.

| Situation | What zypper does | Recommended | Rule |
|---|---|---|---|
| Installing everything removes packages that nothing uses | Asks | Remove them | 5 |
| Installing everything removes a package that is in use | Asks | Keep it, install the rest | 1 |
| The same, but no active software source has the package | Removes it without asking | Keep it, install the rest | 1 |
| A package can only be updated from another supplier | Asks | Keep it, install the rest | 2 |
| A source offers a new version whose library it does not have yet | Asks | Keep it, install the rest | 1 |
| A software source was switched off | Asks about each of its packages | Keep them. The card says to switch the source back on instead | 1 |
| A software source is unreachable | Asks about each of its packages | No choice is shown. The banner says to wait ([checking.md](checking.md), section 9) | 1 |
| A package is replaced by one with another name | Removes the old one without asking | No choice is needed | – |
| A package goes back to an older version | Does it without asking | No choice is needed. It is in the list | – |

"In use" is decided by `leftovers.still_wanted()`: the user installed the package, or a
package that stays requires or recommends it, or it has a menu entry. A package that
includes a system service also counts, because a service runs without anybody opening it.

A command does not count as use, but the window names it. The Clean up window lists such a
package under "You may be using these" and recommends nothing, because removing it there
gains only disk space. Here the package holds other updates back, so removing it is
recommended, and the card for that answer names the command that goes.

### 2.1 Removals zypper does not ask about

Measured on zypper 1.14.101 with test packages: `left` needed version 1 of a library and
was in no software source. The update of that library removed `left` without a question.
With `-y` it would have gone unseen. The same package asked a question when a source still
offered it. This affects programs installed from a downloaded file.

The check therefore treats such a removal as a choice (`ZypperResult.unasked`) if the
package is still in use. The choice is then shown even to a user who prefers the terminal,
because the terminal would not ask.

A package that is replaced is left out. `zypper search --details --obsoletes --match-exact
"NAME = VERSION"` names what replaces it, and that package is among those going in. The
version is part of the question on purpose. By name alone, zypper lists xorg-x11-server for
every version of xorg-x11-driver-video, although it replaces only versions below 7.6_1
(measured, zypper 1.14.103). One search takes 0.4s.

### 2.2 Working out "keep"

`clash.keep()` pins packages, which is what zypper calls a lock, in a temporary file:

1. The first pins are the packages that would be removed or change supplier.
2. A dry run follows. If zypper reports a clash, the names in the first solution that
   consists only of "keep obsolete …" lines are pinned as well, and the dry run is
   repeated, up to 20 times.
3. The result counts only if nothing is removed and nothing changes supplier.

If no such result is found, the window offers no "keep" card and recommends waiting.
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
2. `--switch=NAMES`: with the above, the packages that change supplier must be exactly
   NAMES, unless the user allows supplier changes in Settings.
3. `--keep=NAMES`: the pins are worked out again. Nothing may be removed, apart from
   replaced packages, and nothing may change supplier.
4. None of these: the dry run must not stop at a clash or remove something in use.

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
2. zypper has not asked how to settle a clash.
3. The package lists are the ones the plan was made from. `sources.package_lists()` reads
   the checksum and time of each list from `/var/cache/zypp/solv/*/cookie`. zypper has its
   lock by the time it asks, so the lists cannot change after that.

If the package lists differ, the window answers "no" and reports that the updates have
changed. If the plan does not hold, the question is left to the user, in the terminal.

### 2.5 Pause after "keep"

The same clash is not raised again for seven days (`choices.PAUSE_DAYS`,
`SettingsStore.keeping()`). It is the same if the same packages are at stake. Other updates
are still shown, counted and installed, always with `--keep`. Without the pause, the
question would come back with every check, since keeping a package does not settle the
clash. The pause starts when the update has finished, ends early if the clash goes away or
becomes another one, and "Choose again" in the banner ends it at any time. When the seven
days end while the window is open, the next render shows the choice again.

## 3 Questions while the update runs

zypper 1.14.103 has 26 kinds of question (`src/output/prompt.h` in its source). These can
come up in `zypper refresh` and `zypper dup`. All but the last were provoked in a
container with test packages (section 5).

| Question | When | Enter alone means | Recommended | Rule |
|---|---|---|---|---|
| Continue? | Before the download | Yes | The user decides, on the Confirm screen | – |
| How to settle a clash | Before Continue | Cancel | Stop. The window checks again and shows the choice of section 2 | – |
| Trust this signing key? | Refresh | Reject | Do not trust it | 4 |
| Agree to this licence? | After Continue | No | None | – |
| A file could not be downloaded: abort, retry, ignore? | Download | Abort | Retry twice, then stop. Nothing has been installed | 3 |
| Damaged file: unblock or discard? | Download | Discard | Discard, then retry | 4 |
| Two packages contain the same file: continue? | Before the first install | No | Stop. Nothing has been installed | 2 |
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
4. The list of clashing files begins with "File /" in every language, so the question
   after it is not taken for a licence.
5. A failure counts as a failed package only if the words name the package that is being
   installed. A download between two packages can fail with the same shape.

Anything not recognised opens the terminal, and the headline says that the update needs an
answer. That is the rule for every question added to zypper later. The terminal closes
again after the answer if the user had not opened it.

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
| New version whose library is missing, keep | English, German | The package stayed, the rest was installed |
| The same, remove | English | The package was removed, the rest was installed |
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

The user's own clash was worked out on the computer itself, with dry runs only. Neither
answer has been carried out there yet.
