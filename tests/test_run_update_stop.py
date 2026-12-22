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
echo "$1" >> "$LOG.commands"
if [ "$1" = refresh ]; then
    [ -n "$SLOW_REFRESH" ] || exit 0
    trap 'exit 105' INT
    echo REFRESHING
    while :; do sleep 0.1; done
fi
[ "$1" = clean ] && { echo cleaned >> "$LOG"; exit 0; }
stop=0
trap 'stop=1; echo zypper-int >> "$LOG"' INT
trap '' HUP
python3 -c '
import os, signal, sys, time
def hit(*_):
    open(os.environ["LOG"], "a").write("rpm-int\n"); os._exit(1)
signal.signal(signal.SIGINT, hit)
print("INSTALLING", flush=True)
time.sleep(1)
open(os.environ["LOG"], "a").write("package-finished\n")
' &
rpm=$!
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
sys.argv = ["run-update", *{args!r}]
runpy.run_path({helper!r}, run_name="__main__")
"""


class _Helper:
    """run-update as a process of its own on a terminal, and its record."""

    def __init__(self, folder, args, env):
        self.folder = folder
        self.log = folder / "log"
        self.log.touch()
        self.master, slave = pty.openpty()
        code = RUN.format(
            root=str(ROOT), helper=str(ROOT / "helper" / "run-update"), args=args
        )
        path = f"{folder}:{os.environ['PATH']}"
        self.proc = subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=dict(os.environ, PATH=path, LOG=str(self.log), **env),
            start_new_session=True,
            preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0),
        )
        os.close(slave)

    def commands(self):
        return Path(f"{self.log}.commands").read_text().split()


@pytest.fixture
def start(tmp_path):
    """start(zypper=…, args=…, **environment) runs the helper."""
    started = []

    def start(zypper=ZYPPER, args=("--cleanup",), name="zypper", **env):
        script = tmp_path / name
        script.write_text(zypper)
        script.chmod(0o755)
        started.append(_Helper(tmp_path, list(args), env))
        return started[-1]

    yield start
    for helper in started:
        if helper.proc.poll() is None:
            os.killpg(helper.proc.pid, signal.SIGKILL)
            helper.proc.wait()


@pytest.fixture
def update(start):
    """The helper installing: (process, our end of its terminal, the record)."""
    helper = start()
    return helper.proc, helper.master, helper.log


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


def test_what_is_typed_reaches_zypper(start):
    """Its questions are answered through two terminals now."""
    helper = start(
        '#!/bin/bash\n[ "$1" = dup ] || exit 0\n'
        "read -p 'Continue? ' answer < /dev/tty; echo \"got <$answer>\"\n"
    )
    _read_until(helper.master, b"Continue?")
    os.write(helper.master, b"yes\r")
    _read_until(helper.master, b"got <yes>")
    assert _drain(helper.proc, helper.master) == 0
    os.close(helper.master)


def test_a_stop_while_checking_starts_no_update(start):
    helper = start(SLOW_REFRESH="1")
    _read_until(helper.master, b"REFRESHING")
    os.write(helper.master, b"\x03")
    assert _drain(helper.proc, helper.master) == 130
    os.close(helper.master)
    assert helper.commands() == ["refresh"]


def test_a_stopped_update_is_not_tidied_up_after(update):
    proc, master, log = update
    _read_until(master, b"INSTALLING")
    os.write(master, b"\x03")
    _drain(proc, master)
    os.close(master)
    assert Path(f"{log}.commands").read_text().split() == ["refresh", "dup"]


def test_a_service_left_holding_the_terminal_does_not_hold_up_the_end(start):
    helper = start(
        '#!/bin/bash\n[ "$1" = dup ] || exit 0\n'
        "sleep 20 &\necho LAST WORDS\nexit 0\n",
        args=[],
    )
    begun = time.monotonic()
    _read_until(helper.master, b"LAST WORDS")
    assert _drain(helper.proc, helper.master) == 0
    os.close(helper.master)
    assert time.monotonic() - begun < 10


def test_firmware_is_not_installed_when_the_app_goes_away_at_the_question(start):
    """fwupdmgr takes the default answer, yes, when its input closes."""
    helper = start(
        "#!/usr/bin/python3\n"
        "import os\n"
        "print('Perform operation? [Y|n]: ', end='', flush=True)\n"
        # readline(3), which it uses, takes a closed terminal for no input.
        "try: os.read(0, 100)\n"
        "except OSError: pass\n"
        "open(os.environ['LOG'], 'a').write('installed')\n",
        args=["--firmware"],
        name="fwupdmgr",
    )
    _read_until(helper.master, b"[Y|n]")
    os.close(helper.master)
    helper.proc.wait(10)
    assert helper.log.read_text() == ""
