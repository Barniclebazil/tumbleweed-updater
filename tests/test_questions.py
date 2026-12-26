"""Every question as zypper, Flatpak and fwupdmgr ask it. zypper's were
captured from 1.14.101 with test packages in a container, in the languages
named; Flatpak's and fwupdmgr's come from their source (1.18.6 and 2.1.10)."""

import pytest

from tumbleweed_updater.progress import ZypperProgress
from tumbleweed_updater.questions import Kind, Listener

REFRESH = "\x1b[1m==> Checking for new versions\x1b[0m\r\n"
UPGRADE = "\x1b[1m==> zypper --no-refresh dup\x1b[0m\r\nComputing…\r\n"
YES = "Continue? [y/n/v/...? shows all options] (y): "
GOT = "Retrieving: other-2-1.noarch (Test source)  (1/1),   6.0 KiB    \r\n"
LAST = "(1/1) Installing: other-2-1.noarch ....[done]\r\n"
OK = YES + "\r\n"

CASES = [
    (UPGRADE + YES, Kind.CONTINUE, 3),
    (UPGRADE + "Fortfahren? [j/n/v/...? zeigt alle Optionen] (j): ", Kind.CONTINUE, 3),
    (UPGRADE + "Continuer\xa0? [o/n/v/...? affiche toutes les options] (o): ", Kind.CONTINUE, 3),
    # After "v", zypper lists the changes again and asks once more.
    (UPGRADE + YES + "v\r\nother 1-1 -> 2-1\r\n" + YES, Kind.CONTINUE, 3),
    (UPGRADE + "Choose from above solutions by number or cancel [1/2/c/d/?] (c): ", Kind.CLASH, 4),
    (UPGRADE + "…oder brechen Sie (a)b [1/2/a/d/?] (a): ", Kind.CLASH, 4),
    (REFRESH + "Do you want to reject the key, trust temporarily, or trust always? [r/t/a/?] (r): ", Kind.KEY, 3),
    (REFRESH + "Wollen Sie den Schlüssel abweisen…? [a/t/i/?] (a): ", Kind.KEY, 3),
    (REFRESH + "File 'repomd.xml' is unsigned, continue? [yes/no] (no): ", Kind.UNVERIFIED, 2),
    (UPGRADE + OK + "Do you agree with the terms of the license? [yes/no] (no): ", Kind.LICENCE, 2),
    (UPGRADE + OK + GOT + "Abort, retry, ignore? [a/r/i/...? shows all options] (a): ", Kind.DOWNLOAD, 3),
    (UPGRADE + OK + GOT + "Unblock or discard? [e858/...? shows all options] (discard): ", Kind.DAMAGED, 1),
    (UPGRADE + OK + GOT + "Abort, retry, ignore? [a/r/i] (a): ", Kind.DOWNLOAD, 3),
    (UPGRADE + OK + GOT + "File /usr/share/same\r\nFortfahren? [ja/nein] (nein): ", Kind.SAME_FILE, 2),
    # Nothing to say what it is about.
    (UPGRADE + OK + GOT + "Fortfahren? [ja/nein] (nein): ", Kind.OTHER, 2),
    # Once the summary has been agreed to, it is not asked about again.
    (UPGRADE + OK + "Abort, retry, ignore? [a/r/i] (a): ", Kind.DOWNLOAD, 3),
    (UPGRADE + OK + GOT + "Trust the key? [r/t/a/?] (r): ", Kind.KEY, 3),
    (UPGRADE + OK + "File /usr/share/same\r\nContinue? [yes/no] (no): ", Kind.SAME_FILE, 2),
    (UPGRADE + OK + GOT + LAST + "Abbrechen, wiederholen, ignorieren? [a/w/i] (a): ", Kind.INSTALL, 3),
    (UPGRADE + OK + GOT + LAST + "View the notifications now? [y/n] (n): ", Kind.NOTES, 2),
    (REFRESH + "Authentication required\r\nUser Name: ", Kind.OTHER, 0),
    (UPGRADE + "Something new? [x/y] (x): ", Kind.OTHER, 2),
    # Before the summary there is nothing to have agreed to.
    (UPGRADE + "Something new? [yes/no] (no): ", Kind.OTHER, 2),
]


