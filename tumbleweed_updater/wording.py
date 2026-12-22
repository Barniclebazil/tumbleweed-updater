"""What the window says: its headlines and the sentences in its banner.

Qt-free, and kept apart from the window so the wording can be read, checked
and tested by itself. Written for someone who has never heard of a repository:
see "Conventions" in CLAUDE.md. banner.py decides which of these is shown.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

# Headline and tray tooltip when the check stopped at a question from the
# solver (ZypperResult.needs_decision). The same words in both places so the
# panel and the window cannot disagree.
WAITING_FOR_A_CHOICE = "Updates are waiting for a choice from you"

# Follows sources.NEEDS_A_DECISION in the banner. That text is shared with
# sources.py and says nothing about putting the question off, which only the
# window can do.
PUT_OFF_A_QUESTION = "To decide later, choose when to be reminded."
# The banner once the question has been put off: one line, no buttons, and the
# way back to it is the update button, which stays live.
DEFERRED_QUESTION = (
    "Some updates are waiting for a decision from you. Press Update now when "
    "you are ready to make it."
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
    "Updates will not take a snapshot first, so you will not be able to roll "
    "back if an update goes wrong. To fix this, install the "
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


def updates_available(total: int) -> str:
    """The headline, the tray's tooltip and the desktop notification."""
    return f"{count(total, 'update')} available"


def switched_off_text(name: str) -> str:
    return f"{name} is switched off, so its programs aren't being updated."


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
            "This application could not reach the software source "
            f'"{names[0]}", so its updates were not included in this check.'
        )
        theirs = f'"{names[0]}"'
        again = "it can be reached again"
    else:
        opening = (
            f"This application could not reach {len(names)} of your software "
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
        f"{opening} Press Wait for it and retry to check again when it has "
        "finished."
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


def introduction(
    *,
    system: bool,
    flatpak_system: bool,
    flatpak_user: bool,
    firmware: bool,
    snapshots_ok: bool,
    asks_a_question: bool,
    no_confirm: bool,
    vendor_change: bool,
    wait_for_slow_servers: bool,
    cleanup: bool,
    firmware_needs_power: bool,
    dup_args: list[str],
) -> str:
    """What the terminal says before an update starts: what will run, and how.

    It ends with the exact command. The free-text options are stored in the
    user's config, so this is the only place the argument list that will run as
    root can be seen.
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
            "there is no snapshot to go back to."
        )
    lines = ["The following will run in the terminal below:"]
    lines += [f"  {i}. {text}" for i, text in enumerate(steps, 1)]

    notes = []
    if system:
        if vendor_change:
            notes.append("Packages may switch to a different supplier (vendor change)")
        if no_confirm and not asks_a_question:
            notes.append(
                "Install without asking to confirm. If packages clash, the "
                "update stops instead of asking."
            )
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
        lines += [f"  {i}. {note}" for i, note in enumerate(notes, 1)]
    if firmware and firmware_needs_power:
        lines += [
            "",
            "Keep the computer plugged in. Some of the firmware will not "
            "install while it runs on battery.",
        ]
    if system and asks_a_question:
        lines += [
            "",
            "This update needs a choice from you. zypper will explain the "
            "problem and list numbered ways to settle it. Type a number and "
            "press Enter.",
        ]
        if no_confirm:
            lines.append(
                '"Install without asking me to confirm" is overridden for this '
                "update, so zypper will also ask before it installs anything."
            )
    if system:
        lines += ["", "  $ " + " ".join(["zypper", "dup", *dup_args])]
    return "\n".join(lines)
