"""Telling a leftover from something still in use, with a stand-in for rpm.

The packages are real ones of 26/12/2026: pandoc stopped needing ghc-pandoc,
which in turn is all that needs ghc-skylighting. The stand-in answers from the
query it is given, so a tag missing from the query is missing from the answer.
"""

import re

import pytest

from tumbleweed_updater import leftovers

PACKAGES = {
    "ghc-pandoc": {
        "PROVIDENAME": ["ghc-pandoc"],
        "FILENAMES": ["/usr/share/licenses/ghc-pandoc"],
        "REQUIRENAME": ["libHSskylighting-0.15.1.so()(64bit)"],
    },
    "ghc-skylighting": {
        "PROVIDENAME": ["ghc-skylighting", "libHSskylighting-0.15.1.so()(64bit)"],
        "FILENAMES": ["/usr/bin/skylighting"],
        "REQUIRENAME": ["libgmp.so.10()(64bit)"],
    },
    "steam": {
        "PROVIDENAME": ["steam"],
        "FILENAMES": ["/usr/share/applications/steam.desktop"],
    },
    # Chosen by the user, and not in the menu.
    "htop": {"PROVIDENAME": ["htop"]},
    "mozilla-openh264": {"PROVIDENAME": ["mozilla-openh264"]},
    "MozillaFirefox": {"RECOMMENDNAME": ["mozilla-openh264"]},
    # Real ways of belonging to another package.
    "kf6-kio": {"PROVIDENAME": ["kf6-kio"]},
    "kf6-kio-lang": {"PROVIDENAME": ["kf6-kio-lang", "locale(kf6-kio:de)"]},
    "myspell-en_GB": {"PROVIDENAME": ["myspell-en_GB", "locale(libreoffice:en_GB)"]},
    "liberation-fonts": {"PROVIDENAME": ["liberation-fonts", "locale(bg;el)"]},
    "snapper-lang": {"PROVIDENAME": ["snapper-lang"], "SUPPLEMENTNAME": ["snapper"]},
    "audacity": {"PROVIDENAME": ["audacity"]},
    "audacity-lang": {"PROVIDENAME": ["audacity-lang"]},
    # Of 31/12/2026: a library, its copy for newer processors and what uses it.
    "libcodec2-1_2": {
        "PROVIDENAME": ["libcodec2-1_2", "libcodec2.so.1.2()(64bit)"],
        "FILENAMES": ["/usr/lib64/libcodec2.so.1.2", "/usr/share/licenses/libcodec2-1_2"],
    },
    "libcodec2-1_2-x86-64-v3": {
        "PROVIDENAME": ["libcodec2-1_2-x86-64-v3"],
        "FILENAMES": ["/usr/lib64/glibc-hwcaps/x86-64-v3/libcodec2.so.1.2"],
        "REQUIRENAME": ["libcodec2-1_2"],
        "SUPPLEMENTNAME": ["(libcodec2-1_2 = 1.2.0 and patterns-glibc-hwcaps-x86_64_v3)"],
    },
    "patterns-glibc-hwcaps-x86_64_v3": {
        "PROVIDENAME": ["patterns-glibc-hwcaps-x86_64_v3"],
    },
    "libavcodec62": {
        "PROVIDENAME": ["libavcodec62"],
        "REQUIRENAME": ["libcodec2.so.1.2()(64bit)"],
    },
    # Added to go with others: one of three pairs, both of a pair, a device.
    "gtk2-metatheme-breeze6": {
        "PROVIDENAME": ["gtk2-metatheme-breeze6"],
        "SUPPLEMENTNAME": ["(breeze4-style and gtk2)", "(audacity and kf6-kio)"],
    },
    "groff-full": {
        "PROVIDENAME": ["groff-full"],
        "SUPPLEMENTNAME": ["packageand(audacity:kf6-kio)"],
    },
    "ryzen_smu-kmp": {
        "PROVIDENAME": ["ryzen_smu-kmp"],
        "SUPPLEMENTNAME": ["modalias(pci:v00001022d*)"],
    },
}
CODEC = ["libcodec2-1_2", "libcodec2-1_2-x86-64-v3"]
CHOSEN = {"steam", "htop"}
_GROUP = re.compile(r"\[(?:(\w)\\t)?%\{=NAME\}\\t%\{(\w+)\}\\n\]")


