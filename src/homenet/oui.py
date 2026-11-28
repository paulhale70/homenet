"""Offline vendor names from the first half of a MAC address (the OUI).

A small list of common home-device makers ships with the tool. The checks download Wireshark's full list into the
data folder and refresh it monthly ('python -m homenet oui update' does it now). When Wireshark is installed, its
built-in list is used whenever it's newer and at least as big, which works offline. Being offline is fine.
With HOMENET_MACLOOKUP=true, prefixes the offline list doesn't know are asked of maclookup.app (see maclookup.py).
"""

from __future__ import annotations

import gzip
import io
import subprocess
import urllib.request
from datetime import datetime, timedelta
from importlib import resources
from pathlib import Path

from homenet.macs import is_randomized, normalize

DOWNLOAD_URL = "https://www.wireshark.org/download/automated/data/manuf.gz"
FULL_FILE = "oui.txt"
ATTEMPT_FILE = "oui-download-attempt.txt"
RETRY_AFTER = timedelta(days=7)
REFRESH_AFTER = timedelta(days=30)
WIRESHARK_CHECKED = "oui-wireshark-checked.txt"
MAX_BYTES = 40 * 1024 * 1024


def parse(text: str) -> dict[int, dict[str, str]]:
    """Wireshark manuf format: 'prefix<TAB>short<TAB>long' or 'prefix<TAB>name'. Prefixes may end in /28 or /36."""
    table: dict[int, dict[str, str]] = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("\t") if p.strip()]
        if len(parts) < 2:
            continue
        prefix, vendor = parts[0], parts[-1]
        bits = 24
        if "/" in prefix:
            prefix, _, b = prefix.partition("/")
            try:
                bits = int(b)
            except ValueError:
                continue
        digits = prefix.replace(":", "").replace("-", "").lower()
        need = bits // 4
        if len(digits) < need:
            continue
        table.setdefault(bits, {})[digits[:need]] = vendor
    return table


