"""Skip download servers that are far slower than this connection.

Qt-free: imported by the root helpers.

openSUSE sends every download to one of a handful of mirrors, and libzypp
falls back to the next one only when a download *fails*. A mirror that
trickles never fails: on 28/11/2026 ``mirror.waft.cc`` sent 3-30 KB/s while the
others managed 17-26 MB/s, and it held a check's refresh for the helper's full
10 minutes and the last file of an update for as long again. libzypp's own
"no data" timeout never fired, because data kept arriving.

libzypp can drop a slow transfer and move on (``download.min_download_speed``
and ``download.min_download_speed_time``), and measured on libzypp 17.38 both
halves obey it: the refresh and the update's parallel preloader each print
"Operation too slow ... trying next mirror" and carry on from another. It is
off by default, and for a reason: if *every* mirror is under the minimum, a
refresh fails and an update installs nothing ("Some packages could not be
provided. Aborting commit."). So the minimum cannot be a fixed number. It is
worked out each time from a short test of the mirrors on the connection the
computer is using right now, as a small fraction of the fastest, and is not
set at all when the test fails or the connection is slow.

There is no environment variable for these options. ``ZYPP_CONF`` is the only
way to give them to one run without changing the system, and it replaces all
of libzypp's own config parsing, so :func:`zypp_config` rebuilds what libzypp
would have read (``multiversion.kernels`` lives there) and appends the
minimum. An administrator who has set ``download.min_download_speed``
themselves is left alone.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Iterator

# The main Tumbleweed source: every mirror carries it, so it is a fair test of
# the connection whichever sources this computer has.
BASE_URL = "https://download.opensuse.org/tumbleweed/repo/oss/"
MIRRORLIST_URL = BASE_URL + "?mirrorlist"
REPOMD_URL = BASE_URL + "repodata/repomd.xml"
# Read the first part of the package list (about 17 MB in all) from each.
TEST_FILE_TYPE = "primary"
TEST_BYTES = 2_000_000
TEST_SECONDS = 2.5
# Less than this is not a measurement: a short page (a Wi-Fi sign-in page, a
# mirror's error page) arrives in milliseconds and would look like a very fast
# server, setting the minimum far too high.
MIN_SAMPLE = 256_000
# The real list names four distinct mirrors; the code does not trust it to.
MAX_SERVERS = 8
# A test reads up to 2 MB from each server. Before an update that is nothing,
# and it is always done, on the connection as it is then. A check runs every
# few hours, so it uses the last result for a day, as long as the computer is
# still on the same network. In /run, where only root can write.
RESULT_FILE = "/run/tumbleweed-updater-speed.json"
RESULT_GOOD_FOR = 24 * 3600
_USER_AGENT = "tumbleweed-updater-speed-test"

# Below this the connection itself is slow, and a minimum risks dropping every
# mirror at once, which stops an update dead. Leave zypper alone.
SLOW_CONNECTION = 512 * 1024
# The update downloads five files at a time, so each gets about a fifth of the
# line. A twenty-fifth of the fastest single download is a fifth of that share:
# far below any healthy mirror, far above a trickling one.
FRACTION = 1 / 25
# The minimum also applies to every other source (VLC's, Packman's), which
# have no second server to move on to: a package from one that stays under the
# minimum stops the update. So it never goes above 256 KB/s, twenty times what
# the stalled mirror managed and well under what an ordinary server sends.
CEILING = 256 * 1024
# How long a download may stay under the minimum before zypper drops it.
SLOW_FOR_SECONDS = 30

# How a refresh reports a source it gave up on for time. Measured: when every
# mirror is under the minimum, the refresh prints only its final error,
# "Timeout exceeded when accessing ... Curl error (28)", and that is also what
# a server that never answers gives. So this says "something timed out", not
# "the minimum did it". curl's own words, not translated.
_TIMEOUT_MARKERS = ("Curl error (28)", "Operation too slow")

# The helpers' option that switches all of this off for one run. The GUI
# passes it when the Settings tickbox is off; the overnight timer passes
# nothing, since it runs as root and cannot read anyone's preferences.
ALLOW_SLOW_MIRRORS = "--allow-slow-mirrors"

ETC_DIR = "/etc/zypp"
USR_DIR = "/usr/etc/zypp"
_ADMIN_MINIMUM = re.compile(r"^\s*download\.min_download_speed\s*=", re.M)


@dataclass
class SpeedTest:
    """What the test found and what it means for zypper."""

    # Bytes per second, by server; None for one that did not answer usefully.
    servers: dict[str, int | None] = field(default_factory=dict)

    @property
    def fastest(self) -> int | None:
        speeds = [s for s in self.servers.values() if s]
        return max(speeds) if speeds else None

    @property
    def minimum(self) -> int | None:
        return minimum_for(self.fastest)


def minimum_for(fastest: int | None) -> int | None:
    """The speed below which a download is dropped, or None for no minimum."""
    if not fastest or fastest < SLOW_CONNECTION:
        return None
    return min(int(fastest * FRACTION), CEILING)


def describe_speed(bps: int) -> str:
    """A speed in the units a person expects, e.g. "1.2 MB/s"."""
    if bps >= 1_000_000:
        return f"{bps / 1_000_000:.1f} MB/s"
    return f"{max(1, round(bps / 1000))} KB/s"


def summary(test: SpeedTest, applied: bool) -> str:
    """One line for the terminal about what the test decided.

    *applied* is whether zypper was actually given the minimum; it is not when
    the system's own configuration already sets one.
    """
    fastest = test.fastest
    if fastest is None:
        return (
            "Couldn't test the download servers' speed, so the update will "
            "wait for slow ones as usual."
        )
    minimum = test.minimum
    if minimum is None:
        return (
            f"The fastest download server managed {describe_speed(fastest)}. "
            "This connection is too slow to tell a slow server from a busy "
            "line, so the update will wait for slow servers as usual."
        )
    if not applied:
        return (
            f"The fastest download server managed {describe_speed(fastest)}. "
            "This computer's own settings already say how slow a server may "
            "be, so those are used."
        )
    return (
        f"The fastest download server managed {describe_speed(fastest)}. Any "
        f"server slower than {describe_speed(minimum)} for "
        f"{SLOW_FOR_SECONDS} seconds will be skipped."
    )


# --- Measuring -------------------------------------------------------------


def _open(url: str, timeout: float):
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    return urllib.request.urlopen(req, timeout=timeout)


def _fetch_text(url: str, timeout: float = 10) -> str:
    with _open(url, timeout) as resp:
        return resp.read(1_000_000).decode("utf-8", "replace")


def time_download(
    url: str, max_bytes: int = TEST_BYTES, max_seconds: float = TEST_SECONDS
) -> int | None:
    """Bytes per second for the first *max_bytes* of *url*, or None.

    The clock starts before connecting, so the result is a little low, which
    is the safe direction: a lower minimum drops fewer downloads. ``read1``
    returns whatever has arrived, so a trickling server is measured as slow
    rather than blocking the read until a whole buffer fills.

    The time limit is only checked between reads, so a server can still hold
    this past it (by sending its headers a byte at a time, say).
    :func:`run_speed_test` does not wait for that.
    """
    start = time.monotonic()
    got = 0
    try:
        with _open(url, max_seconds) as resp:
            while got < max_bytes and time.monotonic() - start < max_seconds:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                got += len(chunk)
    except (OSError, ValueError):
        # OSError covers URLError, HTTPError (a mirror that lacks the file yet
        # answers 404), timeouts and refused connections.
        if not got:
            return None
    elapsed = time.monotonic() - start
    if got < MIN_SAMPLE or elapsed <= 0:
        return None
    return int(got / elapsed)


def parse_mirrorlist(text: str) -> list[str]:
    """Distinct mirror base URLs, in the order given, each ending in "/".

    MirrorCache answers ``?mirrorlist`` with JSON, a list of
    ``{"prio": n, "url": "..."}`` naming each mirror more than once. Plain
    strings are accepted too. Anything unreadable gives an empty list.
    """
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):  # RecursionError: "[[[[..." nesting
        return []
    if not isinstance(data, list):
        return []
    out: list[str] = []
    for item in data:
        url = item.get("url") if isinstance(item, dict) else item
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        url = url if url.endswith("/") else url + "/"
        if url not in out:
            out.append(url)
    return out


def package_list_path(repomd: str) -> str | None:
    """Where the package list sits, from the source's ``repomd.xml``."""
    m = re.search(
        r'<data type="%s">.*?<location href="([^"]+)"' % re.escape(TEST_FILE_TYPE),
        repomd,
        re.S,
    )
    if not m:
        return None
    path = m.group(1)
    # Appended to each mirror's address, so it must stay inside the source.
    if path.startswith("/") or "://" in path or ".." in path.split("/"):
        return None
    return path


