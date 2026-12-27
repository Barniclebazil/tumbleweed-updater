"""What the window says: its headlines and the sentences in its banner.

Qt-free, and kept apart from the window so the wording can be read, checked
and tested by itself. Written for someone who has never heard of a repository:
see "Conventions" in CLAUDE.md. banner.py decides which of these is shown.
"""

from __future__ import annotations

import textwrap
from datetime import date, datetime, timezone

from .sources import NEEDS_A_DECISION, ZypperResult

# Headline and tray tooltip when the check stopped at a question from the
# solver (ZypperResult.needs_decision). The same words in both places so the
# panel and the window cannot disagree.
WAITING_FOR_A_CHOICE = "A package conflict needs your decision"

# Follows sources.NEEDS_A_DECISION in the banner. That text is shared with
# sources.py and says nothing about putting the question off, which only the
# window can do.
PUT_OFF_A_QUESTION = "To decide later, choose when to be reminded."
# The banner once the question has been put off: one line, no buttons, and the
# way back to it is the update button, which stays live.
DEFERRED_QUESTION = (
    "Some updates are waiting for your decision. Press Update now when you are "
    "ready to decide."
)

# Why there are conflicts at all, and what to do about most of them.
WAIT_FIRST = (
    "Conflicts like this often occur when some packages have been updated before "
    "others that depend on them. It is usually best to wait a few days and check "
    "again, since that may resolve the conflict."
)

# What the window says when a check failed and nothing more specific is known.
# The reason, in zypper's or a helper's own words, goes in the banner's tooltip
# rather than its text.
CHECK_FAILED = (
    "The update check could not finish. Nothing on this computer has changed. "
    "Try Check now again later."
)
# The tray tooltip and the headline for the same thing.
COULD_NOT_CHECK = "Could not check for updates"
# Likewise for nothing to do: the tray once said "Up to date" here.
UP_TO_DATE = "Your system is up to date"
# The same while the user keeps packages that some of the updates clash with.
REST_UP_TO_DATE = "Everything else is up to date"
UPDATE_TO_CHOOSE = "Press Update now to see what you can do."
# After an update that was answered in the terminal, until the check that
# follows has found out what is left.
UPDATE_ENDED = "The update has ended"
CHECKING_WHAT_IS_LEFT = "Checking for remaining updates…"
# Above the terminal, while an update runs in it and after that.
ANSWER_BELOW = "If the update asks a question, type your answer in the terminal below."
DONE_READING = "Press Done to go back to the updates."
# Before the first check since the computer started: the list is kept in a
# place that is emptied at every start, so there is nothing to go by yet.
NOT_CHECKED_YET = "Not checked for updates yet"
# Nothing found, but the Flatpak check failed, so "up to date" would be a guess.
PARTLY_CHECKED = "Some updates could not be checked"
FLATPAK_NOT_CHECKED = (
    "Flatpak apps could not be checked for updates. This is usually "
    "temporary, so try Check now again later."
)

# Updates that are installed and need a restart to take effect. The headline
# when there is nothing else to say, and the line in the banner and the tray's
# tooltip.
RESTART_TO_FINISH = "Restart to finish updating"
RESTART_NEEDED = "Restart the computer to finish installing earlier updates."
RESTART_WHY = "Some of the updates take effect only after the computer restarts."

NO_SNAPSHOTS = (
    "System updates will not take a snapshot first, so you will not be able "
    "to roll back if one goes wrong. To fix this, install the "
    "snapper-zypp-plugin package, for example with: "
    "sudo zypper install snapper-zypp-plugin"
)

# Buttons that more than one place names.
UPDATE_BUTTON = "Update now…"
WAIT_BUTTON = "Wait for it and retry"
RESTART_BUTTON = "Restart now…"


def count(n: int, singular: str, plural: str | None = None) -> str:
    """A number with the word that goes with it: "1 update", "12 updates"."""
    return f"{n} {singular if n == 1 else (plural or singular + 's')}"


def names_text(names: list[str], most: int | None = 4) -> str:
    """Names in a sentence: "a", "a and b", "a, b, c and 9 more".

    *most* of None gives every name."""
    if most is not None and len(names) > most:
        shown, last = names[: most - 1], f"{len(names) - most + 1} more"
    else:
        shown, last = names[:-1], names[-1]
    return f"{', '.join(shown)} and {last}" if shown else last


