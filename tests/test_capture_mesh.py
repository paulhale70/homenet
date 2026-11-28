"""Capture reports (pcapng cleaning and analysis), Wi-Fi scan marks, and the access point (mesh) view."""

import ipaddress
import json
import struct
import time

import pytest

from homenet.monitor import mesh, pcap, system
from homenet.monitor.engine import ActionError
from homenet.monitor.ping import Pinger, scan_effect
from test_monitor import monitor  # noqa: F401 - the fake-sourced Monitor fixture

PC, SERVER, DNS = "192.168.1.50", "93.184.216.34", "192.168.1.1"


# ------------------------------------------------------------------ building a pktmon-like capture

def _block(btype, body):
    body += b"\0" * (-len(body) % 4)
    n = len(body) + 12
    return struct.pack("<II", btype, n) + body + struct.pack("<I", n)


def shb():
    return _block(pcap.SHB, b"\x4d\x3c\x2b\x1a" + struct.pack("<HHq", 1, 0, -1))


def idb(linktype=1):
    return _block(pcap.IDB, struct.pack("<HHI", linktype, 0, 0))


def epb(t_us, data):
    return _block(pcap.EPB, struct.pack("<IIIII", 0, t_us >> 32, t_us & 0xFFFFFFFF, len(data), len(data)) + data)


def ipv4(src, dst, proto, payload):
    return struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(payload), 0, 0, 64, proto, 0,
                       ipaddress.IPv4Address(src).packed, ipaddress.IPv4Address(dst).packed) + payload


def tcp(sp, dp, seq, flags, payload=b""):
    return struct.pack(">HHIIBBHHH", sp, dp, seq, 0, 5 << 4, flags, 65535, 0, 0) + payload


def udp(sp, dp, payload):
    return struct.pack(">HHHH", sp, dp, 8 + len(payload), 0) + payload


def wifi(l3, retry=False, to_ap=False):
    """An 802.11 data frame as pktmon saves it (no radio header), with an LLC/SNAP header."""
    fc1 = (0x01 if to_ap else 0x02) | (0x08 if retry else 0)
    return bytes([0x08, fc1]) + b"\0\0" + b"\x11" * 18 + b"\0\0" + b"\xaa\xaa\x03\0\0\0\x08\x00" + l3


def dns_response(name, ip):
    q = b"".join(bytes([len(p)]) + p.encode() for p in name.split(".")) + b"\0" + struct.pack(">HH", 1, 1)
    a = b"\xc0\x0c" + struct.pack(">HHIH", 1, 1, 60, 4) + ipaddress.IPv4Address(ip).packed
    return struct.pack(">HHHHHH", 1, 0x8180, 1, 1, 0, 0) + q + a


def client_hello(host):
    name = host.encode()
    sni = struct.pack(">HB H", len(name) + 3, 0, len(name)) + name
    ext = struct.pack(">HH", 0, len(sni)) + sni
    body = b"\x03\x03" + b"\0" * 32 + b"\x00" + struct.pack(">H", 2) + b"\x13\x01" + b"\x01\x00" + \
        struct.pack(">H", len(ext)) + ext
    hs = b"\x01" + len(body).to_bytes(3, "big") + body
    return b"\x16\x03\x01" + struct.pack(">H", len(hs)) + hs


