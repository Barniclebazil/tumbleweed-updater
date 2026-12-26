"""The Clean up window: what ticking does, and what happens on removal."""

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QObject, QSize, Qt, Signal
from PySide6.QtWidgets import QApplication, QMainWindow

from tumbleweed_updater import cleanupdialog as cd
from tumbleweed_updater import runlog
from tumbleweed_updater.unneeded import WOULD_TAKE_MORE, Found, Item, Why


def _needed_by(name, detail, *users):
    users = frozenset(users)
    return Item(name, why=Why.NEEDED_BY, detail=detail, used_by=users, kept_by=users)


# pandoc uses skylighting (a command) and text; skylighting and citeproc (a
# command as well) both use text; only skylighting uses regex.
FOUND = Found(
    leftovers=[Item("jasper", size=1_000_000), Item("pandoc", size=2_000_000)],
    doubtful=[
        Item("citeproc", why=Why.COMMAND, detail="citeproc"),
        Item("citeproc-lang", why=Why.ADDED_TO, detail="citeproc",
             kept_by=frozenset({"citeproc"})),
        _needed_by("regex", "skylighting", "skylighting"),
        Item("skylighting", why=Why.COMMAND, detail="skylighting",
             used_by=frozenset({"pandoc"})),
        _needed_by("text", "regex", "pandoc", "skylighting", "citeproc", "regex"),
    ],
    orphaned=[
        Item("google-earth", size=5_000_000, why=Why.NO_SOURCE),
        Item("old-library", why=Why.IN_USE, detail="vlc"),
    ],
)


class _Runner(QObject):
    removalFinished = Signal(bool, str)

    def __init__(self) -> None:
        super().__init__()
        self.calls = []
        self.accepts = True

    def remove_unneeded(self, names) -> bool:
        self.calls.append(names)
        return self.accepts


class _Finder(QObject):
    finished = Signal(object)
    started = 0

    def start(self) -> None:
        self.started += 1


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def boxes(monkeypatch):
    """Answers for the message boxes, and what they were given."""
    seen = {"asked": [], "failed": [], "answer": True}

    def ask(_parent, title, text, yes, no, **_kw):
        seen["asked"].append((title, text))
        return seen["answer"]

    monkeypatch.setattr(cd.dialogs, "ask", ask)
    monkeypatch.setattr(
        cd.dialogs, "show_failure",
        lambda _p, _title, lead, message="": seen["failed"].append((lead, message)),
    )
    return seen


@pytest.fixture
def make(app):
    window = QMainWindow()
    made = []

    def _make(found=FOUND, busy=lambda: False, snapshots_ok=True):
        dialog = cd.CleanUpDialog(_Runner(), _Finder(), busy, snapshots_ok, window)
        dialog._finder.finished.emit(found)
        made.append(dialog)
        return dialog

    yield _make
    for dialog in filter(shiboken6.isValid, made):
        dialog._removing = []
        dialog.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _tick(dialog, name, on=True):
    dialog._rows[name].setCheckState(0, Qt.Checked if on else Qt.Unchecked)


def _group(dialog, title):
    for i in range(dialog._tree.topLevelItemCount()):
        if dialog._tree.topLevelItem(i).text(0).startswith(title):
            return dialog._tree.topLevelItem(i)
    raise AssertionError(title)


def test_nothing_is_ticked_to_begin_with(make):
    dialog = make()
    assert dialog.ticked() == []
    assert not dialog._btn_remove.isEnabled()


def test_the_first_group_ticks_the_plain_leftovers_only(make):
    dialog = make()
    _group(dialog, cd.LEFTOVERS).setCheckState(0, Qt.Checked)
    assert dialog.ticked() == ["jasper", "pandoc"]
    assert dialog._chosen.text() == "2 packages ticked, 3 MB"
    assert dialog._btn_remove.isEnabled()


def test_ticking_takes_the_users_along_and_what_only_they_kept(make):
    dialog = make()
    _tick(dialog, "skylighting")
    # pandoc uses it; regex was only there for it; citeproc still needs text.
    assert set(dialog.ticked()) == {"skylighting", "pandoc", "regex"}
    assert _group(dialog, cd.DOUBTFUL).checkState(0) == Qt.PartiallyChecked
    _tick(dialog, "citeproc")
    assert {"text", "citeproc-lang"} <= set(dialog.ticked())


