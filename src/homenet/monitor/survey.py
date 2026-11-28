"""Room-by-room Wi-Fi site survey.

Samples are tagged with the current room and saved to JSON after every sample (so closing the page loses nothing
and a later visit can add rooms), then summarised with advice and an HTML report. Each room is measured either by
this PC's Wi-Fi or by a phone running phone.py (see monitor/phone.py); samples record which.
"""

from __future__ import annotations

import html
import json
import os
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from homenet.monitor.floorplan import Plans, heat_svg
from homenet.monitor.wifi import connected, dbm_to_pct

DEFAULT_SAMPLES = 10  # samples per room visit (about 30 s at the default 3 s refresh)
SOURCES = {"pc": "This PC", "phone": "Phone"}
WAITING_FOR_PHONE = ("Waiting for the phone: run 'python phone.py' in Termux on the phone "
                     "(and start homenet with --lan).")
HELD = ("Paused: the phone's signal hasn't changed for a while, which usually means its screen is off and Android "
        "is repeating an old reading. Turn the phone's screen on; recording carries on by itself.")
FROZEN_RUN = 10  # this many identical phone samples in a row in one room: the report says they may be stale


def _position(p) -> bool:
    """A saved room position: {floor, x, y} with x and y between 0 and 1."""
    if not isinstance(p, dict) or not isinstance(p.get("floor"), str):
        return False
    try:
        return all(0 <= float(p[k]) <= 1 and not isinstance(p[k], bool) for k in ("x", "y"))
    except (KeyError, TypeError, ValueError):
        return False


def _frozen(samples: list[dict]) -> int:
    """The longest run of identical phone samples (access point, signal, speed), or 0 if under FROZEN_RUN."""
    best = run = 0
    prev = None
    for s in samples:
        key = (s.get("bssid"), s.get("rssi"), s.get("rx")) if s.get("source") == "phone" and s.get("connected") else None
        run = run + 1 if key is not None and key == prev else (1 if key is not None else 0)
        prev, best = key, max(best, run)
    return best if best >= FROZEN_RUN else 0


def rssi_verdict(dbm: int | None) -> tuple[str, str]:
    """(label, CSS class)."""
    if dbm is None:
        return "no data", "none"
    if dbm >= -60:
        return "Excellent", "great"
    if dbm >= -70:
        return "Good", "good"
    if dbm >= -80:
        return "Weak", "weak"
    return "Very weak", "poor"