def make_capture(path):
    t = 1_700_000_000_000_000
    out = [shb(), idb(1)]

    def add(dt_ms, frame, copies=1):
        nonlocal t
        t += int(dt_ms * 1000)
        for k in range(copies):  # pktmon logs a packet at several layers, microseconds apart
            out.append(epb(t + k * 5, frame))

    add(0, wifi(ipv4(DNS, PC, 17, udp(53, 50000, dns_response("example.com", SERVER)))), copies=2)
    add(1, wifi(ipv4(PC, SERVER, 6, tcp(50001, 443, 100, 0x02)), to_ap=True), copies=3)        # SYN
    add(40, wifi(ipv4(SERVER, PC, 6, tcp(443, 50001, 900, 0x12)), retry=True), copies=2)       # SYN-ACK, 40 ms
    add(1, wifi(ipv4(PC, SERVER, 6, tcp(50001, 443, 101, 0x18, client_hello("example.com"))), to_ap=True))
    data = wifi(ipv4(SERVER, PC, 6, tcp(443, 50001, 901, 0x18, b"x" * 500)))
    add(5, data, copies=2)
    add(250, data)                                                                             # a real resend
    add(1000, wifi(ipv4(PC, SERVER, 6, tcp(50001, 443, 100, 0x10, b"\0")), to_ap=True))        # keep-alive
    add(5, wifi(ipv4(PC, "192.168.1.20", 6, tcp(50002, 80, 1, 0x18, b"GET / HTTP/1.1\r\n\r\n")), to_ap=True))
    path.write_bytes(b"".join(out))
    return path


def linktype(path):
    with open(path, "rb") as f:
        return next(struct.unpack_from(e + "H", b, 8)[0] for t, e, b in pcap._blocks(f) if t == pcap.IDB)


def test_clean_relabels_wifi_and_drops_pktmons_copies(tmp_path):
    cap = make_capture(tmp_path / "capture_x.pcapng")
    assert linktype(cap) == pcap.LINKTYPE_ETHERNET
    assert pcap.clean(cap) == {"relabelled": True, "duplicates": 5}
    assert linktype(cap) == pcap.LINKTYPE_80211
    assert pcap.clean(cap) == {"relabelled": False, "duplicates": 0}  # already clean: left alone
    assert not list(tmp_path.glob("*.tmp"))


def test_analyse_finds_sites_resends_setup_time_and_retries(tmp_path):
    cap = make_capture(tmp_path / "capture_x.pcapng")
    r = pcap.analyse(cap)
    json.dumps(r)
    assert r["packets"] == 8 and r["duplicates_skipped"] == 5 and r["this_pc"] == PC
    assert {s["name"] for s in r["sites"]} == {"example.com"} and r["sites"][0]["count"] == 2
    server = r["servers"][0]
    assert server["ip"] == SERVER and server["name"] == "example.com" and server["resent"] == 1
    assert r["tcp"]["resent"] == 1 and r["tcp"]["segments"] == 4  # the keep-alive isn't counted
    assert r["tcp"]["connections"] == 1 and r["tcp"]["setup_ms"]["p50"] == 40
    assert r["wifi"] == {"frames": 4, "retries": 1, "retry_pct": 25.0}
    assert r["plain_http_segments"] == 1
    levels = [f["level"] for f in r["findings"]]
    assert levels[0] == "bad" and "info" in levels  # worst first; the plain HTTP note is there


def test_report_survives_a_read_only_file_and_uses_tshark_when_present(tmp_path, monkeypatch):
    cap = make_capture(tmp_path / "capture_x.pcapng")
    monkeypatch.setattr(pcap, "clean", lambda p: (_ for _ in ()).throw(PermissionError(13, "Access is denied")))
    monkeypatch.setattr(pcap, "find_tshark", lambda: "tshark.exe")
    monkeypatch.setattr(system, "run", lambda cmd, timeout=30: "12\n15\n" if "frame.number" in cmd
                        else "0.010\n0.020,0.030\n0.200\n")
    r = pcap.report(cap)
    assert "Access is denied" in r["cleaned"]["error"] and r["packets"] == 8
    assert r["tshark"] == {"resent": 2, "ack_rtt_ms": {"p50": 20, "p90": 200, "p99": 200}}
    monkeypatch.setattr(pcap, "find_tshark", lambda: None)
    assert pcap.tshark_check(cap) is None


def test_reader_stops_quietly_at_a_truncated_file(tmp_path):
    cap = make_capture(tmp_path / "capture_x.pcapng")
    cap.write_bytes(cap.read_bytes()[:-7])
    assert pcap.analyse(cap)["packets"] == 7


