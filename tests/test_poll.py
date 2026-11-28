from datetime import timedelta

from conftest import BEACON, NETNEIGHBOR_CSV, PHONE, ROUTER, STRANGER, T0, blue, lan
from homenet import lan as lanmod
from homenet import store
from homenet.oui import Vendors
from homenet.poll import gather_lan, poll


def fake_lan(*sightings, problem=None):
    return lambda state, now: (list(sightings), problem)


def fake_ble(*sightings, problem=None):
    return lambda: (list(sightings), problem)


def test_poll_saves_to_the_configured_folder_only(cfg, tmp_path):
    vendors = Vendors.load(cfg.home)
    result = poll(cfg, T0, lan_fn=fake_lan(lan(ROUTER), lan(PHONE)), ble_fn=fake_ble(blue(BEACON)), vendors=vendors)
    assert result.first_poll and result.events == []
    assert (result.lan_count, result.ble_count) == (2, 1)
    state = store.load(cfg.home)
    assert set(state["devices"]) == {ROUTER, PHONE, BEACON}
    assert state["last_counts"] == {"lan": 2, "ble": 1, "problems": []}
    assert not (tmp_path / "default-home").exists()


def test_failed_scan_does_not_send_everyone_away(cfg):
    vendors = Vendors.load(cfg.home)
    poll(cfg, T0, lan_fn=fake_lan(lan(PHONE), lan(ROUTER)), use_ble=False, vendors=vendors)
    state = store.load(cfg.home)
    state["devices"][PHONE].update(name="Phone", person="Paul")
    store.save(cfg.home, state)
    poll(cfg, T0 + timedelta(minutes=5), lan_fn=fake_lan(lan(PHONE)), use_ble=False, vendors=vendors)

    broken = poll(cfg, T0 + timedelta(hours=1), lan_fn=fake_lan(problem="Couldn't read"),
                  ble_fn=fake_ble(problem="no adapter"), use_ble=True, vendors=vendors)
    assert broken.events == [] and store.load(cfg.home)["people"]["Paul"]["home"] is True
    assert broken.problems == ["Couldn't read", "no adapter"]

    working = poll(cfg, T0 + timedelta(hours=1, minutes=5), lan_fn=fake_lan(lan(ROUTER)), use_ble=False, vendors=vendors)
    assert [e.kind for e in working.events] == ["left"]


def test_new_unknown_after_first_poll_produces_an_event(cfg):
    vendors = Vendors.load(cfg.home)
    poll(cfg, T0, lan_fn=fake_lan(lan(ROUTER)), use_ble=False, vendors=vendors)
    result = poll(cfg, T0 + timedelta(minutes=5), lan_fn=fake_lan(lan(ROUTER), lan(STRANGER)), use_ble=False,
                  vendors=vendors)
    assert [e.kind for e in result.events] == ["new_unknown"]


def test_gather_lan_sweeps_reads_filters_and_resolves(cfg):
    swept, resolved = [], []

    def resolve(ips):
        resolved.append(sorted(ips))
        return {"192.168.1.23": "pauls-iphone.lan"}

    def sweep(net, own_ip=None):
        swept.append((str(net), own_ip))
        return 253

    sightings, n, problem = gather_lan(
        cfg, store.empty(), T0, sweep=True, read=lambda: lanmod.parse_netneighbor_csv(NETNEIGHBOR_CSV),
        own_ip=lambda: "192.168.1.50", do_sweep=sweep, resolve=resolve)
    assert problem is None and n == 253 and swept == [("192.168.1.0/24", "192.168.1.50")]
    # Stale laptop and the Hyper-V 172.20.x neighbour are left out
    assert {s.mac for s in sightings} == {ROUTER, PHONE, STRANGER}
    assert next(s for s in sightings if s.mac == PHONE).hostname == "pauls-iphone.lan"
    assert resolved == [["192.168.1.1", "192.168.1.23", "192.168.1.77"]]


def test_gather_lan_without_sweep_and_with_empty_table(cfg):
    def no_sweep(*a, **k):
        raise AssertionError("should not sweep")

    sightings, n, problem = gather_lan(cfg, store.empty(), T0, sweep=False, read=lambda: [],
                                       own_ip=lambda: "192.168.1.50", do_sweep=no_sweep, resolve=lambda ips: {})
    assert sightings == [] and n == 0 and problem
