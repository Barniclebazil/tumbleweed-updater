"""What the app recommends for each clash and each question, and its words."""

import pytest

from tumbleweed_updater import choices
from tumbleweed_updater.choices import Pick, apply_pause, before, during
from tumbleweed_updater.questions import Kind, Question
from tumbleweed_updater.sources import Action, Package, ZypperResult


def _pkgs(action, *names):
    old, new = ("1", "") if action is Action.REMOVE else ("1", "2")
    return [Package(n, action, new, "" if action is Action.INSTALL else old) for n in names]


def _clash(wanted=(), kept=("free",), going=("prog", "helper"), **more):
    settled = _pkgs(Action.REMOVE, *going) + _pkgs(Action.UPGRADE, "lib", "tool", "free")
    return ZypperResult(
        needs_decision=True,
        settled=settled + _pkgs(Action.INSTALL, "extra"),
        settled_download=19_073_934,
        still_wanted=list(wanted),
        kept=None if kept is None else _pkgs(Action.UPGRADE, *kept),
        kept_download=3_131_035,
        **more,
    )


def test_unused_leftovers_go_and_the_command_is_named_on_the_card():
    choice = before(_clash(commands={"helper": ["helpme"]}))
    assert [o.pick for o in choice.options] == [Pick.EVERYTHING, Pick.KEEP]
    assert [o.suggested for o in choice.options] == [True, False]
    assert choice.first is Pick.EVERYTHING
    remove, keep = choice.options
    assert remove.title == "Remove both packages and install all updates"
    assert remove.text == (
        "All 3 updates and 1 new package are installed, and 2 packages are removed. This "
        "also removes the command helpme. 19.1 MB to download."
    )
    assert keep.title == "Hold both packages and install the other updates"
    assert keep.text == (
        "1 update is installed and nothing is removed. Both packages and 2 others stay at "
        "the currently installed version for now. 3.1 MB to download."
    )
    assert (remove.short, keep.short) == ("Remove both packages", "Hold both packages")
    assert choice.why == (
        "Installing all 3 updates requires removing 2 packages: prog and helper. They were "
        "installed automatically as dependencies, and no other installed package needs "
        "them any more."
    )
    assert "ends as soon as a check finds that the conflict is resolved" in " ".join(keep.info)
    assert choice.advice.startswith("Conflicts like this often occur when")
    assert "wait a few days and check again" in choice.advice
    assert choice.advice.endswith("If you want to proceed now, choose one of the options below.")
    # The banner shows the reason where there are no options below it.
    assert "below" not in choice.why


def test_something_in_use_is_kept_and_comes_first():
    choice = before(_clash(wanted=["prog"]))
    assert [o.pick for o in choice.options] == [Pick.KEEP, Pick.EVERYTHING]
    keep, remove = choice.options
    assert keep.suggested and not remove.suggested and choice.first is Pick.KEEP
    assert keep.title == "Hold both packages and install the other updates"
    assert remove.title == "Remove both packages and install all updates"
    assert "you can no longer use it" in " ".join(remove.info)
    assert "switched off a software source" in " ".join(remove.info)
    assert "helper would be removed too" in choice.why


def test_waiting_is_the_advice_when_nothing_can_be_kept():
    choice = before(_clash(wanted=["prog"], kept=None))
    assert [o.pick for o in choice.options] == [Pick.EVERYTHING]
    assert not choice.options[0].suggested and choice.advice.endswith("If you want to proceed now, select the option below.")
    # So the user has to pick it, rather than find it picked.
    assert choice.first is None
    # Leftovers can go all the same.
    assert before(_clash(kept=None)).options[0].suggested


def test_another_supplier_is_not_suggested():
    choice = before(_clash(going=(), supplier_changes=["codec"]))
    keep, switch = choice.options
    assert keep.suggested and keep.title == "Hold codec and install the other updates"
    assert switch.title == "Change vendor and install all updates"
    assert "requires changing the vendor of codec." in choice.why
    assert "1 package changes vendor." in switch.text