def test_ethernet_captures_are_read_as_ethernet(tmp_path):
    eth = b"\x22" * 6 + b"\x33" * 6 + b"\x08\x00" + ipv4(PC, SERVER, 6, tcp(1, 443, 1, 0x18, b"y" * 10))
    p = tmp_path / "capture_e.pcapng"
    p.write_bytes(shb() + idb(1) + epb(1, eth))
    assert pcap.clean(p) == {"relabelled": False, "duplicates": 0}
    r = pcap.analyse(p)
    assert r["wifi"] is None and r["protocols"][0]["name"] == "HTTPS (encrypted)"


# ------------------------------------------------------------------ the engine's capture actions

def test_capture_report_action_analyses_in_the_background_then_reuses_it(monitor, cfg, monkeypatch):  # noqa: F811
    monkeypatch.setattr(pcap, "find_tshark", lambda: None)
    cfg.captures.mkdir(parents=True)
    make_capture(cfg.captures / "capture_2026-11-26_044003.pcapng")
    for bad in ("../secret.pcapng", "capture_nope.pcapng", "snapshot_x.json"):
        with pytest.raises(ActionError):
            monitor.action("capture_report", {"file": bad})
    assert "Analysing" in monitor.action("capture_report", {"file": "capture_2026-11-26_044003.pcapng"})
    for _ in range(100):
        if not monitor.analysis["running"]:
            break
        time.sleep(0.05)
    live = monitor.live()["capture"]
    assert live["report"]["packets"] == 8 and live["captures"][0]["report"] is True
    assert "Report ready" in live["analysis"]["message"]
    monitor.report = None
    assert "Showing" in monitor.action("capture_report", {"file": "capture_2026-11-26_044003.pcapng"})
    assert monitor.report["packets"] == 8


def test_capture_open_opens_only_capture_files(monitor, cfg, monkeypatch):  # noqa: F811
    opened = []
    monkeypatch.setattr(system, "open_path", opened.append)
    cfg.captures.mkdir(parents=True)
    make_capture(cfg.captures / "capture_a.pcapng")
    monitor.action("capture_open", {"file": "capture_a.pcapng"})
    assert opened == [cfg.captures / "capture_a.pcapng"]
    with pytest.raises(ActionError):
        monitor.action("capture_open", {"file": "..\\capture_a.pcapng"})


# ------------------------------------------------------------------ Wi-Fi scans

def test_pinger_marks_samples_taken_during_a_scan():
    p = Pinger("1.1.1.1", ping=lambda ip: 5, gateway_fn=lambda: "192.168.1.1")
    p.gateway = "192.168.1.1"
    p.scan_at = 1000.0
    for now in (1001, 1003, 1005, 1010):
        p.tick(now)
    assert list(p.marks) == [True, True, False, False]
    assert p.summary()["scans"] == [True, True, False, False]


def test_scan_effect_compares_spikes_during_scans_with_the_rest():
    router = [2] * 10 + [120, None, 80, 3, 2] + [2] * 5
    marks = [False] * 10 + [True] * 5 + [False] * 5
    e = scan_effect(router, marks)
    assert e["during"] == {"n": 5, "avg": 51, "spikes": 3} and e["other"] == {"n": 15, "avg": 2, "spikes": 0}
    assert scan_effect(router[:12], marks[:12]) is None  # not enough scan samples yet


def test_scan_modes_change_how_often_windows_is_asked_to_scan(monitor):  # noqa: F811
    calls = []
    monitor.scanner.scan = lambda: calls.append(1)
    monitor.last_scan = 0
    monitor._maybe_scan(100)
    monitor._maybe_scan(103)
    assert len(calls) == 2  # normal: every refresh
    assert "Quiet" in monitor.action("scan_mode", {"mode": "quiet"})
    monitor._maybe_scan(110)
    monitor._maybe_scan(130)
    assert len(calls) == 2 and monitor.net_cache.ttl == 75
    monitor._maybe_scan(140)
    assert len(calls) == 3 and monitor.pinger.scan_at > 0
    monitor.action("scan_mode", {"mode": "paused"})
    monitor._maybe_scan(1000)
    assert len(calls) == 3 and monitor.live()["wifi"]["scan_mode"] == "paused"
    with pytest.raises(ActionError):
        monitor.action("scan_mode", {"mode": "turbo"})