def test_an_unticked_package_does_not_come_back_with_an_unrelated_tick(make):
    dialog = make()
    _tick(dialog, "skylighting")
    _tick(dialog, "regex", False)
    _tick(dialog, "jasper")
    assert set(dialog.ticked()) == {"skylighting", "pandoc", "jasper"}


def test_unticking_keeps_what_it_uses_and_its_translation(make):
    dialog = make()
    _group(dialog, cd.LEFTOVERS).setCheckState(0, Qt.Checked)
    _group(dialog, cd.DOUBTFUL).setCheckState(0, Qt.Checked)
    _tick(dialog, "citeproc", False)
    assert set(dialog.ticked()) == {"jasper", "pandoc", "skylighting", "regex"}


@pytest.mark.parametrize("first", ["pandoc", "skylighting", "text", "regex", "citeproc"])
@pytest.mark.parametrize("off", ["pandoc", "skylighting", "text", "regex", "citeproc"])
def test_no_ticked_package_is_used_by_an_unticked_one(make, first, off):
    """zypper would otherwise remove the unticked one as well."""
    dialog = make()
    for change in ((first, True), (off, False)):
        _tick(dialog, *change)
        ticked = set(dialog.ticked())
        for name in ticked:
            assert dialog._items[name].used_by <= ticked, (first, off, name)


def test_packages_there_for_a_doubtful_one_sit_below_it(make):
    dialog = make()
    group = _group(dialog, cd.DOUBTFUL)
    assert [group.child(i).text(0) for i in range(group.childCount())] == [
        "citeproc", "skylighting",
    ]
    assert dialog._rows["citeproc"].child(0).text(0) == "citeproc-lang"
    row = dialog._rows["skylighting"]
    assert {row.child(i).text(0) for i in range(row.childCount())} == {"regex", "text"}
    assert row.text(3) == "Includes the command skylighting"
    assert dialog._rows["text"].text(3) == "Needed by regex, also in this list"


def test_an_orphan_can_be_ticked_unless_something_uses_it(make):
    dialog = make()
    group = _group(dialog, cd.ORPHANED)
    group.setCheckState(0, Qt.Checked)
    assert dialog.ticked() == ["google-earth"]
    free, used = group.child(0), group.child(1)
    assert free.checkState(0) == Qt.Checked
    assert free.text(3) == "No active software source has it"
    assert used.data(0, Qt.CheckStateRole) is None
    assert used.text(3) == "Cannot be removed here: needed by vlc"


def test_a_group_of_orphans_that_all_have_to_stay_has_no_tickbox(make):
    dialog = make(Found(orphaned=[Item("old", why=Why.IN_USE, detail="vlc")]))
    assert _group(dialog, cd.ORPHANED).data(0, Qt.CheckStateRole) is None
    assert dialog._hint.text() == cd.ORPHANED_WHY


@pytest.mark.parametrize(
    "snapshots_ok, warning",
    [(True, cd.ORPHANED_WARNING), (False, cd.ORPHANED_NO_SNAPSHOT)],
)
def test_the_question_says_how_to_get_an_orphan_back(make, boxes, snapshots_ok, warning):
    dialog = make(snapshots_ok=snapshots_ok)
    _tick(dialog, "google-earth")
    dialog._on_remove()
    text = boxes["asked"][0][1]
    assert "Listed under “No longer updated”: google-earth." in text
    assert warning in text and cd.DOUBTFUL not in text
    assert dialog._privileged.calls == [["google-earth"]]


def test_the_reasons_are_in_view(make, monkeypatch):
    # The window is never wider than the screen, and Qt's offscreen one is only
    # 800 pixels wide. That is too narrow with the wide stand-in letters of a
    # computer without fonts, such as GitHub's.
    screen = SimpleNamespace(availableSize=lambda: QSize(1920, 1080))
    monkeypatch.setattr(cd.CleanUpDialog, "screen", lambda _self: screen)
    dialog = make()
    dialog.show()
    QApplication.processEvents()
    tree = dialog._tree
    before = sum(tree.columnWidth(column) for column in range(3))
    needed = tree.fontMetrics().horizontalAdvance("Includes files that other programs may use")
    assert tree.viewport().width() - before >= needed


