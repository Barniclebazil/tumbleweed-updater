"""Decides what the window's banner says, and which buttons it offers.

decide() takes everything it needs as Facts and returns a Banner, so each rule
can be tested without a window. bannerbox.py draws it, and wording.py
holds the sentences.

More than one thing can be true at once (a source that could not be reached
*and* no snapshot plugin, say), so the messages are joined rather than one
hiding another. The main button belongs to the first message that wants one.
The two "Remind me" buttons only ever offer the deferral.

One rule for the colour: orange for something wrong with this computer, the
window's own text colour for everything else. A failed check, a held lock and a
missing snapshot plugin are problems. A source the update can get past, a
source the user switched off, a question and a restart are not.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from enum import Enum, auto

from . import choices, wording
from .settings import DEFER_QUESTION, DEFER_SOURCES
from .sources import ZypperResult


class Do(Enum):
    """What the banner's main button does; the window carries it out."""

    NOTHING = auto()
    UPDATE = auto()
    WAIT_FOR_LOCK = auto()
    SWITCH_SOURCE_ON = auto()
    RESTART = auto()
    CHOOSE = auto()  # show the choice about packages that are being kept


@dataclass(frozen=True)
class Facts:
    """Everything the banner is decided from."""

    zypper: ZypperResult = field(default_factory=ZypperResult)
    # Updates of every kind in the list, Flatpak and firmware included.
    total: int = 0
    # When the list was made, in words ("2 hours ago").
    checked: str = ""
    # The deferral in force, as (day, reason), or None.
    deferral: tuple[date, str] | None = None
    # The day the longest-missing source was first found unreachable.
    unreachable_since: date | None = None
    snapshots_ok: bool = True
    # Failures of the app's own jobs, which nothing in the status file says.
    run_failure: str | None = None
    # That failure is an update the user was asked about and that installed
    # nothing: most likely their own "no", so not a problem.
    run_declined: bool = False
    # An update is running that asks the user zypper's question.
    answering: bool = False
    # The question is shown below the banner, with buttons of its own.
    choosing: bool = False
    # Why there is a question, when the window can put it itself but shows the
    # list instead: Update now then leads to the answers.
    why_choose: str = ""
    # The last day on which nothing is asked about the packages in
    # zypper.keeping.
    keeping_until: date | None = None
    check_failure: str | None = None
    check_failure_detail: str = ""
    # (alias, name) of sources an older version of the app switched off.
    switched_off: tuple[tuple[str, str], ...] = ()
    flatpak_failed: bool = False
    flatpak_error: str = ""
    restart_needed: bool = False
    # Settings: whether to offer the restart or only mention it.
    offer_restart: bool = True


@dataclass(frozen=True)
class Banner:
    text: str
    # Other programs' own words, for the tooltip, so the text can stay plain.
    details: str = ""
    button: str = ""
    action: Do = Do.NOTHING
    # The source SWITCH_SOURCE_ON is about, as (alias, name).
    source: tuple[str, str] | None = None
    # The reason the "Remind me" buttons would store, or None to hide them.
    put_off: str | None = None
    problem: bool = False


def is_stuck(z: ZypperResult) -> bool:
    """Did the check work nothing out because a source is unreachable?

    A check that failed, or stopped at a question, while a source was
    unreachable and with no list and no held lock. It is the one situation the
    update cannot get itself past, so nothing in the window may hide it.
    """
    return (bool(z.error) or z.needs_decision) and bool(
        z.failed_repos
    ) and not (z.count or z.locked or z.settled)


def question_put_off(z: ZypperResult, deferral) -> bool:
    """Is the solver's question hidden behind a deferral made for it?

    Not by one made for an unreachable source, which says nothing about a
    question that has turned up since. Not while a source is unreachable too:
    that is the stuck case, and it is never hidden.
    """
    return bool(
        deferral is not None
        and deferral[1] == DEFER_QUESTION
        and z.needs_decision
        and not z.count
        and not is_stuck(z)
    )


