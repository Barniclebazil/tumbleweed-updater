"""The speed test and the zypp config it hands zypper. No network: the one
test that downloads anything talks to a server on localhost."""

import http.server
import os
import threading

import pytest

from tumbleweed_updater import mirrorspeed as m
from tumbleweed_updater.mirrorspeed import network_id as _network_id

MB = 1_000_000


# --- The minimum -----------------------------------------------------------


@pytest.mark.parametrize("fastest", [None, 0, 100_000, m.SLOW_CONNECTION - 1])
def test_no_minimum_without_a_fast_enough_result(fastest):
    assert m.minimum_for(fastest) is None


def test_the_minimum_is_a_fraction_of_the_fastest():
    assert m.minimum_for(5 * MB) == int(5 * MB * m.FRACTION)


def test_the_minimum_never_passes_the_ceiling():
    assert m.minimum_for(500 * MB) == m.CEILING


def test_the_slow_mirror_of_28_11_2026_is_well_under_the_minimum():
    """The measurements this was built on: 7-26 MB/s from the healthy
    mirrors, 3-30 KB/s from mirror.waft.cc."""
    minimum = m.minimum_for(7 * MB)
    assert 30_000 < minimum  # the trickling mirror is dropped
    fair_share = 7 * MB // 5  # five downloads at once share the line
    assert minimum * 2 < fair_share  # a healthy one is nowhere near it


def test_speeds_read_as_a_person_expects():
    assert m.describe_speed(25_100_000) == "25.1 MB/s"
    assert m.describe_speed(440_123) == "440 KB/s"
    assert m.describe_speed(12) == "1 KB/s"


def test_the_summary_says_what_was_decided():
    assert "Couldn't test" in m.summary(m.SpeedTest(), applied=False)
    slow = m.SpeedTest({"a/": 300_000})
    assert "wait for slow servers as usual" in m.summary(slow, applied=False)
    fast = m.SpeedTest({"a/": 11 * MB, "b/": 30_000, "c/": None})
    text = m.summary(fast, applied=True)
    assert "11.0 MB/s" in text and "262 KB/s" in text
    assert f"{m.SLOW_FOR_SECONDS} seconds" in text


def test_the_summary_does_not_promise_a_minimum_that_was_not_applied():
    """An administrator's own minimum wins, so nothing of ours is skipped."""
    text = m.summary(m.SpeedTest({"a/": 11 * MB}), applied=False)
    assert "skipped" not in text and "own settings" in text


# --- Reading openSUSE's answers --------------------------------------------


def test_the_mirror_list_is_deduplicated_and_kept_in_order():
    text = (
        '[{"prio":0,"url":"http:\\/\\/b.example\\/oss\\/"},'
        '{"prio":1,"url":"http:\\/\\/a.example\\/oss"},'
        '{"prio":2,"url":"http:\\/\\/b.example\\/oss\\/"},'
        '{"prio":3,"url":"ftp:\\/\\/c.example\\/oss\\/"},'
        '{"prio":4}]'
    )
    assert m.parse_mirrorlist(text) == [
        "http://b.example/oss/",
        "http://a.example/oss/",
    ]


def test_a_mirror_list_of_plain_strings_is_read_too():
    assert m.parse_mirrorlist('["https://a.example/x/"]') == ["https://a.example/x/"]


@pytest.mark.parametrize(
    "text", ["", "<html>", '{"url": "http://a/"}', "[1, 2]", "[" * 100_000 + "]" * 100_000]
)
def test_an_unreadable_mirror_list_gives_nothing(text):
    assert m.parse_mirrorlist(text) == []


REPOMD = """<repomd>
  <data type="filelists"><location href="repodata/filelists.xml.zst"/></data>
  <data type="primary">
    <checksum type="sha512">abc</checksum>
    <location href="repodata/abc-primary.xml.zst"/>
    <size>17370778</size>
  </data>
</repomd>"""


def test_the_package_list_is_found_in_repomd():
    assert m.package_list_path(REPOMD) == "repodata/abc-primary.xml.zst"


@pytest.mark.parametrize(
    "href", ["/etc/shadow", "http://evil.example/x", "repodata/../../x"]
)
def test_a_path_that_leaves_the_source_is_refused(href):
    repomd = f'<data type="primary"><location href="{href}"/></data>'
    assert m.package_list_path(repomd) is None


def test_no_package_list_gives_none():
    assert m.package_list_path("<repomd/>") is None


# --- Running the test ------------------------------------------------------


def _fake_fetch(mirrorlist='["http://a/", "http://b/"]'):
    def fetch(url):
        if url == m.REPOMD_URL:
            return REPOMD
        if url == m.MIRRORLIST_URL:
            if isinstance(mirrorlist, Exception):
                raise mirrorlist
            return mirrorlist
        raise AssertionError(url)

    return fetch


def test_every_mirror_is_timed_on_the_same_file():
    seen = []

    def timer(url):
        seen.append(url)
        return {"http://a/": 9 * MB, "http://b/": 20_000}[url.split("repodata")[0]]

    result = m.run_speed_test(_fake_fetch(), timer)
    assert sorted(seen) == [
        "http://a/repodata/abc-primary.xml.zst",
        "http://b/repodata/abc-primary.xml.zst",
    ]
    assert result.fastest == 9 * MB
    assert result.minimum == m.minimum_for(9 * MB)