class Vendors:
    def __init__(self, table: dict[int, dict[str, str]], source: str, online=None):
        self.table, self.source, self.online = table, source, online
        self._bits = sorted(table, reverse=True)  # most specific prefix first

    @classmethod
    def for_config(cls, cfg, now: datetime | None = None) -> "Vendors":
        """The offline list, plus maclookup.app for misses when HOMENET_MACLOOKUP is on."""
        vendors = cls.load(cfg.home)
        if cfg.maclookup:
            from homenet.maclookup import Online
            vendors.online = Online(cfg.home, cfg.maclookup_key, now)
            vendors.source += " + maclookup.app"
        return vendors

    @classmethod
    def load(cls, home: Path) -> "Vendors":
        full = home / FULL_FILE
        if full.is_file():
            try:
                return cls(parse(full.read_text(encoding="utf-8", errors="replace")), "full list")
            except OSError:
                pass
        bundled = resources.files("homenet").joinpath("data/oui_small.tsv").read_text(encoding="utf-8")
        return cls(parse(bundled), "small built-in list")

    def lookup(self, mac: str | None, online: bool = True) -> str | None:
        """online=False for Bluetooth: its random addresses can't be told apart by the address alone (the 'private'
        bit is a Wi-Fi rule), so they're never sent to maclookup.app."""
        mac = normalize(mac)
        if not mac or is_randomized(mac):
            return None  # private addresses are random: the first half means nothing
        digits = mac.replace(":", "")
        for bits in self._bits:
            vendor = self.table[bits].get(digits[:bits // 4])
            if vendor:
                return vendor
        return self.online.lookup(mac) if online and self.online is not None else None


def _save(home: Path, text: str, minimum: int = 1000) -> int:
    """Write a manuf list as the full list if it has at least `minimum` prefixes. Returns the count."""
    count = sum(len(v) for v in parse(text).values())
    if count < max(minimum, 1000):
        raise OSError(f"the vendor list has only {count:,} prefixes, so it wasn't saved")
    home.mkdir(parents=True, exist_ok=True)
    tmp = home / (FULL_FILE + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(home / FULL_FILE)
    return count


def download(home: Path, url: str = DOWNLOAD_URL, timeout: float = 20) -> int:
    """Fetch the full list into the data folder and return how many prefixes it has. Raises OSError when offline."""
    with urllib.request.urlopen(url, timeout=timeout) as response:  # fixed https URL
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise OSError("the vendor list is unexpectedly large, so it wasn't saved")
    if raw[:2] == bytes.fromhex("1f8b"):
        raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read(MAX_BYTES * 4)
    return _save(home, raw.decode("utf-8", errors="replace"))


def count(home: Path) -> int:
    """Prefixes in the saved full list (0 without one)."""
    try:
        return sum(len(v) for v in parse((home / FULL_FILE).read_text(encoding="utf-8", errors="replace")).values())
    except OSError:
        return 0


def find_tshark() -> str | None:
    from homenet.monitor.pcap import find_tshark
    return find_tshark()


def tshark_manuf(tshark: str) -> str:
    """The maker list built into an installed Wireshark ('tshark -G manuf'), UTF-8. '' if it can't run."""
    try:
        r = subprocess.run([tshark, "-G", "manuf"], capture_output=True, encoding="utf-8", errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=60)
        return r.stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def from_wireshark(home: Path, force: bool = False) -> int:
    """Use the installed Wireshark's maker list when it's newer than the saved one and at least as big.

    Cheap when nothing changed: tshark only runs again after Wireshark is installed or updated (or with force).
    Returns the prefixes saved, 0 if nothing changed. Raises OSError when forced and it can't be used."""
    tshark = find_tshark()
    if not tshark:
        if force:
            raise OSError("Wireshark isn't installed")
        return 0
    full, marker = home / FULL_FILE, home / WIRESHARK_CHECKED
    try:
        built = Path(tshark).stat().st_mtime
    except OSError:
        return 0
    stamp = f"{tshark}|{built:.0f}"
    if not force:
        if full.is_file() and full.stat().st_mtime >= built:
            return 0  # the saved list is newer than this Wireshark
        try:
            if marker.read_text(encoding="utf-8").strip() == stamp:
                return 0  # already compared with this Wireshark
        except OSError:
            pass
    try:
        home.mkdir(parents=True, exist_ok=True)
        marker.write_text(stamp, encoding="utf-8")
    except OSError:
        pass
    text = tshark_manuf(tshark)
    try:
        return _save(home, text, minimum=0 if force else count(home))
    except OSError:
        if force:
            raise
        return 0


def _age(path: Path, now: datetime) -> timedelta | None:
    try:
        saved = datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        return None
    return now.replace(tzinfo=None) - saved


def ensure_full(home: Path, now: datetime | None = None, download_ok: bool = True) -> bool:
    """Keep the full list current. Never raises; returns whether a full list is saved.

    1. An installed Wireshark that's newer than the saved list (and knows at least as many makers) replaces it.
    2. A list that's missing or over REFRESH_AFTER old is downloaded again, trying at most weekly while offline.
       If the download fails the old list stays in use."""
    now = now or datetime.now()
    full = home / FULL_FILE
    try:
        from_wireshark(home)
    except Exception:
        pass
    age = _age(full, now)
    if not download_ok or (age is not None and age < REFRESH_AFTER):
        return full.is_file()
    marker = home / ATTEMPT_FILE
    try:
        last = datetime.fromisoformat(marker.read_text(encoding="utf-8").strip())
        if now.replace(tzinfo=None) - last.replace(tzinfo=None) < RETRY_AFTER:
            return full.is_file()
    except (OSError, ValueError):
        pass
    try:
        home.mkdir(parents=True, exist_ok=True)
        marker.write_text(now.isoformat(), encoding="utf-8")
        download(home)
    except Exception:  # offline, blocked, bad file: the saved or small list still works
        pass
    return full.is_file()