def _answer(query, names):
    groups = _GROUP.findall(query)
    assert groups and _GROUP.sub("", query) == "", f"rpm would not read {query!r}"
    return "".join(
        f"{mark + chr(9) if mark else ''}{name}\t{value}\n"
        for name in names
        for mark, tag in groups
        for value in PACKAGES[name].get(tag, [])
    )


@pytest.fixture
def system(tmp_path, monkeypatch):
    """A computer with PACKAGES on it, all but CHOSEN installed automatically."""
    monkeypatch.setitem(PACKAGES, "other", {"REQUIRENAME": []})
    auto = tmp_path / "AutoInstalled"
    names = [n for n in PACKAGES if n not in CHOSEN]
    auto.write_text("\n".join(["# AutoInstalled generated", *names, "gone"]))
    monkeypatch.setattr(leftovers, "AUTO_INSTALLED", str(auto))

    def rpm(option, _qf, query, *asked):
        if option == "-qa":
            return _answer(query, PACKAGES)
        if query == r"%{NAME}\n":
            return "".join(f"{n}\n" if n in PACKAGES else "not installed\n" for n in asked)
        return _answer(query, [n for n in asked if n in PACKAGES]) or "not installed"

    monkeypatch.setattr(leftovers, "_rpm", rpm)
    return PACKAGES["other"]["REQUIRENAME"]


def test_packages_only_each_other_use_are_leftovers(system):
    assert leftovers.still_wanted(["ghc-pandoc", "ghc-skylighting"]) == []


def test_a_package_that_something_staying_needs_is_wanted(system):
    assert leftovers.still_wanted(["ghc-skylighting"]) == ["ghc-skylighting"]


def test_a_file_that_something_staying_needs_is_noticed(system):
    system.append("/usr/bin/skylighting")
    names = ["ghc-pandoc", "ghc-skylighting"]
    assert leftovers.still_wanted(names) == ["ghc-skylighting"]


def test_a_recommended_package_is_wanted(system):
    assert leftovers.still_wanted(["mozilla-openh264"]) == ["mozilla-openh264"]


@pytest.mark.parametrize(
    "condition, wanted",
    [
        ("(ghc-pandoc if pulseaudio)", ["ghc-pandoc"]),
        ("(a if b else ghc-pandoc)", ["ghc-pandoc"]),
        ("(ghc-pandoc >= 3 or b)", ["ghc-pandoc"]),
        ("((libHSskylighting-0.15.1.so()(64bit) and y) if z)", ["ghc-skylighting"]),
        # Only the condition: without it, nothing is asked for.
        ("(a if (b or ghc-pandoc))", []),
        ("(x if libHSskylighting-0.15.1.so()(64bit))", []),
        ("(x unless ghc-pandoc)", []),
    ],
)
def test_what_a_conditional_dependency_asks_for_is_wanted(system, condition, wanted):
    system.append(condition)
    assert leftovers.still_wanted(["ghc-pandoc", "ghc-skylighting"]) == wanted


def test_what_the_user_chose_is_wanted(system):
    names = ["ghc-pandoc", "htop", "ghc-skylighting"]
    assert leftovers.still_wanted(names) == ["htop"]


def test_something_in_the_application_menu_is_wanted_however_it_came(system):
    with open(leftovers.AUTO_INSTALLED, "a") as fh:
        fh.write("\nsteam\n")
    assert leftovers.still_wanted(["steam"]) == ["steam"]


@pytest.mark.parametrize(
    "name",
    ["kf6-kio-lang", "myspell-en_GB", "liberation-fonts", "snapper-lang", "audacity-lang"],
)
def test_an_add_on_for_something_staying_is_wanted(system, name):
    assert leftovers.still_wanted([name]) == [name]


@pytest.mark.parametrize("package", ["kf6-kio", "audacity"])
def test_a_translation_goes_with_what_it_translates(system, package):
    names = [package, f"{package}-lang"]
    assert leftovers.still_wanted(names) == []
    system.append(package)
    assert leftovers.still_wanted(names) == names


def test_what_cannot_be_looked_up_counts_as_wanted(system, monkeypatch):
    # "gone" is in zypper's list, and rpm does not know it.
    assert leftovers.still_wanted(["gone", "ghc-pandoc"]) == ["gone"]
    monkeypatch.setattr(leftovers, "_rpm", lambda *a: None)
    assert leftovers.still_wanted(["ghc-pandoc"]) == ["ghc-pandoc"]


