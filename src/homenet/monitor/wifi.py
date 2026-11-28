"""Wi-Fi from netsh: this PC's link, nearby networks and saved profiles. netsh's labels are English only."""

from __future__ import annotations

import re
import sys
import time

from homenet.monitor import system
from homenet.monitor.channels import band_for_channel

KV = re.compile(r"^(\s*)([^:]+?)\s*:\s?(.*)$")
NET_TTL = 30  # seconds a BSSID is kept after it was last seen


def pct_to_dbm(pct: int | None) -> int | None:
    """Windows' signal quality is linear between -100 dBm (0 %) and -50 dBm (100 %)."""
    return round(pct / 2 - 100) if pct is not None else None


def dbm_to_pct(dbm: int | None) -> int:
    return max(0, min(100, 2 * (dbm + 100))) if dbm is not None else 0


def parse_interfaces(text: str) -> list[dict]:
    """`netsh wlan show interfaces` -> one dict per adapter, netsh's own keys plus 'signal' (%) and 'rssi' (dBm)."""
    ifaces, cur = [], None
    for line in text.splitlines():
        m = KV.match(line)
        if not m:
            continue
        key, val = m.group(2).strip(), m.group(3).strip()
        if key == "Name":
            cur = {"Name": val}
            ifaces.append(cur)
        elif cur is not None:
            cur[key] = val
    for i in ifaces:
        sig = i.get("Signal", "").rstrip("%")
        i["signal"] = int(sig) if sig.isdigit() else None
        i["rssi"] = int(i["Rssi"]) if re.fullmatch(r"-?\d+", i.get("Rssi", "")) else pct_to_dbm(i["signal"])
        i["connected"] = i.get("State", "").lower() == "connected"
    return ifaces


def parse_networks(text: str) -> list[dict]:
    """`netsh wlan show networks mode=bssid` -> one dict per BSSID (access point radio)."""
    nets, ssid, auth, cur = [], None, "", None
    for line in text.splitlines():
        m = KV.match(line)
        if not m:
            continue
        key, val = m.group(2).strip(), m.group(3).strip()
        if re.fullmatch(r"SSID \d+", key):
            ssid, auth, cur = val, "", None
        elif key == "Authentication":
            auth = val
        elif re.fullmatch(r"BSSID \d+", key):
            cur = {"ssid": ssid or "<hidden>", "bssid": val.lower(), "auth": auth}
            nets.append(cur)
        elif cur is not None and key in ("Signal", "Radio type", "Band", "Channel"):
            cur[key] = val
    for n in nets:
        sig = n.get("Signal", "0%").rstrip("%")
        n["signal"] = int(sig) if sig.isdigit() else 0
        n["rssi"] = pct_to_dbm(n["signal"])
        n["channel"] = int(n["Channel"]) if n.get("Channel", "").isdigit() else None
        n["band"] = n.get("Band") or band_for_channel(n["channel"])
        n["radio"] = n.get("Radio type", "")
    return nets


def parse_profiles(text: str) -> list[str]:
    return [m.group(1).strip() for m in re.finditer(r"(?:All User|Current User) Profile\s*:\s*(.+)", text)]


def interfaces() -> list[dict]:
    return parse_interfaces(system.run(["netsh", "wlan", "show", "interfaces"]))


def networks() -> list[dict]:
    return parse_networks(system.run(["netsh", "wlan", "show", "networks", "mode=bssid"]))


def profiles() -> list[str]:
    return parse_profiles(system.run(["netsh", "wlan", "show", "profiles"]))


def connected(ifaces: list[dict]) -> dict | None:
    return next((i for i in ifaces if i.get("connected")), None)


class NetCache:
    """Windows empties its BSS list while a scan runs, so each BSSID is kept for NET_TTL seconds to stop the
    list and the channel advice flickering between full and partial results."""

    def __init__(self, ttl: float = NET_TTL):
        self.ttl, self.seen = ttl, {}

    def update(self, nets: list[dict], now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        for n in nets:
            self.seen[n["bssid"]] = dict(n, t=now)
        for k in [k for k, n in self.seen.items() if now - n["t"] > self.ttl]:
            del self.seen[k]
        return [{k: v for k, v in n.items() if k != "t"} for n in self.seen.values()]


class WlanScanner:
    """Calls WlanScan so `netsh wlan show networks` returns fresh results instead of the cached list."""

    def __init__(self):
        self.ok = False
        if sys.platform != "win32":
            return
        import ctypes
        from ctypes import wintypes
        try:
            self.api = ctypes.windll.wlanapi
        except OSError:
            return

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        class IFACE_INFO(ctypes.Structure):
            _fields_ = [("InterfaceGuid", GUID), ("strInterfaceDescription", ctypes.c_wchar * 256),
                        ("isState", ctypes.c_uint)]

        class IFACE_LIST(ctypes.Structure):
            _fields_ = [("dwNumberOfItems", wintypes.DWORD), ("dwIndex", wintypes.DWORD),
                        ("InterfaceInfo", IFACE_INFO * 8)]

        self._ctypes, self._list = ctypes, IFACE_LIST
        self.handle = wintypes.HANDLE()
        ver = wintypes.DWORD()
        self.ok = self.api.WlanOpenHandle(2, None, ctypes.byref(ver), ctypes.byref(self.handle)) == 0

    def scan(self) -> None:
        if not self.ok:
            return
        ctypes = self._ctypes
        plist = ctypes.POINTER(self._list)()
        if self.api.WlanEnumInterfaces(self.handle, None, ctypes.byref(plist)) != 0:
            return
        try:
            for i in range(min(plist.contents.dwNumberOfItems, 8)):
                guid = plist.contents.InterfaceInfo[i].InterfaceGuid
                self.api.WlanScan(self.handle, ctypes.byref(guid), None, None, None)
        finally:
            self.api.WlanFreeMemory(plist)

    def close(self) -> None:
        if self.ok:
            self.api.WlanCloseHandle(self.handle, None)
            self.ok = False
