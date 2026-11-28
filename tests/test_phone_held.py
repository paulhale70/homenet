"""Held phone readings: with its screen off, Android can keep repeating the last signal it measured (issue #1)."""

import csv
from datetime import datetime

import homenet.monitor.survey as survey_mod
from test_phone import INFO, Clock

from homenet.monitor.phone import HELD_AFTER, PhoneFeed, PhoneLog
from homenet.monitor.survey import FROZEN_RUN, HELD, Survey

NOW = datetime(2026, 11, 27, 18, 0).timestamp()
PC = [{"Name": "Wi-Fi", "connected": True, "SSID": "HomeNet", "rssi": -40, "signal": 100}]


def send(feed, clock, rssi, speed=433, step=3.0):
    clock.t += step
    return feed.update({"info": dict(INFO, rssi=rssi, link_speed_mbps=speed)})


def test_identical_readings_become_held_after_a_while():
    clock = Clock(NOW)
    feed = PhoneFeed(clock=clock)
    assert not send(feed, clock, -60)["held"]
    for _ in range(int(HELD_AFTER / 3)):
        assert not send(feed, clock, -70)["held"]  # the same value, but not for long enough yet (12 = 33 s)
    assert send(feed, clock, -70)["held"]
    snap = feed.snapshot()
    assert snap["held"] and snap["held_for"] == HELD_AFTER and feed.fresh()["held_since"] == NOW + 6
    assert not send(feed, clock, -71)["held"]  # a real reading moves: fresh again
    assert feed.snapshot()["held_for"] is None and feed.fresh()["held_since"] is None


def test_a_change_in_speed_or_a_gap_starts_the_count_again():
    clock = Clock(NOW)
    feed = PhoneFeed(clock=clock)
    for i in range(30):
        assert not send(feed, clock, -60, speed=400 + i % 2)["held"]  # signal steady, link speed wobbles
    for _ in range(int(HELD_AFTER / 3) - 1):
        send(feed, clock, -62)
    assert not send(feed, clock, -62, step=60)["held"]  # the phone was quiet for a minute in between
    disconnected = feed.update({"info": dict(INFO, supplicant_state="DISCONNECTED")})
    assert not disconnected["held"]


def test_held_readings_are_logged_and_old_logs_keep_their_columns(tmp_path):
    old = tmp_path / "phone_2026-11-27.csv"
    old.write_text(",".join(PhoneLog.READINGS[:-1]) + "\n", encoding="utf-8")  # written by an older homenet
    clock = Clock(NOW)
    feed = PhoneFeed(clock=clock, log=PhoneLog(tmp_path))
    for _ in range(int(HELD_AFTER / 3) + 2):
        send(feed, clock, -70)
    with open(old, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows[0] == PhoneLog.READINGS[:-1] and all(len(r) == len(rows[0]) for r in rows)  # nothing misaligned
    feed = PhoneFeed(clock=Clock(NOW + 86400), log=PhoneLog(tmp_path))  # a new day: a new file with the column
    clock = feed.clock
    for _ in range(int(HELD_AFTER / 3) + 2):
        send(feed, clock, -70)
    with open(tmp_path / "phone_2026-11-28.csv", newline="", encoding="utf-8") as f:
        held = [r["held"] for r in csv.DictReader(f)]
    assert held[:int(HELD_AFTER / 3)] == [""] * int(HELD_AFTER / 3) and held[-1] == "yes"


def test_saved_readings_are_marked_in_the_order_they_were_taken(tmp_path):
    feed = PhoneFeed(clock=Clock(NOW + 600), log=PhoneLog(tmp_path))
    bodies = [{"info": dict(INFO, rssi=-70), "sent": NOW + 3.0 * i} for i in range(20)]
    assert feed.backfill(list(reversed(bodies))) == (20, 0)
    with open(tmp_path / "phone_2026-11-27.csv", newline="", encoding="utf-8") as f:
        held = [r["held"] for r in csv.DictReader(f)]
    assert held.index("yes") == int(HELD_AFTER / 3) and held[-1] == "yes"


class FakeNow(datetime):
    clock = None

    @classmethod
    def now(cls, tz=None):
        return datetime.fromtimestamp(cls.clock())


def test_the_survey_skips_held_readings_and_drops_the_ones_before(tmp_path, monkeypatch):
    clock = Clock(NOW)
    FakeNow.clock = clock
    monkeypatch.setattr(survey_mod, "datetime", FakeNow)
    feed = PhoneFeed(clock=clock)
    s = Survey(tmp_path / "survey_x.json", target=30)
    s.start_room("Garage", "phone")
    for rssi in (-60, -62, -61):
        send(feed, clock, rssi)
        s.add_sample(PC, None, phone=feed.fresh())
    while not feed.fresh() or not feed.fresh()["held"]:  # the screen goes off: the value freezes at -75
        send(feed, clock, -75)
        s.add_sample(PC, None, phone=feed.fresh())
    assert s.message == HELD
    samples = s.data["rooms"]["Garage"]["samples"]
    assert [x["rssi"] for x in samples] == [-60, -62, -61] and s.session == 3  # the frozen ones went too
    assert Survey(s.path).data["rooms"]["Garage"]["samples"] == samples  # and the file agrees
    send(feed, clock, -75)
    s.add_sample(PC, None, phone=feed.fresh())
    assert len(samples) == 3  # still held: still skipped
    send(feed, clock, -66)  # the screen comes back on
    s.add_sample(PC, None, phone=feed.fresh())
    assert [x["rssi"] for x in samples] == [-60, -62, -61, -66] and "Recording Garage" in s.message


def test_the_report_flags_a_room_whose_phone_signal_never_moved(tmp_path):
    s = Survey(tmp_path / "survey_x.json")
    sample = {"source": "phone", "connected": True, "bssid": "aa:bb:cc:11:22:33", "rssi": -70, "rx": 433,
              "band": "5 GHz", "channel": "36"}
    s.data["rooms"]["Hall"] = {"samples": [dict(sample, t=f"2026-11-27T18:00:{i:02d}") for i in range(FROZEN_RUN)]}
    s.data["rooms"]["Kitchen"] = {"samples": [dict(sample, rssi=-60 - i % 2) for i in range(FROZEN_RUN)]}
    rows = {r["room"]: r for r in s.summaries()}
    assert rows["Hall"]["frozen"] == FROZEN_RUN and rows["Kitchen"]["frozen"] == 0
    assert any("didn't change at all in Hall" in a for a in s.advice(list(rows.values())))
    report = s.report_html()
    assert report.count("may be stale:") == 1 and "Hall<div class=\"stale\">" in report