# ------------------------------------------------------------------ access points

def ap(bssid, band, ch, rssi, ssid="Home", radio="802.11ax"):
    return {"ssid": ssid, "bssid": bssid, "band": band, "channel": ch, "rssi": rssi, "signal": 2 * (rssi + 100),
            "radio": radio}


GATEWAY = [ap("4c:a1:b2:da:eb:5b", "6 GHz", 133, -78), ap("4e:a1:b2:d3:eb:5a", "5 GHz", 157, -60),
           ap("4e:a1:b2:cc:eb:59", "2.4 GHz", 11, -59), ap("4e:a1:b2:cc:eb:5f", "2.4 GHz", 11, -59, ssid="<hidden>")]
POD = [ap("d2:33:44:55:f1:a0", "2.4 GHz", 6, -58, radio="802.11ac"),
       ap("d2:33:44:55:f1:a1", "5 GHz", 44, -59, radio="802.11ac")]
OTHERS = [ap("bc:9b:68:aa:00:01", "2.4 GHz", 1, -61, ssid="Neighbour"), ap("22:3e:a4:aa:00:02", "2.4 GHz", 6, -57, ssid="<hidden>")]


def iface(bssid="4c:a1:b2:da:eb:5b", rssi=-70, band="6 GHz"):
    return [{"Name": "Wi-Fi", "connected": True, "SSID": "Home", "AP BSSID": bssid.upper(), "Band": band,
             "Channel": "133", "rssi": rssi}]


def test_radios_group_into_units_with_hidden_networks_and_not_the_neighbours():
    m = mesh.mesh(GATEWAY + POD + OTHERS, iface())
    assert [u["name"] for u in m["units"]] == ["Unit A", "Unit B"]
    pod, gw = m["units"]
    assert {r["bssid"] for r in gw["radios"]} == {n["bssid"] for n in GATEWAY} and gw["current"]
    assert [r["band"] for r in gw["radios"]] == ["2.4 GHz", "5 GHz", "6 GHz", "2.4 GHz"]  # hidden last
    assert gw["radios"][-1]["hidden"] and not pod["current"] and pod["radio_types"] == ["802.11ac"]
    assert mesh.mesh(GATEWAY, []) is None


def test_advice_suggests_the_stronger_band_only_when_the_link_is_weak():
    m = mesh.mesh(GATEWAY + POD, iface(rssi=-70))
    assert len(m["advice"]) == 1 and "5 GHz radio is 18 dB stronger" in m["advice"][0]["text"]
    m = mesh.mesh(GATEWAY + POD, iface(rssi=-60))
    assert m["advice"][0]["level"] == "ok"


def test_advice_points_out_a_much_stronger_unit_on_the_same_band():
    far = [ap("4e:a1:b2:d3:eb:5a", "5 GHz", 157, -80), ap("4e:a1:b2:cc:eb:59", "2.4 GHz", 11, -75)]
    m = mesh.mesh(far + POD, iface("4e:a1:b2:d3:eb:5a", rssi=-79, band="5 GHz"))
    assert any("Unit A is 21 dB stronger on 5 GHz" in a["text"] for a in m["advice"])


def test_connected_radio_missing_from_the_scan_still_shows():
    m = mesh.mesh(POD, iface())
    gw = next(u for u in m["units"] if u["current"])
    assert gw["radios"][0]["bssid"] == "4c:a1:b2:da:eb:5b" and gw["radios"][0]["rssi"] == -70


def test_monitor_logs_each_move_between_access_points(monitor):  # noqa: F811
    m = monitor.live()["wifi"]["mesh"]
    assert m["ssid"] == "HomeNet" and m["switches"][0]["unit"] == "Unit A"
    monitor._log_link(None)
    monitor._log_link(None)
    sw = monitor.live()["wifi"]["mesh"]["switches"]
    assert len(sw) == 2 and sw[0]["bssid"] is None and sw[0]["unit"] is None
