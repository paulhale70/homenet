"""Keeping what the monitor sees: a CSV of every refresh, and snapshots (all the data as JSON, plus a text summary)."""

from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path

from homenet.monitor.wifi import dbm_to_pct


class CsvLog:
    FIELDS = ["time", "kind", "name", "address", "band", "channel", "signal_pct", "rssi_dbm", "extra"]

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        new = not self.path.exists() or self.path.stat().st_size == 0
        self.f = open(self.path, "a", newline="", encoding="utf-8")
        self.w = csv.DictWriter(self.f, fieldnames=self.FIELDS)
        self.rows = 0
        if new:
            self.w.writeheader()

    @staticmethod
    def rows_for(live: dict) -> list[dict]:
        rows = []
        for i in live["wifi"]["interfaces"]:
            if i.get("connected"):
                rows.append(dict(kind="wifi_link", name=i.get("SSID"), address=i.get("AP BSSID"), band=i.get("Band"),
                                 channel=i.get("Channel"), signal_pct=i.get("signal"), rssi_dbm=i.get("rssi"),
                                 extra=f"rx={i.get('Receive rate (Mbps)')} tx={i.get('Transmit rate (Mbps)')}"))
        for n in live["wifi"]["networks"]:
            rows.append(dict(kind="wifi_bss", name=n["ssid"], address=n["bssid"], band=n["band"], channel=n["channel"],
                             signal_pct=n["signal"], rssi_dbm=n["rssi"], extra=n["auth"]))
        for d in live["bluetooth"]["paired"]:
            rows.append(dict(kind="bt_paired", name=d.get("name"), address=d["address"], band=d.get("type"),
                             extra="connected" if d.get("connected") else "idle"))
        for d in live["ble"]["devices"]:
            rows.append(dict(kind="ble_adv", name=d["name"], address=d["address"], rssi_dbm=d["rssi"],
                             signal_pct=dbm_to_pct(d["rssi"]), extra=f"yours={d['yours']}" if d.get("yours") else ""))
        ping = live.get("ping")
        if ping:
            for name in ("router", "internet"):
                s = ping[name]
                if s["n"]:
                    recent = [v for v in s["hist"][-5:]]
                    ok = [v for v in recent if v is not None]
                    avg = round(sum(ok) / len(ok)) if ok else None
                    loss = round(100 * (len(recent) - len(ok)) / len(recent)) if recent else None
                    rows.append(dict(kind="ping", name=name, address=s.get("target"), extra=f"avg_ms={avg} loss={loss}%"))
        for e in live.get("new_events", []):
            rows.append(dict(kind="event", name=e["kind"], extra=f"{e['level']}: {e['message']}"))
        return rows

    def write(self, live: dict) -> None:
        t = live.get("time") or datetime.now().isoformat(timespec="seconds")
        for r in self.rows_for(live):
            r["time"] = t
            self.w.writerow(r)
            self.rows += 1
        self.f.flush()

    def close(self) -> None:
        self.f.close()


def text_summary(live: dict) -> str:
    """A readable plain-text version of a snapshot."""
    L = [f"homenet snapshot {live.get('time', '')}", ""]
    wifi = live["wifi"]
    L.append("Wi-Fi link")
    links = [i for i in wifi["interfaces"] if i.get("connected")]
    if not wifi["interfaces"]:
        L.append("  No Wi-Fi adapter found (or location access is off for netsh).")
    for i in wifi["interfaces"]:
        if not i.get("connected"):
            L.append(f"  {i.get('Name')}: {i.get('State', '?')}")
    for i in links:
        L.append(f"  {i.get('SSID', '')}  {i.get('AP BSSID', '')}  {i.get('Band', '')} ch {i.get('Channel', '?')}  "
                 f"{i.get('signal')}%  {i.get('rssi')} dBm  rx {i.get('Receive rate (Mbps)', '?')} / "
                 f"tx {i.get('Transmit rate (Mbps)', '?')} Mbps")
    ping = live.get("ping")
    if ping:
        L += ["", "Network health (last 60 s)"]
        for name in ("router", "internet"):
            s = ping[name]
            L.append(f"  {name:<9} {s.get('target') or '-':<15} avg {s['avg'] if s['avg'] is not None else '-'} ms  "
                     f"max {s['max'] if s['max'] is not None else '-'} ms  loss {s['loss'] if s['loss'] is not None else '-'}%")
        L.append(f"  {ping['verdict']['text']}")
    L += ["", f"Nearby Wi-Fi ({len(wifi['networks'])})"]
    for n in wifi["networks"]:
        L.append(f"  {n['ssid'][:26]:<26} {n['bssid']}  {n['band']:<7} ch {n['channel'] or '?':>3}  "
                 f"{n['signal']:>3}% {n['rssi']:>4} dBm  {n.get('radio', '')}  {n['auth']}")
    L += ["", "Channel advice"]
    for band, ranked in wifi["advice"]["clearest"].items():
        L.append(f"  {band:<8} clearest: " + ", ".join(
            f"{c['channel']}{' DFS' if c['dfs'] else ''} ({c['score']})" for c in ranked[:4]))
    L += [f"  {a['text']}" for a in wifi["advice"]["yours"]]
    L += ["", "Saved Wi-Fi profiles"]
    L += [f"  {p['state']:<12} {p['name']}" for p in wifi["profiles"]] or ["  none"]
    bt = live["bluetooth"]
    L += ["", f"Bluetooth paired devices ({bt['radio']} {bt['radio_status']})".rstrip()]
    for d in bt["paired"]:
        L.append(f"  {'connected' if d.get('connected') else 'idle':<10} {d.get('name', '')[:28]:<28} "
                 f"{d.get('type', ''):<7} {d['address']}" + (f"  = {d['yours']}" if d.get("yours") else ""))
    ble = live["ble"]
    L += ["", f"Nearby Bluetooth LE ({len(ble['devices'])})"]
    if ble.get("error"):
        L.append(f"  {ble['error']}")
    for d in ble["devices"]:
        L.append(f"  {d['label'][:30]:<30} {d['address']}  {d['rssi']:>4} dBm" + ("  paired" if d.get("paired") else ""))
    L += ["", "Events"]
    L += [f"  {e['time'][11:]}  {e['kind']:<16} {e['message']}" for e in live["events"]] or ["  none"]
    return "\n".join(L) + "\n"


def save_snapshot(live: dict, folder: Path, when: datetime | None = None) -> Path:
    """Writes snapshot_<time>.json (all the data) and snapshot_<time>.txt (a summary). Returns the .json path."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    base = folder / f"snapshot_{(when or datetime.now()):%Y-%m-%d_%H%M%S}"
    data = {k: v for k, v in live.items() if k != "new_events"}
    base.with_suffix(".json").write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
    base.with_suffix(".txt").write_text(text_summary(live), encoding="utf-8")
    return base.with_suffix(".json")
