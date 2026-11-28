"""The phone's room button: pick a room in a Termux dialog, record it with the phone, show the result (issue #2)."""

import json

from test_monitor import monitor  # noqa: F401 - the fake-sourced Monitor fixture
from test_phone import INFO, KEY, as_phone, lan_server, request  # noqa: F401
from test_phone_launcher import CFG, load_phone_script


def phone_post(server, path, body, key=KEY):
    code, _, data = request(server, "POST", path, json.dumps(body),
                            {"X-Homenet-Key": key, "Content-Type": "application/json"})
    return code, json.loads(data)


def test_room_endpoint_needs_the_key_and_the_phone_feed(lan_server, monitor):  # noqa: F811
    assert phone_post(lan_server, "/api/phone/room", {}, key="WRONG-KEYXX")[0] == 403
    code, state = phone_post(lan_server, "/api/phone/room", {})
    assert code == 200 and state["rooms"] == [] and state["current"] is None and not state["recording"]
    code, state = phone_post(lan_server, "/api/phone/room", {"room": "Kitchen"})
    assert code == 400 and "phone.py" in state["message"]  # the feed isn't sending yet
    assert phone_post(lan_server, "/api/phone/room", {"room": 5})[0] == 400
    assert phone_post(lan_server, "/api/phone", {"info": INFO})[0] == 200
    code, state = phone_post(lan_server, "/api/phone/room", {"room": "  Kitchen  "})
    assert code == 200 and state["current"] == "Kitchen" and state["recording"] and state["source"] == "phone"
    assert state["session"] == 0 and state["target"] == 10 and "Recording Kitchen with the phone" in state["message"]
    monitor.refresh()  # the monitor's loop takes the phone's latest reading as a sample
    code, state = phone_post(lan_server, "/api/phone/room", {})
    assert state["session"] == 1 and state["rooms"] == ["Kitchen"] and state["result"]["avg"] == -55
    assert monitor.survey.data["rooms"]["Kitchen"]["samples"][0]["source"] == "phone"


class FakePC:
    """Answers /api/phone/room the way homenet does, one recorded sample per status check."""

    def __init__(self, rooms=(), feed=True, target=3, frozen=0):
        self.rooms, self.feed, self.target, self.frozen = list(rooms), feed, target, frozen
        self.current, self.session, self.posts = None, 0, []

    def state(self):
        rec = self.current is not None and self.session < self.target
        return {"rooms": self.rooms, "current": self.current, "recording": rec, "source": "phone",
                "session": self.session, "target": self.target, "message": "m",
                "result": {"avg": -61, "verdict": "Good", "n": self.session, "frozen": self.frozen}}

    def post(self, cfg, path, body, timeout=8):
        assert path == "/api/phone/room"
        self.posts.append(body)
        if body.get("room"):
            if not self.feed:
                return 400, {"ok": False, "message": "Waiting for the phone"}
            self.current, self.session = body["room"], 0
            if body["room"] not in self.rooms:
                self.rooms.append(body["room"])
            return 200, dict(self.state(), message=f"Recording {body['room']} with the phone")
        if self.current:
            self.session = min(self.target, self.session + 1)
        return 200, self.state()


def setup(monkeypatch, pc, answers):
    phone = load_phone_script()
    monkeypatch.setattr(phone, "post", pc.post)
    asked, shown = [], []

    def termux(cmd, *args, timeout=20):
        asked.append((cmd, args))
        return answers.pop(0)
    monkeypatch.setattr(phone, "termux", termux)
    monkeypatch.setattr(phone, "notify", shown.append)
    return phone, asked, shown


def test_picking_a_room_records_it_and_shows_the_result(monkeypatch):
    pc = FakePC(rooms=["Office", "Hall, upstairs"])
    phone, asked, shown = setup(monkeypatch, pc, [{"code": -1, "text": "Office", "index": 0}])
    msg = phone.room(CFG, wait=lambda s: None)
    assert asked[0][0] == "termux-dialog" and asked[0][1][0] == "radio"
    assert asked[0][1][-1] == "Office," + phone.NEW_ROOM  # a name with a comma can't be offered in the list
    assert {"room": "Office"} in pc.posts
    assert msg == "Office: -61 dBm, Good (3 readings so far)" and shown == [msg]


def test_a_new_room_is_typed_and_cancelling_does_nothing(monkeypatch):
    pc = FakePC(rooms=["Office"])
    phone, asked, _ = setup(monkeypatch, pc, [{"code": -1, "text": phone_new()}, {"code": -1, "text": " Garage "}])
    assert phone.room(CFG, wait=lambda s: None).startswith("Garage:")
    assert [a[1][0] for a in asked] == ["radio", "text"] and pc.rooms == ["Office", "Garage"]
    pc = FakePC()
    phone, asked, shown = setup(monkeypatch, pc, [{"code": -2, "text": ""}])  # no rooms yet: straight to typing
    assert phone.room(CFG, wait=lambda s: None) is None and [a[1][0] for a in asked] == ["text"]
    assert pc.posts == [{}] and not shown


def phone_new():
    return load_phone_script().NEW_ROOM


def test_the_feed_is_started_when_it_isnt_running(monkeypatch):
    pc = FakePC(feed=False)
    phone, _, _ = setup(monkeypatch, pc, [{"code": -1, "text": "Garden"}])
    started = []
    monkeypatch.setattr(phone, "feed_running", lambda: False)

    def start_feed(me=None):
        started.append(True)
        pc.feed = True
    monkeypatch.setattr(phone, "start_feed", start_feed)
    assert phone.room(CFG, wait=lambda s: None).startswith("Garden:") and started == [True]


def test_a_frozen_room_says_to_record_it_again(monkeypatch):
    phone, _, shown = setup(monkeypatch, FakePC(frozen=10), [{"code": -1, "text": "Hall"}])
    assert "record it again with the screen on" in phone.room(CFG, wait=lambda s: None) and shown


def test_the_pc_out_of_reach_is_reported(monkeypatch):
    phone = load_phone_script()
    monkeypatch.setattr(phone, "post", lambda cfg, path, body, timeout=8: (None, {}))
    assert "Can't reach the PC" in phone.room(CFG, wait=lambda s: None)
