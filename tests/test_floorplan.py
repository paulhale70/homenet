"""Floor plans: pictures per floor, rooms placed on them, heat maps in the report (issue #3)."""

import base64
import json
import shutil
import struct
import subprocess
import zlib
from datetime import datetime
from pathlib import Path

import urllib.error

import pytest
from test_monitor import monitor  # noqa: F401 - the fake-sourced Monitor fixture
from test_web import post, served, urlopen  # noqa: F401

from homenet.monitor.floorplan import MAX_IMAGE, Plans, decode_upload, heat_cells, heat_svg, image_info
from homenet.monitor.survey import Survey


def png(w=40, h=20):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    raw = b"".join(b"\x00" + b"\xff\xff\xff" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def jpeg(w=300, h=200):
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


def test_pictures_are_recognised_by_their_contents():
    assert image_info(png(40, 20)) == ("png", 40, 20)
    assert image_info(jpeg(300, 200)) == ("jpg", 300, 200)
    for bad in (b"GIF89a....", b"", b"<svg/>", b"\xff\xd8\xff\x00"):
        with pytest.raises(ValueError):
            image_info(bad)
    assert decode_upload("data:image/png;base64," + base64.b64encode(png()).decode()) == png()
    for bad in (None, "", "data:image/png;base64,***"):
        with pytest.raises(ValueError):
            decode_upload(bad)
    with pytest.raises(ValueError, match="MB"):
        decode_upload(base64.b64encode(b"x" * (MAX_IMAGE + 1)).decode())


def test_floors_are_added_listed_served_and_deleted(tmp_path):
    plans = Plans(tmp_path / "floorplans")
    assert plans.floors() == []
    f = plans.add("  Ground floor ", png(40, 20))
    assert f["name"] == "Ground floor" and (f["w"], f["h"], f["type"]) == (40, 20, "png")
    assert plans.image(f["id"]) == (png(40, 20), "image/png") and plans.data_url(f).startswith("data:image/png;base64,")
    assert plans.image("../floors.json") is None and plans.image("nope") is None
    with pytest.raises(ValueError):
        plans.add("Junk", b"not a picture")
    assert plans.delete(f["id"])["name"] == "Ground floor" and plans.floors() == []
    assert not list((tmp_path / "floorplans").glob("*.png"))


def survey_with_rooms(tmp_path, name="survey_2026-11-27.json"):
    s = Survey(tmp_path / "surveys" / name)
    for room, rssi in (("Office", -50), ("Garage", -78)):
        s.data["rooms"][room] = {"samples": [{"source": "pc", "connected": True, "rssi": rssi, "bssid": "aa:bb:cc:00:00:01",
                                              "band": "5 GHz", "channel": "36"}]}
    return s


def test_rooms_are_placed_and_carried_over_to_the_next_survey(tmp_path):
    s = survey_with_rooms(tmp_path)
    floor = s.plans.add("Ground", png(100, 50))
    s.place("Office", floor["id"], 0.2, 0.5)
    for room, fl, x, y in (("Attic", floor["id"], 0.5, 0.5), ("Office", "gone1234", 0.5, 0.5),
                           ("Office", floor["id"], 1.5, 0.5), ("Office", floor["id"], "x", 0.5)):
        with pytest.raises(ValueError):
            s.place(room, fl, x, y)
    assert s.status()["plan"] == {"Office": {"floor": floor["id"], "x": 0.2, "y": 0.5}}
    assert [r["room"] for r in s.placed(floor["id"])] == ["Office"] and s.placed(floor["id"])[0]["cls"] == "great"
    nxt = Survey(tmp_path / "surveys" / "survey_2026-11-28.json")  # a new day: the rooms are where they were
    assert nxt.data["plan"] == s.data["plan"]
    s.unplace("Office")
    with pytest.raises(ValueError):
        s.unplace("Office")
    assert Survey(s.path).data["plan"] == {}  # saved


def test_the_heat_map_fades_away_from_measured_rooms():
    cells = heat_cells([(0.1, 0.5, -50), (0.9, 0.5, -85)], aspect=0.5, grid=20)
    left = [c for c in cells if c[0] == 2 and c[1] == 5][0]
    right = [c for c in cells if c[0] == 17 and c[1] == 5][0]
    assert left[4] == "great" and right[4] == "poor"
    middle = [c for c in cells if c[0] in (9, 10) and c[1] == 5]
    assert not middle  # 0.4 of the width from either room: too far to claim anything
    assert heat_cells([], 1.0) == []
    svg = heat_svg({"name": "G", "w": 100, "h": 50},
                   [{"room": "Office <1>", "x": 0.1, "y": 0.5, "avg": -50, "cls": "great"}], "data:image/png;base64,AA")
    assert svg.startswith("<svg") and "Office &lt;1&gt; -50 dBm" in svg and '<image href="data:image/png' in svg


def test_the_report_has_a_heat_map_per_floor_with_rooms(tmp_path):
    s = survey_with_rooms(tmp_path)
    ground, upstairs = s.plans.add("Ground", png(100, 50)), s.plans.add("Upstairs", png(100, 50))
    s.place("Office", ground["id"], 0.2, 0.5)
    s.place("Garage", ground["id"], 0.8, 0.5)
    report = s.report_html(now=datetime(2026, 11, 27, 18, 0))
    assert report.count('<svg class="plan"') == 1 and ">Ground</h2>" in report and "Upstairs" not in report
    assert "data:image/png;base64," in report  # the picture travels with the report


def get(url):
    try:
        with urlopen(url) as r:
            return r.status, r.headers.get("Content-Type"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, None, b""


def test_plan_actions_and_picture_route(served, monitor):  # noqa: F811
    from homenet.monitor.engine import ActionError
    monitor.cfg.surveys.mkdir(parents=True, exist_ok=True)
    image = "data:image/png;base64," + base64.b64encode(png(40, 20)).decode()
    assert "Added the floor plan Ground" in monitor.action("plan_upload", {"name": "Ground", "image": image})
    floor = monitor.live()["floors"][0]
    assert floor["url"] == f"/plan/{floor['id']}"
    assert get(served + floor["url"]) == (200, "image/png", png(40, 20))
    monitor._survey().data["rooms"]["Hall"] = {"samples": []}
    assert "Placed Hall" in monitor.action("plan_place", {"room": "Hall", "floor": floor["id"], "x": 0.5, "y": 0.5})
    assert monitor.live()["survey"]["plan"]["Hall"]["floor"] == floor["id"]
    with pytest.raises(ActionError):
        monitor.action("plan_upload", {"name": "Bad", "image": "data:image/gif;base64,R0lGODlh"})
    assert "Took Hall off" in monitor.action("plan_unplace", {"room": "Hall"})
    assert "Deleted" in monitor.action("plan_delete", {"floor": floor["id"]}) and monitor.live()["floors"] == []
    assert get(served + floor["url"])[0] == 404


def test_a_large_upload_is_accepted_only_for_floor_plans(served):  # noqa: F811
    big = json.dumps({"name": "G", "image": "A" * 100_000}).encode()
    assert post(served, "snapshot", big)[0] == 413
    code, answer = post(served, "plan_upload", big)
    assert code == 400 and "PNG or JPEG" in answer["message"]  # read in full, then refused as a picture


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_the_page_script_parses():
    """A stray quote once broke the whole page; nothing else would have caught it."""
    script = Path(__file__).resolve().parents[1] / "src" / "homenet" / "static" / "app.js"
    r = subprocess.run(["node", "--check", str(script)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