def test_without_zyppers_list_everything_is_wanted(system, monkeypatch):
    monkeypatch.setattr(leftovers, "AUTO_INSTALLED", "/nonexistent")
    assert leftovers.still_wanted(["ghc-pandoc"]) == ["ghc-pandoc"]


def test_nothing_to_remove_asks_nothing(monkeypatch):
    monkeypatch.setattr(leftovers, "_rpm", lambda *a: pytest.fail("rpm was run"))
    assert leftovers.still_wanted([]) == []


def test_only_a_complete_answer_from_rpm_is_used(monkeypatch):
    def run(argv, **_kw):
        if argv[1] == "--missing":
            raise FileNotFoundError("rpm")
        return leftovers.subprocess.CompletedProcess(argv, 1, "half\ta list\n", "")

    monkeypatch.setattr(leftovers.subprocess, "run", run)
    assert leftovers._rpm("--missing") is None
    assert leftovers._rpm("-qa") is None
    # Fails as soon as one name is not installed, and still answers the rest.
    assert leftovers._rpm("-q") == "half\ta list\n"


# --------------------------------------------------------------------------- #
# what the same update installs
# --------------------------------------------------------------------------- #


def _entry(name, version, requires, recommends):
    """One package as "zypper info" shows it (1.14.103, 31/12/2026)."""
    lines = [f"Information for package {name}:", "-" * (25 + len(name))]
    lines += ["Repository     : Main Repository (OSS)", f"Name           : {name}"]
    lines += [f"Version        : {version}", "Arch           : x86_64"]
    lines += ["Description    : ", "    Requires       : no attention, this is prose."]
    for heading, asks in (("Requires      ", requires), ("Recommends    ", recommends)):
        if len(asks) > 1:
            lines += [f"{heading} : [{len(asks)}]", *(f"    {ask}" for ask in asks)]
        else:
            lines.append(f"{heading} : {asks[0] if asks else '---'}")
    return "\n".join(["", *lines, ""])


@pytest.fixture
def offered(monkeypatch):
    """The versions on offer, for a test to fill: name to version, what it
    requires and what it recommends."""
    offer = {"calls": 0}

    def run(argv, **kw):
        assert argv[:5] == ["zypper", "--no-refresh", "info", "--requires", "--recommends"]
        assert kw["env"]["LC_ALL"] == "C"
        offer["calls"] += 1
        said = "".join(_entry(name, *offer[name]) for name in argv[5:] if name in offer)
        text = f"Loading repository data...\n{said}"
        return leftovers.subprocess.CompletedProcess(argv, 0, text, "")

    monkeypatch.setattr(leftovers.subprocess, "run", run)
    return offer


def test_a_library_whose_users_are_updated_to_the_next_is_a_leftover(system, offered):
    """The false alarm of 31/12/2026, and of nearly every larger update."""
    assert leftovers.still_wanted(CODEC) == ["libcodec2-1_2"]
    offered["libavcodec62"] = "8-2", ["libm.so.6", "libcodec2.so.1.3()(64bit)"], []
    assert leftovers.still_wanted(CODEC, {("libavcodec62", "8-2")}) == []


@pytest.mark.parametrize(
    "requires, recommends",
    [
        (["libcodec2.so.1.2()(64bit)"], []),
        (["libm.so.6", "libcodec2.so.1.2()(64bit)"], []),
        ([], ["libcodec2.so.1.2()(64bit)"]),
        # By another name than the installed version uses, or as one of several.
        ([], ["one", "libcodec2-1_2 >= 1.2"]),
        ([], ["(gdm or lightdm or libcodec2-1_2)"]),
        (["(libcodec2-1_2 = 1.2.0 if pulseaudio)"], []),
        (["/usr/lib64/libcodec2.so.1.2"], []),
    ],
)
def test_what_the_new_version_asks_for_is_wanted(system, offered, requires, recommends):
    # Required, too: something else then provides it, and that may do less.
    offered["libavcodec62"] = "8-2", requires, recommends
    coming = {("libavcodec62", "8-2")}
    assert leftovers.still_wanted(CODEC, coming) == ["libcodec2-1_2"]


