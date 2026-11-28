import ipaddress

import pytest

from conftest import ARP_A, BEACON, LAPTOP, NETNEIGHBOR_CSV, PHONE, ROUTER, STRANGER
from homenet import ble, lan, oui
from homenet.macs import is_mac, is_randomized, is_usable, normalize


def test_normalize_accepts_windows_colon_and_cisco_styles():
    assert normalize("DA-A1-19-00-00-01") == PHONE
    assert normalize("da:a1:19:00:00:01") == PHONE
    assert normalize("daa1.1900.0001") == PHONE
    assert normalize("pauls-iphone") is None
    assert not is_mac("12:34")


@pytest.mark.parametrize("mac, random", [
    (PHONE, True),                 # 0xda: bit 1 set
    ("02:00:00:00:00:00", True),
    ("a6:00:00:00:00:00", True),   # iPhone private addresses often start x2/x6/xA/xE
    (LAPTOP, False),
    (ROUTER, False),
    ("00:00:00:00:00:01", False),
])
def test_locally_administered_bit_marks_private_addresses(mac, random):
    assert is_randomized(mac) is random


def test_unusable_addresses():
    assert not is_usable("ff:ff:ff:ff:ff:ff")
    assert not is_usable("01:00:5e:00:00:16")
    assert not is_usable("00:00:00:00:00:00")
    assert is_usable(PHONE)


def test_get_netneighbor_csv_keeps_real_devices_with_states():
    found = {n.mac: n for n in lan.parse_netneighbor_csv(NETNEIGHBOR_CSV)}
    assert set(found) == {ROUTER, PHONE, LAPTOP, STRANGER, "00:15:5d:00:00:09"}
    assert found[PHONE].ip == "192.168.1.23" and found[PHONE].present
    assert found[STRANGER].present          # Delay = recently confirmed
    assert not found[LAPTOP].present        # Stale entries linger for hours: not proof it's here


def test_arp_a_parsing():
    found = {n.mac: n for n in lan.parse_arp_a(ARP_A)}
    assert set(found) == {ROUTER, PHONE, "00:15:5d:00:00:09"}
    assert all(n.present for n in found.values())


def test_read_neighbors_falls_back_to_arp_when_powershell_fails():
    calls = []

    def run(cmd):
        calls.append(cmd[0])
        return "" if cmd[0] == "powershell" else ARP_A

    assert len(lan.read_neighbors(run)) == 3
    assert calls == ["powershell", "arp"]


def test_home_subnet_only_for_private_addresses():
    assert str(lan.home_subnet("192.168.1.50")) == "192.168.1.0/24"
    assert str(lan.home_subnet("10.0.5.9")) == "10.0.5.0/24"
    assert lan.home_subnet("8.8.8.8") is None
    assert lan.home_subnet("169.254.3.4") is None
    assert lan.home_subnet(None) is None


def test_sweep_pings_only_the_local_24_and_refuses_anything_else():
    pinged = []
    n = lan.sweep(ipaddress.IPv4Network("192.168.1.0/24"), own_ip="192.168.1.50", ping=pinged.append)
    assert n == 253 and len(pinged) == 253
    assert "192.168.1.50" not in pinged and "192.168.1.0" not in pinged and "192.168.1.255" not in pinged
    with pytest.raises(ValueError):
        lan.sweep(ipaddress.IPv4Network("192.168.0.0/16"), ping=pinged.append)
    with pytest.raises(ValueError):
        lan.sweep(ipaddress.IPv4Network("8.8.8.0/24"), ping=pinged.append)


def test_ble_keeps_strongest_reading_and_drops_weak_signals():
    adverts = [
        ble.Advert("C4:7C:8D:00:00:05", None, -80),
        ble.Advert("C4:7C:8D:00:00:05", "Flower care", -55),
        ble.Advert("11:22:33:44:55:66", "Neighbour TV", -88),
        ble.Advert("not-an-address", "x", -40),
    ]
    kept = ble.strongest(adverts, min_rssi=-70)
    assert [(a.address, a.name, a.rssi) for a in kept] == [(BEACON, "Flower care", -55)]


def test_ble_scan_without_bleak_degrades(monkeypatch):
    from conftest import REAL_BLE_SCAN
    monkeypatch.setattr("homenet.ble.available", lambda: (False, "needs bleak"))
    assert REAL_BLE_SCAN(1, -70) == ([], "needs bleak")


def test_vendor_lookup_offline_from_bundled_list(cfg):
    vendors = oui.Vendors.load(cfg.home)
    assert vendors.source == "small built-in list"
    assert "Apple" in vendors.lookup(LAPTOP)
    assert vendors.lookup(PHONE) is None  # private address: no maker


def test_manuf_parsing_with_longer_prefixes():
    table = oui.parse("# comment\n00:1B:C5\tIeee\tIEEE Registration\n00:1B:C5:00:00:00/36\tConverging\tConverging Systems\n")
    v = oui.Vendors(table, "test")
    assert v.lookup("00:1b:c5:00:00:99") == "Converging Systems"
    assert v.lookup("00:1b:c5:ff:00:99") == "IEEE Registration"


