"""Opening the page from a phone (web --lan) and the Termux phone feed for surveys."""

import http.client
import json
import threading

import pytest
from click.testing import CliRunner

from homenet import remote
from homenet.cli import main
from homenet.monitor.engine import ActionError
from homenet.monitor.phone import PhoneFeed, band_channel, parse
from homenet.monitor.survey import Survey
from homenet.web import make_server
from test_monitor import monitor  # noqa: F401 - the fake-sourced Monitor fixture

KEY = "ABCDE-FGHJK"
PHONE_IP = "192.168.1.50"
INFO = {"bssid": "AA:BB:CC:11:22:33", "frequency_mhz": 5180, "ip": "192.168.1.77", "link_speed_mbps": 433,
        "rssi": -55, "ssid": '"HomeNet"', "supplicant_state": "COMPLETED"}


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def lan_server(monitor, cfg):  # noqa: F811
    access = remote.LanAccess(KEY, addresses=lambda: {PHONE_IP})
    server = make_server(lambda: {"people": []}, 0, monitor=monitor, token="tok", surveys=cfg.surveys,
                         lan=access, host="127.0.0.1")  # tests stay on loopback; LOOPBACK is emptied to act remote
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def as_phone(monkeypatch):
    """Treat the test's own 127.0.0.1 connections as coming from another device on the network."""
    monkeypatch.setattr("homenet.web.LOOPBACK", set())


def request(server, method, path, body=None, headers=None):
    port = server.server_address[1]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    h = {"Host": f"127.0.0.1:{port}"}
    h.update(headers or {})
    conn.request(method, path, body=body, headers=h)
    r = conn.getresponse()
    data = r.read()
    conn.close()
    return r.status, dict(r.getheaders()), data


def test_frequencies_become_bands_and_channels():
    assert band_channel(2412) == ("2.4 GHz", 1)
    assert band_channel(2437) == ("2.4 GHz", 6)
    assert band_channel(2484) == ("2.4 GHz", 14)
    assert band_channel(5180) == ("5 GHz", 36)
    assert band_channel(5745) == ("5 GHz", 149)
    assert band_channel(5955) == ("6 GHz", 1)
    assert band_channel(6615) == ("6 GHz", 133)
    assert band_channel(900) == (None, None) and band_channel("x") == (None, None)


def test_phone_readings_are_validated():
    r = parse({"info": INFO, "scan": [{"bssid": "aa:bb:cc:11:22:34", "frequency_mhz": 2437, "rssi": -70, "ssid": "Other"},
                                      {"rssi": "loud"}, "junk", {"frequency_mhz": 5180, "rssi": -40, "ssid": ""}]})
    assert r["connected"] and r["ssid"] == "HomeNet" and r["bssid"] == "aa:bb:cc:11:22:33"
    assert (r["band"], r["channel"], r["speed"], r["rssi"]) == ("5 GHz", 36, 433, -55)
    assert [n["rssi"] for n in r["scan"]] == [-40, -70] and r["scan"][0]["ssid"] is None
    hidden = parse({"info": dict(INFO, bssid="02:00:00:00:00:00", ssid="<unknown ssid>")})
    assert hidden["location_off"] and hidden["bssid"] is None and hidden["ssid"] is None
    off = parse({"info": dict(INFO, supplicant_state="DISCONNECTED", rssi=-127)})
    assert not off["connected"] and off["rssi"] is None
    assert parse({"info": dict(INFO, rssi=50, ip="nope")})["ip"] is None
    for bad in (None, [], {}, {"info": "x"}):
        with pytest.raises(ValueError):
            parse(bad)


def test_phone_feed_goes_stale():
    clock = Clock()
    feed = PhoneFeed(clock=clock)
    assert feed.fresh() is None and feed.snapshot() is None
    feed.update({"info": INFO})
    assert feed.fresh()["seq"] == 1 and feed.snapshot()["history"] == [-55]
    clock.t += 20
    assert feed.fresh() is None and feed.snapshot()["stale"]


