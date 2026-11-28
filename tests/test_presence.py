from datetime import timedelta

from conftest import BEACON, LAPTOP, PHONE, ROUTER, STRANGER, T0, blue, lan
from homenet import store
from homenet.macs import normalize
from homenet.presence import (MAX_UNNAMED_BLE, host_key, is_flagged, new_device, record, unknown_devices,
                                    update_people)


def name(state, key, name, person=None, **extra):
    dev = state["devices"].setdefault(key, new_device(extra.pop("kind", "lan"), mac=normalize(key),
                                                      host=extra.pop("host", None)))
    dev.update(name=name, person=person, **extra)


def step(state, cfg, when, *sightings):
    events = record(state, list(sightings), when, cfg)
    return events + update_people(state, when, cfg)


def test_arrive_and_leave_only_after_the_away_window(cfg):
    state = store.empty()
    name(state, PHONE, "Paul's phone", "Paul")
    assert step(state, cfg, T0, lan(PHONE)) == []                # first look: no event
    assert state["people"]["Paul"]["home"] is True

    # Phone naps its Wi-Fi for 10 minutes: still home (away after 15)
    assert step(state, cfg, T0 + timedelta(minutes=10)) == []
    assert state["people"]["Paul"]["home"] is True

    events = step(state, cfg, T0 + timedelta(minutes=20))
    assert [(e.kind, e.subject) for e in events] == [("left", "Paul")]
    assert state["people"]["Paul"] == {"home": False, "since": "2026-11-02T08:00:00-08:00"}  # last seen time

    events = step(state, cfg, T0 + timedelta(hours=3), lan(PHONE))
    assert [(e.kind, e.subject) for e in events] == [("arrived", "Paul")]
    assert state["people"]["Paul"]["since"] == "2026-11-02T11:00:00-08:00"


def test_any_device_keeps_a_person_home(cfg):
    state = store.empty()
    name(state, PHONE, "Phone", "Angela")
    name(state, BEACON, "Watch", "Angela", kind="ble")
    step(state, cfg, T0, lan(PHONE), blue(BEACON))
    events = step(state, cfg, T0 + timedelta(minutes=30), blue(BEACON))
    assert events == [] and state["people"]["Angela"]["home"] is True
    assert state["devices"][PHONE]["home"] is False and state["devices"][BEACON]["home"] is True
    assert state["devices"][BEACON]["rssi"] == -60  # named Bluetooth devices keep a reading


def test_unknown_flagged_after_several_separate_days(cfg):
    state = store.empty()
    record(state, [lan(ROUTER)], T0 - timedelta(days=1), cfg, quiet=True)  # an earlier poll existed
    events = record(state, [lan(STRANGER)], T0, cfg)
    assert [e.kind for e in events] == ["new_unknown"]
    for minutes in (5, 10, 15):  # many sightings on one day don't flag it
        assert record(state, [lan(STRANGER)], T0 + timedelta(minutes=minutes), cfg) == []
    assert not is_flagged(state["devices"][STRANGER], cfg)
    assert record(state, [lan(STRANGER)], T0 + timedelta(days=1), cfg) == []
    events = record(state, [lan(STRANGER)], T0 + timedelta(days=3), cfg)
    assert [e.kind for e in events] == ["flagged"]
    dev = state["devices"][STRANGER]
    assert (dev["days_seen"], dev["sightings"]) == (3, 6)
    assert dev["first_seen"].startswith("2026-11-02") and dev["last_seen"].startswith("2026-11-05")
    assert record(state, [lan(STRANGER)], T0 + timedelta(days=4), cfg) == []  # announced once
    assert unknown_devices(state, cfg)[0][0] == STRANGER


def test_thresholds_are_configurable(cfg):
    cfg.unknown_days, cfg.unknown_min_sightings = 2, 2
    state = store.empty()
    record(state, [lan(STRANGER)], T0, cfg, quiet=True)
    events = record(state, [lan(STRANGER)], T0 + timedelta(days=1), cfg)
    assert [e.kind for e in events] == ["flagged"]


def test_first_poll_is_quiet_and_ignored_devices_never_alert(cfg):
    state = store.empty()
    assert record(state, [lan(ROUTER), lan(STRANGER)], T0, cfg, quiet=True) == []
    state["devices"][STRANGER]["ignored"] = True
    for d in range(1, 5):
        assert record(state, [lan(STRANGER)], T0 + timedelta(days=d), cfg) == []
    assert [k for k, _ in unknown_devices(state, cfg)] == [ROUTER]


def test_new_bluetooth_devices_are_counted_not_announced(cfg):
    state = store.empty()
    record(state, [], T0, cfg, quiet=True)
    assert record(state, [blue(BEACON, rssi=-65, name="Tag")], T0 + timedelta(minutes=1), cfg) == []
    dev = state["devices"][BEACON]
    assert dev["sightings"] == 1 and dev["rssi"] is None and dev["ble_name"] == "Tag"
    assert unknown_devices(state, cfg) == []              # one day only: hidden from the short list
    assert len(unknown_devices(state, cfg, include_all=True)) == 1


def test_unnamed_bluetooth_records_are_pruned(cfg):
    state = store.empty()
    record(state, [blue(BEACON)], T0, cfg)
    record(state, [lan(ROUTER)], T0 + timedelta(days=15), cfg)
    assert BEACON not in state["devices"] and ROUTER in state["devices"]
    many = [blue(f"c4:00:00:00:{i // 256:02x}:{i % 256:02x}") for i in range(MAX_UNNAMED_BLE + 5)]
    record(state, many, T0 + timedelta(days=16), cfg)
    assert sum(1 for d in state["devices"].values() if d["kind"] == "ble") == MAX_UNNAMED_BLE


def test_named_by_hostname_follows_a_changing_mac(cfg):
    state = store.empty()
    name(state, host_key("pauls-iphone"), "Paul's phone", "Paul", host="pauls-iphone")
    step(state, cfg, T0, lan(PHONE, hostname="Pauls-iPhone.lan"))
    rotated = "6e:00:00:00:00:07"
    step(state, cfg, T0 + timedelta(days=1), lan(rotated, hostname="pauls-iphone.lan"))
    dev = state["devices"][host_key("pauls-iphone")]
    assert dev["mac"] == rotated and dev["randomized"] and dev["sightings"] == 2
    assert PHONE not in state["devices"] and rotated not in state["devices"]  # no false 'unknown'
    assert state["people"]["Paul"]["home"] is True


def test_vendor_recorded_for_real_addresses_only(cfg):
    from homenet.oui import Vendors
    state = store.empty()
    record(state, [lan(LAPTOP), lan(PHONE)], T0, cfg, Vendors.load(cfg.home), quiet=True)
    assert "Apple" in state["devices"][LAPTOP]["vendor"]
    assert state["devices"][PHONE]["vendor"] is None and state["devices"][PHONE]["randomized"]


def test_people_without_devices_disappear(cfg):
    state = store.empty()
    name(state, PHONE, "Phone", "Paul")
    step(state, cfg, T0, lan(PHONE))
    state["devices"][PHONE]["person"] = None
    update_people(state, T0, cfg)
    assert state["people"] == {}
