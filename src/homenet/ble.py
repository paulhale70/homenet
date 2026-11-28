"""Passive Bluetooth LE scan: listen to advertisements for a few seconds. Needs the optional 'bleak' package.

Nothing is sent to any device. Weak signals (probably the neighbours) are dropped before anything is kept.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Iterable

from homenet.macs import normalize


@dataclass
class Advert:
    address: str
    name: str | None
    rssi: int


def available() -> tuple[bool, str]:
    try:
        import bleak  # noqa: F401
    except ImportError:
        return False, "Bluetooth LE scanning needs bleak:  pip install -e .[ble]"
    return True, "bleak installed"


def strongest(adverts: Iterable[Advert], min_rssi: int) -> list[Advert]:
    """One entry per address with its strongest signal, keeping only those at or above min_rssi."""
    best: dict[str, Advert] = {}
    for a in adverts:
        mac = normalize(a.address)
        # all-zero / all-FF are placeholders some adapters report, not devices. (No multicast check here:
        # Bluetooth random addresses use those bits for something else, so is_usable() would drop real ones.)
        if not mac or mac in ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff") or a.rssi is None:
            continue
        prev = best.get(mac)
        name = a.name or (prev.name if prev else None)
        if prev is None or a.rssi > prev.rssi:
            best[mac] = Advert(mac, name, a.rssi)
        elif name and not prev.name:
            prev.name = name
    return sorted((a for a in best.values() if a.rssi >= min_rssi), key=lambda a: -a.rssi)


def scan(seconds: float, min_rssi: int) -> tuple[list[Advert], str | None]:
    """Returns (adverts, problem). problem is None when the scan worked."""
    ok, why = available()
    if not ok:
        return [], why
    from bleak import BleakScanner

    heard: list[Advert] = []

    def on_advert(device, adv):
        heard.append(Advert(device.address, adv.local_name or device.name, adv.rssi))

    async def listen():
        async with BleakScanner(on_advert):
            await asyncio.sleep(seconds)

    try:
        asyncio.run(listen())
    except Exception as e:  # no adapter, radio off, permission: carry on without Bluetooth
        return [], f"Bluetooth scan unavailable: {e or type(e).__name__}"
    return strongest(heard, min_rssi), None
