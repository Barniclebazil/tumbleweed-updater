"""Finding, sorting and removing packages nothing needs, with stand-ins for rpm
and zypper.

The names are real ones of 26/12/2026. The stand-in for rpm answers from the
query it is given, so a tag missing from the query is missing from the answer.
"""

import re
import subprocess

import pytest

from tumbleweed_updater import leftovers, unneeded
from tumbleweed_updater.repos import LOCKED_MESSAGE
from tumbleweed_updater.unneeded import Found, Item, Why

LIB = "-rwxr-xr-x\t/usr/lib64/"
FILE = "-rw-r--r--\t"
FOLDER = "drwxr-xr-x\t"

PACKAGES = {
    # The top of a chain, all of it installed for pandoc.
    "ghc-pandoc": {
        "FILES": [LIB + "ghc-9.14.2/lib/libHSpandoc.so"],
        "REQUIRENAME": ["libHSskylighting.so()(64bit)", "libHStext.so()(64bit)"],
    },
    "ghc-skylighting": {
        "PROVIDENAME": ["libHSskylighting.so()(64bit)"],
        "FILES": ["-rwxr-xr-x\t/usr/bin/skylighting"],
        "REQUIRENAME": ["libHSregex.so()(64bit)"],
    },
    "ghc-regex-tdfa": {
        "PROVIDENAME": ["libHSregex.so()(64bit)"],
        "REQUIRENAME": ["libHStext.so()(64bit)"],
    },
    "ghc-text": {"PROVIDENAME": ["libHStext.so()(64bit)"]},
    # Ordinary leftovers and ones with a sign of use.
    "libjasper7": {
        "FILES": [
            LIB + "libjasper.so.7.0.0",
            FILE + "/usr/share/licenses/libjasper7/LICENSE",
            FOLDER + "/usr/lib64/jasper",
        ],
    },
    "timidity": {
        "FILES": [
            "-rwxr-xr-x\t/usr/bin/timidity",
            FILE + "/usr/share/applications/timidity.desktop",
        ],
    },
    "wireless-tools": {"FILES": ["-rwxr-xr-x\t/usr/sbin/iwconfig"]},
    "watcher": {"FILES": [FILE + "/usr/lib/systemd/system/watcher.service"]},
    "qt6-sql-mysql": {"FILES": [LIB + "qt6/plugins/sqldrivers/libqsqlmysql.so"]},
    "kcalutils": {},
    "kcalutils-lang": {
        "PROVIDENAME": ["locale(kcalutils:de)"],
        "FILES": [FILE + "/usr/share/locale/de/LC_MESSAGES/kcalutils.mo"],
    },
    "gone-lang": {"PROVIDENAME": ["locale(gone:de)"]},
    # What stays, and what it needs.
    "pandoc-cli": {"REQUIRENAME": ["libgmp.so.10()(64bit)"]},
    "libgmp10": {"PROVIDENAME": ["libgmp.so.10()(64bit)"]},
    "bluedevil6": {"RECOMMENDNAME": ["(libldac2 if pulseaudio)"]},
    "libldac2": {},
    "python313-pyte": {"PROVIDENAME": ["python3-pyte"]},
    "driver": {"SUPPLEMENTNAME": ["modalias(pci:v1)"]},
    "samba-client-32bit": {
        "SUPPLEMENTNAME": ["packageand(samba-client:glibc-32bit)"],
        "FILES": ["-rwxr-xr-x\t/usr/lib/libnss_wins.so.2"],
    },
    "glibc-32bit": {},
    # The copy of a library for newer processors. The pattern always stays.
    "libjasper7-x86-64-v3": {
        "FILES": [LIB + "glibc-hwcaps/x86-64-v3/libjasper.so.7.0.0"],
        "SUPPLEMENTNAME": ["(libjasper7 = 1.0 and patterns-glibc-hwcaps-x86_64_v3)"],
    },
    "patterns-glibc-hwcaps-x86_64_v3": {},
    "libnss_mine2": {"FILES": [LIB + "libnss_mine.so.2"]},
    "libpreload": {"FILES": [LIB + "libpreload.so"]},
    "libboost1_90": {"FILES": [LIB + "libboost-1.90.0.so"]},
    "gimp": {"FILES": ["-rwxr-xr-x\t/usr/bin/gimp"]},
    "gimp-lang": {
        "PROVIDENAME": ["locale(gimp:de)"],
        "FILES": [FILE + "/usr/share/locale/de/LC_MESSAGES/gimp.mo"],
    },
    "kernel-default": {"PROVIDENAME": ["multiversion(kernel)"]},
    "google-earth-pro-stable": {"FILES": ["-rwxr-xr-x\t/usr/bin/google-earth-pro"]},
}
CHOSEN = {"pandoc-cli", "kcalutils", "bluedevil6", "google-earth-pro-stable"}