def test_ensure_full_survives_being_offline_and_waits_before_retrying(cfg, monkeypatch):
    tries = []

    def offline(home):
        tries.append(1)
        raise OSError("no internet")

    monkeypatch.setattr("homenet.oui.download", offline)
    from conftest import T0
    assert oui.ensure_full(cfg.home, T0) is False
    assert oui.ensure_full(cfg.home, T0) is False  # marker: no second attempt this week
    assert len(tries) == 1


def _manuf(n, extra=""):
    return "".join(f"{i >> 16:02X}:{(i >> 8) & 255:02X}:{i & 255:02X}\tM{i}\tMaker {i}\n" for i in range(n)) + extra


def test_ensure_full_refreshes_a_month_old_list_and_keeps_it_when_offline(cfg, monkeypatch):
    import os
    from conftest import T0
    cfg.home.mkdir(parents=True, exist_ok=True)
    full = cfg.home / oui.FULL_FILE
    full.write_text(_manuf(1200), encoding="utf-8")
    fresh = T0.replace(tzinfo=None).timestamp() - 10 * 86400
    os.utime(full, (fresh, fresh))
    tries = []

    def offline(home):
        tries.append(1)
        raise OSError("no internet")

    monkeypatch.setattr("homenet.oui.download", offline)
    assert oui.ensure_full(cfg.home, T0) is True and tries == []  # 10 days old: no refresh
    old = T0.replace(tzinfo=None).timestamp() - 40 * 86400
    os.utime(full, (old, old))
    assert oui.ensure_full(cfg.home, T0) is True and tries == [1]  # 40 days: tried, old list kept
    assert oui.ensure_full(cfg.home, T0) is True and tries == [1]  # not again this week
    assert oui.ensure_full(cfg.home, T0 + oui.RETRY_AFTER) is True and tries == [1, 1]
    assert oui.ensure_full(cfg.home, T0 + 2 * oui.RETRY_AFTER, download_ok=False) and tries == [1, 1]


def test_installed_wireshark_list_is_used_when_newer_and_bigger(cfg, monkeypatch, tmp_path):
    import os
    from conftest import T0
    tshark = tmp_path / "tshark.exe"
    tshark.write_text("")
    runs = []

    def manuf(path):
        runs.append(path)
        return _manuf(1300, "08:BB:CC\tNew\tNew Maker Inc\n")

    monkeypatch.setattr("homenet.oui.find_tshark", lambda: str(tshark))
    monkeypatch.setattr("homenet.oui.tshark_manuf", manuf)
    cfg.home.mkdir(parents=True, exist_ok=True)
    full = cfg.home / oui.FULL_FILE
    full.write_text(_manuf(1200), encoding="utf-8")
    now = T0.replace(tzinfo=None).timestamp()
    os.utime(full, (now - 86400, now - 86400))
    os.utime(tshark, (now, now))  # Wireshark installed after the list was saved

    assert oui.ensure_full(cfg.home, T0, download_ok=False) is True
    assert len(runs) == 1 and oui.count(cfg.home) == 1301
    assert oui.Vendors.load(cfg.home).lookup("08:bb:cc:00:00:01") == "New Maker Inc"
    oui.ensure_full(cfg.home, T0, download_ok=False)
    assert len(runs) == 1  # the saved list is now newer: tshark isn't run again


def test_smaller_wireshark_list_is_ignored_and_only_checked_once(cfg, monkeypatch, tmp_path):
    import os
    from conftest import T0
    tshark = tmp_path / "tshark.exe"
    tshark.write_text("")
    runs = []
    monkeypatch.setattr("homenet.oui.find_tshark", lambda: str(tshark))
    monkeypatch.setattr("homenet.oui.tshark_manuf", lambda p: runs.append(p) or _manuf(1100))
    cfg.home.mkdir(parents=True, exist_ok=True)
    full = cfg.home / oui.FULL_FILE
    full.write_text(_manuf(1200), encoding="utf-8")
    now = T0.replace(tzinfo=None).timestamp()
    os.utime(full, (now - 86400, now - 86400))
    os.utime(tshark, (now, now))

    oui.ensure_full(cfg.home, T0, download_ok=False)
    oui.ensure_full(cfg.home, T0, download_ok=False)
    assert len(runs) == 1 and oui.count(cfg.home) == 1200
    assert oui.from_wireshark(cfg.home, force=True) == 1100  # 'oui update' fallback takes it anyway


def test_ble_drops_placeholder_addresses_but_keeps_random_ones():
    adverts = [ble.Advert("00:00:00:00:00:00", None, -50), ble.Advert("FF:FF:FF:FF:FF:FF", None, -50),
               ble.Advert("55:2E:2E:00:B3:8A", None, -58)]  # 0x55: a random address with the 'multicast' bit set
    assert [a.address for a in ble.strongest(adverts, min_rssi=-70)] == ["55:2e:2e:00:b3:8a"]
