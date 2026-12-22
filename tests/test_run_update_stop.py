"""Stopping an update, and losing the app during one, with the real helper.

The helper runs as a process of its own on a terminal, the way pkexec starts
it, with a shell script standing in for zypper. The script records what reached
it. The same scenarios were measured with the real zypper in a container; these
keep them true.
"""

import os
import pty
import select
import signal
import subprocess
import sys
import termios
import fcntl
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

# "refresh" returns at once. "dup" starts a child, as zypper starts rpm, and
# answers a Ctrl-C the way zypper does: note it, finish the package, leave.
ZYPPER = r"""#!/bin/bash
[ "$1" = refresh ] && exit 0
[ "$1" = clean ] && { echo cleaned >> "$LOG"; exit 0; }
stop=0
trap 'stop=1; echo zypper-int >> "$LOG"' INT
trap '' HUP
python3 -c '
import os, signal, sys, time
def hit(*_):
    open(os.environ["LOG"], "a").write("rpm-int\n"); os._exit(1)
signal.signal(signal.SIGINT, hit)
time.sleep(1)
open(os.environ["LOG"], "a").write("package-finished\n")
' &
rpm=$!
echo INSTALLING
while kill -0 $rpm 2>/dev/null; do wait $rpm; done
[ $stop = 1 ] && exit 8
echo all-finished >> "$LOG"
"""

RUN = """
import runpy, sys
sys.path.insert(0, {root!r})
from tumbleweed_updater import mirrorspeed, packagekit
mirrorspeed.run_speed_test = lambda: mirrorspeed.SpeedTest()
packagekit.lock_holder = lambda: None
sys.argv = ["run-update", "--cleanup"]
runpy.run_path({helper!r}, run_name="__main__")
"""


@pytest.fixture
def update(tmp_path):
    """The helper on a terminal: (process, our end of it, the record)."""
    zypper = tmp_path / "zypper"
    zypper.write_text(ZYPPER)
    zypper.chmod(0o755)
    log = tmp_path / "log"
    log.touch()
    master, slave = pty.openpty()
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}", LOG=str(log))
    code = RUN.format(root=str(ROOT), helper=str(ROOT / "helper" / "run-update"))
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=env,
        start_new_session=True,
        preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0),
    )
    os.close(slave)
    yield proc, master, log
    if proc.poll() is None:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()


def _read_until(master, text, timeout=10):
    seen = b""
    deadline = time.monotonic() + timeout
    while text not in seen:
        assert time.monotonic() < deadline, seen
        if select.select([master], [], [], 0.2)[0]:
            seen += os.read(master, 4096)
    return seen


def _drain(proc, master, timeout=10):
    """Wait for the helper, reading what it prints so that it can print it."""
    deadline = time.monotonic() + timeout
    while proc.poll() is None:
        assert time.monotonic() < deadline
        if select.select([master], [], [], 0.05)[0]:
            try:
                os.read(master, 4096)
            except OSError:
                pass
    return proc.returncode


def test_ctrl_c_reaches_zypper_but_not_the_package_it_is_installing(update):
    proc, master, log = update
    _read_until(master, b"INSTALLING")
    os.write(master, b"\x03")
    assert _drain(proc, master) == 8
    os.close(master)
    # zypper was told once, the package got to its end, and nothing followed.
    assert log.read_text().split() == ["zypper-int", "package-finished"]


def test_a_sigterm_does_not_cut_the_install_short(update):
    proc, master, log = update
    _read_until(master, b"INSTALLING")
    proc.send_signal(signal.SIGTERM)
    assert _drain(proc, master) == 0
    os.close(master)
    assert log.read_text().split() == ["package-finished", "all-finished"]


def test_an_install_carries_on_when_the_app_goes_away(update):
    proc, master, log = update
    _read_until(master, b"INSTALLING")
    os.close(master)
    assert proc.wait(10) == 0
    assert log.read_text().split() == ["package-finished", "all-finished"]


def test_what_is_typed_reaches_zypper(tmp_path, update):
    """Its questions are answered through two terminals now."""
    proc, master, _log = update
    _drain(proc, master)
    os.close(master)
    (tmp_path / "zypper").write_text(
        '#!/bin/bash\n[ "$1" = dup ] || exit 0\n'
        "read -p 'Continue? ' answer < /dev/tty; echo \"got <$answer>\"\n"
    )
    master, slave = pty.openpty()
    code = RUN.format(root=str(ROOT), helper=str(ROOT / "helper" / "run-update"))
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}"),
        start_new_session=True,
        preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0),
    )
    os.close(slave)
    _read_until(master, b"Continue?")
    os.write(master, b"yes\r")
    _read_until(master, b"got <yes>")
    assert _drain(proc, master) == 0
    os.close(master)