def test_survey_measured_by_the_phone(tmp_path):
    s = Survey(tmp_path / "survey_x.json")
    s.start_room("Garden", "phone")
    pc = [{"Name": "Wi-Fi", "connected": True, "SSID": "HomeNet", "rssi": -40, "signal": 100}]
    s.add_sample(pc, None, phone=None)
    assert "phone.py" in s.message and not s.data["rooms"]["Garden"]["samples"]  # waits, doesn't count a dropout
    feed = PhoneFeed()
    feed.update({"info": dict(INFO, rssi=-72)})
    s.add_sample(pc, None, phone=feed.fresh())
    s.add_sample(pc, None, phone=feed.fresh())  # same reading again: not a second sample
    feed.update({"info": dict(INFO, supplicant_state="DISCONNECTED")})
    s.add_sample(pc, None, phone=feed.fresh())
    samples = s.data["rooms"]["Garden"]["samples"]
    assert [x["source"] for x in samples] == ["phone", "phone"]
    assert samples[0]["rssi"] == -72 and samples[0]["band"] == "5 GHz" and samples[0]["channel"] == "36"
    assert "router_ms" not in samples[0]  # the PC's pings say nothing about the garden
    row = s.summary("Garden")
    assert row["avg"] == -72 and row["dropped"] == 1 and row["device"] == "Phone" and row["rx"] == 433
    assert "Measured by" in s.report_html() and ">Phone<" in s.report_html()
    s.start_room("Garden", "tablet")
    assert "Unknown device" in s.message


def test_phone_survey_action_needs_the_phone(monitor):  # noqa: F811
    with pytest.raises(ActionError, match="phone.py"):
        monitor.action("survey_start", {"room": "Garden", "source": "phone"})
    with pytest.raises(ActionError):
        monitor.action("survey_start", {"room": "Garden", "source": "fridge"})
    monitor.phone.update({"info": INFO})
    assert "with the phone" in monitor.action("survey_start", {"room": "Garden", "source": "phone"})
    monitor.refresh()
    assert monitor.live()["survey"]["rooms"][0]["avg"] == -55
    assert monitor.live()["phone"]["ssid"] == "HomeNet"


def test_this_pc_needs_no_key_and_sees_the_link(lan_server):
    code, _, body = request(lan_server, "GET", "/")
    assert code == 200 and b"homenet-token" in body
    live = json.loads(request(lan_server, "GET", "/api/live")[2])
    assert live["viewer"]["local"] and KEY in live["viewer"]["link"] and PHONE_IP in live["viewer"]["link"]


def test_a_phone_needs_the_key_link_then_the_cookie_works(lan_server, as_phone):
    code, _, body = request(lan_server, "GET", "/")
    assert code == 403 and b"access key" in body and b"homenet-token" not in body
    assert request(lan_server, "GET", "/api/live")[0] == 403
    assert request(lan_server, "GET", "/phone.py")[0] == 200  # the script holds no secrets
    assert request(lan_server, "GET", "/k/WRONG-KEYXX")[0] == 403
    code, headers, _ = request(lan_server, "GET", "/k/abcde-fghjk")  # typed in lower case: still fine
    assert code == 303 and headers["Location"] == "/"
    cookie = headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and KEY not in cookie
    jar = {"Cookie": cookie.split(";")[0]}
    assert request(lan_server, "GET", "/", headers=jar)[0] == 200
    live = json.loads(request(lan_server, "GET", "/api/live", headers=jar)[2])
    assert not live["viewer"]["local"] and "link" not in live["viewer"]  # the key is never sent to the phone
    port = lan_server.server_address[1]
    act = {"Content-Type": "application/json", "X-Homenet-Token": "tok", "Origin": f"http://{PHONE_IP}:{port}",
           "Host": f"{PHONE_IP}:{port}"}
    assert request(lan_server, "POST", "/api/action/scan_mode", b'{"mode": "quiet"}', dict(act, **jar))[0] == 200
    assert request(lan_server, "POST", "/api/action/scan_mode", b'{"mode": "quiet"}', act)[0] == 403  # no cookie
    bad_cookie = {"Cookie": f"{remote.COOKIE}=0123456789abcdef0123456789abcdef"}
    assert request(lan_server, "GET", "/", headers=bad_cookie)[0] == 403


