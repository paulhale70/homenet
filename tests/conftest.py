"""Fake scans and a temp data folder, so tests never touch the network, the radio or ~/.homenet."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from homenet import ble as _ble
from homenet.config import Config
from homenet.presence import Sighting

TZ = timezone(timedelta(hours=-8))
REAL_BLE_SCAN = _ble.scan  # saved before the guard below replaces it

T0 = datetime(2026, 11, 2, 8, 0, tzinfo=TZ)

PHONE = "da:a1:19:00:00:01"      # private (locally administered) address, like a modern phone
LAPTOP = "3c:22:fb:00:00:02"     # Apple OUI, globally unique
ROUTER = "f8:bb:bf:00:00:03"     # eero
STRANGER = "00:17:88:00:00:04"   # Philips (Hue)
BEACON = "c4:7c:8d:00:00:05"

NETNEIGHBOR_CSV = '''"IPAddress","LinkLayerAddress","State"
"224.0.0.22","01-00-5E-00-00-16","Permanent"
"192.168.1.255","FF-FF-FF-FF-FF-FF","Permanent"
"192.168.1.1","F8-BB-BF-00-00-03","Reachable"
"192.168.1.23","DA-A1-19-00-00-01","Reachable"
"192.168.1.40","3C-22-FB-00-00-02","Stale"
"192.168.1.77","00-17-88-00-00-04","Delay"
"192.168.1.99","00-00-00-00-00-00","Unreachable"
"172.20.16.5","00-15-5D-00-00-09","Reachable"
'''

ARP_A = """
Interface: 192.168.1.50 --- 0x7
  Internet Address      Physical Address      Type
  192.168.1.1           f8-bb-bf-00-00-03     dynamic
  192.168.1.23          da-a1-19-00-00-01     dynamic
  192.168.1.255         ff-ff-ff-ff-ff-ff     static
  224.0.0.251           01-00-5e-00-00-fb     static

Interface: 172.20.16.1 --- 0x1c
  Internet Address      Physical Address      Type
  172.20.16.5           00-15-5d-00-00-09     dynamic
"""


@pytest.fixture
def cfg(tmp_path):
    return Config.from_env({"HOMENET_HOME": str(tmp_path / "home"), "HOMENET_OUI_DOWNLOAD": "false"})


def lan(mac, ip="192.168.1.10", hostname=None):
    return Sighting("lan", mac, ip=ip, hostname=hostname)


def blue(mac, rssi=-60, name=None):
    return Sighting("ble", mac, rssi=rssi, name=name)


@pytest.fixture(autouse=True)
def never_touch_the_real_world(tmp_path, monkeypatch):
    """Default data folder -> temp folder; no real commands, pings, DNS, downloads or Bluetooth."""
    monkeypatch.setattr("homenet.config.default_home", lambda: tmp_path / "default-home")
    monkeypatch.setattr("homenet.config.legacy_home", lambda: tmp_path / "legacy-home")  # never the real ~\.home-presence
    monkeypatch.delenv("HOMENET_HOME", raising=False)

    def refuse(*a, **k):
        raise AssertionError("a test tried to run a real command, scan or download")

    monkeypatch.setattr("homenet.lan._run", refuse)
    monkeypatch.setattr("homenet.lan._reverse", refuse)
    monkeypatch.setattr("homenet.lan.local_ipv4", lambda: "192.168.1.50")
    monkeypatch.setattr("homenet.ble.scan", refuse)
    monkeypatch.setattr("homenet.oui.download", refuse)
    monkeypatch.setattr("homenet.oui.find_tshark", lambda: None)   # tests opt in to a fake Wireshark
    monkeypatch.setattr("homenet.oui.tshark_manuf", refuse)
    monkeypatch.setattr("homenet.maclookup.fetch", refuse)
    monkeypatch.setattr("homenet.notify.toast", lambda title, body: False)
    monkeypatch.setattr("homenet.autorun._schtasks", refuse)
    monkeypatch.setattr("homenet.monitor.system.run", refuse)        # netsh, pktmon, route, PowerShell
    monkeypatch.setattr("homenet.monitor.system.is_admin", lambda: False)
    monkeypatch.setattr("homenet.monitor.system.pid_alive", lambda pid: False)
    monkeypatch.setattr("homenet.monitor.system.open_path", refuse)