def _it(names: list[str]) -> str:
    return "it" if len(names) == 1 else "them"


def _unused(z: ZypperResult) -> list[str]:
    """The packages that would go and that no other software uses."""
    return [name for name in z.would_remove if name not in z.still_wanted]


def _why_it_is_here(unused: list[str]) -> str:
    """The rest of a sentence about leftovers: why they came, who uses them.

    The same words before the update, in the terminal and while the question
    is asked: that is the moment somebody wonders what else a removal breaks.
    """
    return (
        f"{'was' if len(unused) == 1 else 'were'} installed automatically as "
        f"{'a dependency' if len(unused) == 1 else 'dependencies'}, and no other "
        f"installed package needs {_it(unused)} any more."
    )


def _why_it_matters(wanted: list[str]) -> str:
    it = _it(wanted)
    return f"You installed {it} yourself, or another package needs {it}."


def _requires_removing(z: ZypperResult, what: str, updates: str = "all updates") -> str:
    """Why *what* is at stake. Not every conflict needs a removal."""
    if z.holds_nothing_back:
        return f"These updates conflict with {what}."
    return f"Installing {updates} requires removing {what}."


def question_text(z: ZypperResult) -> str:
    """The notice when the check stopped at a question from zypper.

    The question reads as a riddle in zypper's words: it names libraries
    nobody has heard of and does not say whether anything uses them. So this
    says what installing everything would cost, whether that matters here, and
    which way to go. It never calls a removal safe, only unused by other
    software, because that is all clash.explain() can know.
    """
    going, wanted, unused = z.would_remove, z.still_wanted, _unused(z)
    if not z.settled:
        return f"{NEEDS_A_DECISION} {PUT_OFF_A_QUESTION}"
    if z.unasked and not going:
        return (
            f"These updates would change the vendor of "
            f"{names_text(z.supplier_changes)}. The vendor is whoever built the "
            "package. A program can lose features that way, such as support for "
            f"some video formats. {PUT_OFF_A_QUESTION}"
        )
    if not going:
        return (
            "Some of these updates conflict with installed packages. Nothing has "
            "to be removed, but you need to choose a solution. Press Update "
            "now and the terminal will list numbered solutions: type the number "
            f"of the one you want and press Enter. {PUT_OFF_A_QUESTION}"
        )
    if not wanted:
        it = _it(going)
        return (
            f"{_requires_removing(z, f'{count(len(going), "package")}: {names_text(going)}')} "
            f"{'It' if it == 'it' else 'They'} {_why_it_is_here(going)}\n\n"
            f"{WAIT_FIRST}\n\n"
            f"If you want to proceed now, press Update now. The terminal explains how "
            f"to remove {it}. The list below shows everything that would change."
        )
    too = (
        f" {names_text(unused)} would be removed too. No other installed package "
        f"needs {_it(unused)}."
        if unused
        else ""
    )
    return (
        f"{_requires_removing(z, names_text(wanted))} "
        f"{_why_it_matters(wanted)}{too}\n\n"
        f"{WAIT_FIRST} If you recently switched off a software source, switch it "
        "back on instead.\n\n"
        "If you want to proceed now, press Update now. The terminal explains how "
        f"to keep {names_text(wanted)}. The list below shows everything that "
        "would change."
    )


def answering_text(z: ZypperResult) -> str:
    """The notice while the update runs and zypper asks its question."""
    going, wanted = z.would_remove, z.still_wanted
    if wanted:
        what = (
            f"{_requires_removing(z, names_text(wanted))} "
            f"{_why_it_matters(wanted)}\n\n"
            f"To keep {_it(wanted)}, choose a solution that does not remove or "
            f"break {_it(wanted)}."
        )
    elif going:
        what = (
            f"{names_text(going)} {_why_it_is_here(going)}\n\n"
            f"To remove {_it(going)}, choose the solution that begins "
            '"deinstallation of" each time.'
        )
    else:
        what = "Choose one of the numbered solutions in the terminal."
    return (
        f"{what} Type its number and press Enter. If you are not sure, type c and "
        "press Enter, and nothing is installed. Scroll up in the terminal to see "
        "what the solutions mean."
    )