def test_without_a_mirror_list_opensuse_s_own_address_is_timed():
    seen = []
    result = m.run_speed_test(
        _fake_fetch(OSError("no list")), lambda url: seen.append(url) or 2 * MB
    )
    assert seen == [m.BASE_URL + "repodata/abc-primary.xml.zst"]
    assert result.fastest == 2 * MB


def test_no_index_means_no_test_and_no_minimum():
    def fetch(url):
        raise OSError("offline")

    result = m.run_speed_test(fetch, lambda url: pytest.fail("should not time"))
    assert result.servers == {} and result.minimum is None


@pytest.mark.parametrize("error", [OSError("x"), RuntimeError("x"), ValueError("x")])
def test_a_failing_index_means_no_minimum_and_no_exception(error):
    """http.client raises its own errors (BadStatusLine) for a garbled reply,
    which a captive portal or a broken proxy can produce."""

    def fetch(url):
        raise error

    assert m.run_speed_test(fetch, lambda url: 1).minimum is None


def test_a_stuck_server_is_left_behind_on_time(monkeypatch):
    monkeypatch.setattr(m, "TEST_SECONDS", 0.2)
    release = threading.Event()

    def timer(url):
        if url.startswith("http://b/"):
            release.wait(10)  # a server sending its headers a byte at a time
            return 99 * MB
        return 3 * MB

    import time

    start = time.monotonic()
    result = m.run_speed_test(_fake_fetch(), timer)
    took = time.monotonic() - start
    release.set()
    assert took < 2
    assert result.servers == {"http://a/": 3 * MB, "http://b/": None}


def test_no_more_than_eight_servers_are_tried():
    many = "[" + ",".join(f'"http://m{i}/"' for i in range(30)) + "]"
    seen = []
    m.run_speed_test(_fake_fetch(many), lambda url: seen.append(url) or MB)
    assert len(seen) == m.MAX_SERVERS


def test_a_timer_that_blows_up_counts_as_an_unknown_server():
    def timer(url):
        if url.startswith("http://b/"):
            raise RuntimeError("boom")
        return 3 * MB

    result = m.run_speed_test(_fake_fetch(), timer)
    assert result.servers == {"http://a/": 3 * MB, "http://b/": None}


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path not in ("/file", "/short"):
            self.send_error(404)
            return
        body = b"x" * (300_000 if self.path == "/file" else 1_000)
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def local_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_a_real_download_is_timed(local_server):
    speed = m.time_download(local_server + "/file", max_bytes=300_000)
    assert speed and speed > 0


def test_a_short_page_is_not_a_speed(local_server):
    """A sign-in page arrives in a millisecond and would look like the
    fastest server there is."""
    assert m.time_download(local_server + "/short") is None


def test_a_missing_file_is_not_a_speed(local_server):
    assert m.time_download(local_server + "/nothing") is None


def test_nobody_listening_is_not_a_speed():
    assert m.time_download("http://127.0.0.1:9/", max_seconds=1) is None


# --- The config handed to zypper -------------------------------------------


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def zypp_dirs(tmp_path):
    etc, usr = tmp_path / "etc", tmp_path / "usr"
    _write(usr / "zypp.conf", "[main]\nmultiversion.kernels = latest,running\n")
    return etc, usr


def test_the_vendor_file_is_used_when_etc_has_none(zypp_dirs):
    etc, usr = zypp_dirs
    assert m._conf_files(str(etc), str(usr)) == [str(usr / "zypp.conf")]


def test_etc_replaces_the_vendor_file_and_drop_ins_follow_in_name_order(zypp_dirs):
    etc, usr = zypp_dirs
    _write(etc / "zypp.conf", "[main]\n")
    _write(usr / "zypp.conf.d" / "20-vendor.conf", "")
    _write(usr / "zypp.conf.d" / "50-both.conf", "")
    _write(etc / "zypp.conf.d" / "50-both.conf", "")
    _write(etc / "zypp.conf.d" / "10-admin.conf", "")
    _write(etc / "zypp.conf.d" / "notes.txt", "")
    assert m._conf_files(str(etc), str(usr)) == [
        str(etc / "zypp.conf"),
        str(etc / "zypp.conf.d" / "10-admin.conf"),
        str(usr / "zypp.conf.d" / "20-vendor.conf"),
        str(etc / "zypp.conf.d" / "50-both.conf"),
    ]


def test_the_config_keeps_everything_and_adds_the_minimum_last(zypp_dirs):
    etc, usr = zypp_dirs
    _write(etc / "zypp.conf.d" / "10-x.conf", "[main]\nsolver.onlyRequires = true\n")
    text = m.zypp_config(440_000, str(etc), str(usr))
    assert "multiversion.kernels = latest,running" in text
    assert "solver.onlyRequires = true" in text
    tail = text[text.rindex("[main]"):]
    assert "download.min_download_speed = 440000" in tail
    assert f"download.min_download_speed_time = {m.SLOW_FOR_SECONDS}" in tail


