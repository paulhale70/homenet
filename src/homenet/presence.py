"""Turns sightings into device records, Home/Away for people, and unknown-device flags.

Pure functions over the stored state (a dict), so they're easy to test with fake scans.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from homenet.config import Config
from homenet.macs import is_randomized

BLE_FORGET_AFTER = timedelta(days=14)  # unnamed Bluetooth devices not seen for this long are dropped
MAX_UNNAMED_BLE = 2000


@dataclass
class Sighting:
    kind: str                   # "lan" or "ble"
    mac: str                    # normalised aa:bb:cc:dd:ee:ff
    ip: str | None = None
    hostname: str | None = None
    rssi: int | None = None
    name: str | None = None     # Bluetooth advertised name


@dataclass
class Event:
    kind: str      # "arrived", "left", "new_unknown", "flagged"
    subject: str   # person name or device label
    text: str


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def parse_time(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def host_key(hostname: str) -> str:
    return "host:" + hostname.strip().lower()


def short_host(hostname: str | None) -> str | None:
    return hostname.split(".")[0].lower() if hostname else None


def new_device(kind: str, mac: str | None = None, host: str | None = None) -> dict:
    return {
        "kind": kind, "mac": mac, "host": host, "name": None, "person": None, "ignored": False,
        "first_seen": None, "last_seen": None, "sightings": 0, "days_seen": 0, "last_day": None,
        "ip": None, "hostname": None, "vendor": None, "ble_name": None, "rssi": None,
        "randomized": bool(mac and is_randomized(mac)), "flag_notified": False,
        "home": None, "home_since": None,
    }


def label(dev: dict) -> str:
    return (dev.get("name") or dev.get("hostname") or dev.get("ble_name") or dev.get("vendor")
            or dev.get("mac") or dev.get("host") or "device")


def is_flagged(dev: dict, cfg: Config) -> bool:
    return (not dev.get("name") and not dev.get("ignored")
            and dev.get("days_seen", 0) >= cfg.unknown_days
            and dev.get("sightings", 0) >= cfg.unknown_min_sightings)


def _host_rule_for(devices: dict, hostname: str | None) -> str | None:
    if not hostname:
        return None
    full, short = hostname.lower(), short_host(hostname)
    for key, dev in devices.items():
        rule = (dev.get("host") or "").lower()
        if rule and dev.get("name") and rule in (full, short):
            return key
    return None


def _touch(dev: dict, s: Sighting, now: datetime, vendors) -> None:
    today = now.date().isoformat()
    dev["first_seen"] = dev.get("first_seen") or iso(now)
    dev["last_seen"] = iso(now)
    dev["sightings"] = dev.get("sightings", 0) + 1
    if dev.get("last_day") != today:  # a count of separate days, not a log of them
        dev["days_seen"] = dev.get("days_seen", 0) + 1
        dev["last_day"] = today
    if s.kind == "lan":
        dev["ip"] = s.ip or dev.get("ip")
        dev["hostname"] = s.hostname or dev.get("hostname")
    if s.kind == "ble":
        dev["ble_name"] = s.name or dev.get("ble_name")
        dev["rssi"] = s.rssi if dev.get("name") else None  # only named devices keep a signal reading
    if dev.get("host"):
        dev["mac"] = s.mac
        dev["randomized"] = is_randomized(s.mac)
    if vendors is not None and not dev.get("vendor") and dev.get("mac"):
        dev["vendor"] = vendors.lookup(dev["mac"], online=dev.get("kind") != "ble")


def record(state: dict, sightings: list[Sighting], now: datetime, cfg: Config, vendors=None,
           quiet: bool = False) -> list[Event]:
    """Update device records from one poll. quiet=True (the very first poll) doesn't report new devices."""
    devices = state.setdefault("devices", {})
    events: list[Event] = []
    done: set[str] = set()
    for s in sightings:
        key = s.mac
        dev = devices.get(key)
        if s.kind == "lan" and not (dev and dev.get("name")):
            rule = _host_rule_for(devices, s.hostname)
            if rule:  # a device named by its hostname: follow it whatever MAC it uses today
                devices.pop(key, None)
                key, dev = rule, devices[rule]
        if key in done:
            continue
        done.add(key)
        is_new = dev is None
        if is_new:
            dev = devices[key] = new_device(s.kind, mac=s.mac)
        _touch(dev, s, now, vendors)
        if dev.get("name") or dev.get("ignored") or quiet:
            continue
        if is_new and s.kind == "lan":  # new Bluetooth addresses are too common (and rotate) to announce
            events.append(Event("new_unknown", label(dev), f"New device on the network: {describe(dev)}"))
        if is_flagged(dev, cfg) and not dev.get("flag_notified"):
            dev["flag_notified"] = True
            events.append(Event("flagged", label(dev),
                                f"Unknown device keeps showing up ({dev['days_seen']} days): {describe(dev)}"))
    prune(state, now)
    return events