_REPEATED = re.compile(r"\[(\w)\\t%\{=NAME\}\\t%\{(\w+)(?::perms)?\}(?:\\t%\{(\w+)\})?\\n\]")
_ONCE = r"N\t%{NAME}\t%{VERSION}-%{RELEASE}\t%{SIZE}\t%{SUMMARY}\n"


def _rpm(option, _qf, query, *names):
    if option == "-q":
        # rpm reads "\\n" itself, but gives other control characters back as
        # they are.
        assert query == "%{NAME}\\n%{DESCRIPTION}\x1e"
        return "".join(f"{n}\nWhat {n} is,\nin two lines.\x1e" for n in names)
    assert option == "-qa"
    if query == r"%{NAME}\n":
        return "\n".join(PACKAGES)
    groups = _REPEATED.findall(query)
    assert _REPEATED.sub("", query) == _ONCE, f"rpm would not read {query!r}"
    lines = []
    for name, tags in PACKAGES.items():
        lines.append(f"N\t{name}\t1.0-1.1\t1000\tAbout {name}")
        for mark, tag, second in groups:
            if second:
                assert (tag, second) == ("FILEMODES", "FILENAMES")
            values = tags.get("FILES" if second else tag, [])
            if tag == "PROVIDENAME":
                values = [name, *values]
            lines += [f"{mark}\t{name}\t{value}" for value in values]
    return "\n".join(lines)


@pytest.fixture
def system(tmp_path, monkeypatch):
    """PACKAGES installed, all but CHOSEN automatically. Returns what zypper
    lists, for a test to fill."""
    auto = tmp_path / "AutoInstalled"
    auto.write_text("\n".join(n for n in PACKAGES if n not in CHOSEN))
    monkeypatch.setattr(leftovers, "AUTO_INSTALLED", str(auto))
    monkeypatch.setattr(leftovers, "_rpm", _rpm)
    listed = {"--unneeded": [], "--orphaned": []}
    monkeypatch.setattr(unneeded, "_list", lambda option: (listed[option], None))
    return listed


def _found(system, *names) -> Found:
    system["--unneeded"] = list(names)
    found = unneeded.find()
    assert found.error is None
    return found


def _why(found: Found) -> dict:
    return {i.name: (i.why, i.detail) for i in found.doubtful}


def test_a_library_nothing_needs_is_a_plain_leftover(system):
    found = _found(system, "libjasper7")
    (item,) = found.leftovers
    assert (item.name, item.version, item.size) == ("libjasper7", "1.0-1.1", 1000)
    assert (item.summary, item.why) == ("About libjasper7", None)
    assert found.doubtful == []


def test_each_package_comes_with_its_description_and_commands(system):
    system["--orphaned"] = ["google-earth-pro-stable"]
    found = _found(system, "libjasper7", "timidity")
    (jasper,), (timidity,), (earth,) = found.leftovers, found.doubtful, found.orphaned
    assert jasper.description == "What libjasper7 is,\nin two lines."
    assert jasper.commands == ()
    assert timidity.commands == ("timidity",)
    assert earth.commands == ("google-earth-pro",) and earth.description


