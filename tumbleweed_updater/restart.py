"""Whether the computer still has to restart for an update to take effect.

Qt-free. zypper leaves a file behind when something it installed needs a
restart (solve-commit.cc, bsc#1217873). The file is in /run, which is emptied
at every start, so it answers the question for as long as it matters, and for
an update run in a terminal as well as one run here.

Firmware has nothing like it, so the app remembers those itself, by the
identity the kernel gives each start of the computer (settings.py).
"""

from __future__ import annotations

import os

REBOOT_FLAG = "/run/reboot-needed"
_BOOT_ID = "/proc/sys/kernel/random/boot_id"


def zypper_wants_restart() -> bool:
    return os.path.exists(REBOOT_FLAG)


def boot_id() -> str:
    """This start of the computer, or "" if the kernel does not say."""
    try:
        with open(_BOOT_ID, encoding="ascii") as fh:
            return fh.read().strip()
    except (OSError, ValueError):
        return ""
