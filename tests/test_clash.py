"""What each answer to a clash comes to, with a stand-in for zypper that reads
the packages it has to leave alone from its config, as the real one does."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from tumbleweed_updater import clash, dupargs, mirrorspeed, sources
from tumbleweed_updater.sources import Action, Package, ZypperResult, check_zypper

QUESTION = (
    "<stream><prompt id='1'><description>{}</description>"
    "<text>Choose from above solutions by number or cancel</text></prompt></stream>"
)
# The shape measured on zypper 1.14.103, 26/12/2026.
KEEP_LIB = """Problem: 1: nothing provides 'libold' needed by the installed prog-1-1.x86_64
 Solution 1: Following actions will be done:
  keep obsolete lib-1-1.x86_64
  keep obsolete tool-2.0~rc1-3.2.x86_64
 Solution 2: deinstallation of prog-1-1.x86_64
 Solution 3: break prog-1-1.x86_64 by ignoring some of its dependencies
"""


def _summary(download=0, **groups):
    body = ""
    for tag, names in groups.items():
        rows = "".join(
            f'<solvable type="package" name="{n}" edition="2-1" arch="x86_64" edition-old="1-1"/>'
            for n in names
        )
        body += f"<{tag.replace('_', '-')}>{rows}</{tag.replace('_', '-')}>"
    return f'<stream><install-summary download-size="{download}">{body}</install-summary></stream>'


class Zypper:
    """Answers by what is asked of it; see each test."""

    def __init__(self):
        self.calls = []
        self.dup = lambda argv, pinned: _summary()
        # A package on offer and its version, and what it replaces: "old = 1-1".
        self.obsoleting = {}
        self.files = {}

    def run(self, argv, **kw):
        self.calls.append(argv)
        env = kw.get("env") or {}
        if argv[0] == "rpm":
            text = "".join(
                f"{n}\t{path}\n" for n in argv[4:] for path in self.files.get(n, [])
            )
        elif "search" in argv:
            asked = set(argv[argv.index("--match-exact") + 1 :])
            text = "<stream>" + "".join(
                f'<solvable name="{new}" edition="{version}"/>'
                for (new, version), old in self.obsoleting.items()
                if old in asked
            ) + "</stream>"
        else:
            text = self.dup(argv, self._pinned(env))
        return SimpleNamespace(returncode=0, stdout=text, stderr="")

    @staticmethod
    def _pinned(env):
        if "ZYPP_CONF" not in env:
            return set()
        locks = re.findall(r"locksfile\.path = (\S+)", Path(env["ZYPP_CONF"]).read_text())
        return set(re.findall(r"solvable_name: (\S+)", Path(locks[-1]).read_text()))


@pytest.fixture
def zypper(monkeypatch, tmp_path):
    fake = Zypper()
    monkeypatch.setattr(sources.subprocess, "run", fake.run)
    monkeypatch.setattr(clash, "LOCKS_FILE", str(tmp_path / "locks"))
    monkeypatch.setattr(mirrorspeed, "whole_config", lambda: "[main]\nmine = 1\n")
    monkeypatch.setattr(
        clash.leftovers, "still_wanted", lambda names: [n for n in names if n == "steam"]
    )
    monkeypatch.setattr(
        clash.leftovers, "_rpm", lambda *a: fake.run(["rpm", *a]).stdout
    )
    monkeypatch.delenv("ZYPP_CONF", raising=False)
    return fake


def _clashing(*going, download=500):
    """prog needs the old lib, so either it goes or lib and tool stay."""

    def dup(argv, pinned):
        if sources.SETTLE in argv:
            return _summary(download, to_upgrade=["lib", "tool", "free"], to_remove=going)
        if {"lib", "tool"} <= pinned:
            return _summary(100, to_upgrade=["free"])
        return QUESTION.format(KEEP_LIB)

    return dup


def test_both_answers_are_worked_out(zypper):
    zypper.dup = _clashing("prog")
    zypper.files["prog"] = ["/usr/bin/prog", "/usr/share/doc/prog"]
    z = check_zypper(["--no-recommends"])
    clash.explain(z, ["--no-recommends"])

    assert z.needs_decision and not z.unasked and z.count == 0
    assert z.would_remove == z.at_stake == ["prog"]
    assert z.still_wanted == [] and z.commands == {"prog": ["prog"]}
    assert z.settled_download == 500
    assert [p.name for p in z.kept] == ["free"] and z.kept_download == 100
    assert [p.name for p in z.held] == ["lib", "tool"]
    dups = [argv for argv in zypper.calls if "dup" in argv]
    assert all("--dry-run" in argv and "--no-recommends" in argv for argv in dups)


def test_a_package_in_use_is_named_and_so_is_one_with_a_service(zypper):
    zypper.dup = _clashing("prog", "steam", "daemon")
    zypper.files["daemon"] = ["/usr/lib/systemd/system/daemon.service"]
    z = check_zypper()
    clash.explain(z)
    assert z.still_wanted == ["daemon", "steam"]


@pytest.mark.parametrize("answer", ["", QUESTION.format(""), "<stream><message type='error'>x</message></stream>"])
def test_an_answer_that_cannot_be_worked_out_leaves_the_question(zypper, answer):
    zypper.dup = lambda argv, _p: answer if sources.SETTLE in argv else QUESTION.format("")
    z = check_zypper()
    clash.explain(z)
    assert z.needs_decision and z.error is None
    assert z.settled == [] and z.kept is None and z.still_wanted == []


def test_keeping_is_not_offered_when_something_would_still_go(zypper):
    def dup(argv, pinned):
        if sources.SETTLE in argv:
            return _summary(to_upgrade=["lib"], to_remove=["prog"])
        # However much is pinned, prog itself goes.
        return _summary(to_remove=["prog"]) if pinned else QUESTION.format(KEEP_LIB)

    zypper.dup = dup
    z = check_zypper()
    clash.explain(z)
    assert z.settled and z.kept is None


def test_keeping_gives_up_rather_than_going_on_for_ever(zypper):
    rounds = []

    def dup(argv, pinned):
        rounds.append(pinned)
        n = len(rounds)
        return QUESTION.format(f" Solution 1: keep obsolete lib{n}-1-1.noarch\n")

    zypper.dup = dup
    assert clash.keep(["prog"]) is None
    assert len(rounds) == clash.MOST_ROUNDS


def test_a_solution_that_also_removes_something_is_not_one_that_keeps():
    text = QUESTION.format(
        " Solution 1: Following actions will be done:\n  keep obsolete a-1-1.noarch\n"
        "  deinstallation of b-1-1.noarch\n"
        " Solution 2: keep obsolete with-dash-1.2-3.4.x86_64\n"
    )
    assert clash._what_has_to_stay(text) == {"with-dash"}


def test_a_removal_nobody_would_ask_about_becomes_a_question(zypper):
    """Measured on zypper 1.14.101: a package that no source has any more goes
    without a word once an update breaks what it needs."""

    def dup(argv, pinned):
        if "steam" not in pinned:
            return _summary(500, to_upgrade=["lib", "free"], to_remove=["steam"])
        return _summary(100, to_upgrade=["free"]) if "lib" in pinned else QUESTION.format(
            " Solution 1: keep obsolete lib-1-1.noarch\n"
        )

    zypper.dup = dup
    z = check_zypper()
    clash.explain(z)
    assert z.needs_decision and z.unasked and z.count == 0 and z.download_size == 0
    assert z.still_wanted == ["steam"] and [p.name for p in z.kept] == ["free"]
    assert z.would_remove == ["steam"] and [p.name for p in z.held] == ["lib"]


def test_a_removal_of_something_unused_is_just_listed(zypper):
    zypper.dup = lambda *_: _summary(to_upgrade=["lib"], to_remove=["old"])
    z = check_zypper()
    clash.explain(z)
    assert not z.needs_decision and z.count == 2


def test_a_package_replaced_under_another_name_is_no_question(zypper):
    zypper.dup = lambda *_: _summary(to_install=["steam-new"], to_remove=["steam"])
    zypper.obsoleting["steam-new", "2-1"] = "steam = 1-1"
    z = check_zypper()
    clash.explain(z)
    assert not z.needs_decision and z.replaced == ["steam"]


@pytest.mark.parametrize(
    "offer, old",
    [
        (("steam-new", "2-1"), "steam = 0-1"),  # replaces older ones only
        (("steam-new", "1-1"), "steam = 1-1"),  # it is another version that does
    ],
)
def test_a_replacement_has_to_be_for_this_version(zypper, offer, old):
    zypper.dup = lambda *_: _summary(to_install=["steam-new"], to_remove=["steam"])
    zypper.obsoleting[offer] = old
    z = check_zypper()
    clash.explain(z)
    assert z.needs_decision and z.replaced == [] and z.would_remove == ["steam"]


def test_no_room_for_the_pins_means_no_answer(zypper, monkeypatch):
    def full(*_a, **_k):
        raise OSError("no space left")

    monkeypatch.setattr(clash.tempfile, "mkdtemp", full)
    assert clash.keep(["prog"]) is None


def test_another_supplier_is_a_question_unless_settings_allow_it(zypper):
    def dup(argv, pinned):
        if "codec" in pinned:
            return _summary(to_upgrade=["free"])
        if sources.SETTLE in argv or "--allow-vendor-change" in argv:
            return _summary(to_upgrade=["codec", "free"], to_change_vendor=["codec"])
        return QUESTION.format("")

    zypper.dup = dup
    z = check_zypper()
    clash.explain(z)
    assert z.supplier_changes == z.at_stake == ["codec"] and z.would_remove == []
    assert [p.name for p in z.kept] == ["free"]

    z = check_zypper(["--allow-vendor-change"])
    clash.explain(z, ["--allow-vendor-change"])
    assert not z.needs_decision and z.count == 2


def test_the_pins_are_temporary_and_the_users_own_still_count(zypper, tmp_path):
    (tmp_path / "locks").write_text("type: package\nsolvable_name: mine\n")
    with clash.pins(["prog", "lib"]) as env:
        conf = Path(env["ZYPP_CONF"])
        assert "mine = 1" in conf.read_text()
        assert Zypper._pinned(env) == {"mine", "prog", "lib"}
    assert not conf.exists()
    assert (tmp_path / "locks").read_text() == "type: package\nsolvable_name: mine\n"


def test_the_pins_go_with_the_minimum_speed_and_a_locks_file_elsewhere(
    zypper, tmp_path, monkeypatch
):
    (tmp_path / "other").write_text("solvable_name: elsewhere\n")
    speed = tmp_path / "speed.conf"
    speed.write_text(f"[main]\nmin = 5\nlocksfile.path = {tmp_path}/other\n")
    monkeypatch.setenv("ZYPP_CONF", str(speed))
    with clash.pins(["prog"]) as env:
        assert "min = 5" in Path(env["ZYPP_CONF"]).read_text()
        assert Zypper._pinned(env) == {"elsewhere", "prog"}


@pytest.mark.parametrize("name", ["", "-y", "a b", "a*", "a?", "/a", "a\nb", "a,b", "[a]"])
def test_only_a_plain_name_is_a_name(name):
    assert not clash.VALID_NAME.fullmatch(name)


@pytest.mark.parametrize("name", ["libstdc++6", "gtk3-tools", "python3.13", "7zip", "a_b"])
def test_real_names_are_names(name):
    assert clash.VALID_NAME.fullmatch(name)


def test_no_real_update_can_settle_questions_by_itself():
    """It would remove programs without asking. Only helper/run-update adds it,
    after a dry run that did what the user agreed to."""
    assert dupargs.unknown_args([sources.SETTLE]) == [sources.SETTLE]
    assert sources.SETTLE not in dupargs.SOLVER_FLAGS


def test_what_stays_leaves_out_what_is_added():
    z = ZypperResult(
        settled=[
            Package("prog", Action.REMOVE, "", "1"),
            Package("lib", Action.UPGRADE, "2", "1"),
            Package("extra", Action.INSTALL, "1"),
        ],
        kept=[],
    )
    assert [p.name for p in z.held] == ["lib"]
