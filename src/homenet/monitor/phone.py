"""Wi-Fi readings sent by a phone running homenet's phone.py in Termux (Android).

The phone posts what Android reports about its own link (and, every 30 s, the networks it heard). This keeps the
latest reading and a short signal history, and turns frequencies into bands and channels. With a PhoneLog, every
reading is also written to dated CSV files, including readings the phone saved while it couldn't reach the PC and
sends later ("backfill").

With the phone's screen off, Android can keep reporting the last signal it measured instead of a fresh one. Real
readings wobble by a dB or two, so when the signal, link speed and access point stay exactly the same for
HELD_AFTER seconds, readings are marked "held": they may be stale, and the survey doesn't use them.
"""

from __future__ import annotations

import csv
import ipaddress
import re
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

STALE = 15.0          # seconds without a reading before the phone counts as gone
HISTORY = 60
MAX_SCAN = 200
MAX_BACKFILL = 2000   # readings per backfill request
MAX_AGE = 30 * 86400  # saved readings older than this (by the phone's clock) are refused
SEEN = 50_000         # backfilled reading times remembered, so a resent batch isn't logged twice
MAC = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
NO_PERMISSION_BSSID = "02:00:00:00:00:00"  # what Android reports without location permission
# Identical readings for this long count as held. In testing, a phone with its screen on never repeated the same
# signal, speed and access point for more than 30 s (11 readings); with the screen off it did for 40 s to 4 min.
HELD_AFTER = 36.0
HELD_GAP = 15.0       # a gap this long between readings starts the count again


class HeldRun:
    """Tracks a run of identical readings (same access point, signal and link speed), in time order."""

    def __init__(self):
        self.key = None
        self.since: float | None = None
        self.last: float | None = None

    def see(self, t: float, reading: dict) -> bool:
        """True when this reading continues a run that has lasted HELD_AFTER seconds or more."""
        key = (reading["bssid"], reading["rssi"], reading["speed"]) if reading["connected"] else None
        if key is None or key != self.key or self.last is None or not 0 <= t - self.last <= HELD_GAP:
            self.key, self.since = key, t
        self.last = t
        return key is not None and t - self.since >= HELD_AFTER


def band_channel(mhz) -> tuple[str | None, int | None]:
    """2412 -> ('2.4 GHz', 1), 5180 -> ('5 GHz', 36), 5955 -> ('6 GHz', 1)."""
    try:
        f = int(mhz)
    except (TypeError, ValueError):
        return None, None
    if f == 2484:
        return "2.4 GHz", 14
    if 2412 <= f <= 2472:
        return "2.4 GHz", (f - 2407) // 5
    if 5150 <= f <= 5895:
        return "5 GHz", (f - 5000) // 5
    if 5925 <= f <= 7125:
        return "6 GHz", (f - 5950) // 5 if f > 5935 else 2
    return None, None


def _int(v, lo, hi):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = int(v)
    return v if lo <= v <= hi else None


def _ssid(v) -> str | None:
    if not isinstance(v, str):
        return None
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] == '"':
        v = v[1:-1]
    if not v or v == "<unknown ssid>":
        return None
    return "".join(c for c in v if c.isprintable())[:64] or None


def _mac(v) -> str | None:
    v = v.strip().lower() if isinstance(v, str) else ""
    return v if MAC.match(v) and v != NO_PERMISSION_BSSID else None