def test_a_package_that_is_new_in_the_update_counts_as_well(system, offered):
    # An ordinary split: what asked for the library is now a package of its own.
    offered["libavcodec62"] = "8-2", ["libavcodec62-core"], []
    offered["libavcodec62-core"] = "8-2", [], ["libcodec2-1_2"]
    coming = {("libavcodec62", "8-2"), ("libavcodec62-core", "8-2")}
    assert leftovers.still_wanted(CODEC, coming) == ["libcodec2-1_2"]


def test_each_package_is_judged_for_itself_and_zypper_is_asked_once(system, offered):
    system += ["ghc-pandoc", "htop", "audacity", "mozilla-openh264"]
    offered["other"] = "2-1", ["audacity"], []
    offered["libavcodec62"] = "8-2", [], []
    names = ["ghc-pandoc", "audacity", *CODEC]
    coming = {("other", "2-1"), ("libavcodec62", "8-2")}
    assert leftovers.still_wanted(names, coming) == ["audacity"]
    assert offered["calls"] == 1


def test_a_user_that_is_not_updated_settles_it_without_asking_zypper(system, offered):
    assert leftovers.still_wanted(["libcodec2-1_2"], {("other", "2-1")}) == ["libcodec2-1_2"]
    assert offered["calls"] == 0


def test_another_version_than_the_one_that_comes_settles_nothing(system, offered):
    coming = {("libavcodec62", "8-2")}
    offered["libavcodec62"] = "9-1", [], []
    assert leftovers.still_wanted(CODEC, coming) == ["libcodec2-1_2"]
    del offered["libavcodec62"]
    assert leftovers.still_wanted(CODEC, coming) == ["libcodec2-1_2"]


def test_if_zypper_cannot_say_everything_is_wanted(system, monkeypatch):
    def fails(*_a, **_kw):
        raise OSError

    locked = leftovers.subprocess.CompletedProcess([], 7, "", "")
    for run in (fails, lambda *_a, **_kw: locked):
        monkeypatch.setattr(leftovers.subprocess, "run", run)
        assert leftovers.still_wanted(CODEC, {("libavcodec62", "8-2")}) == CODEC


@pytest.mark.parametrize("pattern_goes", [False, True])
def test_a_program_from_a_pattern_is_wanted_until_the_user_says_otherwise(
    system, monkeypatch, offered, pattern_goes
):
    # openSUSE drops a program and takes it off the pattern in the same update.
    asks = ["ghc-skylighting", "libcodec2-1_2"]
    monkeypatch.setitem(PACKAGES, "patterns-x", {"RECOMMENDNAME": asks})
    offered["patterns-x"] = "2-1", [], []
    offered["libavcodec62"] = "8-2", [], []
    coming = {("patterns-x", "2-1"), ("libavcodec62", "8-2"), ("ghc-pandoc", "9-1")}
    offered["ghc-pandoc"] = "9-1", [], []
    names = ["ghc-skylighting", *CODEC]
    if pattern_goes:
        names.append("patterns-x")
        with open(leftovers.AUTO_INSTALLED, "a") as fh:
            fh.write("\npatterns-x\n")
        monkeypatch.setitem(PACKAGES["patterns-x"], "PROVIDENAME", ["patterns-x"])
    # The program, and not the library.
    assert leftovers.still_wanted(names, coming) == ["ghc-skylighting"]


# --------------------------------------------------------------------------- #
# supplements and faster copies
# --------------------------------------------------------------------------- #


def test_a_faster_copy_is_never_wanted_for_itself(system, monkeypatch):
    copy = "libcodec2-1_2-x86-64-v3"
    assert leftovers.still_wanted([copy]) == [], "the library itself stays"
    with open(leftovers.AUTO_INSTALLED) as fh:
        rest = [line for line in fh if line.strip() != copy]
    with open(leftovers.AUTO_INSTALLED, "w") as fh:
        fh.writelines(rest)
    assert leftovers.still_wanted([copy]) == []
    system.append(copy)
    assert leftovers.still_wanted([copy]) == [copy]


@pytest.mark.parametrize("name", ["gtk2-metatheme-breeze6", "groff-full"])
def test_an_add_on_goes_with_either_of_the_two_it_needs(system, name):
    assert leftovers.still_wanted([name]) == [name]
    assert leftovers.still_wanted([name, "audacity"]) == []