def updates_available(total: int) -> str:
    """The headline, the tray's tooltip and the desktop notification."""
    return f"{count(total, 'update')} available"


def switched_off_text(name: str) -> str:
    return f"{name} is switched off, so its programs are not being updated."


# How long a source has to have been unreachable before the window stops
# calling it a passing problem. Three days: long enough that "try again
# tomorrow" has been tried and did not work, short enough to be useful.
STALE_SOURCE_DAYS = 3


def missing_sources_text(failed, total: int, since=None) -> str:
    """The notice for software sources that could not be reached.

    Written for someone who has never heard of a repository: what happened,
    what it means for the programs that came from the source, and whether it is
    their problem to fix. The user sees the source's display name; the alias
    stays internal.

    It says the source was left out "when checking for updates", which is the
    literal truth. Nothing has been left out of an *update* at this point: no
    update has run. The check refreshed every source, this one failed, zypper
    skipped it, and the dry run then counted what the rest had to offer.

    Nor is there anything to press. The update itself needs no help getting
    past this: helper/run-update refreshes first and then runs the dup with
    --no-refresh, so the details already on this computer stand in for the
    source that is missing and the upgrade goes ahead.

    *since* is the day the oldest of these sources was first found unreachable,
    or None if that is not known. Past STALE_SOURCE_DAYS it stops being
    somebody else's bad afternoon and the closing sentence says so, because by
    then the only thing that will help is changing the source.
    """
    names = [name for _alias, name in failed]
    if len(names) == 1:
        opening = (
            "This app could not reach the software source "
            f'"{names[0]}", so its updates were not included in this check.'
        )
        theirs = f'"{names[0]}"'
        again = "it can be reached again"
    else:
        opening = (
            f"This app could not reach {len(names)} of your software "
            f"sources ({', '.join(names)}), so their updates were not included "
            "in this check."
        )
        theirs = "those software sources"
        again = "they can be reached again"
    # *total* counts the Flatpak updates too, so this says where the list came
    # from without claiming it all came from the other software sources.
    if total == 1:
        rest = "Everything else was checked as usual and found the update below."
    elif total:
        rest = (
            f"Everything else was checked as usual and found the {total} "
            "updates below."
        )
    else:
        rest = "Everything else was checked as usual."
    return (
        f"{opening} {rest} Programs installed from {theirs} keep working, but "
        f"will not get updates until {again}. " + closing(names, since)
    )


def closing(names: list[str], since) -> str:
    """The last sentence of the notice: wait, or do something about it."""
    if since is None or (date.today() - since).days < STALE_SOURCE_DAYS:
        return "This is usually temporary, so try again tomorrow."
    one = len(names) == 1
    subject = "It" if one else "They"
    verb = "has" if one else "have"
    pronoun = "it" if one else "them"
    working = "a working address for it" if one else "working addresses for them"
    return (
        f"{subject} {verb} not been reachable since {day(since)}, so the "
        f"problem is unlikely to fix itself. Find {working}, or remove "
        f"{pronoun}, in YaST → Software Repositories."
    )


def stuck_sources_text(failed, since, *, can_choose: bool = False) -> str:
    """The notice when the check could not work anything out at all.

    NEEDS_A_DECISION on its own names no cause, because sources.py has only the
    solver's behaviour to go on. Here the window also knows which source went
    missing and when, so it can say the thing that is actually true and name
    the way out.

    *can_choose* is set when the solver stopped at a question rather than
    failing outright. The update button is live then, and answering in the
    terminal - keeping what is installed, say - is what someone at a terminal
    running `sudo zypper dup` would do, so the notice says it can be done here.
    """
    names = [name for _alias, name in failed]
    one = len(names) == 1
    if one:
        subject = f'The software source "{names[0]}" cannot be reached'
        them, they = "it", "it"
        been = "It has"
        working = "a working address for it"
    else:
        subject = (
            f"{len(names)} of your software sources ({', '.join(names)}) "
            "cannot be reached"
        )
        them, they = "them", "they"
        been = "They have"
        working = "working addresses for them"
    aged = f" {been} not been reachable since {day(since)}." if since else ""
    choose = (
        " You can also press Update now and choose in the terminal what "
        f"happens to the programs that came from {them}."
        if can_choose
        else ""
    )
    return (
        "The list of updates could not be worked out, so nothing has been "
        f"installed. {subject}, and the details about {them} saved on this "
        "computer are no longer enough to work out the updates without "
        f"{them}.{aged} Find {working}, or remove {them}, in YaST → Software "
        f"Repositories, or wait until {they} can be reached again.{choose}"
    )