def _listen(text, step="zypper", chunk=None):
    progress = ZypperProgress() if step == "zypper" else None
    listener = Listener(step, progress)
    data = text.encode()
    size = chunk or len(data) or 1
    for i in range(0, len(data), size):
        listener.feed(data[i : i + size])
        if progress:
            progress.feed(data[i : i + size])
    return listener


@pytest.mark.parametrize("text, kind, answers", CASES)
def test_each_question_is_recognised(text, kind, answers):
    for chunk in (1, 7, 64):
        question = _listen(text, chunk=chunk).question()
        assert (question.kind, question.answers) == (kind, answers)


@pytest.mark.parametrize(
    "text",
    [
        "",
        UPGRADE,
        UPGRADE + OK,
        UPGRADE + OK + "(1/2) Installing: other-2-1.noarch ....[|]",
        UPGRADE + YES + "n",  # being typed
        UPGRADE + OK + GOT + LAST + "Regenerating the cache: ",
        "Retrieving repository 'Main' metadata ....[/]",
        "Preloading Packages: [ (29.2 MiB / 33.6 MiB) (29.2 MiB/s)] ....<87%>===[|]",
    ],
)
def test_output_that_asks_nothing(text):
    assert _listen(text).question() is None


def test_the_words_before_a_question_come_with_it():
    text = REFRESH + "Fetching…\r\n\r\n  Key Name: \x1b[1mSomebody\x1b[0m\r\nTrust? [r/t/a/?] (r): "
    assert _listen(text).question().words == "Fetching…\n  Key Name: Somebody\nTrust? [r/t/a/?] (r): "


def test_an_answered_question_is_not_among_the_next_one_s_words():
    text = UPGRADE + "12 packages\r\n" + YES + "#1\r\n" + GOT + "Try? [a/r/i] (a): "
    words = _listen(text).question().words
    assert "Continue" not in words and "12 packages" not in words
    assert words.startswith("Retrieving")


def test_lines_are_counted_so_an_answer_is_noticed():
    listener = _listen(UPGRADE + YES)
    before = listener.lines_read
    listener.feed(b"#1")
    assert listener.lines_read == before and listener.question() is None
    listener.feed(b"\r\n")
    assert listener.lines_read == before + 1


def test_what_was_rubbed_out_in_the_terminal_is_not_there():
    listener = _listen(UPGRADE + YES + "1x\b \b\b \b")
    assert listener.question().kind is Kind.CONTINUE
    listener.feed(b"#1\r\n")
    assert listener.agreed


def test_flatpak_and_firmware():
    text = "org.gimp.GIMP  stable\r\nProceed with these changes to the system installation? [Y/n]: "
    question = _listen(text, "flatpak-system").question()
    assert question.kind is Kind.FLATPAK and "org.gimp.GIMP" in question.words
    text = "Upgrade SSD 990 PRO?\r\nPerform operation? [Y|n]: "
    assert _listen(text, "firmware").question().kind is Kind.FIRMWARE
    # fwupdmgr takes a line of its own once answered.
    assert _listen(text + "y\r\nWriting…", "firmware").question() is None
    # Another one's shape means nothing to it.
    assert _listen("[Y/n]: ").question().kind is Kind.OTHER


def test_the_heading_says_what_the_helper_is_doing():
    assert _listen(REFRESH + "All up to date.\r\n").heading == "Checking for new versions"


def test_a_question_that_scrolls_for_ever_keeps_only_its_end():
    words = _listen(UPGRADE + "line\r\n" * 3000 + YES).question().words
    assert len(words.splitlines()) == 401
