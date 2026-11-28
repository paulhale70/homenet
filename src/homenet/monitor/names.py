"""Your device names (from homenet's own state.json) and makers (from the offline list) for the live page.

state.json is written by the scheduled presence check, so it's re-read whenever it changes. Read-only here.
"""

from __future__ import annotations

import time
from pathlib import Path

from homenet import oui, store
from homenet.macs import normalize

RECHECK = 10  # seconds between checks for a changed state.json / oui.txt


def parse_names(devices) -> dict[str, dict]:
    """{mac: {name, person}} for named devices with a real MAC, skipping records whose fields aren't text."""
    names = {}
    for d in devices.values() if isinstance(devices, dict) else ():
        if not isinstance(d, dict):
            continue
        name, person, mac = d.get("name"), d.get("person"), normalize(d.get("mac") if isinstance(d.get("mac"), str) else None)
        if not (isinstance(name, str) and name.strip() and mac):
            continue
        names[mac] = {"name": name.strip(),
                      "person": person.strip() if isinstance(person, str) and person.strip() else None}
    return names


class DeviceNames:
    def __init__(self, home: Path):
        self.home = Path(home)
        self.names: dict[str, dict] = {}
        self.vendors = oui.Vendors.load(self.home)
        self.checked, self.mtimes = 0.0, {}
        self.refresh(force=True)

    def _mtime(self, name: str):
        try:
            return (self.home / name).stat().st_mtime
        except OSError:
            return None

    def refresh(self, force: bool = False) -> None:
        if not force and time.time() - self.checked < RECHECK:
            return
        self.checked = time.time()
        m = self._mtime(store.STATE_FILE)
        if m is None:
            self.names = {}
        elif m != self.mtimes.get(store.STATE_FILE):
            try:
                self.names = parse_names(store.load(self.home).get("devices"))
                self.mtimes[store.STATE_FILE] = m
            except RuntimeError:
                pass  # caught mid-write: keep the names we had and try again next time
        m = self._mtime(oui.FULL_FILE)
        if m != self.mtimes.get(oui.FULL_FILE):
            self.vendors = oui.Vendors.load(self.home)
            self.mtimes[oui.FULL_FILE] = m

    def label(self, addr: str | None) -> str | None:
        """'Name (Person)' for a device you named, or None."""
        d = self.names.get(normalize(addr) or "")
        return (d["name"] + (f" ({d['person']})" if d["person"] else "")) if d else None

    def maker(self, addr: str | None, addr_type: str | None = None) -> str | None:
        """Who registered the address's prefix. Bluetooth 'random' addresses (most phones and watches) are never
        looked up: their first half is random, so a match would be a coincidence. Offline only."""
        mac = normalize(addr)
        if addr_type == "random" or not mac or mac in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
            return None
        return self.vendors.lookup(mac, online=False)