def median(values) -> int | None:
    v = sorted(x for x in values if x is not None)
    return v[len(v) // 2] if v else None


def mean(values) -> int | None:
    v = [x for x in values if x is not None]
    return round(sum(v) / len(v)) if v else None


def default_path(folder: Path, when: datetime | None = None) -> Path:
    return folder / f"survey_{(when or datetime.now()):%Y-%m-%d}.json"


def _rate(link: dict, key: str) -> int | None:
    v = link.get(key, "")
    return int(float(v)) if re.fullmatch(r"[\d.]+", v) else None


class Survey:
    def __init__(self, path: Path, target: int = DEFAULT_SAMPLES, plans: Path | None = None):
        """plans: the floor plan folder (default: floorplans/ next to the surveys folder, as in the data folder)."""
        self.path, self.target = Path(path), max(1, target)
        self.report_path = self.path.with_suffix(".html")
        self.plans = Plans(plans if plans is not None else self.path.parent.parent / "floorplans")
        self.data = {"created": datetime.now().isoformat(timespec="seconds"), "rooms": {}}
        if self.path.is_file():
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("rooms"), dict):
                self.data = loaded
        else:
            self.data["plan"] = self._earlier_plan()  # rooms are usually where they were last time
        if not isinstance(self.data.get("plan"), dict):
            self.data["plan"] = {}
        self.current, self.recording, self.session = None, False, 0
        self.source, self.last_phone = "pc", None
        self.message = (f"Loaded {len(self.data['rooms'])} room(s) from an earlier survey. Add another room."
                        if self.data["rooms"] else "Walk to the first room, type its name and press Start.")

    def _earlier_plan(self) -> dict:
        """Room positions from the latest earlier survey in the same folder that has any."""
        for other in sorted(self.path.parent.glob("survey_*.json"), reverse=True):
            if other == self.path:
                continue
            try:
                plan = json.loads(other.read_text(encoding="utf-8")).get("plan")
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(plan, dict) and plan:
                return {k: v for k, v in plan.items() if _position(v)}
        return {}

    def place(self, room: str, floor: str, x, y) -> None:
        """Put a room on a floor plan; x and y are fractions (0-1) of the picture's width and height."""
        room = (room or "").strip()
        if room not in self.data["rooms"]:
            raise ValueError("Record that room first, then place it.")
        if self.plans.get(floor) is None:
            raise ValueError("That floor plan is gone; add it again.")
        pos = {"floor": floor, "x": x, "y": y}
        if not _position(pos):
            raise ValueError("Tap inside the floor plan.")
        self.data["plan"][room] = {"floor": floor, "x": round(float(x), 4), "y": round(float(y), 4)}
        self.save()

    def unplace(self, room: str) -> None:
        if self.data["plan"].pop((room or "").strip(), None) is None:
            raise ValueError("That room isn't on a floor plan.")
        self.save()

    def placed(self, floor: str) -> list[dict]:
        """The rooms on one floor, with their summaries: {room, x, y, avg, cls}."""
        rows = {r["room"]: r for r in self.summaries()}
        out = []
        for room, pos in self.data["plan"].items():
            if _position(pos) and pos["floor"] == floor and room in self.data["rooms"]:
                r = rows.get(room, {})
                out.append({"room": room, "x": pos["x"], "y": pos["y"], "avg": r.get("avg"), "cls": r.get("cls")})
        return out

    def start_room(self, name: str, source: str = "pc") -> None:
        name = (name or "").strip() or self.current
        if not name:
            self.message = "Type a room name first."
            return
        if source not in SOURCES:
            self.message = f"Unknown device to measure with: {source}"
            return
        self.current, self.recording, self.session = name, True, 0
        self.source, self.last_phone = source, None
        self.data["rooms"].setdefault(name, {"samples": []})
        who = " with the phone" if source == "phone" else ""
        self.message = f"Recording {name}{who}: stay put for about {self.target * 3} s."

    def toggle_pause(self) -> None:
        if not self.current:
            self.message = "Start a room first."
            return
        self.recording = not self.recording
        self.message = f"{'Recording' if self.recording else 'Paused'} {self.current}."

    def add_sample(self, ifaces: list[dict], pinger=None, phone=None) -> None:
        """phone: the phone feed's fresh() reading (None when it's quiet), used when this room is measured by it."""
        if not (self.recording and self.current):
            return
        s = {"t": datetime.now().isoformat(timespec="seconds"), "source": self.source}
        if self.source == "phone":
            if phone is None:
                self.message = WAITING_FOR_PHONE
                return
            if phone.get("seq") == self.last_phone:
                return  # nothing new from the phone since the last sample
            self.last_phone = phone.get("seq")
            if phone.get("held"):
                self._drop_held(phone.get("held_since"))
                return
            if self.message == HELD:
                self.message = f"Recording {self.current} with the phone: stay put for about {self.target * 3} s."
            s["connected"] = bool(phone.get("connected"))
            if s["connected"]:
                s.update(ssid=phone.get("ssid"), bssid=phone.get("bssid"), band=phone.get("band"),
                         channel=str(phone["channel"]) if phone.get("channel") is not None else None,
                         rssi=phone.get("rssi"), signal=dbm_to_pct(phone.get("rssi")), rx=phone.get("speed"), tx=None)
            if self.message == WAITING_FOR_PHONE:
                self.message = f"Recording {self.current} with the phone: stay put for about {self.target * 3} s."
        else:
            link = connected(ifaces)
            s["connected"] = bool(link)
            if link:
                s.update(ssid=link.get("SSID"), bssid=link.get("AP BSSID", "").lower(), band=link.get("Band"),
                         channel=link.get("Channel"), rssi=link["rssi"], signal=link["signal"],
                         rx=_rate(link, "Receive rate (Mbps)"), tx=_rate(link, "Transmit rate (Mbps)"))
        if pinger and self.source == "pc":  # the PC's pings say nothing about the room the phone is in
            for name in ("router", "internet"):
                p = pinger.stats(name, last=3)
                s[f"{name}_ms"], s[f"{name}_loss"] = p["avg"], p["loss"]
        self.data["rooms"][self.current]["samples"].append(s)
        self.session += 1
        if self.session >= self.target:
            self.recording = False
            self.message = f"{self.current} done. Walk to the next room and start it (or start {self.current} again for more)."
        self.save()

    def _drop_held(self, since: float | None) -> None:
        """The phone's value froze at `since`: this visit's phone samples from then on were probably stale too."""
        samples = self.data["rooms"][self.current]["samples"]
        cut = datetime.fromtimestamp(since).isoformat(timespec="seconds") if since is not None else None
        dropped = 0
        while (cut and dropped < self.session and samples and samples[-1].get("source") == "phone"
               and samples[-1].get("t", "") >= cut):
            samples.pop()
            dropped += 1
        self.session -= dropped
        self.message = HELD
        if dropped:
            self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def summary(self, name: str) -> dict:
        samples = self.data["rooms"][name]["samples"]
        conn = [s for s in samples if s.get("connected")]
        aps = Counter((s.get("bssid"), s.get("band"), s.get("channel")) for s in conn)
        ap = aps.most_common(1)[0][0] if aps else (None, None, None)
        pings = lambda k: [s.get(k) for s in samples]  # noqa: E731
        avg = mean(s.get("rssi") for s in conn)
        label, cls = rssi_verdict(avg)
        used = {s.get("source", "pc") for s in samples}
        return {
            "device": "Both" if len(used) > 1 else SOURCES.get(used.pop() if used else "pc", "This PC"),
            "room": name, "n": len(samples), "dropped": len(samples) - len(conn),
            "avg": avg, "min": min((s["rssi"] for s in conn if s.get("rssi") is not None), default=None),
            "max": max((s["rssi"] for s in conn if s.get("rssi") is not None), default=None),
            "rx": median(s.get("rx") for s in conn),
            "router_ms": mean(pings("router_ms")), "internet_ms": mean(pings("internet_ms")),
            "loss": max((x for x in pings("internet_loss") + pings("router_loss") if x is not None), default=None),
            "ap": ap[0], "band": ap[1], "channel": ap[2], "aps": len(aps), "verdict": label, "cls": cls,
            "frozen": _frozen(samples),
        }

    def summaries(self) -> list[dict]:
        return [self.summary(name) for name, room in self.data["rooms"].items() if room["samples"]]

    @staticmethod
    def advice(rows: list[dict]) -> list[str]:
        if not rows:
            return ["No rooms recorded yet."]
        weak = [r for r in rows if r["avg"] is not None and r["avg"] < -70]
        poor = [r for r in rows if r["avg"] is not None and r["avg"] < -80]
        drops = [r for r in rows if r["dropped"]]
        lossy = [r for r in rows if (r["loss"] or 0) >= 10 and r not in weak]
        out = []
        if not weak:
            out.append("Coverage is good in every room you tested. No changes needed.")
        else:
            out.append(f"Weak signal in: {', '.join(r['room'] for r in weak)}. Moving the router closer to these rooms "
                       "(central and off the floor) or adding a mesh point / extender halfway between the router and "
                       "them would help most.")
        if poor:
            out.append(f"{', '.join(r['room'] for r in poor)} {'is' if len(poor) == 1 else 'are'} very weak "
                       "(below -80 dBm): expect dropouts there until coverage improves.")
        if drops:
            out.append(f"The Wi-Fi dropped completely while recording in {', '.join(r['room'] for r in drops)}.")
        if lossy:
            out.append(f"{', '.join(r['room'] for r in lossy)} had packet loss despite a decent signal, which usually "
                       "means interference (microwaves, cordless phones, thick walls, neighbours' networks).")
        frozen = [r for r in rows if r.get("frozen")]
        if frozen:
            out.append(f"The phone's signal didn't change at all in {', '.join(r['room'] for r in frozen)}, which "
                       "usually means its screen was off and Android repeated an old reading. Record "
                       f"{'that room' if len(frozen) == 1 else 'those rooms'} again with the screen on.")
        best = max((r for r in rows if r["avg"] is not None), key=lambda r: r["avg"], default=None)
        if best and len(rows) > 1:
            out.append(f"Best spot: {best['room']} ({best['avg']} dBm).")
        return out

    def status(self) -> dict:
        rows = self.summaries()
        return {"file": str(self.path), "report": str(self.report_path) if self.report_path.is_file() else None,
                "current": self.current, "recording": self.recording, "session": self.session, "source": self.source,
                "target": self.target, "message": self.message, "rooms": rows, "advice": self.advice(rows),
                "plan": {k: v for k, v in self.data["plan"].items() if _position(v)}}

    def _plan_cards(self) -> str:
        """A heat map card per floor plan that has rooms on it (the picture is embedded, so the report stands alone)."""
        cards = []
        for floor in self.plans.floors():
            rooms = self.placed(floor["id"])
            if not rooms:
                continue
            svg = heat_svg(floor, rooms, self.plans.data_url(floor))
            cards.append(f'<div class="card"><h2>{html.escape(floor["name"])}</h2>{svg}'
                         '<p class="key">Colours blend the signal measured in nearby rooms and fade out where no room '
                         'was measured. They show the trend, not exact values between rooms.</p></div>')
        return "".join(cards)

    def report_html(self, now: datetime | None = None) -> str:
        rows = self.summaries()
        ssids = Counter(s.get("ssid") for r in self.data["rooms"].values() for s in r["samples"] if s.get("ssid"))
        net = ssids.most_common(1)[0][0] if ssids else "your Wi-Fi"
        fmt = lambda v, unit="": "—" if v is None else f"{v}{unit}"  # noqa: E731
        body = []
        for r in sorted(rows, key=lambda r: -(r["avg"] if r["avg"] is not None else -999)):
            pct = dbm_to_pct(r["avg"]) if r["avg"] is not None else 0
            ap = f"{r['band'] or ''} ch {r['channel'] or '?'} · {r['ap'] or '?'}" + (
                f" (+{r['aps'] - 1} more)" if r["aps"] > 1 else "")
            offline = f" ({r['dropped']} offline)" if r["dropped"] else ""
            stale = (f'<div class="stale">may be stale: {r["frozen"]} identical phone readings</div>'
                     if r.get("frozen") else "")
            body.append(f"""
      <tr>
        <td class="room">{html.escape(r['room'])}{stale}</td>
        <td><span class="chip {r['cls']}">{r['verdict']}</span></td>
        <td class="barcell"><div class="bar"><div class="fill {r['cls']}" style="width:{pct}%"></div></div>
            <span class="num">{fmt(r['avg'], ' dBm')}</span></td>
        <td class="num">{fmt(r['min'])} / {fmt(r['max'])}</td>
        <td class="num">{fmt(r['rx'], ' Mbps')}</td>
        <td class="num">{fmt(r['router_ms'], ' ms')}</td>
        <td class="num">{fmt(r['internet_ms'], ' ms')}</td>
        <td class="num">{fmt(r['loss'], '%')}</td>
        <td class="ap">{html.escape(ap)}</td>
        <td class="num">{r['n']}{offline}</td>
        <td>{html.escape(r['device'])}</td>
      </tr>""")
        advice = "".join(f"<li>{html.escape(a)}</li>" for a in self.advice(rows))
        started = html.escape(str(self.data.get("created", ""))[:16].replace("T", " "))
        return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Wi-Fi Site Survey</title>
