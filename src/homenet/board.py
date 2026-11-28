"""The 'who's around' board: one data shape shared by the terminal view and the web page."""

from __future__ import annotations

from datetime import datetime

from homenet.config import Config
from homenet.presence import is_flagged, label, parse_time, unknown_devices


def when(text: str | None, now: datetime) -> str:
    """'7:42 PM', 'Tue 7:42 PM' or '3 Nov 7:42 PM'."""
    dt = parse_time(text)
    if not dt:
        return "never"
    if dt.tzinfo and now.tzinfo:
        dt = dt.astimezone(now.tzinfo)
    clock = dt.strftime("%I:%M %p").lstrip("0")
    days = (now.date() - dt.date()).days
    if days == 0:
        return clock
    if 0 < days < 7:
        return f"{dt:%a} {clock}"
    return f"{dt.day} {dt:%b} {clock}"


def ago(text: str | None, now: datetime) -> str:
    dt = parse_time(text)
    if not dt:
        return "never"
    minutes = int((now - dt).total_seconds() // 60)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h ago"
    return f"{minutes // 1440} days ago"


def _device_row(key: str, dev: dict, now: datetime, cfg: Config) -> dict:
    return {
        "key": key, "label": label(dev), "name": dev.get("name"), "person": dev.get("person"),
        "kind": dev.get("kind"), "mac": dev.get("mac"), "host": dev.get("host"), "ip": dev.get("ip"),
        "hostname": dev.get("hostname"), "vendor": dev.get("vendor"), "ble_name": dev.get("ble_name"),
        "randomized": bool(dev.get("randomized")), "home": bool(dev.get("home")),
        "since": when(dev.get("home_since"), now), "last_seen": when(dev.get("last_seen"), now),
        "last_seen_ago": ago(dev.get("last_seen"), now), "first_seen": when(dev.get("first_seen"), now),
        "sightings": dev.get("sightings", 0), "days_seen": dev.get("days_seen", 0),
        "flagged": is_flagged(dev, cfg),
    }


def board_data(state: dict, now: datetime, cfg: Config, all_unknown: bool = False) -> dict:
    devices = state.get("devices", {})
    named = [(k, d) for k, d in devices.items() if d.get("name")]
    named.sort(key=lambda kv: ((kv[1].get("person") or "~").lower(), kv[1]["name"].lower()))
    people = []
    for person, info in sorted(state.get("people", {}).items(), key=lambda kv: kv[0].lower()):
        people.append({
            "name": person, "home": bool(info.get("home")), "since": when(info.get("since"), now),
            "devices": [_device_row(k, d, now, cfg) for k, d in named if d.get("person") == person],
        })
    unknown = [_device_row(k, d, now, cfg) for k, d in unknown_devices(state, cfg, include_all=all_unknown)]
    for i, row in enumerate(unknown, 1):
        row["number"] = i
    counts = state.get("last_counts") or {}
    return {
        "now": when(now.isoformat(), now), "last_poll": when(state.get("last_poll"), now),
        "last_poll_ago": ago(state.get("last_poll"), now), "away_minutes": cfg.away_minutes,
        "people": people, "devices": [_device_row(k, d, now, cfg) for k, d in named],
        "unknown": unknown, "flagged": sum(1 for u in unknown if u["flagged"]),
        "counts": {"lan": counts.get("lan", 0), "ble": counts.get("ble", 0)},
        "problems": counts.get("problems") or [],
        "ignored": sum(1 for d in devices.values() if d.get("ignored") and not d.get("name")),
    }


def render_text(data: dict, style=lambda text, **kw: text, unknown_limit: int = 15) -> str:
    """Plain-text board. style is click.style (or a no-op for plain output)."""
    lines = [style("Who's around", bold=True) + f"   last check {data['last_poll']} ({data['last_poll_ago']})"
             + f", {data['counts']['lan']} on the network, {data['counts']['ble']} Bluetooth nearby"]
    for problem in data["problems"]:
        lines.append(style(f"  ! {problem}", fg="yellow"))
    lines.append("")
    if not data["people"]:
        lines.append("  No people yet. Name a device with: python -m homenet add <mac> \"Paul's phone\" --person Paul")
    for p in data["people"]:
        mark = style("HOME", fg="green", bold=True) if p["home"] else style("AWAY", fg="bright_black", bold=True)
        lines.append(f"  {mark}  {p['name']:<16} since {p['since']}")
        for d in p["devices"]:
            dot = style("*", fg="green") if d["home"] else "-"
            lines.append(f"          {dot} {d['name']:<24} seen {d['last_seen_ago']}")
    loose = [d for d in data["devices"] if not d["person"]]
    if loose:
        lines += ["", style("Devices", bold=True)]
        for d in loose:
            state = style("home", fg="green") if d["home"] else "away"
            lines.append(f"  {state:<6} {d['name']:<26} seen {d['last_seen_ago']}")
    lines += ["", style("Unknown devices", bold=True) + (
        f"  ({data['flagged']} flagged: seen on several days)" if data["flagged"] else "")]
    if not data["unknown"]:
        lines.append("  None.")
    for u in data["unknown"][:unknown_limit]:
        flag = style("FLAG", fg="red", bold=True) if u["flagged"] else "    "
        lines.append(f"  {flag} #{u['number']:<3} {unknown_summary(u)}")
    if len(data["unknown"]) > unknown_limit:
        lines.append(f"  ... and {len(data['unknown']) - unknown_limit} more (python -m homenet unknown)")
    return "\n".join(lines)


def unknown_summary(u: dict) -> str:
    what = u["hostname"] or u["ble_name"] or ("private address" if u["randomized"] else u["vendor"]) or "unknown maker"
    where = u["ip"] or ("Bluetooth" if u["kind"] == "ble" else "")
    return (f"{u['mac'] or u['key']}  {what:<28} {where:<15} "
            f"{u['days_seen']} days, {u['sightings']}x, last {u['last_seen_ago']}")