def test_an_administrator_s_own_minimum_stands(zypp_dirs):
    etc, usr = zypp_dirs
    _write(etc / "zypp.conf.d" / "10-x.conf", "[main]\ndownload.min_download_speed = 9\n")
    assert m.zypp_config(440_000, str(etc), str(usr)) is None


def test_only_the_time_being_set_is_not_an_administrator_s_minimum(zypp_dirs):
    etc, usr = zypp_dirs
    _write(etc / "zypp.conf.d" / "10-x.conf", "download.min_download_speed_time = 9\n")
    assert m.zypp_config(440_000, str(etc), str(usr)) is not None


def test_no_minimum_means_no_config(monkeypatch):
    monkeypatch.setattr(m, "zypp_config", lambda *a: pytest.fail("not needed"))
    with m.zypp_env(m.SpeedTest()) as env:
        assert env == {}


def test_the_config_file_lasts_only_as_long_as_the_block(monkeypatch):
    monkeypatch.setattr(m, "zypp_config", lambda minimum: f"[main]\nx = {minimum}\n")
    with m.zypp_env(m.SpeedTest({"a/": 10 * MB})) as env:
        path = env["ZYPP_CONF"]
        with open(path) as f:
            assert f.read() == f"[main]\nx = {m.minimum_for(10 * MB)}\n"
        assert os.stat(path).st_mode & 0o777 == 0o644
    assert not os.path.exists(path)


def test_no_room_for_the_config_file_means_no_minimum(monkeypatch):
    monkeypatch.setattr(m, "zypp_config", lambda minimum: "[main]\n")

    def full(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(m.tempfile, "mkstemp", full)
    with m.zypp_env(m.SpeedTest({"a/": 10 * MB})) as env:
        assert env == {}


def test_an_administrator_s_minimum_means_no_config(monkeypatch):
    monkeypatch.setattr(m, "zypp_config", lambda minimum: None)
    with m.zypp_env(m.SpeedTest({"a/": 10 * MB})) as env:
        assert env == {}


@pytest.mark.parametrize(
    "output, expected",
    [
        # What a refresh printed on 28/11/2026 when every mirror was under
        # the minimum: only the final error, nothing per mirror.
        ("Timeout exceeded when accessing 'http://x/'.\n Timeout reached Curl error (28)", True),
        ('Error: "Operation too slow. Less than 440000 bytes/sec", trying next', True),
        ("Repository 'VLC' is invalid.", False),
        ("", False),
    ],
)
def test_a_timeout_is_recognised(output, expected):
    assert m.timed_out(output) is expected


# --- The remembered result ---------------------------------------------------

_ROUTE = (
    "Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\n"
    "eth0\t0001A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\n"
    "eth0\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\n"
)
_ARP = (
    "IP address       HW type     Flags       HW address            Mask     Device\n"
    "192.168.1.1      0x1         0x2         aa:bb:cc:dd:ee:ff     *        eth0\n"
)


@pytest.fixture
def speed_file(tmp_path, monkeypatch):
    path = tmp_path / "speed.json"
    monkeypatch.setattr(m, "RESULT_FILE", str(path))
    monkeypatch.setattr(m, "network_id", lambda: "eth0 aa")
    return path


def test_a_test_is_remembered_for_a_day_on_the_same_network(speed_file, monkeypatch):
    test = m.SpeedTest({"a/": 10 * MB, "b/": None})
    m.remember(test)
    assert m.remembered() == test
    real = m.time.time()
    monkeypatch.setattr(m.time, "time", lambda: real + m.RESULT_GOOD_FOR + 1)
    assert m.remembered() is None


def test_another_network_means_a_new_test(speed_file, monkeypatch):
    m.remember(m.SpeedTest({"a/": 10 * MB}))
    monkeypatch.setattr(m, "network_id", lambda: "wlan0 bb")
    assert m.remembered() is None
    monkeypatch.setattr(m, "network_id", lambda: None)
    assert m.remembered() is None


def test_a_test_that_measured_nothing_is_not_kept(speed_file):
    m.remember(m.SpeedTest())
    assert not speed_file.exists()


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"time": "x"}', "\x00"])
def test_a_damaged_file_means_a_new_test(speed_file, text):
    speed_file.write_text(text)
    assert m.remembered() is None


def test_forgetting_removes_it_and_may_find_nothing(speed_file):
    m.remember(m.SpeedTest({"a/": 10 * MB}))
    m.forget()
    m.forget()
    assert m.remembered() is None


def _proc(tmp_path, route, arp):
    (tmp_path / "route").write_text(route)
    (tmp_path / "arp").write_text(arp)
    return str(tmp_path)


def test_a_network_is_known_by_its_router(tmp_path):
    # conftest replaces the function for everyone else.
    network_id = _network_id
    assert network_id(_proc(tmp_path, _ROUTE, _ARP)) == "eth0 aa:bb:cc:dd:ee:ff"
    assert network_id(_proc(tmp_path, _ROUTE, "header\n")) is None
    assert network_id(str(tmp_path / "nowhere")) is None