def test_no_choice_where_there_is_none_or_it_could_not_be_worked_out():
    assert before(ZypperResult()) is None
    assert before(ZypperResult(needs_decision=True)) is None


def test_without_snapshots_nothing_promises_one():
    info = " ".join(before(_clash(), snapshots_ok=False).options[0].info)
    assert "No snapshot is taken" in info and "open Snapshots" not in info


def test_one_of_each_reads_as_one():
    z = ZypperResult(
        needs_decision=True,
        settled=_pkgs(Action.REMOVE, "prog") + _pkgs(Action.UPGRADE, "lib"),
        kept=[],
        commands={"prog": ["prog"]},
    )
    remove, keep = before(z).options
    assert remove.title == "Remove prog and install all updates"
    assert remove.text.startswith("The update is installed and 1 package is removed.")
    assert keep.title == "Hold prog and wait"
    assert keep.text == (
        "No updates are installed. prog and 1 other stay at the currently installed "
        "version for now."
    )
    assert before(z).why.startswith("Installing this update requires removing prog. It was")
    assert "The update is installed" in " ".join(remove.info)


def test_a_replaced_package_is_not_counted_as_gone():
    packages = _pkgs(Action.REMOVE, "old") + _pkgs(Action.INSTALL, "new")
    assert choices.outcome_text(packages, 0, ["old"]) == (
        "1 new package is installed and nothing is removed."
    )


def test_the_pause_turns_the_same_clash_into_ordinary_updates():
    z = _clash()
    paused = apply_pause(z, ["helper", "prog"])
    assert not paused.needs_decision and paused.count == 1
    assert paused.keeping == ["prog", "helper"] and paused.download_size == 3_131_035
    assert z.needs_decision  # the original is left alone
    text = choices.keeping_text(paused, "02/01/2027")
    assert text == (
        "prog and helper are held at the currently installed version until 02/01/2027. "
        "2 other updates are held back with them."
    )


@pytest.mark.parametrize("names", [[], ["prog"], ["helper", "more"]])
def test_another_clash_is_asked_about(names):
    assert apply_pause(_clash(), names).needs_decision


def test_an_unused_library_more_or_a_settled_package_less_is_the_same_clash():
    """On 28 to 31/12/2026 the same question came four times in a week."""
    more = _clash(going=("prog", "helper", "oldlib"), wanted=["prog"])
    paused = apply_pause(more, ["prog", "helper"])
    assert not paused.needs_decision
    assert paused.keeping == ["prog", "helper", "oldlib"], "the helper is told of all"
    less = _clash(wanted=["prog"])
    assert not apply_pause(less, ["prog", "helper", "settled"]).needs_decision


def test_holding_ends_when_nothing_in_use_is_left_in_the_clash():
    # prog was the reason to hold, and helper alone can go.
    assert apply_pause(_clash(going=("helper",)), ["prog", "helper"]).needs_decision


def test_one_more_package_in_use_is_a_new_question():
    more = _clash(going=("prog", "helper", "game"), wanted=["prog", "game"])
    assert apply_pause(more, ["prog", "helper"]).needs_decision
    codec = _clash(wanted=["prog"], supplier_changes=["codec"])
    assert apply_pause(codec, ["prog", "helper"]).needs_decision


def test_no_pause_when_keeping_no_longer_works():
    assert apply_pause(_clash(kept=None), ["prog", "helper"]).needs_decision


def test_the_helper_is_told_the_names_that_were_shown():
    options = choices.helper_options
    z = _clash(supplier_changes=["codec"])
    assert options(z, Pick.EVERYTHING) == ["--remove=prog,helper", "--switch=codec"]
    assert options(z, Pick.KEEP) == ["--keep=prog,helper,codec"]
    assert options(z, None) == []
    # A clash can also be settled with nothing removed, and the helper has to
    # know that this has been agreed to.
    assert options(_clash(going=()), Pick.EVERYTHING) == ["--remove="]
    # An ordinary update while something is being kept has to keep it too.
    assert options(apply_pause(_clash(), ["prog", "helper"]), None) == ["--keep=prog,helper"]


