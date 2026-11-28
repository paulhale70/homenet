"""A continuous Bluetooth LE listen (bleak) for the live page: who's advertising nearby, with signal history.

Optionally records every raw advertisement to a JSON Lines file (rfmon's --sniff-ble). Listening only: nothing is
sent to any device.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

# Bluetooth SIG company IDs for the most common advertisers, to label nameless BLE devices
COMPANIES = {0x004C: "Apple", 0x0006: "Microsoft", 0x0075: "Samsung", 0x00E0: "Google", 0x0046: "MediaTek",
             0x0087: "Garmin", 0x0157: "Huami", 0x038F: "Xiaomi", 0x02E5: "Espressif", 0x01DA: "Logitech",
             0x0171: "Amazon", 0x0059: "Nordic", 0x0310: "SGL Italia", 0x0499: "Ruuvi", 0x0822: "Tile"}

HISTORY = 20
PLACEHOLDERS = ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff")


def address_type(dev) -> str | None:
    """'public' or 'random', from the Windows advertisement event bleak keeps in dev.details; None if unknown."""
    try:
        args = dev.details.adv or dev.details.scan
        return {0: "public", 1: "random"}.get(int(args.bluetooth_address_type))
    except Exception:  # another bleak version or backend: just don't know
        return None


def advert_record(address: str, name, rssi, tx_power, manufacturer_data: dict, service_uuids, service_data: dict,
                  when: datetime | None = None) -> dict:
    """One advertisement as a JSON-ready dict, payload bytes as hex."""
    return {
        "time": (when or datetime.now()).isoformat(timespec="milliseconds"),
        "address": address.lower(), "name": name, "rssi": rssi, "tx_power": tx_power,
        "manufacturer_data": {f"0x{k:04X}": bytes(v).hex() for k, v in manufacturer_data.items()},
        "manufacturer": [COMPANIES.get(k) for k in manufacturer_data],
        "service_uuids": list(service_uuids or []),
        "service_data": {k: bytes(v).hex() for k, v in service_data.items()},
    }


class BleScanner(threading.Thread):
    """Keeps every device heard in the last `ttl` seconds: address, name, RSSI and its last few readings."""

    def __init__(self, ttl: float = 30):
        super().__init__(daemon=True, name="homenet-ble")
        self.ttl, self.seen, self.lock, self.error = ttl, {}, threading.Lock(), None
        self.stopping = threading.Event()
        self.recording: Path | None = None
        self.record_count = 0
        self._file = None

    # recording raw advertisements --------------------------------------------------------------
    def start_recording(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        f = open(path, "a", encoding="utf-8")
        with self.lock:
            if self._file:
                self._file.close()
            self._file, self.recording, self.record_count = f, path, 0

    def stop_recording(self) -> tuple[Path | None, int]:
        with self.lock:
            path, count = self.recording, self.record_count
            if self._file:
                self._file.close()
            self._file, self.recording = None, None
        return path, count

    # what bleak calls ----------------------------------------------------------------------------
    def heard(self, address: str, name, rssi: int, tx=None, mfr=None, atype=None, record: dict | None = None,
              now: float | None = None) -> None:
        address = address.lower()
        if address in PLACEHOLDERS:
            return
        with self.lock:
            if self._file and record is not None:
                self._file.write(json.dumps(record) + "\n")
                self.record_count += 1
            prev = self.seen.get(address, {})
            hist = prev.get("hist", deque(maxlen=HISTORY))
            hist.append(rssi)
            self.seen[address] = {
                "address": address, "name": name or prev.get("name") or "", "rssi": rssi, "hist": hist,
                "tx": tx, "mfr": mfr, "atype": atype or prev.get("atype"), "t": time.time() if now is None else now,
            }

    def run(self) -> None:
        try:
            from bleak import BleakScanner
        except ImportError:
            self.error = "Live Bluetooth LE needs bleak:  pip install -e .[ble]"
            return

        def on_adv(dev, adv):
            record = None
            if self._file:
                record = advert_record(dev.address, adv.local_name or dev.name, adv.rssi, adv.tx_power,
                                       adv.manufacturer_data, adv.service_uuids, adv.service_data)
            self.heard(dev.address, adv.local_name or dev.name, adv.rssi, adv.tx_power,
                       next(iter(adv.manufacturer_data), None), address_type(dev), record)

        async def main():
            async with BleakScanner(on_adv):
                while not self.stopping.is_set():
                    await asyncio.sleep(0.5)

        try:
            asyncio.run(main())
        except Exception as e:  # radio off, no adapter, etc.
            self.error = f"Bluetooth LE scan unavailable: {e}"

    def stop(self) -> None:
        self.stopping.set()
        self.stop_recording()

    def snapshot(self, now: float | None = None) -> list[dict]:
        """Devices heard within ttl. The history is copied under the lock, so the scan thread can't change it
        while the page is being built."""
        now = time.time() if now is None else now
        with self.lock:
            for k in [k for k, v in self.seen.items() if now - v["t"] > self.ttl]:
                del self.seen[k]
            return [dict(v, hist=list(v["hist"])) for v in self.seen.values()]