def locked_text(listed: int, checked: str) -> str:
    """What to say when the check could not get at the package system.

    zypper's own words for this are "System management is locked by the
    application with pid 38917 (zypper). Close this application before trying
    again", and helper/check wraps them in a count of its automatic attempts.
    Every part of that breaks the house rule, and the pid it names is usually
    one of ours - this application's own upgrade, or its own check. The
    terminal still has the real thing when an upgrade is running.
    """
    opening = (
        "The update check could not run because another program was using the "
        "package system."
    )
    if listed:
        # Not "and nothing has changed since": the other program may have been
        # installing something, so the window cannot know that.
        which = (
            "The update below was"
            if listed == 1
            else f"The {listed} updates below were"
        )
        return f"{opening} {which} found by the last check, {checked}."
    return (
        f"{opening} When it has finished, press {WAIT_BUTTON}."
    )


def day(when) -> str:
    """A date the way the user writes one."""
    return when.strftime("%d/%m/%Y")


def next_reminder(when) -> str:
    """Headline and tray tooltip while the check is put off.

    In the words of the buttons that put it off ("Remind me tomorrow"), and
    true: the scheduled checks still run, and only the reminding waits.
    """
    return f"Next reminder on {day(when)}"


def deferred_sources_text(failed: list[tuple[str, str]]) -> str:
    """The banner while the check is put off: one line, no buttons.

    The full explanation is the right thing to read once and the wrong thing to
    keep reading after deciding to ignore it. The headline carries the date;
    this says which source it was about.
    """
    names = [name for _alias, name in failed]
    subject = (
        f'The software source "{names[0]}"'
        if len(names) == 1
        else f"{len(names)} of your software sources ({', '.join(names)})"
    )
    return f"{subject} could not be reached."


def relative_time(iso: str) -> str:
    if not iso:
        return "never"
    try:
        when = datetime.fromisoformat(iso)
    except ValueError:
        return "unknown"
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    delta = datetime.now(timezone.utc) - when
    secs = int(delta.total_seconds())
    if secs < 90:
        return "just now"
    if secs < 3600:
        return f"{count(secs // 60, 'minute')} ago"
    if secs < 86400:
        return f"{count(secs // 3600, 'hour')} ago"
    return f"{count(secs // 86400, 'day')} ago"


def _wrapped(text: str, indent: str = "") -> str:
    """A paragraph for the terminal, which breaks a long line mid-word.
    *indent* goes before every line but the first."""
    return textwrap.fill(
        text, 78, subsequent_indent=indent, break_long_words=False, break_on_hyphens=False
    )


def _how_to_answer(z: ZypperResult) -> list[str]:
    """What the terminal says about the question zypper is about to ask.

    The solutions are explained without numbers, and not as a numbered list:
    zypper numbers its own, in an order that changes. It prints them in the
    user's language, so the English is given as English. Every name is given in
    full, because the window's list is hidden while the update runs.
    """
    wanted, unused = z.still_wanted, _unused(z)
    if z.unasked and not wanted:
        names = z.supplier_changes
        return [
            _wrapped(
                f"{names_text(names, None)} would change vendor. The vendor is whoever "
                "built the package. zypper, the program that installs the updates, "
                "changes it without asking, because Settings allows that. A program "
                "can lose features that way, such as support for some video formats. "
                "Before it installs "
                'anything, zypper lists every change and asks "Continue?". To keep '
                f"{_it(names)}, type n and press Enter: nothing is installed."
            )
        ]
    if z.unasked:
        it = _it(wanted)
        return [
            _wrapped(
                f"No software source has {names_text(wanted, None)} any more, and "
                f"these updates conflict with {it}. zypper, the program that "
                f"installs the updates, removes {it} without asking about it. "
                f"{_why_it_matters(wanted)} Before it installs anything, zypper "
                f'lists every change and asks "Continue?". To keep {it}, type n '
                "and press Enter: nothing is installed."
            )
        ]
    lines = [
        "A package conflict needs your decision. zypper, the program that installs "
        "the updates, describes each conflict and lists numbered solutions. Type "
        "the number of the one you want and press Enter. If you are not sure, "
        "type c and press Enter: nothing is installed, and you can update later."
    ]
    if wanted:
        lines += [
            "",
            f"{_requires_removing(z, names_text(wanted, None))} "
            f"{_why_it_matters(wanted)} To keep {_it(wanted)}, choose a "
            f"solution that does not remove or break {_it(wanted)}.",
        ]
    if unused:
        lines += [
            "",
            f"{names_text(unused, None)} {_why_it_is_here(unused)} To remove "
            f"{_it(unused)}, choose the solution that begins \"deinstallation of\" "
            f"and names {'it' if len(unused) == 1 else 'one of them'}.",
        ]
    expected = (
        f"Only {names_text(z.would_remove, None)} should be listed as REMOVED."
        if unused and not wanted
        else "Check what it says will be REMOVED."
    )
    return [
        *map(_wrapped, lines),
        "",
        "What the solutions mean, by how they begin in English:",
        "  deinstallation of ...   remove that package",
        "  keep obsolete ...       keep the currently installed version of that package",
        "  Following actions ...   do everything listed under it",
        "  break ...               update anyway, and that package may stop working",
        "",
        _wrapped(
            "Before it installs anything, zypper lists every change and asks "
            f'"Continue?". {expected} Type y to go ahead or n to stop. Enter alone '
            "means y."
        ),
    ]