def test_without_descriptions_the_list_is_the_same(system, monkeypatch):
    """Nothing is decided by them, so a missing answer is no error."""
    monkeypatch.setattr(
        leftovers, "_rpm", lambda *args: _rpm(*args) if args[0] == "-qa" else None
    )
    found = _found(system, "libjasper7")
    assert [(i.name, i.description) for i in found.leftovers] == [("libjasper7", "")]


def test_what_only_a_listed_package_uses_is_found_too(system):
    """zypper names the top of the chain only."""
    found = _found(system, "ghc-pandoc")
    assert found.names == {
        "ghc-pandoc", "ghc-skylighting", "ghc-regex-tdfa", "ghc-text",
    }


def test_what_a_doubtful_package_uses_is_doubtful_and_says_so(system):
    found = _found(system, "ghc-pandoc")
    assert [i.name for i in found.leftovers] == ["ghc-pandoc"]
    assert _why(found) == {
        "ghc-skylighting": (Why.COMMAND, "skylighting"),
        "ghc-regex-tdfa": (Why.NEEDED_BY, "ghc-skylighting"),
        "ghc-text": (Why.NEEDED_BY, "ghc-regex-tdfa"),
    }


def test_each_package_names_those_it_can_only_go_with(system):
    found = _found(system, "ghc-pandoc")
    users = {i.name: i.used_by for i in (*found.leftovers, *found.doubtful)}
    assert users["ghc-pandoc"] == frozenset()
    assert users["ghc-skylighting"] == {"ghc-pandoc"}
    assert users["ghc-text"] == {"ghc-pandoc", "ghc-regex-tdfa"}


@pytest.mark.parametrize(
    "name, why",
    [
        ("timidity", (Why.IN_MENU, "")),
        ("wireless-tools", (Why.COMMAND, "iwconfig")),
        ("watcher", (Why.SERVICE, "")),
        ("qt6-sql-mysql", (Why.OTHER_FILES, "")),
        ("kcalutils-lang", (Why.GOES_WITH, "kcalutils")),
        ("samba-client-32bit", (Why.GOES_WITH, "glibc-32bit")),
        ("driver", (Why.ADDED_FOR, "")),
        ("libnss_mine2", (Why.OTHER_FILES, "")),
        ("libpreload", (Why.OTHER_FILES, "")),
    ],
)
def test_a_sign_of_use_makes_a_package_doubtful(system, name, why):
    assert _why(_found(system, name)) == {name: why}


def test_a_translation_of_something_gone_is_a_plain_leftover(system):
    assert [i.name for i in _found(system, "gone-lang").leftovers] == ["gone-lang"]


def test_a_faster_copy_goes_with_its_library(system, monkeypatch):
    names = ["libjasper7", "libjasper7-x86-64-v3"]
    found = _found(system, *names)
    assert [i.name for i in found.leftovers] == names and found.doubtful == []
    assert _why(_found(system, names[1])) == {names[1]: (Why.GOES_WITH, "libjasper7")}


def test_a_driver_that_also_goes_with_a_package_is_not_a_plain_leftover(
    system, monkeypatch
):
    says = ["modalias(pci:v1)", "libjasper7"]
    monkeypatch.setitem(PACKAGES["driver"], "SUPPLEMENTNAME", says)
    found = _found(system, "driver", "libjasper7")
    assert _why(found) == {"driver": (Why.ADDED_FOR, "")}


def test_a_translation_is_as_doubtful_as_its_program(system):
    found = _found(system, "gimp", "gimp-lang")
    assert found.leftovers == []
    assert _why(found)["gimp-lang"] == (Why.ADDED_TO, "gimp")
    assert found.doubtful[1].kept_by == {"gimp"}