def run_speed_test(
    fetch_text: Callable[[str], str] = _fetch_text,
    timer: Callable[[str], int | None] = time_download,
) -> SpeedTest:
    """Time the same file from every mirror at once.

    Never raises, and never takes much more than :data:`TEST_SECONDS` once
    the two small files are in: a test that fails in any way means no minimum,
    which is zypper as it always was. That is why this catches everything.
    """
    try:
        return _run_speed_test(fetch_text, timer)
    except Exception:
        return SpeedTest()


def _run_speed_test(fetch_text, timer) -> SpeedTest:
    test = SpeedTest()
    path = package_list_path(fetch_text(REPOMD_URL))
    if path is None:
        return test
    try:
        mirrors = parse_mirrorlist(fetch_text(MIRRORLIST_URL))
    except Exception:
        mirrors = []
    # openSUSE's own address picks a mirror itself: the test still means
    # something if the list could not be had.
    servers = (mirrors or [BASE_URL])[:MAX_SERVERS]

    results: dict[str, int | None] = {}

    def run(base: str) -> None:
        try:
            results[base] = timer(base + path)
        except Exception:
            results[base] = None

    # Daemon threads, and one deadline for all of them: a server that stalls
    # (on its headers, or on a name lookup, which no timeout covers) is left
    # behind rather than waited for, and a daemon thread does not hold up the
    # helper's exit the way a thread pool's workers do.
    threads = [
        threading.Thread(target=run, args=(base,), daemon=True) for base in servers
    ]
    for t in threads:
        t.start()
    deadline = time.monotonic() + TEST_SECONDS + 1
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    for base in servers:
        test.servers[base] = results.get(base)
    return test