def test_wrong_keys_are_rate_limited(lan_server, as_phone):
    for _ in range(remote.FAIL_LIMIT):
        assert request(lan_server, "GET", "/k/WRONG-KEYXX")[0] == 403
    assert request(lan_server, "GET", f"/k/{KEY}")[0] == 429  # even the right key, for a minute
    assert request(lan_server, "POST", "/api/phone", json.dumps({"info": INFO}),
                   {"X-Homenet-Key": KEY})[0] == 429


def test_lan_hosts_and_origins(lan_server, as_phone):
    port = lan_server.server_address[1]
    jar = {"Cookie": f"{remote.COOKIE}={remote.cookie_value(KEY)}"}
    assert request(lan_server, "GET", "/", headers=dict(jar, Host=f"{PHONE_IP}:{port}"))[0] == 200
    assert request(lan_server, "GET", "/", headers=dict(jar, Host=f"evil.example:{port}"))[0] == 403
    act = dict(jar, **{"Content-Type": "application/json", "X-Homenet-Token": "tok"})
    assert request(lan_server, "POST", "/api/action/scan_mode", b'{"mode": "quiet"}',
                   dict(act, Origin=f"http://evil.example:{port}"))[0] == 403


def test_phone_feed_endpoint(lan_server, monitor):  # noqa: F811
    send = lambda body, key=KEY: request(lan_server, "POST", "/api/phone", body,  # noqa: E731
                                         {"X-Homenet-Key": key, "Content-Type": "application/json"} if key else {})
    assert send(json.dumps({"info": INFO}), key=None)[0] == 403
    assert send(json.dumps({"info": INFO}), key="WRONG-KEYXX")[0] == 403
    assert send(b"not json")[0] == 400
    assert send(json.dumps({"info": "nope"}))[0] == 400
    try:  # refused before it's read: Windows may reset the connection while the test is still sending
        assert send(b"x" * (70 * 1024))[0] == 413
    except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
        pass
    code, _, body = send(json.dumps({"info": INFO}))
    assert code == 200 and json.loads(body)["ok"]
    assert monitor.live()["phone"]["rssi"] == -55


def test_without_lan_phones_are_refused(monitor, cfg):  # noqa: F811
    server = make_server(lambda: {}, 0, monitor=monitor, token="tok")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert server.server_address[0] == "127.0.0.1"
        assert request(server, "POST", "/api/phone", json.dumps({"info": INFO}), {"X-Homenet-Key": KEY})[0] == 403
        assert request(server, "GET", f"/k/{KEY}")[0] == 404
        assert json.loads(request(server, "GET", "/api/live")[2])["viewer"] == {"local": True, "lan": False}
    finally:
        server.shutdown()
        server.server_close()


def test_access_key_is_kept_and_can_be_replaced(cfg):
    key = remote.load_key(cfg.home)
    assert len(key) == 11 and key[5] == "-" and remote.load_key(cfg.home) == key
    new = remote.load_key(cfg.home, new=True)
    assert new != key and remote.load_key(cfg.home) == new
    access = remote.LanAccess(new, addresses=lambda: set())
    assert access.key_ok("x", new.lower().replace("-", " ")) and not access.key_ok("x", key)
    assert access.cookie_ok(f"other=1; {remote.COOKIE}={remote.cookie_value(new)}")
    assert not access.cookie_ok(f"{remote.COOKIE}={remote.cookie_value(key)}") and not access.cookie_ok("garbage;;=")


def test_phone_key_command(cfg, monkeypatch):
    monkeypatch.setenv("HOMENET_HOME", str(cfg.home))
    r = CliRunner().invoke(main, ["phone", "key"])
    assert r.exit_code == 0, r.output
    key = remote.load_key(cfg.home)
    assert f"http://192.168.1.50:8765/k/{key}" in r.output and "--lan" in r.output
    r = CliRunner().invoke(main, ["phone", "key", "--new"])
    assert r.exit_code == 0 and remote.load_key(cfg.home) != key