def test_a_library_with_its_version_first_is_a_library(system):
    assert _found(system, "libboost1_90").doubtful == []


@pytest.mark.parametrize(
    "name",
    [
        "libgmp10",  # required by something staying
        "libldac2",  # named in a condition
        "kcalutils",  # asked for by name
        "kernel-default",  # zypper has its own way with kernels
        "python313-pyte",  # this app runs on it, and rpm need not know
        "nonesuch",
    ],
)
def test_never_offered_whatever_zypper_says(system, name):
    assert _found(system, name).names == set()


def test_something_added_for_a_piece_of_hardware_does_not_come_along(
    system, monkeypatch
):
    monkeypatch.setitem(PACKAGES["libjasper7"], "REQUIRENAME", ["driver"])
    assert _found(system, "libjasper7").names == {"libjasper7"}


def test_two_versions_of_one_package_are_not_offered(system, monkeypatch):
    monkeypatch.setattr(
        leftovers, "_rpm", lambda *a: _rpm(*a) + "\nN\tlibjasper7\t0.9-1\t1\tOlder"
    )
    assert _found(system, "libjasper7").names == set()


def _orphans(system, *names) -> dict:
    system["--orphaned"] = list(names)
    found = _found(system)
    can_go = {i.name for i in found.orphaned if i.why is Why.NO_SOURCE}
    assert found.names == can_go
    return {i.name: (i.why, i.detail) for i in found.orphaned}


def test_an_orphan_can_go_even_if_it_was_asked_for(system):
    assert _orphans(system, "google-earth-pro-stable") == {
        "google-earth-pro-stable": (Why.NO_SOURCE, "")
    }


@pytest.mark.parametrize(
    "name, why",
    [
        ("libgmp10", (Why.IN_USE, "pandoc-cli")),
        ("python313-pyte", (Why.IN_USE, "tumbleweed-updater")),
        ("kernel-default", (Why.SEVERAL, "")),
    ],
)
def test_an_orphan_that_has_to_stay_says_why(system, name, why):
    assert _orphans(system, name) == {name: why}


def test_orphans_that_only_each_other_use_can_go_together(system):
    assert _orphans(system, "pandoc-cli", "libgmp10") == {
        "libgmp10": (Why.NO_SOURCE, ""),
        "pandoc-cli": (Why.NO_SOURCE, ""),
    }
    assert unneeded.find().orphaned[0].used_by == {"pandoc-cli"}


def test_an_orphan_used_by_one_that_has_to_stay_stays_too(system, monkeypatch):
    monkeypatch.setitem(PACKAGES["kernel-default"], "REQUIRENAME", ["libldac2"])
    monkeypatch.setitem(PACKAGES, "bluedevil6", {})
    assert _orphans(system, "kernel-default", "libldac2")["libldac2"] == (
        Why.IN_USE, "kernel-default",
    )


def test_an_unneeded_orphan_is_listed_once(system):
    system["--orphaned"] = ["libjasper7"]
    found = _found(system, "libjasper7")
    assert found.names == {"libjasper7"} and found.orphaned == []


def test_no_answer_offers_nothing(system, monkeypatch):
    system["--unneeded"] = ["libjasper7"]
    monkeypatch.setattr(leftovers, "AUTO_INSTALLED", "/nonexistent")
    assert unneeded.find().names == set()
    monkeypatch.setattr(leftovers, "_rpm", lambda *a: None)
    assert unneeded.find().error
    monkeypatch.setattr(unneeded, "_list", lambda option: ([], "zypper exited 1"))
    assert unneeded.find() == Found(error="zypper exited 1")


