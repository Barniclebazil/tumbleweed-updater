"""The notice and the terminal's introduction when zypper stops at a question."""

from dataclasses import replace

import pytest

from tumbleweed_updater import wording
from tumbleweed_updater.banner import Do, Facts, decide
from tumbleweed_updater.settings import DEFER_QUESTION
from tumbleweed_updater.sources import NEEDS_A_DECISION, Action, Package, ZypperResult


def _question(*going, wanted=(), other=1):
    settled = [Package(n, Action.REMOVE, "", "1", "x86_64") for n in going]
    settled += [Package(f"u{i}", Action.UPGRADE, "2", "1", "x86_64") for i in range(other)]
    return ZypperResult(needs_decision=True, settled=settled, still_wanted=list(wanted))


LEFTOVERS = _question("ghc-pandoc", "ghc-skylighting")
IN_USE = _question("steam", "ghc-pandoc", wanted=["steam"])
NO_REMOVAL = _question()
UNKNOWN = ZypperResult(needs_decision=True)
# Said wherever the user has to decide, in the same words.
WHY = (
    "were installed automatically as dependencies, and no other installed package "
    "needs them any more."
)


def _introduction(z, no_confirm=False, choice=""):
    text = wording.introduction(
        system=True, flatpak_system=False, flatpak_user=False, firmware=False,
        snapshots_ok=True, question=z, no_confirm=no_confirm, vendor_change=False,
        wait_for_slow_servers=False, cleanup=False, firmware_needs_power=False,
        dup_args=[], choice=choice,
    )
    assert max(map(len, text.splitlines())) <= 80, "the terminal would split a word"
    return " ".join(text.split())


def test_leftovers_are_named_and_the_update_is_offered():
    banner = decide(Facts(zypper=LEFTOVERS))
    assert banner.text.startswith("Installing all updates requires removing 2 packages")
    assert f": ghc-pandoc and ghc-skylighting. They {WHY}" in banner.text
    assert banner.action is Do.UPDATE and banner.put_off == DEFER_QUESTION
    assert not banner.problem


def test_one_leftover_reads_as_one():
    text = wording.question_text(_question("ghc-pandoc"))
    assert "requires removing 1 package: ghc-pandoc. It was" in text
    assert "as a dependency" in text and "needs it any more." in text and "to remove it." in text


def test_something_in_use_is_a_reason_to_wait():
    banner = decide(Facts(zypper=IN_USE))
    assert "requires removing steam. You installed it yourself, or another" in banner.text
    assert "ghc-pandoc would be removed too. No other installed package needs it." in banner.text
    assert "best to wait" in banner.text
    # Waiting does not help if the user took the source away.
    assert "switched off a software source, switch it back on" in banner.text
    # Waiting is what the banner offers. The window's own button stays live.
    assert banner.action is Do.NOTHING and banner.put_off == DEFER_QUESTION
    assert not banner.problem


def test_a_clash_that_removes_nothing_says_so():
    text = wording.question_text(NO_REMOVAL)
    assert "Nothing has to be removed" in text and "Update now" in text


def test_a_question_nobody_could_explain_keeps_the_general_notice():
    text = wording.question_text(UNKNOWN)
    assert text == f"{NEEDS_A_DECISION} {wording.PUT_OFF_A_QUESTION}"


@pytest.mark.parametrize("z", [LEFTOVERS, IN_USE, NO_REMOVAL, UNKNOWN])
def test_the_notice_is_written_for_anyone(z):
    text = wording.question_text(z).lower()
    for jargon in ("repositor", "solver", "zypper", "exit", "clash", "safe"):
        assert jargon not in text, jargon


def test_long_lists_of_names_are_cut_short():
    assert wording.names_text(["a"]) == "a"
    assert wording.names_text(["a", "b", "c", "d"]) == "a, b, c and d"
    assert wording.names_text(["a", "b", "c", "d", "e"]) == "a, b, c and 2 more"


def test_the_terminal_says_which_solution_removes_a_leftover():
    text = _introduction(LEFTOVERS)
    assert f"ghc-pandoc and ghc-skylighting {WHY}" in text
    assert 'begins "deinstallation of" and names one of them' in text
    assert "Only ghc-pandoc and ghc-skylighting should be listed as REMOVED." in text
    assert "Enter alone means y" in text


def test_the_terminal_says_how_to_keep_something_in_use():
    text = _introduction(IN_USE, no_confirm=True)
    assert "To keep it, choose a solution that does not remove or break it." in text
    assert "ghc-pandoc was installed automatically" in text
    # "Only these should go" would be wrong whichever way the user answers.
    assert "should be listed" not in text
    assert "is off for this update" in text


def test_the_terminal_names_every_package():
    """The list in the window is hidden while the update runs."""
    names = [f"lib{i}" for i in range(12)]
    text = _introduction(_question(*names))
    assert all(name in text for name in names) and " and 9 more" not in text
    assert "lib11" in _introduction(_question(*names, wanted=names))


@pytest.mark.parametrize(
    "z, expected",
    [
        (LEFTOVERS, "To remove them, choose the solution that begins"),
        (LEFTOVERS, f"ghc-pandoc and ghc-skylighting {WHY}"),
        (IN_USE, "requires removing steam. You installed it yourself, or another"),
        (IN_USE, "To keep it, choose a solution that does not remove or break it."),
        (NO_REMOVAL, "Choose one of the numbered solutions"),
        (UNKNOWN, "Choose one of the numbered solutions"),
    ],
)
def test_the_banner_helps_while_the_question_is_asked(z, expected):
    banner = decide(Facts(zypper=z, answering=True))
    assert expected in banner.text and "type c" in banner.text
    # Nothing to press: the answer goes in the terminal.
    assert banner.button == "" and banner.put_off is None and not banner.problem


def test_saying_no_is_not_shown_as_a_problem():
    assert not decide(Facts(run_failure="It ended.", run_declined=True)).problem
    assert decide(Facts(run_failure="It failed.")).problem


def test_a_package_in_two_versions_is_named_once():
    assert _question("foo", "foo").would_remove == ["foo"]


def test_an_ordinary_update_explains_no_question():
    assert "needs your decision" not in _introduction(None)


def test_the_terminal_says_what_was_chosen_in_the_window():
    names = "Remove both packages and install all updates (" + "ghc-skylighting and " * 4 + "pandoc)"
    text = _introduction(None, no_confirm=True, choice=names)
    assert f"1. Your choice: {names}" in text
    assert "2. Install without asking to confirm" in text and "conflict" not in text


def test_the_terminal_warns_of_a_removal_zypper_does_not_ask_about():
    text = _introduction(replace(_question("steam", wanted=["steam"]), unasked=True))
    assert "No software source has steam any more" in text
    assert 'asks "Continue?". To keep it, type n' in text
    assert "numbered solutions" not in text


def test_a_silent_change_of_supplier_is_named_in_the_terminal():
    """Reached with options in Settings that install nothing."""
    z = ZypperResult(
        needs_decision=True, unasked=True, settled=[Package("codec", Action.DOWNGRADE, "1", "2")],
        supplier_changes=["codec"],
    )
    text = _introduction(z)
    assert "codec would change vendor" in text and "type n" in text
    assert "numbered solutions" not in text
    assert "change the vendor of codec" in wording.question_text(z)
