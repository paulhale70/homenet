"""Phone readings kept on the PC (dated CSV logs) and saved on the phone while the PC is out of reach."""

import csv
import json
from datetime import datetime

from test_monitor import monitor  # noqa: F401 - the fake-sourced Monitor fixture
from test_phone import INFO, KEY, Clock, as_phone, lan_server, request  # noqa: F401
from test_phone_launcher import CFG, load_phone_script

from homenet.monitor.phone import PhoneFeed, PhoneLog

NOW = datetime(2026, 11, 27, 15, 0).timestamp()
SCAN = [{"ssid": "HomeNet", "bssid": "AA:BB:CC:11:22:33", "rssi": -50, "frequency_mhz": 5180},
        {"ssid": "Neighbour", "bssid": "08:BB:CC:11:22:44", "rssi": -80, "frequency_mhz": 2437}]


def rows(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_live_readings_are_logged_with_their_scans(tmp_path):
    feed = PhoneFeed(clock=Clock(NOW), log=PhoneLog(tmp_path))
    feed.update({"info": INFO, "scan": SCAN, "sent": NOW - 0.5})
    feed.update({"info": INFO, "sent": NOW + 0.5})
    readings = rows(tmp_path / "phone_2026-11-27.csv")
    assert [r["how"] for r in readings] == ["live", "live"]
    assert readings[0]["rssi_dbm"] == "-55" and readings[0]["ssid"] == "HomeNet" and readings[0]["channel"] == "36"
    assert readings[0]["networks_heard"] == "2" and readings[1]["networks_heard"] == ""
    nets = rows(tmp_path / "phone_networks_2026-11-27.csv")
    assert [(n["ssid"], n["band"], n["channel"]) for n in nets] == [("HomeNet", "5 GHz", "36"), ("Neighbour", "2.4 GHz", "6")]
    snap = feed.snapshot()
    assert snap["logged"] == 2 and snap["log"] == str(tmp_path) and snap["backfilled"] == 0


def test_saved_readings_are_logged_by_the_time_they_were_taken(tmp_path):
    feed = PhoneFeed(clock=Clock(NOW), log=PhoneLog(tmp_path))
    feed.update({"info": INFO, "sent": NOW - 1.0})  # arrived live; the phone may resend it if it missed the answer
    yesterday = NOW - 86400 + 0.25
    saved, skipped = feed.backfill([
        {"info": INFO, "scan": SCAN, "sent": yesterday},
        {"info": {"supplicant_state": "DISCONNECTED", "rssi": -127}, "sent": NOW - 60.5},
        {"info": INFO, "sent": NOW - 1.0},             # already arrived live
        {"info": INFO, "sent": NOW - 40 * 86400.0},    # too old
        {"info": INFO, "sent": NOW + 3600.0},          # phone clock far ahead
        {"info": "junk", "sent": NOW - 30.0},
        "junk",
    ])
    assert (saved, skipped) == (2, 5)
    assert feed.backfill([{"info": INFO, "scan": SCAN, "sent": yesterday}]) == (0, 1)  # a resent batch
    old = rows(tmp_path / "phone_2026-11-26.csv")
    assert len(old) == 1 and old[0]["how"] == "saved on phone" and old[0]["time"].startswith("2026-11-26T15:00")
    assert len(rows(tmp_path / "phone_networks_2026-11-26.csv")) == 2
    today = rows(tmp_path / "phone_2026-11-27.csv")
    assert [(r["how"], r["connected"]) for r in today] == [("live", "True"), ("saved on phone", "False")]
    assert feed.snapshot()["rssi"] == -55  # saved readings never replace the live one
    assert feed.snapshot()["backfilled"] == 2


def test_backfill_endpoint_needs_the_key_and_writes_the_log(lan_server, monitor, cfg):  # noqa: F811
    def send(body, key=KEY):
        return request(lan_server, "POST", "/api/phone/backfill", json.dumps(body),
                       {"X-Homenet-Key": key, "Content-Type": "application/json"})
    import time
    t = time.time() - 120.5
    assert send({"readings": [{"info": INFO, "sent": t}]}, key="WRONG-KEYXX")[0] == 403
    assert send({"readings": "nope"})[0] == 400
    code, _, body = send({"readings": [{"info": INFO, "sent": t}]})
    assert code == 200 and json.loads(body) == {"ok": True, "saved": 1, "skipped": 0}
    logs = list(cfg.phone_logs.glob("phone_*.csv"))
    assert len(logs) == 1 and rows(logs[0])[0]["how"] == "saved on phone"


def test_phone_keeps_readings_and_sends_them_in_batches(tmp_path, monkeypatch):
    phone = load_phone_script()
    monkeypatch.setattr(phone, "BATCH", 3)
    backlog = phone.Backlog(str(tmp_path / "backlog.jsonl"))
    for i in range(7):
        backlog.add({"info": {}, "sent": 1000.0 + i})
    posted = []

    def pc(status):
        def post(cfg, path, body, timeout=8):
            posted.append((path, [r["sent"] for r in body["readings"]]))
            return status, {"saved": len(body["readings"])}
        return post

    monkeypatch.setattr(phone, "post", pc(None))  # PC still out of reach: nothing is lost
    assert phone.send_saved(CFG, backlog) is None and backlog.waiting == 7
    monkeypatch.setattr(phone, "post", pc(200))
    assert phone.send_saved(CFG, backlog) == 3 and backlog.waiting == 4
    assert phone.Backlog(str(tmp_path / "backlog.jsonl")).waiting == 4  # survives a restart of phone.py
    assert phone.send_saved(CFG, backlog) == 3 and phone.send_saved(CFG, backlog) == 1
    assert [p[1] for p in posted[1:]] == [[1000.0, 1001.0, 1002.0], [1003.0, 1004.0, 1005.0], [1006.0]]
    assert posted[0][0] == "/api/phone/backfill"
    assert backlog.waiting == 0 and not (tmp_path / "backlog.jsonl").exists()
    assert phone.send_saved(CFG, backlog) == 0 and len(posted) == 4


def test_phone_backlog_drops_the_oldest_when_full(tmp_path):
    phone = load_phone_script()
    backlog = phone.Backlog(str(tmp_path / "b.jsonl"), limit=2000)
    for i in range(100):
        backlog.add({"info": {}, "sent": float(i)})
    readings, _, _ = backlog.batch()
    assert readings[-1]["sent"] == 99.0 and readings[0]["sent"] > 0
    assert len(readings) == backlog.waiting < 100


def test_what_the_phone_saves_for_later(monkeypatch):
    phone = load_phone_script()
    for status, keep in [(None, True), (500, True), (404, True), (403, False), (400, False)]:
        monkeypatch.setattr(phone, "post", lambda cfg, path, body, timeout=8, s=status: (s, {"message": "m"}))
        ok, _, saved = phone.send(CFG, {"info": {}})
        assert not ok and saved is keep, status
    monkeypatch.setattr(phone, "post", lambda cfg, path, body, timeout=8: (200, {"message": "connected"}))
    assert phone.send(CFG, {"info": {}}) == (True, "connected", False)