# A real capture, trimmed: LC_ALL=C zypper --no-refresh packages --unneeded.
# "i+" is a package asked for by name.
LISTING = """\
Loading repository data...
Reading installed packages...
S  | Repository            | Name       | Version         | Arch
---+-----------------------+------------+-----------------+-------
i  | Main Repository (OSS) | deltarpm   | 3.6.5-1.8       | x86_64
i  | Other                 | deltarpm   | 3.6.5-1.8       | x86_64
i+ | @System               | fixmath    | 2022.07.20-6.10 | x86_64
v  | Main Repository (OSS) | newer      | 2.0-1.1         | x86_64
"""


def _zypper_says(monkeypatch, code, out="", err=""):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, code, out, err)

    monkeypatch.setattr(unneeded.subprocess, "run", run)
    return calls


def test_reading_zyppers_table(monkeypatch):
    calls = _zypper_says(monkeypatch, 0, LISTING)
    assert unneeded._list("--unneeded") == (["deltarpm", "fixmath"], None)
    argv, kwargs = calls[0]
    assert argv[-2:] == ["packages", "--unneeded"]
    assert kwargs["env"]["LC_ALL"] == "C"


def test_an_empty_table_and_a_failure(monkeypatch):
    _zypper_says(monkeypatch, 0, "No packages found.\n")
    assert unneeded._list("--unneeded") == ([], None)
    _zypper_says(monkeypatch, 7, "", "System management is locked")
    assert unneeded._list("--unneeded") == ([], LOCKED_MESSAGE)
    _zypper_says(monkeypatch, 1, "", "first\nlast\n")
    assert unneeded._list("--unneeded") == ([], "last")


# -- removing ------------------------------------------------------------------ #

# A real capture, trimmed: zypper --xmlout rm --name fixmath, at its question.
SUMMARY = """<?xml version='1.0'?>
<stream>
<message type="info">Resolving package dependencies...</message>
<install-summary download-size="0" space-usage-diff="-18544" packages-to-change="1">
<{tag}>{solvables}</{tag}>
</install-summary>
"""
QUESTION = """<prompt id="0">
<text>Backend:  classic_rpmtrans
Continue?</text>
<option default="1" value="y" desc="Yes, accept the summary."/>
</prompt>
"""
# The same for glibc: a question from the solver, before any summary.
CLASH = """<?xml version='1.0'?>
<stream>
<prompt id="1">
<description>Problem: 1: conflicting requests</description>
</prompt>
"""
# Answers come from the terminal, as with the real one (measured, 1.14.103):
# if it hangs up, zypper says so, changes nothing and exits 4.
ZYPPER = """#!/bin/bash
printf '%s\\n' "$*" "$LC_ALL $PAGER" > "{here}/args"
cat "{here}/before"
[ -e "{here}/exit" ] && exit $(cat "{here}/exit")
if ! read -r answer < /dev/tty; then
    echo '<message type="error">Cannot read input: bad stream or EOF.</message></stream>'
    exit 4
fi
echo "$answer" > "{here}/answer"
cat "{here}/after"
exit $(cat "{here}/code")
"""


def _summary(*names, tag="to-remove"):
    return SUMMARY.format(
        tag=tag,
        solvables="".join(
            f'<solvable type="package" name="{n}" edition="1" arch="x86_64"/>'
            for n in names
        ),
    )


@pytest.fixture
def zypper(tmp_path, monkeypatch):
    """remove() with a list of three packages and a zypper that asks."""

    class Zypper:
        left: list = []

        def says(self, before=None, after="</stream>", code=0, exits=None):
            (tmp_path / "before").write_text(before or _summary("one", "two") + QUESTION)
            (tmp_path / "after").write_text(after)
            (tmp_path / "code").write_text(str(code))
            if exits is not None:
                (tmp_path / "exit").write_text(str(exits))

        @property
        def answer(self):
            file = tmp_path / "answer"
            return file.read_text().strip() if file.exists() else None

        @property
        def args(self):
            file = tmp_path / "args"
            return file.read_text().splitlines() if file.exists() else None

    folder = tmp_path / "bin"
    folder.mkdir()
    (folder / "zypper").write_text(ZYPPER.replace("{here}", str(tmp_path)))
    (folder / "zypper").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    z = Zypper()
    z.says()
    listed = [Item(name) for name in ("one", "two", "three")]
    monkeypatch.setattr(unneeded, "find", lambda: Found(leftovers=listed))
    monkeypatch.setattr(unneeded, "_still_installed", lambda names: z.left)
    return z