def test_removing_asks_first_and_hands_over_the_ticked_names(make, boxes):
    dialog = make()
    _tick(dialog, "skylighting")
    boxes["answer"] = False
    dialog._on_remove()
    assert dialog._privileged.calls == []

    boxes["answer"] = True
    dialog._on_remove()
    title, text = boxes["asked"][-1]
    assert title == "Remove 3 packages?"
    assert "Listed under “You may be using these”: regex and skylighting." in text
    assert cd.WITH_SNAPSHOT in text and cd.ORPHANED not in text
    assert [set(c) for c in dialog._privileged.calls] == [
        {"skylighting", "pandoc", "regex"}
    ]


def test_without_snapshots_the_question_says_so(make, boxes):
    dialog = make(snapshots_ok=False)
    _tick(dialog, "jasper")
    dialog._on_remove()
    text = boxes["asked"][0][1]
    assert cd.NO_SNAPSHOT in text and "Listed under" not in text


def test_it_waits_for_our_other_jobs(make, boxes):
    dialog = make(busy=lambda: True)
    _tick(dialog, "jasper")
    dialog._on_remove()
    assert boxes["failed"] == [(cd.BUSY, "")]
    assert boxes["asked"] == [] and dialog._privileged.calls == []


def test_it_stays_open_until_the_removal_is_over(make, boxes):
    dialog = make()
    dialog.show()
    _tick(dialog, "jasper")
    dialog._on_remove()
    dialog.reject()
    dialog.close()
    assert dialog.isVisible() and not dialog._btn_close.isEnabled()

    dialog._privileged.removalFinished.emit(True, "")
    assert dialog.changed and dialog._finder.started == 2
    dialog._finder.finished.emit(Found())
    assert dialog._hint.text() == (
        f"Removed 1 package. {cd.SAVED}\n\n{cd.NOTHING_FOUND}"
    )
    dialog.reject()
    assert not dialog.isVisible()


@pytest.mark.parametrize(
    "left, outcome",
    [
        ({"jasper", "pandoc"}, "Nothing was removed."),
        ({"pandoc"}, "Removed 1 of 2 packages."),
    ],
)
def test_after_a_failure_the_new_list_says_how_far_it_got(make, boxes, left, outcome):
    dialog = make()
    _group(dialog, cd.LEFTOVERS).setCheckState(0, Qt.Checked)
    dialog._on_remove()
    dialog._privileged.removalFinished.emit(False, WOULD_TAKE_MORE)
    assert boxes["failed"] == [(cd.NOT_FINISHED, WOULD_TAKE_MORE)]
    dialog._finder.finished.emit(Found(leftovers=[Item(name) for name in left]))
    assert dialog._hint.text() == f"{outcome}\n\n{cd.INTRODUCTION}"


def test_a_job_of_ours_that_starts_during_the_question_wins(make, boxes):
    answers = iter([False, True])
    dialog = make(busy=lambda: next(answers))
    _tick(dialog, "jasper")
    dialog._on_remove()
    assert boxes["asked"] and dialog._privileged.calls == []
    assert boxes["failed"] == [(cd.BUSY, "")]


def test_a_failed_search_keeps_other_programs_words_in_the_tooltip(make):
    dialog = make(Found(error="zypper exited 1"))
    assert dialog._hint.text() == cd.COULD_NOT_LOOK
    assert "zypper exited 1" in dialog._hint.toolTip()


def test_a_closed_dialog_gets_no_more_results(make):
    dialog = make()
    runner, finder = dialog._privileged, dialog._finder
    dialog.close()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    finder.finished.emit(FOUND)
    runner.removalFinished.emit(True, "")


# -- the list of what was removed ------------------------------------------- #


def _record():
    """What the list of removals says, without its heading."""
    path = os.path.join(runlog.log_dir(), runlog.REMOVALS)
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    assert text.startswith(runlog._REMOVALS_HEADING)
    return text.removeprefix(runlog._REMOVALS_HEADING)


LISTED = Found(
    leftovers=[Item("jasper", "4.2-1.3", 1_000_000, "JPEG library")],
    doubtful=[Item("gpart", "0.3-2.1", 50_000, "Partition finder", Why.COMMAND, "gpart")],
    orphaned=[Item("earth", "7.3-0", 5_000_000, "Globe", Why.NO_SOURCE)],
)