def decide(f: Facts) -> Banner | None:
    """The banner for *f*, or None when there is nothing to say."""
    z = f.zypper
    parts: list[str] = []
    details: list[str] = []
    problem = False
    button, action, source = "", Do.NOTHING, None
    put_off = None

    # Our own jobs failing come first: they are what just happened.
    for failure, wrong in (
        (f.run_failure, not f.run_declined),
        (f.check_failure, True),
    ):
        if failure:
            parts.append(failure)
            problem = problem or wrong
    if f.check_failure and f.check_failure_detail:
        details.append(f.check_failure_detail)

    stuck = is_stuck(z)
    if z.needs_decision and not z.count and not stuck and not f.choosing:
        if f.answering:
            # The terminal's own explanation scrolls away under zypper's
            # solutions, some of which run to 30 lines. This stays in sight.
            parts.append(wording.answering_text(z))
        elif question_put_off(z, f.deferral):
            # One line and no buttons, like a source put off: the choice has
            # been made, and the update button is still the way in.
            parts.append(wording.DEFERRED_QUESTION)
        elif f.why_choose:
            parts.append(f"{f.why_choose} {wording.UPDATE_TO_CHOOSE}")
            put_off = DEFER_QUESTION
            button, action = wording.UPDATE_BUTTON, Do.UPDATE
        else:
            parts.append(wording.question_text(z))
            put_off = DEFER_QUESTION
            if not z.still_wanted:
                # The window's own update button. Left out when the update
                # would take something that is in use: the advice then is to
                # wait, and the other button is still there.
                button, action = wording.UPDATE_BUTTON, Do.UPDATE

    if z.keeping and f.keeping_until is not None:
        parts.append(choices.keeping_text(z, wording.day(f.keeping_until)))
        button, action = choices.CHOOSE_AGAIN, Do.CHOOSE

    if stuck:
        # sources.py sees only the solver giving up and cannot tell a source
        # that is switched off from one that is unreachable. Here both facts
        # are known, so the notice can name the source and the way out.
        parts.append(
            wording.stuck_sources_text(
                z.failed_repos, f.unreachable_since, can_choose=z.needs_decision
            )
        )
        problem = True
    elif z.error:
        problem = True
        if z.locked:
            # The one check failure the user can do something about from here,
            # so the one that gets a button.
            parts.append(wording.locked_text(z.count, f.checked))
            button, action = wording.WAIT_BUTTON, Do.WAIT_FOR_LOCK
        else:
            parts.append(wording.CHECK_FAILED)
            details.append(z.error)

    if z.failed_repos and f.deferral is not None and f.deferral[1] == DEFER_SOURCES:
        # Put off for a source, so the paragraph and the buttons go and one
        # line stays. Nothing else is suppressed.
        parts.append(wording.deferred_sources_text(z.failed_repos))
    elif z.failed_repos and not stuck:
        # Not a problem, and no button of its own: the update runs anyway,
        # using the details already here for the source (repos.py). Waiting is
        # the only thing left for the user to choose.
        parts.append(
            wording.missing_sources_text(z.failed_repos, f.total, f.unreachable_since)
        )
        put_off = DEFER_SOURCES

    if f.flatpak_failed:
        parts.append(wording.FLATPAK_NOT_CHECKED)
        if f.flatpak_error:
            details.append(f.flatpak_error)

    for alias, name in f.switched_off:
        parts.append(wording.switched_off_text(name))
        if not button:
            button, action = f"Switch {name} back on", Do.SWITCH_SOURCE_ON
            source = (alias, name)

    if not z.error and z.count and not f.snapshots_ok:
        parts.append(wording.NO_SNAPSHOTS)
        problem = True

    if f.restart_needed:
        parts.append(wording.RESTART_NEEDED)
        if f.offer_restart and not button:
            button, action = wording.RESTART_BUTTON, Do.RESTART

    if not parts:
        return None
    return Banner(
        text="\n\n".join(parts),
        details="\n".join(details),
        button=button,
        action=action,
        source=source,
        put_off=put_off,
        problem=problem,
    )