def introduction(
    *,
    system: bool,
    flatpak_system: bool,
    flatpak_user: bool,
    firmware: bool,
    snapshots_ok: bool,
    question: ZypperResult | None,
    no_confirm: bool,
    vendor_change: bool,
    wait_for_slow_servers: bool,
    cleanup: bool,
    firmware_needs_power: bool,
    dup_args: list[str],
    choice: str = "",
) -> str:
    """What the terminal says before an update starts: what will run, and how.

    It ends with the exact command. The free-text options are stored in the
    user's config, so this is the only place the argument list that will run as
    root can be seen. *question* is the check's result when it stopped at a
    question for the user to answer in this run, or None. *choice* is what they
    chose in the window instead.
    """
    flatpak = flatpak_system or flatpak_user
    steps = []
    if system:
        steps.append(
            "System update (a snapshot is taken first, so you can roll back)"
            if snapshots_ok
            else "System update. No snapshot will be taken first, because "
            "snapper-zypp-plugin is not installed."
        )
    if flatpak_system:
        steps.append("Flatpak update for all users")
    if flatpak_user:
        steps.append("Flatpak update for your own apps")
    if firmware:
        steps.append(
            "Firmware update. It asks before it installs anything, and "
            "there is no snapshot to roll back to."
        )
    lines = ["The following will run in the terminal below:"]
    lines += [f"  {i}. {text}" for i, text in enumerate(steps, 1)]

    notes = []
    if system:
        if choice:
            notes.append(f"Your choice: {choice}")
        if vendor_change:
            notes.append("Packages may change vendor")
        if no_confirm and question is None:
            clash = "" if choice else ". A package conflict stops the update instead of asking."
            notes.append(f"Install without asking to confirm{clash}")
        if wait_for_slow_servers:
            notes.append("Wait for slow download servers instead of moving on")
        if cleanup:
            notes.append("Delete the downloaded package files afterwards")
    # The solver's question turns off "without asking" for zypper only.
    if flatpak and no_confirm:
        notes.append("Flatpak apps update without asking to confirm")
    if flatpak and cleanup:
        notes.append(
            "Remove the shared Flatpak parts (runtimes) that no app uses any more"
        )
    if notes:
        lines += ["", "Options in effect:"]
        lines += [_wrapped(f"  {i}. {note}", "     ") for i, note in enumerate(notes, 1)]
    if firmware and firmware_needs_power:
        lines += [
            "",
            "Keep the computer plugged in. Some of the firmware will not "
            "install while it runs on battery.",
        ]
    if system and question is not None:
        lines += ["", *_how_to_answer(question)]
        if no_confirm:
            lines += [
                "",
                '"Install without asking me to confirm" is off for this update.',
            ]
    if system:
        lines += ["", "  $ " + " ".join(["zypper", "dup", *dup_args])]
    return "\n".join(lines)
