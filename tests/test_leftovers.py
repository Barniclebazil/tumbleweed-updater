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
}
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
    "condition, name",
    [
        ("(ghc-pandoc if pulseaudio)", "ghc-pandoc"),
        ("(a if (b or ghc-pandoc))", "ghc-pandoc"),
        ("(x if (b or libHSskylighting-0.15.1.so()(64bit)))", "ghc-skylighting"),
        ("((libHSskylighting-0.15.1.so()(64bit) and y) if z)", "ghc-skylighting"),
    ],
)
def test_a_package_named_in_a_condition_is_wanted(system, condition, name):
    system.append(condition)
    assert leftovers.still_wanted(["ghc-pandoc", "ghc-skylighting"]) == [name]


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
