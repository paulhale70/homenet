"""The live monitor (formerly rfmon): parsing, channel advice, ping verdicts, alerts, survey, capture, records."""

import json
from pathlib import Path

import pytest

from homenet import store
from homenet.monitor import capture, channels, records, system, wifi
from homenet.monitor.alerts import AlertMonitor
from homenet.monitor.blescan import BleScanner, advert_record
from homenet.monitor.bluetooth import BluetoothPoller, parse_paired
from homenet.monitor.engine import ActionError, Monitor
from homenet.monitor.names import DeviceNames, parse_names
from homenet.monitor.ping import Pinger, parse_gateway, stats, verdict
from homenet.monitor.survey import Survey, rssi_verdict

INTERFACES = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Intel(R) Wi-Fi 6E AX211 160MHz
    GUID                   : 1234
    Physical address       : 3c:22:fb:00:00:09
    Interface type         : Primary
    State                  : connected
    SSID                   : HomeNet
    AP BSSID               : F8:BB:BF:00:00:03
    Band                   : 5 GHz
    Channel                : 44
    Radio type             : 802.11ax
    Authentication         : WPA2-Personal
    Receive rate (Mbps)    : 1201
    Transmit rate (Mbps)   : 960.5
    Signal                 : 84%
    Rssi                   : -58
    Profile                : HomeNet
"""

NETWORKS = """
Interface name : Wi-Fi
There are 3 networks currently visible.

SSID 1 : HomeNet
    Network type            : Infrastructure
    Authentication          : WPA2-Personal
    Encryption              : CCMP
    BSSID 1                 : f8:bb:bf:00:00:03
         Signal             : 84%
         Radio type         : 802.11ax
         Band               : 5 GHz
         Channel            : 44
    BSSID 2                 : f8:bb:bf:00:00:04
         Signal             : 90%
         Radio type         : 802.11ax
         Band               : 2.4 GHz
         Channel            : 6

SSID 2 : Neighbour
    Network type            : Infrastructure
    Authentication          : WPA3-Personal
    BSSID 1                 : 00:11:22:33:44:55
         Signal             : 70%
         Radio type         : 802.11ac
         Channel            : 44

SSID 3 :
    Authentication          : Open
    BSSID 1                 : 00:11:22:33:44:66
         Signal             : 40%
         Channel            : 1
"""

PROFILES = """
Profiles on interface Wi-Fi:

User profiles
-------------
    All User Profile     : HomeNet
    All User Profile     : Cafe Free WiFi
    Current User Profile : Work
"""

ROUTE = """
IPv4 Route Table
===========================================================================
Active Routes:
Network Destination        Netmask          Gateway       Interface  Metric
          0.0.0.0          0.0.0.0      192.168.1.1     192.168.1.50     35
          0.0.0.0          0.0.0.0      172.20.16.1      172.20.16.5    5000
