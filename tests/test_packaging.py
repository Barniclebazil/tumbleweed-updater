"""The polkit policy, paths.py and the installer must name the same files.

An action whose exec.path does not exist simply fails at pkexec time, and a
helper with no action cannot be elevated at all, so keep the three in step.
"""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from tumbleweed_updater import paths

REPO_ROOT = Path(__file__).resolve().parent.parent
POLICY = REPO_ROOT / "data" / "org.opensuse.tumbleweedupdater.policy"
INSTALL_SH = REPO_ROOT / "packaging" / "install.sh"
SPEC = REPO_ROOT / "packaging" / "tumbleweed-updater.spec"
_EXEC_PATH = "org.freedesktop.policykit.exec.path"


def _actions() -> dict[str, str]:
    root = ET.parse(POLICY).getroot()
    out = {}
    for action in root.findall("action"):
        annotations = {a.get("key"): a.text for a in action.findall("annotate")}
        out[action.get("id")] = annotations[_EXEC_PATH]
    return out


def _allow_active(action_id: str) -> str:
    root = ET.parse(POLICY).getroot()
    for action in root.findall("action"):
        if action.get("id") == action_id:
            return action.find("defaults").find("allow_active").text
    raise AssertionError(f"no such action: {action_id}")


def test_every_action_points_at_a_helper_in_the_repo():
    for action_id, path in _actions().items():
        assert path.startswith(paths.LIBEXEC_DIR + "/"), action_id
        assert (REPO_ROOT / "helper" / Path(path).name).is_file(), action_id


def test_every_helper_path_constant_has_an_action():
    declared = set(_actions().values())
    for constant in (
        paths.HELPER_CHECK,
        paths.HELPER_SET_INTERVAL,
        paths.HELPER_RUN_UPDATE,
        paths.HELPER_SNAPSHOTS,
        paths.HELPER_SNAPSHOTS_MANAGE,
        paths.HELPER_REPOS,
        paths.HELPER_REMOVE_UNNEEDED,
    ):
        assert constant in declared, constant


def test_action_id_constants_match_the_policy():
    ids = set(_actions())
    for constant in (
        paths.ACTION_CHECK,
        paths.ACTION_SET_INTERVAL,
        paths.ACTION_UPDATE,
        paths.ACTION_SNAPSHOTS,
        paths.ACTION_SNAPSHOTS_MANAGE,
        paths.ACTION_REPOS,
        paths.ACTION_REMOVE_UNNEEDED,
    ):
        assert constant in ids, constant


def test_the_installer_installs_every_helper_an_action_names():
    script = INSTALL_SH.read_text(encoding="utf-8")
    for path in _actions().values():
        name = Path(path).name
        assert re.search(rf"install -m755 helper/{re.escape(name)}\b", script), name


def test_destructive_actions_do_not_cache_their_authorisation():
    """auth_admin_keep stays valid for minutes. Anything that changes the
    system irreversibly has to ask every time."""
    assert _allow_active(paths.ACTION_SNAPSHOTS_MANAGE) == "auth_admin"
    # Switching a source off is reversible, but the check action costs an
    # active session no authentication at all, so this must not be able to ride
    # anything cached either.
    assert _allow_active(paths.ACTION_REPOS) == "auth_admin"
    assert _allow_active(paths.ACTION_REMOVE_UNNEEDED) == "auth_admin"
    # The read-only ones may keep it: check changes nothing at all, and the
    # snapshots dialog re-lists after every operation.
    assert _allow_active(paths.ACTION_CHECK) == "yes"
    assert _allow_active(paths.ACTION_SNAPSHOTS) == "auth_admin_keep"


def test_the_installer_puts_the_package_under_prefix():
    """A bare sysconfig.get_path("purelib") answers with the user-local tree,
    /usr/local/lib/..., wherever PREFIX points. That directory sits *after*
    /usr/lib/... on sys.path, so an install there is shadowed by whatever the
    RPM left behind and quietly changes nothing. Caught the hard way: a
    make install reported success while the running app kept the old code."""
    import subprocess

    line = next(
        l for l in INSTALL_SH.read_text().splitlines() if l.startswith("SITELIB=")
    )
    for prefix in ("/usr", "/opt/somewhere"):
        sitelib = subprocess.run(
            ["sh", "-c", f'PREFIX={prefix}\n{line}\nprintf %s "$SITELIB"'],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert sitelib.startswith(prefix + "/"), sitelib
        assert "/local/" not in sitelib, sitelib


def test_the_package_requires_pkexec():
    """Every helper is started through pkexec, and Tumbleweed ships it as its
    own package. polkit does not pull it in and nothing else requires it (only
    gvfs-backends recommends it), so a fresh install can be without it."""
    requires = {
        line.split(":", 1)[1].strip()
        for line in SPEC.read_text(encoding="utf-8").splitlines()
        if line.startswith("Requires:")
    }
    assert "pkexec" in requires
    assert "polkit" in requires
