"""What the banner says, decided without a window.

test_mainwindow.py covers the same rules through the window; these are the ones
about several things being true at once.
"""

from datetime import date

from tumbleweed_updater import wording
from tumbleweed_updater.banner import Do, Facts, decide
from tumbleweed_updater.settings import DEFER_SOURCES
from tumbleweed_updater.sources import Action, Package, ZypperResult

_LIST = [Package("a", Action.UPGRADE, "2", "1", "x86_64")]


def test_nothing_to_say_is_no_banner():
    assert decide(Facts()) is None


def test_messages_are_joined_and_the_first_button_wins():
    banner = decide(
        Facts(
            zypper=ZypperResult(error="locked", locked=True),
            switched_off=(("vlc", "VLC"),),
            restart_needed=True,
        )
    )
    assert banner.action is Do.WAIT_FOR_LOCK
    assert wording.switched_off_text("VLC") in banner.text
    assert wording.RESTART_NEEDED in banner.text
    assert banner.problem


def test_a_restart_is_not_a_problem_and_offers_itself_only_if_wanted():
    banner = decide(Facts(restart_needed=True))
    assert (banner.action, banner.problem) == (Do.RESTART, False)
    assert decide(Facts(restart_needed=True, offer_restart=False)).button == ""


def test_a_source_switched_back_on_is_named_to_the_window():
    banner = decide(Facts(switched_off=(("vlc", "VLC"), ("pm", "Packman"))))
    assert banner.source == ("vlc", "VLC")
    assert banner.button == "Switch VLC back on"


def test_no_snapshots_matters_only_with_packages_to_install():
    assert decide(Facts(total=1, snapshots_ok=False)) is None
    banner = decide(Facts(zypper=ZypperResult(packages=_LIST), total=1, snapshots_ok=False))
    assert banner.text == wording.NO_SNAPSHOTS and banner.problem


def test_a_deferral_hides_only_what_it_was_made_for():
    banner = decide(
        Facts(
            zypper=ZypperResult(packages=_LIST, failed_repos=[("vlc", "VLC")]),
            total=1,
            deferral=(date.today(), DEFER_SOURCES),
            run_failure="The system update did not finish.",
        )
    )
    assert banner.text.startswith("The system update did not finish.")
    assert banner.put_off is None and banner.problem


def test_other_programs_words_go_to_the_details_only():
    banner = decide(
        Facts(
            zypper=ZypperResult(error="[|] Curl error (28)"),
            flatpak_failed=True,
            flatpak_error="Unable to load summary",
        )
    )
    assert "Curl" not in banner.text and "summary" not in banner.text
    assert banner.details == "[|] Curl error (28)\nUnable to load summary"