def describe(dev: dict) -> str:
    bits = [label(dev)]
    if dev.get("ip"):
        bits.append(dev["ip"])
    if dev.get("kind") == "ble":
        bits.append("Bluetooth")
    if dev.get("randomized"):
        bits.append("private address")
    elif dev.get("vendor") and dev["vendor"] != bits[0]:
        bits.append(dev["vendor"])
    return ", ".join(bits)


def prune(state: dict, now: datetime) -> None:
    """Keep the Bluetooth count small: forget unnamed BLE devices that haven't been around lately."""
    devices = state.get("devices", {})
    unnamed_ble = []
    for key, dev in list(devices.items()):
        if dev.get("kind") != "ble" or dev.get("name") or dev.get("ignored"):
            continue
        last = parse_time(dev.get("last_seen"))
        if last and now - last > BLE_FORGET_AFTER:
            del devices[key]
        else:
            unnamed_ble.append((dev.get("last_seen") or "", key))
    for _, key in sorted(unnamed_ble)[:max(0, len(unnamed_ble) - MAX_UNNAMED_BLE)]:
        del devices[key]


def _is_home(dev: dict, now: datetime, cfg: Config) -> bool:
    last = parse_time(dev.get("last_seen"))
    return bool(last) and now - last <= timedelta(minutes=cfg.away_minutes)


def update_people(state: dict, now: datetime, cfg: Config) -> list[Event]:
    """Home if any of a person's devices was seen in the last away_minutes. Reports changes, not the first look."""
    devices = state.setdefault("devices", {})
    people_state = state.setdefault("people", {})
    events: list[Event] = []
    owned: dict[str, list[dict]] = {}
    for dev in devices.values():
        if not dev.get("name"):
            continue
        home = _is_home(dev, now, cfg)
        if dev.get("home") != home:
            dev["home_since"] = iso(now) if home else dev.get("last_seen")
            dev["home"] = home
        if dev.get("person"):
            owned.setdefault(dev["person"], []).append(dev)

    for person, devs in owned.items():
        home = any(d["home"] for d in devs)
        seen = [d["last_seen"] for d in devs if d.get("last_seen")]
        since = iso(now) if home else (max(seen) if seen else None)
        prev = people_state.get(person)
        if prev is None or prev.get("home") is None:
            people_state[person] = {"home": home, "since": since}
        elif prev["home"] != home:
            people_state[person] = {"home": home, "since": since}
            events.append(Event("arrived" if home else "left", person,
                                f"{person} {'arrived home' if home else 'left'}"))
    for person in [p for p in people_state if p not in owned]:
        del people_state[person]
    return events


def unknown_devices(state: dict, cfg: Config, include_all: bool = False) -> list[tuple[str, dict]]:
    """Unnamed, not-ignored devices, flagged ones first. Bluetooth ones seen only on one day are hidden unless include_all."""
    def passing(dev: dict) -> bool:
        return dev.get("kind") == "ble" and dev.get("days_seen", 0) < 2

    items = [(k, d) for k, d in state.get("devices", {}).items() if not d.get("name") and not d.get("ignored")]
    items.sort(key=lambda kv: kv[1].get("last_seen") or "", reverse=True)  # newest first, then (stable sort):
    # Hidden ones go last, so the short list is the start of the full list and numbers match in both.
    items.sort(key=lambda kv: (passing(kv[1]), not is_flagged(kv[1], cfg), -kv[1].get("days_seen", 0)))
    return items if include_all else [kv for kv in items if not passing(kv[1])]