def parse(body) -> dict:
    """Validate what the phone sent. Raises ValueError for anything that isn't a reading."""
    if not isinstance(body, dict) or not isinstance(body.get("info"), dict):
        raise ValueError("expected {'info': {...}} from termux-wifi-connectioninfo")
    info = body["info"]
    rssi = _int(info.get("rssi"), -127, 0)
    state = str(info.get("supplicant_state") or "")[:32]
    connected = state == "COMPLETED" and rssi is not None and rssi > -127
    band, channel = band_channel(info.get("frequency_mhz"))
    ip = info.get("ip")
    try:
        ip = str(ipaddress.IPv4Address(ip)) if isinstance(ip, str) and ip != "0.0.0.0" else None
    except ValueError:
        ip = None
    reading = {
        "connected": connected, "state": state or None,
        "ssid": _ssid(info.get("ssid")) if connected else None,
        "bssid": _mac(info.get("bssid")) if connected else None,
        "rssi": rssi if connected else None,
        "band": band if connected else None, "channel": channel if connected else None,
        "speed": _int(info.get("link_speed_mbps"), 0, 100000) if connected else None,
        "ip": ip,
        "location_off": connected and str(info.get("bssid", "")).lower() == NO_PERMISSION_BSSID,
    }
    scan = body.get("scan")
    nets = None
    if isinstance(scan, list):
        nets = []
        for n in scan[:MAX_SCAN]:
            if not isinstance(n, dict):
                continue
            r = _int(n.get("rssi"), -127, 0)
            b, ch = band_channel(n.get("frequency_mhz"))
            if r is None or b is None:
                continue
            nets.append({"ssid": _ssid(n.get("ssid")), "bssid": _mac(n.get("bssid")), "rssi": r, "band": b,
                         "channel": ch})
        nets.sort(key=lambda n: -n["rssi"])
    reading["scan"] = nets
    return reading


