"""MAC address helpers."""

from __future__ import annotations

import re

_HEX12 = re.compile(r"^[0-9a-f]{12}$")


def normalize(text: str | None) -> str | None:
    """'AA-BB-CC-DD-EE-FF', 'aabb.ccdd.eeff' or 'aa:bb:...' -> 'aa:bb:cc:dd:ee:ff'. None if it isn't a MAC."""
    if not text:
        return None
    raw = re.sub(r"[:\-.\s]", "", text.strip().lower())
    if not _HEX12.match(raw):
        return None
    return ":".join(raw[i:i + 2] for i in range(0, 12, 2))


def is_mac(text: str | None) -> bool:
    return normalize(text) is not None


def _first_octet(mac: str) -> int:
    return int(mac[:2], 16)


def is_randomized(mac: str) -> bool:
    """The 'locally administered' bit. It's set on the private, random addresses phones use per network."""
    return bool(_first_octet(mac) & 0x02)


def is_multicast(mac: str) -> bool:
    return bool(_first_octet(mac) & 0x01)


def is_usable(mac: str | None) -> bool:
    """A real single device: not empty, broadcast or multicast."""
    return bool(mac) and mac != "00:00:00:00:00:00" and not is_multicast(mac)