SAFE = {
    Kind.KEY: "#1",
    Kind.UNVERIFIED: "#2",
    Kind.SAME_FILE: "#2",
    Kind.DAMAGED: "",
    Kind.CLASH: "",
}


@pytest.mark.parametrize("kind, sent", SAFE.items())
def test_the_careful_answer_is_the_one_suggested(kind, sent):
    card = during(Question(kind, answers=3))
    assert [a.send for a in card.answers if a.suggested] == [sent]
    assert card.answers[0].suggested


def test_trusting_a_key_is_the_last_answer_zypper_shows():
    assert [a.send for a in during(Question(Kind.KEY, answers=3)).answers] == ["#1", "#3"]
    assert [a.send for a in during(Question(Kind.KEY, answers=2)).answers] == ["#1", "#2"]


def test_a_failure_is_tried_again_and_then_not():
    def best(kind, times):
        card = during(Question(kind, answers=3), times)
        return [(a.send, a.stops) for a in card.answers if a.suggested]

    assert best(Kind.DOWNLOAD, 1) == best(Kind.DOWNLOAD, 2) == [("#2", False)]
    assert best(Kind.DOWNLOAD, 3) == [("#1", True)]
    assert best(Kind.INSTALL, 1) == [("#2", False)]
    assert best(Kind.INSTALL, 2) == [("#3", False)]


@pytest.mark.parametrize("kind", [Kind.LICENCE, Kind.FIRMWARE])
def test_nothing_is_suggested_where_the_decision_is_the_user_s(kind):
    assert not any(a.suggested for a in during(Question(kind, answers=2)).answers)


def test_an_unknown_question_goes_to_the_terminal():
    assert during(Question(Kind.OTHER)) is None
    assert during(Question(Kind.CONTINUE)) is None


@pytest.mark.parametrize(
    "size, text",
    [(0, "0 kB"), (400, "1 kB"), (999_400, "999 kB"), (19_073_934, "19.1 MB"), (2_500_000_000, "2.5 GB")],
)
def test_sizes(size, text):
    assert choices.size_text(size) == text


# -- what the forum's clashes come to (docs/design/choices.md, section 2.6) ---- #


def _codecs(on, **more):
    """vlc-codecs would go and libvlc would come from openSUSE."""
    given = {"going": ("vlc-codecs",), "wanted": ["vlc-codecs"], "supplier_changes": ["libvlc"]}
    return _clash(**{**given, "suppliers": {"Packman": on}, **more})


def test_a_clash_with_packman_says_that_it_usually_passes():
    choice = before(_codecs(True))
    keep, remove = choice.options
    assert keep.suggested and choice.first is Pick.KEEP
    assert "Packman, which is often a few days behind openSUSE" in choice.why
    assert "libvlc" not in choice.why  # the answers say it
    assert "often resolves itself once Packman has caught up" in choice.advice
    assert "1 package changes vendor." in remove.text
    info = " ".join(remove.info)
    assert "no longer want packages from Packman" in info
    assert "switched off a software source" not in info


def test_packages_that_only_change_vendor_are_counted_among_those_that_stay():
    """The card once left them out: "1 other stays" where seven did."""
    keep = before(_codecs(True)).options[0]
    # libvlc is not in the list of updates here, so it counts only as held.
    assert "vlc-codecs and 3 others stay at the currently installed version" in keep.text
    assert "3 other packages also stay" in " ".join(keep.info)


def test_a_conflict_that_holds_nothing_back_does_not_ask_for_a_removal():
    """wine-mono newer than the one on offer: the other updates do without."""
    z = _clash(going=("mono",), wanted=["mono"], kept=("lib", "tool", "free", "extra"))
    z.kept[-1] = z.settled[-1]
    keep, remove = before(z).options
    assert before(z).why.startswith("These updates conflict with mono. You installed it")
    assert keep.text.startswith("All 3 updates and 1 new package are installed, and nothing")
    assert "mono stays at the currently installed version for now." in keep.text