<style>
  :root {{ --bg:#f7f7f5; --card:#ffffff; --text:#1d1d1b; --muted:#6b6b66; --line:#e3e3de;
          --great:#1f8a4c; --good:#4caf6e; --weak:#d49a12; --poor:#c8442f; --track:#ecece7; }}
  @media (prefers-color-scheme: dark) {{
    :root {{ --bg:#161615; --card:#1f1f1d; --text:#ecece8; --muted:#9a9a93; --line:#33332f;
            --great:#3fbf75; --good:#7bd39a; --weak:#e6b440; --poor:#e8705c; --track:#2c2c29; }} }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text);
         font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif; padding:32px 16px; }}
  main {{ max-width:1100px; margin:0 auto; }}
  h1 {{ font-size:26px; margin:0 0 4px; }}
  .sub {{ color:var(--muted); margin:0 0 24px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:20px; margin-bottom:20px; }}
  h2 {{ font-size:16px; margin:0 0 12px; }}
  ul {{ margin:0; padding-left:20px; }} li {{ margin:4px 0; }}
  .scroll {{ overflow-x:auto; }}
  table {{ width:100%; border-collapse:collapse; font-size:14px; }}
  th {{ text-align:left; color:var(--muted); font-weight:500; padding:8px; border-bottom:1px solid var(--line); white-space:nowrap; }}
  td {{ padding:10px 8px; border-bottom:1px solid var(--line); vertical-align:middle; }}
  tr:last-child td {{ border-bottom:none; }}
  .room {{ font-weight:600; }}
  .num {{ font-variant-numeric:tabular-nums; white-space:nowrap; }}
  .ap {{ color:var(--muted); font-size:12px; }}
  .chip {{ display:inline-block; padding:2px 10px; border-radius:999px; font-size:12px; font-weight:600; color:#fff; white-space:nowrap; }}
  .chip.great {{ background:var(--great); }} .chip.good {{ background:var(--good); }}
  .chip.weak {{ background:var(--weak); }} .chip.poor {{ background:var(--poor); }} .chip.none {{ background:var(--muted); }}
  .barcell {{ display:flex; align-items:center; gap:10px; min-width:200px; }}
  .bar {{ flex:1; height:10px; background:var(--track); border-radius:5px; overflow:hidden; }}
  .fill {{ height:100%; border-radius:5px; }}
  .fill.great {{ background:var(--great); }} .fill.good {{ background:var(--good); }}
  .fill.weak {{ background:var(--weak); }} .fill.poor {{ background:var(--poor); }}
  .key {{ color:var(--muted); font-size:13px; }}
  .stale {{ color:var(--weak); font-size:12px; font-weight:500; }}
  svg.plan {{ display:block; width:100%; height:auto; border-radius:8px; border:1px solid var(--line); }}
  @media print {{ .card {{ break-inside:avoid; }} }}
</style></head>
<body><main>
  <h1>Wi-Fi site survey</h1>
  <p class="sub">{html.escape(net)} · {len(rows)} room(s) · started {started} ·
     report {(now or datetime.now()):%Y-%m-%d %H:%M}</p>
  <div class="card"><h2>What to do</h2><ul>{advice}</ul></div>
  <div class="card"><h2>Rooms, strongest first</h2><div class="scroll"><table>
    <tr><th>Room</th><th>Verdict</th><th>Average signal</th><th>Worst / best</th><th>Speed</th>
        <th>Router ping</th><th>Internet ping</th><th>Loss</th><th>Access point</th><th>Samples</th><th>Measured by</th></tr>{''.join(body)}
  </table></div></div>
  {self._plan_cards()}
  <p class="key">Signal: -30 to -60 dBm excellent · -60 to -70 good · -70 to -80 weak · below -80 very weak (closer to
  zero is stronger). Speed is the link rate the device reports (Windows or Android), not an internet speed test. Pings
  and loss come from the PC, so they're shown only for rooms the PC measured. Loss is the worst packet loss seen in that room. A phone and a PC can read a few dB
  apart in the same spot, so compare rooms measured by the same device. With its screen off, a phone may repeat an
  old reading: rooms marked "may be stale" should be measured again with the screen on.</p>
</main></body></html>
"""

    def write_report(self) -> Path:
        self.report_path.parent.mkdir(parents=True, exist_ok=True)
        self.report_path.write_text(self.report_html(), encoding="utf-8")
        return self.report_path