def test_says_yes_to_exactly_what_was_asked_for(zypper):
    assert unneeded.remove(["two", "one"]) is None
    assert zypper.answer == "y"
    options, environment = zypper.args
    assert options == "--no-refresh --xmlout rm --name --no-clean-deps --details two one"
    locale, pager = environment.split()
    assert locale == "C" and len(pager) >= 4


@pytest.mark.parametrize(
    "names", [[], ["glibc"], ["one", "glibc"], ["one", "one"], ["--clean-deps"]]
)
def test_a_name_that_is_not_in_our_own_list_is_refused(zypper, names):
    assert unneeded.remove(names) == unneeded.LIST_CHANGED
    assert zypper.args is None


@pytest.mark.parametrize(
    "before",
    [
        _summary("one", "two", "steam") + QUESTION,
        _summary("one") + QUESTION,
        _summary("one", "two", tag="to-upgrade") + QUESTION,
        CLASH,
        "not XML at all <prompt></prompt>",
    ],
)
def test_anything_else_in_the_summary_gets_no_answer(zypper, before):
    zypper.says(before=before)
    assert unneeded.remove(["one", "two"]) == unneeded.WOULD_TAKE_MORE
    assert zypper.answer is None


def test_a_second_question_is_not_answered(zypper):
    """Such as "Abort, retry, ignore?" when a package will not go."""
    zypper.says(after=QUESTION + "</stream>", code=8)
    zypper.left = ["two"]
    assert unneeded.remove(["one", "two"]) == "zypper exited 8"
    assert zypper.answer == "y"


def test_a_failed_removal_gives_rpms_own_reason(zypper):
    """A real capture, trimmed: a package whose uninstall script would not run."""
    zypper.says(
        after='<message type="info">error: %preun(two) scriptlet failed</message>\n'
        '<message type="info">Checking for running processes</message>\n'
        '<message type="error">Removal of two failed:\nCan&apos;t go on</message>\n'
        + QUESTION
        + "</stream>",
        code=8,
    )
    zypper.left = ["two"]
    assert unneeded.remove(["one", "two"]) == (
        "error: %preun(two) scriptlet failed Removal of two failed: Can't go on"
    )


def test_a_failure_before_any_question(zypper):
    zypper.says(before='<stream><message type="error">No\nluck</message></stream>', exits=4)
    zypper.left = ["one", "two"]
    assert unneeded.remove(["one", "two"]) == "No luck"
    zypper.says(exits=7)
    assert unneeded.remove(["one", "two"]) == LOCKED_MESSAGE


def test_what_is_gone_decides_not_the_exit_code(zypper):
    zypper.says(code=107)
    assert unneeded.remove(["one", "two"]) is None
    zypper.left = ["two"]
    assert unneeded.remove(["one", "two"]) == "zypper exited 107"


def test_no_zypper_and_a_failed_search_remove_nothing(zypper, monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    assert unneeded.remove(["one"]) == "zypper is not installed"
    monkeypatch.setattr(unneeded, "find", lambda: Found(error="zypper exited 1"))
    assert unneeded.remove(["one"]) == "zypper exited 1"
    assert zypper.args is None


def test_no_answer_from_rpm_counts_as_still_installed(monkeypatch):
    monkeypatch.setattr(leftovers, "_rpm", lambda *a: None)
    assert unneeded._still_installed(["one"]) == ["one"]
    monkeypatch.setattr(leftovers, "_rpm", _rpm)
    assert unneeded._still_installed(["one", "timidity"]) == ["timidity"]