# --- Remembering ------------------------------------------------------------


def network_id(proc: str = "/proc/net") -> str | None:
    """Something that differs between networks, or None if it cannot be told.

    The router's hardware address, because its IP address is the same in half
    the homes there are. A connection without one (a VPN, a mobile modem) gives
    None, and is tested every time.
    """
    try:
        with open(os.path.join(proc, "route"), encoding="ascii") as fh:
            routes = [line.split() for line in fh][1:]
        with open(os.path.join(proc, "arp"), encoding="ascii") as fh:
            arp = [line.split() for line in fh][1:]
        for iface, dest, gateway, *_ in routes:
            if dest != "00000000" or gateway == "00000000":
                continue
            # The kernel writes the address as one little-endian number.
            ip = ".".join(str(b) for b in reversed(bytes.fromhex(gateway)))
            for row in arp:
                if row[0] == ip and row[-1] == iface and row[3] != "00:00:00:00:00:00":
                    return f"{iface} {row[3]}"
    except (OSError, ValueError, IndexError):
        pass
    return None


def remember(test: SpeedTest) -> None:
    """Keep *test* for later checks. One that measured nothing is not kept."""
    network = network_id()
    if network is None or test.fastest is None:
        return
    data = {"time": time.time(), "network": network, "servers": test.servers}
    tmp = f"{RESULT_FILE}.{os.getpid()}"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, RESULT_FILE)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp)