def test_a_removal_is_written_down_before_it_is_over(make, boxes):
    dialog = make(LISTED)
    for name in ("jasper", "gpart", "earth"):
        _tick(dialog, name)
    boxes["answer"] = False
    dialog._on_remove()
    assert not os.path.exists(runlog.log_dir())  # nothing was started

    boxes["answer"] = True
    dialog._on_remove()
    before = _record()
    first, *rest = before.strip().splitlines()
    assert first.endswith(f": removing 3 packages ({cd.human_bytes(6_050_000)})")
    assert [line.strip() for line in rest] == [
        f"{cd.LEFTOVERS}:",
        f"jasper 4.2-1.3 ({cd.human_bytes(1_000_000)}): JPEG library",
        f"{cd.DOUBTFUL}:",
        f"gpart 0.3-2.1 ({cd.human_bytes(50_000)}): Partition finder",
        f"{cd.ORPHANED}:",
        f"earth 7.3-0 ({cd.human_bytes(5_000_000)}): Globe",
    ]
    dialog._privileged.removalFinished.emit(True, "")
    assert _record() == before + "  Removed 3 packages.\n"


@pytest.mark.parametrize(
    "result, said",
    [
        (Found(leftovers=[Item("pandoc")]), "Removed 1 of 2 packages. Removed: jasper."),
        (Found(leftovers=[Item("jasper"), Item("pandoc")]), "Nothing was removed."),
        (Found(error="zypper exited 1"), cd.NOT_KNOWN),
        (None, cd.NOT_KNOWN),  # closed before the new list was there
    ],
)
def test_a_failed_removal_is_written_down_with_what_went(make, boxes, result, said):
    dialog = make()
    _group(dialog, cd.LEFTOVERS).setCheckState(0, Qt.Checked)
    dialog._on_remove()
    before = _record()
    dialog._privileged.removalFinished.emit(False, WOULD_TAKE_MORE)
    if result is None:
        dialog.reject()
    else:
        dialog._finder.finished.emit(result)
        dialog.reject()
    assert _record() == before + (
        f"  {cd.NOT_FINISHED} {WOULD_TAKE_MORE}\n  {said}\n"
    )


def test_a_removal_that_cannot_be_written_down_still_happens(make, boxes, monkeypatch):
    monkeypatch.setattr(cd.runlog, "add_removal", lambda _text: False)
    dialog = make()
    _tick(dialog, "jasper")
    dialog._on_remove()
    assert dialog._privileged.calls == [["jasper"]]
    dialog._privileged.removalFinished.emit(True, "")
    dialog._finder.finished.emit(Found())
    assert dialog._hint.text() == f"Removed 1 package.\n\n{cd.NOTHING_FOUND}"


# -- the selected package ---------------------------------------------------- #


def test_the_box_below_shows_the_selected_package(make):
    snmp = Item(
        "net-snmp", "5.9-1", why=Why.COMMAND, detail="snmpd",
        commands=("snmpd", "snmpget"), description="A daemon.",
    )
    stuck = Item("old", why=Why.SEVERAL, summary="An old library")
    dialog = make(Found(doubtful=[snmp], orphaned=[stuck]))
    assert dialog._details.toPlainText() == ""
    assert dialog._details.placeholderText() == cd.SELECT_ONE

    dialog._tree.setCurrentItem(dialog._rows["net-snmp"])
    assert dialog._details.toPlainText() == (
        "net-snmp 5.9-1\nCommands: snmpd, snmpget\n\nA daemon."
    )
    # Also one that cannot be ticked.
    group = _group(dialog, cd.ORPHANED)
    dialog._tree.setCurrentItem(group.child(0))
    assert dialog._details.toPlainText() == "old\nCommands: none\n\nAn old library"
    dialog._tree.setCurrentItem(group)
    assert dialog._details.toPlainText() == ""

    dialog._tree.setCurrentItem(dialog._rows["net-snmp"])
    dialog._finder.finished.emit(Found())
    assert dialog._details.toPlainText() == ""


def test_a_description_loses_its_packagers_line_breaks_but_keeps_its_lists():
    text = (
        "Net-SNMP is a suite of applications used to implement SNMP v1, SNMP v2c\n"
        "and SNMP v3. The suite includes:\n"
        "\n"
        "- An extensible agent for responding to SNMP queries including built-in\n"
        "  support for a wide range of modules\n"
        "- A graphical MIB browser.\n"
        "Authors:\n"
        "--------\n"
    )
    assert cd._unwrapped(text).splitlines() == [
        "Net-SNMP is a suite of applications used to implement SNMP v1, SNMP v2c "
        "and SNMP v3. The suite includes:",
        "",
        "- An extensible agent for responding to SNMP queries including built-in "
        "support for a wide range of modules",
        "- A graphical MIB browser.",
        "Authors:",
        "--------",
    ]