@pytest.mark.parametrize(
    "more", [[], ["audacity"], ["packageand(audacity:kf6-kio)"], ["(modalias(x:y) or audacity)"]]
)
def test_what_was_added_for_a_device_is_wanted(system, monkeypatch, more):
    # Whatever else it was added for: whether the device is there, nobody can tell.
    says = PACKAGES["ryzen_smu-kmp"]["SUPPLEMENTNAME"] + more
    monkeypatch.setitem(PACKAGES["ryzen_smu-kmp"], "SUPPLEMENTNAME", says)
    assert leftovers.still_wanted(["ryzen_smu-kmp", "audacity"]) == ["ryzen_smu-kmp"]


def test_without_a_list_of_what_is_there_an_add_on_is_wanted(system, monkeypatch):
    rpm = leftovers._rpm
    monkeypatch.setattr(
        leftovers,
        "_rpm",
        lambda *a: None if a[2] == leftovers._WHO_PROVIDES else rpm(*a),
    )
    names = ["groff-full", "audacity"]
    assert leftovers.still_wanted(names) == ["groff-full"]


@pytest.mark.parametrize(
    "condition, so",
    [
        ("a", True),
        ("z", False),
        ("a = 1.2", True),
        ("(a = 1.2 and b)", True),
        ("(a and b and z)", False),
        ("(z or (a and b))", True),
        ("(a >= 1 with a < 2)", True),
        ("(a without z)", True),
        ("(a without b)", False),
        ("(a if b)", True),
        ("(z if b)", False),
        ("(z if y)", True),
        ("(z if y else a)", True),
        ("(z unless b)", True),
        ("(z unless y)", False),
        ("(lib(x)(64bit) and a)", True),
        ("packageand(a:b)", True),
        ("packageand(a:z)", False),
    ],
)
def test_reading_a_condition(condition, so):
    assert leftovers.holds(condition, {"a", "b", "lib(x)(64bit)"}.__contains__) is so


# --------------------------------------------------------------------------- #
# zypper's list of what it installed by itself
# --------------------------------------------------------------------------- #


def test_the_marks_are_put_back_and_nothing_else_changes(system):
    with open(leftovers.AUTO_INSTALLED) as fh:
        before = fh.read().splitlines()
    names = ["audacity", "htop", "ghc-pandoc", "never-heard-of"]
    automatic = leftovers.marked_automatic(names)
    assert automatic == ["audacity", "ghc-pandoc"]
    with open(leftovers.AUTO_INSTALLED, "w") as fh:  # what zypper leaves behind
        fh.write("\n".join(line for line in before if line not in automatic) + "\n")
    leftovers.os.chmod(leftovers.AUTO_INSTALLED, 0o644)

    leftovers.mark_automatic([*automatic, "gone"])
    with open(leftovers.AUTO_INSTALLED) as fh:
        after = fh.read().splitlines()
    assert sorted(after) == sorted(before) and after[0].startswith("#")
    assert leftovers.os.stat(leftovers.AUTO_INSTALLED).st_mode & 0o777 == 0o644
    folder = leftovers.os.path.dirname(leftovers.AUTO_INSTALLED)
    assert leftovers.os.listdir(folder) == ["AutoInstalled"]


def test_a_stop_part_way_leaves_no_half_written_list(system, monkeypatch):
    with open(leftovers.AUTO_INSTALLED) as fh:
        before = [line for line in fh if line.strip() != "audacity"]
    with open(leftovers.AUTO_INSTALLED, "w") as fh:
        fh.writelines(before)

    def stopped(*_a):
        raise SystemExit(4)

    monkeypatch.setattr(leftovers.os, "replace", stopped)
    with pytest.raises(SystemExit):
        leftovers.mark_automatic(["audacity"])
    with open(leftovers.AUTO_INSTALLED) as fh:
        assert fh.readlines() == before
    folder = leftovers.os.path.dirname(leftovers.AUTO_INSTALLED)
    assert leftovers.os.listdir(folder) == ["AutoInstalled"]


def test_nothing_to_put_back_leaves_the_list_alone(system, monkeypatch):
    before = leftovers.os.stat(leftovers.AUTO_INSTALLED)
    leftovers.mark_automatic(["audacity"])
    assert leftovers.os.stat(leftovers.AUTO_INSTALLED) == before
    missing = leftovers.AUTO_INSTALLED + "-not-here"
    monkeypatch.setattr(leftovers, "AUTO_INSTALLED", missing)
    leftovers.mark_automatic(["audacity"])
    assert not leftovers.os.path.exists(missing)