def forget() -> None:
    """Drop the remembered test, because a download has just timed out."""
    with contextlib.suppress(OSError):
        os.unlink(RESULT_FILE)


def remembered() -> SpeedTest | None:
    """The last test, if it is recent and from this network."""
    try:
        with open(RESULT_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        age = time.time() - data["time"]
        if not 0 <= age < RESULT_GOOD_FOR or data["network"] != network_id():
            return None
        servers = {str(k): int(v) if v else None for k, v in data["servers"].items()}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    return SpeedTest(servers)


def speed_for_a_check() -> SpeedTest:
    """The remembered test, or a new one."""
    test = remembered()
    if test is None:
        test = run_speed_test()
        remember(test)
    return test


# --- Telling zypper --------------------------------------------------------


def _conf_files(etc_dir: str, usr_dir: str) -> list[str]:
    """The files libzypp reads, in its order (zypp.conf(5), FILES).

    The main file from /etc if there is one, else the vendor's. Then the
    drop-ins from both ``zypp.conf.d`` folders, a name in /etc replacing the
    same name under /usr, all in the order of their names.
    """
    files = []
    for d in (etc_dir, usr_dir):
        main = os.path.join(d, "zypp.conf")
        if os.path.exists(main):
            files.append(main)
            break
    dropins: dict[str, str] = {}
    for d in (usr_dir, etc_dir):  # /etc second, so it wins
        sub = os.path.join(d, "zypp.conf.d")
        try:
            names = os.listdir(sub)
        except OSError:
            continue
        for name in names:
            if name.endswith(".conf"):
                dropins[name] = os.path.join(sub, name)
    files += [dropins[n] for n in sorted(dropins)]
    return files


def whole_config(etc_dir: str = ETC_DIR, usr_dir: str = USR_DIR) -> str:
    """All of libzypp's config in one text, for a ZYPP_CONF to add to.

    Each file brings its own section headers, so laying them end to end and
    letting the last value win is what libzypp's merge does. A drop-in that
    is a link to /dev/null reads as empty, which is how it masks a file.
    """
    parts = []
    for path in _conf_files(etc_dir, usr_dir):
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                parts.append(f"# --- {path}\n{f.read()}\n")
        except OSError:
            continue
    return "".join(parts)


def zypp_config(
    minimum: int, etc_dir: str = ETC_DIR, usr_dir: str = USR_DIR
) -> str | None:
    """The whole of libzypp's config with the minimum added, or None.

    None when an administrator has already chosen a minimum: theirs stands.
    """
    text = whole_config(etc_dir, usr_dir)
    if _ADMIN_MINIMUM.search(text):
        return None
    return (
        text
        + "# --- added by tumbleweed-updater for this run only\n"
        + "[main]\n"
        + f"download.min_download_speed = {minimum}\n"
        + f"download.min_download_speed_time = {SLOW_FOR_SECONDS}\n"
    )


@contextlib.contextmanager
def zypp_env(test: SpeedTest) -> Iterator[dict[str, str]]:
    """Environment for zypper that applies the test's minimum, or ``{}``.

    The config file lives only as long as the ``with`` block.
    """
    minimum = test.minimum
    text = zypp_config(minimum) if minimum else None
    if text is None:
        yield {}
        return
    try:
        fd, path = tempfile.mkstemp(prefix="tumbleweed-updater-zypp-", suffix=".conf")
    except OSError:
        # A full or read-only /tmp: the check or update goes ahead without.
        yield {}
        return
    try:
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.chmod(path, 0o644)
        except OSError:
            yield {}
        else:
            yield {"ZYPP_CONF": path}
    finally:
        with contextlib.suppress(OSError):
            os.unlink(path)


def timed_out(output: str) -> bool:
    """Whether a refresh's output shows a source given up on for time.

    With a minimum in force that may be the minimum's doing, so the helpers
    refresh once more without it. A server that simply never answers costs
    that second attempt too; telling the two apart is not possible from the
    output (see :data:`_TIMEOUT_MARKERS`).
    """
    return any(m in output for m in _TIMEOUT_MARKERS)