def test_the_vendors_are_named_where_both_are_known():
    keep, remove = before(_codecs(True, vendor_change=["Packman", "openSUSE"])).options
    assert "1 package changes vendor, from Packman to openSUSE." in remove.text
    assert "The vendor is whoever built the package." in " ".join(remove.info)


def test_with_packman_switched_off_it_says_how_to_decide():
    choice = before(_codecs(False))
    assert "is not switched on, so they get no updates" in choice.why
    assert "a few days behind" not in choice.why and "wait" not in choice.advice
    keep, remove = choice.options
    assert "switch that software source on again instead" in " ".join(remove.info)


def test_two_sources_of_codecs_are_one_too_many():
    choice = before(_codecs(True, suppliers={"Packman": True, "VideoLAN": True}))
    assert "Packman and VideoLAN" in choice.why and "use only one" in choice.why
    assert choice.advice == "To proceed, choose one of the options below."


def test_leftovers_from_packman_are_no_reason_to_wait():
    choice = before(_clash(suppliers={"Packman": True}))
    assert choice.first is Pick.EVERYTHING and "Packman" not in choice.why


def test_only_a_supplier_change_still_names_the_packages():
    choice = before(_codecs(True, going=(), wanted=(), supplier_changes=["Mesa"]))
    assert choice.why.startswith("Installing all 3 updates requires changing the vendor of Mesa.")
    assert "Packman" in choice.why


def test_what_no_source_has_any_more_comes_back():
    choice = before(_clash(wanted=["prog"], unasked=True))
    assert "until you remove it" in choice.why and choice.first is Pick.KEEP
    # Then waiting is no advice either.
    alone = before(_clash(wanted=["prog"], unasked=True, kept=None))
    assert alone.advice == "To proceed, select the option below." and alone.first is None
    assert choice.advice == "To proceed, choose one of the options below."


def test_losing_the_desktop_is_said_in_so_many_words():
    going = ("kwin6", "plasma6-session", "sddm-qt6")
    keep, remove = before(_clash(going=going, wanted=list(going))).options
    assert keep.suggested
    assert "This removes the Plasma desktop and the login screen." in remove.text
    # More than two are counted, and the reason names them.
    assert keep.title == "Hold 3 packages and install the other updates"
    assert "5 packages stay at the currently installed version" in keep.text
    assert "That includes the Plasma desktop" in " ".join(remove.info)


@pytest.mark.parametrize(
    "name, reason",
    [("systemd", "This computer needs systemd"), ("python3-pyside6", "This app cannot run without")],
)
def test_what_the_computer_needs_cannot_be_removed(name, reason):
    choice = before(_clash(going=("prog", name)))
    assert [o.pick for o in choice.options] == [Pick.KEEP] and choice.first is Pick.KEEP
    assert reason in choice.why
    # Then there may be nothing to do but wait.
    choice = before(_clash(going=("prog", name), kept=None))
    assert choice.options == () and choice.first is None
    assert choice.advice.endswith("Choose when to be reminded.")


# zypper 1.14.101 in German, 26/12/2026.
SAME_FILE = """Überprüfung auf Dateikonflikte läuft: [..Fehler]
1 Dateikonflikt festgestellt:

File /usr/lib64/gst-lab/libgstsiren.so
  from install of
     gstreamer-plugins-bad-1.22.8-2.1.x86_64 (oss)
  conflicts with file from package
     gstreamer-plugins-bad-codecs-1.22.5-pm.1.x86_64 (@System)

Fortfahren? [ja/nein] (nein): """


def test_the_package_that_is_in_the_way_is_named():
    text = during(Question(Kind.SAME_FILE, SAME_FILE, 2)).text
    assert "gstreamer-plugins-bad-codecs may be left over" in text and "Clean up" in text
    # Between two updates there is nothing to remove.
    text = during(Question(Kind.SAME_FILE, SAME_FILE.replace("@System", "oss"), 2)).text
    assert "Clean up" not in text