===========================================================================
"""


# ------------------------------------------------------------------ parsing

def test_interfaces_parse_with_signal_and_rssi():
    [i] = wifi.parse_interfaces(INTERFACES)
    assert i["connected"] and i["SSID"] == "HomeNet" and i["Channel"] == "44"
    assert i["signal"] == 84 and i["rssi"] == -58
    no_rssi = wifi.parse_interfaces(INTERFACES.replace("    Rssi                   : -58\n", ""))
    assert no_rssi[0]["rssi"] == -58  # 84% -> -58 dBm by Windows' linear scale


def test_networks_parse_one_row_per_bssid():
    nets = wifi.parse_networks(NETWORKS)
    assert [n["bssid"] for n in nets] == ["f8:bb:bf:00:00:03", "f8:bb:bf:00:00:04", "00:11:22:33:44:55",
                                          "00:11:22:33:44:66"]
    assert nets[1]["band"] == "2.4 GHz" and nets[1]["channel"] == 6
    assert nets[2]["band"] == "5 GHz"  # no Band line: worked out from the channel
    assert nets[3]["ssid"] == "<hidden>" and nets[3]["auth"] == "Open" and nets[3]["rssi"] == -80


def test_profiles_parse():
    assert wifi.parse_profiles(PROFILES) == ["HomeNet", "Cafe Free WiFi", "Work"]


def test_gateway_is_the_lowest_metric_default_route():
    assert parse_gateway(ROUTE) == "192.168.1.1"
    assert parse_gateway("") is None


def test_net_cache_keeps_bssids_for_a_while():
    cache = wifi.NetCache(ttl=30)
    nets = wifi.parse_networks(NETWORKS)
    assert len(cache.update(nets, now=0)) == 4
    assert len(cache.update(nets[:1], now=20)) == 4   # mid-scan partial list: the rest are kept
    assert len(cache.update(nets[:1], now=40)) == 1   # gone for over 30 s
    assert "t" not in cache.update([], now=41)[0]


def test_paired_bluetooth_parse_handles_one_device_and_junk():
    one = json.dumps({"radio": "Intel Wireless Bluetooth", "radioStatus": "OK",
                      "devices": {"name": "Buds", "type": "LE", "address": "AABBCCDDEEFF", "connected": True}})
    data = parse_paired(one)
    assert data["radio_status"] == "OK" and data["devices"][0]["address"] == "aa:bb:cc:dd:ee:ff"
    assert parse_paired("not json") == {"radio": "", "radio_status": "", "devices": []}
    poller = BluetoothPoller(fetch=lambda: one)
    poller.poll()
    assert poller.snapshot()["ready"] and poller.snapshot()["devices"][0]["name"] == "Buds"


# ------------------------------------------------------------------ channels

def test_channel_scores_and_advice_ignore_your_own_network():
    nets = wifi.parse_networks(NETWORKS)
    ifaces = wifi.parse_interfaces(INTERFACES)
    recs, others = channels.channel_recommendations(nets, {"HomeNet"})
    assert {n["ssid"] for n in others} == {"Neighbour", "<hidden>"}
    assert recs["2.4 GHz"][0][1] in (6, 11) and recs["2.4 GHz"][-1][1] == 1  # the hidden AP sits on 1
    adv = channels.advice(nets, ifaces)
    assert adv["clearest"]["5 GHz"][0]["score"] == 0
    [yours] = adv["yours"]
    assert yours["level"] == "warn" and "channel 44" in yours["text"]  # the neighbour shares 44 at 70%


def test_channel_usage_marks_busy_and_yours():
    nets = wifi.parse_networks(NETWORKS)
    usage = channels.usage(nets, wifi.parse_interfaces(INTERFACES))
    assert [u["band"] for u in usage] == ["2.4 GHz", "5 GHz"]
    ch44 = usage[1]["channels"][0]
    assert ch44 == {"channel": 44, "count": 2, "level": "busy", "mine": True}


def test_5ghz_neighbours_in_the_same_80mhz_block_count_half():
    other = [{"ssid": "x", "band": "5 GHz", "channel": 40, "signal": 60}]
    assert channels.interference(44, "5 GHz", other) == 30
    assert channels.interference(149, "5 GHz", other) == 0
    assert channels.ch5_block(36) == channels.ch5_block(48) != channels.ch5_block(52)


# ------------------------------------------------------------------ ping

def test_ping_stats_and_verdicts():
    s = stats([10, None, 30, 20])
    assert s["avg"] == 20 and s["max"] == 30 and s["loss"] == 25
    good, slow_router, bad_isp = stats([5] * 10), stats([80] * 10), stats([300] * 10)
    assert verdict(good, stats([5] * 3), True)["level"] == "none"
    assert verdict(good, good, True)["level"] == "ok"
    assert verdict(slow_router, good, True)["level"] == "bad"
    assert verdict(good, bad_isp, True)["level"] == "warn"
    assert verdict(stats([]), bad_isp, False)["level"] == "warn"


def test_pinger_records_router_only_with_a_gateway():
    p = Pinger("1.1.1.1", ping=lambda ip: 12 if ip == "1.1.1.1" else 3, gateway_fn=lambda: "192.168.1.1")
    p.tick()
    assert p.stats("router")["n"] == 0 and p.stats("internet")["avg"] == 12
    p.gateway = "192.168.1.1"
    p.tick()
    assert p.summary()["router"] == dict(stats([3]), target="192.168.1.1")


# ------------------------------------------------------------------ alerts

class FakePinger:
    gateway, target = "192.168.1.1", "1.1.1.1"

    def __init__(self):
        self.hist = {"router": [], "internet": []}

    def stats(self, name, last=None):
        h = self.hist[name]
        return stats(h[-last:] if last else h)


def link(rssi, bssid="aa:aa:aa:aa:aa:01", ssid="HomeNet"):
    return [{"Name": "Wi-Fi", "connected": True, "SSID": ssid, "AP BSSID": bssid, "Channel": "44", "rssi": rssi}]


def test_alerts_for_roaming_weak_signal_loss_and_disconnect():
    a, p = AlertMonitor(threshold=-75), FakePinger()
    assert a.update(link(-60), p) == []
    assert a.update(link(-80), p) == []                         # one weak sample is a blip
    assert [e["kind"] for e in a.update(link(-80), p)] == ["weak signal"]
    assert [e["kind"] for e in a.update(link(-70), p)] == ["signal recovered"]
    assert [e["kind"] for e in a.update(link(-70, bssid="aa:aa:aa:aa:aa:02"), p)] == ["roamed"]
    assert [e["kind"] for e in a.update(link(-70, ssid="Other"), p)] == ["network change"]
    p.hist["internet"] = [None] * 4 + [10] * 6
    assert [e["kind"] for e in a.update(link(-70, ssid="Other"), p)] == ["internet loss"]
    p.hist["internet"] = [10] * 10
    assert [e["kind"] for e in a.update([], p)] == ["disconnected", "internet ok"]


def test_alerts_toast_and_log(monkeypatch, tmp_path):
    shown = []
    monkeypatch.setattr("homenet.notify.toast", lambda t, b: shown.append(t) or True)
    a = AlertMonitor(toasts=True, log_path=tmp_path / "events.log")
    a.update(link(-60))
    a.update([])
    assert shown == ["homenet: disconnected"]
    assert "disconnected" in (tmp_path / "events.log").read_text(encoding="utf-8")


# ------------------------------------------------------------------ BLE

def test_ble_snapshot_copies_history_and_forgets_old_devices(tmp_path):
    s = BleScanner(ttl=30)
    s.heard("AA:BB:CC:00:00:01", "Watch", -60, now=100)
    s.heard("aa:bb:cc:00:00:01", None, -50, now=110)
    s.heard("00:00:00:00:00:00", "junk", -40, now=110)
    [d] = s.snapshot(now=120)
    assert d["name"] == "Watch" and d["hist"] == [-60, -50] and isinstance(d["hist"], list)
    assert s.snapshot(now=200) == []


def test_ble_recording_writes_json_lines(tmp_path):
    s = BleScanner()
    path = tmp_path / "caps" / "ble.jsonl"
    s.start_recording(path)
    rec = advert_record("AA:BB:CC:00:00:01", "Watch", -60, None, {0x004C: b"\x01\x02"}, ["180f"], {})
    s.heard("AA:BB:CC:00:00:01", "Watch", -60, record=rec)
    assert s.stop_recording() == (path, 1)
    line = json.loads(path.read_text(encoding="utf-8"))
    assert line["manufacturer_data"] == {"0x004C": "0102"} and line["manufacturer"] == ["Apple"]


# ------------------------------------------------------------------ names

def test_names_come_from_homenet_state_and_random_addresses_get_no_maker(cfg):
    state = store.empty()
    state["devices"] = {"c4:7c:8d:00:00:05": {"mac": "c4:7c:8d:00:00:05", "name": "Plant sensor", "person": None},
                        "host:x": {"mac": None, "name": "Host rule"}, "bad": "junk"}
    store.save(cfg.home, state)
    names = DeviceNames(cfg.home)
    assert names.label("C4-7C-8D-00-00-05") == "Plant sensor"
    assert names.maker("3c:22:fb:00:00:02").startswith("Apple")
    assert names.maker("3c:22:fb:00:00:02", "random") is None
    assert parse_names({"a": {"mac": "f8:bb:bf:00:00:03", "name": " Router ", "person": "Paul"}}) == {
        "f8:bb:bf:00:00:03": {"name": "Router", "person": "Paul"}}


# ------------------------------------------------------------------ survey

def test_survey_records_rooms_and_writes_a_report(tmp_path):
    p = FakePinger()
    p.hist = {"router": [3, 4, 5], "internet": [20, None, 20]}
    s = Survey(tmp_path / "s" / "survey.json", target=2)
    s.start_room("")
    assert not s.recording and "room name" in s.message
    s.start_room("Office")
    for rssi in (-55, -57):
        s.add_sample(wifi.parse_interfaces(INTERFACES.replace("-58", str(rssi))), p)
    assert not s.recording and "Office done" in s.message
    s.start_room("Garage <1>")
    s.add_sample([], p)
    s.add_sample(wifi.parse_interfaces(INTERFACES.replace("-58", "-84")), p)
    rows = {r["room"]: r for r in s.summaries()}
    assert rows["Office"]["avg"] == -56 and rows["Office"]["rx"] == 1201 and rows["Office"]["verdict"] == "Excellent"
    assert rows["Garage <1>"]["dropped"] == 1 and rows["Garage <1>"]["loss"] == 33
    advice = " ".join(s.advice(s.summaries()))
    assert "Weak signal in: Garage <1>" in advice and "dropped completely" in advice and "Best spot: Office" in advice
    page = s.report_html()
    assert "Garage &lt;1&gt;" in page and "<script" not in page
    assert Survey(s.path).data["rooms"].keys() == {"Office", "Garage <1>"}  # saved after every sample
    assert s.write_report().read_text(encoding="utf-8").startswith("<!doctype html>")
    assert rssi_verdict(None) == ("no data", "none") and rssi_verdict(-81)[0] == "Very weak"


# ------------------------------------------------------------------ capture

class FakePktmon:
    def __init__(self, running=False):
        self.running, self.calls = running, []

    def __call__(self, cmd, timeout=30):
        self.calls.append(cmd[1])
        if cmd[1] == "status":
            return "Packet Monitor is running" if self.running else "Packet Monitor is not running."
        if cmd[1] == "start":
            self.running = True
            Path(cmd[cmd.index("--file-name") + 1]).write_bytes(b"etl")
        if cmd[1] == "stop":
            self.running = False
        if cmd[1] == "etl2pcap":
            Path(cmd[cmd.index("--out") + 1]).write_bytes(b"pcap")
        return ""


def test_capture_refuses_without_admin_or_when_pktmon_is_busy(tmp_path, monkeypatch):
    pkt = FakePktmon(running=True)
    monkeypatch.setattr(system, "run", pkt)
    c = capture.PacketCapture(tmp_path, marker=tmp_path / "m.json")
    assert not c.start() and "administrator" in c.message
    monkeypatch.setattr(system, "is_admin", lambda: True)
    assert not c.start() and "pktmon is already running" in c.message
    assert "start" not in pkt.calls


def test_capture_start_stop_converts_and_removes_marker(tmp_path, monkeypatch):
    pkt = FakePktmon()
    monkeypatch.setattr(system, "run", pkt)
    monkeypatch.setattr(system, "is_admin", lambda: True)
    marker = tmp_path / "m.json"
    c = capture.PacketCapture(tmp_path / "caps", marker=marker)
    assert c.start(), c.message
    assert marker.is_file() and c.status()["running"]
    c.stop()
    assert c.path.read_bytes() == b"pcap" and not c.etl.exists() and not marker.exists()
    assert "Wireshark" in c.message


def test_capture_recovers_a_crashed_run_including_rfmons_marker(tmp_path, monkeypatch):
    pkt = FakePktmon(running=True)
    monkeypatch.setattr(system, "run", pkt)
    etl = tmp_path / "old.etl"
    etl.write_bytes(b"etl")
    old = tmp_path / "rfmon_capture.json"
    old.write_text(json.dumps({"pid": 999999, "etl": str(etl), "pcapng": str(tmp_path / "old.pcapng")}))
    assert "administrator" in capture.recover_stale((tmp_path / "none.json", old))
    monkeypatch.setattr(system, "is_admin", lambda: True)
    msg = capture.recover_stale((tmp_path / "none.json", old))
    assert "Recovered" in msg and (tmp_path / "old.pcapng").is_file() and not old.exists() and not etl.exists()
    assert pkt.calls[:2] == ["status", "stop"]
    assert capture.recover_stale((old,)) is None


# ------------------------------------------------------------------ the engine

class FakeWifi:
    def interfaces(self):
        return wifi.parse_interfaces(INTERFACES)

    def networks(self):
        return wifi.parse_networks(NETWORKS)

    def profiles(self):
        return wifi.parse_profiles(PROFILES)


class FakeScanner:
    def scan(self):
        pass


@pytest.fixture
def monitor(cfg):
    state = store.empty()
    state["devices"] = {"aa:bb:cc:00:00:01": {"mac": "aa:bb:cc:00:00:01", "name": "Watch", "person": "Paul"}}
    store.save(cfg.home, state)
    ble = BleScanner()
    ble.heard("aa:bb:cc:00:00:02", None, -40, mfr=0x004C)
    ble.heard("aa:bb:cc:00:00:01", None, -70)
    bt = BluetoothPoller(fetch=lambda: json.dumps({"devices": [
        {"name": "Watch", "type": "LE", "address": "AABBCC000001", "connected": False}]}))
    bt.poll()
    pinger = Pinger("1.1.1.1", ping=lambda ip: 10, gateway_fn=lambda: "192.168.1.1")
    m = Monitor(cfg, scanner=FakeScanner(), bt=bt, ble=ble, pinger=pinger, wifi_source=FakeWifi(), admin=False)
    m.refresh()
    return m


def test_live_has_every_tab_and_is_json(monitor):
    live = monitor.live()
    json.dumps(live)
    assert live["wifi"]["interfaces"][0]["SSID"] == "HomeNet" and live["wifi"]["link_history"] == {"Wi-Fi": [-58]}
    assert live["wifi"]["networks"][0]["signal"] == 90  # strongest first
    assert {p["name"]: p["state"] for p in live["wifi"]["profiles"]} == {
        "HomeNet": "connected", "Cafe Free WiFi": "out of range", "Work": "out of range"}
    assert live["bluetooth"]["paired"][0]["yours"] == "Watch (Paul)"
    ble = live["ble"]["devices"]
    assert ble[0]["label"] == "Watch (Paul)" and ble[0]["paired"]        # yours first, even though weaker
    assert ble[1]["label"] == "<Apple>" and ble[1]["company"] == "Apple"
    assert live["capture"]["available"] is False and live["survey"] is None and live["csv"] is None


def test_actions_snapshot_csv_and_survey(monitor, cfg):
    msg = monitor.action("snapshot")
    snap = next(cfg.captures.glob("snapshot_*.json"))
    assert str(snap) in msg and json.loads(snap.read_text(encoding="utf-8"))["wifi"]["networks"]
    assert "HomeNet" in snap.with_suffix(".txt").read_text(encoding="utf-8")

    monitor.action("csv_start")
    with pytest.raises(ActionError):
        monitor.action("csv_start")
    monitor.refresh()
    assert "rows saved" in monitor.action("csv_stop")
    csv_text = next(cfg.captures.glob("homenet_*.csv")).read_text(encoding="utf-8")
    assert csv_text.startswith("time,kind") and "wifi_bss" in csv_text and "ble_adv" in csv_text

    with pytest.raises(ActionError):
        monitor.action("survey_report")
    monitor.action("survey_start", {"room": "Office"})
    monitor.refresh()
    assert monitor.live()["survey"]["rooms"][0]["room"] == "Office"
    assert "Report written" in monitor.action("survey_report")
    assert monitor.survey_reports()

    with pytest.raises(ActionError):
        monitor.action("capture_start")  # not an administrator
    with pytest.raises(ActionError):
        monitor.action("rm -rf")


def test_stop_saves_what_is_open(monitor):
    monitor.action("csv_start")
    monitor.action("survey_start", {"room": "Office"})
    monitor.refresh()
    done = monitor.stop()
    assert any("CSV" in d for d in done) and any("Survey saved" in d for d in done)


def test_csv_rows_and_text_summary_without_ping_or_ble(monitor):
    live = monitor.live()
    live["ping"], live["ble"] = None, {"devices": [], "error": "no bleak"}
    assert {r["kind"] for r in records.CsvLog.rows_for(live)} == {"wifi_link", "wifi_bss", "bt_paired"}
    assert "no bleak" in records.text_summary(live)