class PhoneLog:
    """phone_<date>.csv: one row per reading. phone_networks_<date>.csv: one row per access point in each scan.
    Rows go in the file for the day the reading was taken; 'how' says whether it arrived live or was saved on the
    phone and sent later."""

    READINGS = ["time", "how", "connected", "ssid", "bssid", "rssi_dbm", "band", "channel", "speed_mbps", "ip",
                "networks_heard", "held"]
    NETWORKS = ["time", "how", "ssid", "bssid", "rssi_dbm", "band", "channel"]

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.lock = threading.Lock()
        self.rows = 0

    def _append(self, name: str, fields: list[str], rows: list[dict]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / name
        new = not path.exists() or path.stat().st_size == 0
        if not new:  # keep the columns a file already has (one written by an older homenet has no 'held')
            with open(path, newline="", encoding="utf-8") as f:
                header = next(csv.reader(f), None)
            if header:
                fields = header
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            if new:
                w.writeheader()
            w.writerows(rows)

    def write(self, readings: list[tuple[float, dict]], how: str) -> None:
        """readings: (time taken, parsed reading with 'scan')."""
        blank = lambda v: "" if v is None else v  # noqa: E731
        by_day: dict[str, tuple[list, list]] = {}
        for t, r in sorted(readings, key=lambda x: x[0]):
            when = datetime.fromtimestamp(t)
            stamp = when.isoformat(timespec="seconds")
            rows, nets = by_day.setdefault(f"{when:%Y-%m-%d}", ([], []))
            scan = r.get("scan")
            rows.append({"time": stamp, "how": how, "connected": r["connected"], "ssid": blank(r["ssid"]),
                         "bssid": blank(r["bssid"]), "rssi_dbm": blank(r["rssi"]), "band": blank(r["band"]),
                         "channel": blank(r["channel"]), "speed_mbps": blank(r["speed"]), "ip": blank(r["ip"]),
                         "networks_heard": "" if scan is None else len(scan),
                         "held": "yes" if r.get("held") else ""})
            for n in scan or []:
                nets.append({"time": stamp, "how": how, "ssid": blank(n["ssid"]), "bssid": blank(n["bssid"]),
                             "rssi_dbm": n["rssi"], "band": n["band"], "channel": blank(n["channel"])})
        with self.lock:
            for day, (rows, nets) in by_day.items():
                self._append(f"phone_{day}.csv", self.READINGS, rows)
                if nets:
                    self._append(f"phone_networks_{day}.csv", self.NETWORKS, nets)
                self.rows += len(rows)


class PhoneFeed:
    def __init__(self, clock=time.time, log: PhoneLog | None = None):
        self.clock = clock
        self.log = log
        self.backfilled = 0
        self.backfilled_at = 0.0
        self.seen: set = set()
        self.seen_order: deque = deque()
        self.latest: dict | None = None
        self.at = 0.0
        self.seq = 0
        self.hist: deque = deque(maxlen=HISTORY)
        self.nets: list[dict] = []
        self.nets_at = 0.0
        self.run = HeldRun()           # live readings
        self.saved_run = HeldRun()     # readings saved on the phone, in the order they were taken
        self.held_since: float | None = None
        self.lock = threading.Lock()

    def update(self, body) -> dict:
        reading = parse(body)
        now = self.clock()
        with self.lock:
            reading["held"] = self.run.see(now, reading)
            self.held_since = self.run.since if reading["held"] else None
        if self.log:
            try:
                self.log.write([(now, reading)], "live")
            except OSError:
                pass  # a full or locked disk mustn't stop the live view
        reading = dict(reading)
        with self.lock:
            sent = body.get("sent")
            if isinstance(sent, float):  # the PC got it even if the phone missed the answer and saves it to resend
                self._remember(sent)
            scan = reading.pop("scan")
            if scan is not None:
                self.nets, self.nets_at = scan, now
            self.latest, self.at = reading, now
            self.seq += 1
            self.hist.append(reading["rssi"])
        return reading

    def _remember(self, t) -> None:
        """Call with the lock held."""
        if t not in self.seen:
            self.seen.add(t)
            self.seen_order.append(t)
            if len(self.seen_order) > SEEN:
                self.seen.discard(self.seen_order.popleft())

    def backfill(self, bodies) -> tuple[int, int]:
        """Readings the phone saved while it couldn't reach the PC: logged with the phone's own times, never shown
        as live. Returns (saved, skipped): skipped are invalid, too old, from the future or already received."""
        if not isinstance(bodies, list) or len(bodies) > MAX_BACKFILL:
            raise ValueError(f"expected a list of up to {MAX_BACKFILL} readings")
        now = self.clock()
        good, skipped = [], 0
        with self.lock:
            for body in bodies:
                t = body.get("sent") if isinstance(body, dict) else None
                if isinstance(t, bool) or not isinstance(t, (int, float)) or not now - MAX_AGE <= t <= now + 300 \
                        or t in self.seen:
                    skipped += 1
                    continue
                try:
                    good.append((float(t), parse(body)))
                except ValueError:
                    skipped += 1
                    continue
                self._remember(t)
            good.sort(key=lambda g: g[0])
            for t, r in good:
                r["held"] = self.saved_run.see(t, r)
            if good:
                self.backfilled += len(good)
                self.backfilled_at = now
        if good and self.log:
            self.log.write(good, "saved on phone")
        return len(good), skipped

    def fresh(self) -> dict | None:
        """The latest reading with its sequence number, or None if the phone has gone quiet."""
        with self.lock:
            if self.latest is None or self.clock() - self.at > STALE:
                return None
            return dict(self.latest, seq=self.seq, held_since=self.held_since)

    def snapshot(self) -> dict | None:
        with self.lock:
            if self.latest is None:
                return None
            age = self.clock() - self.at
            return dict(self.latest, age=round(age), stale=age > STALE, history=list(self.hist),
                        networks=self.nets[:30], networks_age=round(self.clock() - self.nets_at) if self.nets_at else None,
                        heard=len(self.nets),
                        held_for=round(self.clock() - self.held_since) if self.held_since is not None else None,
                        log=str(self.log.folder) if self.log else None, logged=self.log.rows if self.log else 0,
                        backfilled=self.backfilled,
                        backfilled_age=round(self.clock() - self.backfilled_at) if self.backfilled_at else None)
