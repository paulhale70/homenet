"""Turns successive samples into events: weak signal, roaming, network change, disconnect, packet loss."""

from __future__ import annotations

import time
from collections import deque
from datetime import datetime
from pathlib import Path

from homenet import notify
from homenet.monitor.wifi import connected

TOAST_GAP = 10  # seconds between notifications of the same kind


class AlertMonitor:
    def __init__(self, threshold: int = -75, toasts: bool = False, log_path: Path | None = None, keep: int = 100):
        self.threshold, self.toasts, self.log_path = threshold, toasts, log_path
        self.events: deque = deque(maxlen=keep)
        self.new: list[dict] = []
        self.prev, self.first, self.weak_count, self.weak = None, True, 0, False
        self.lossy, self.last_toast = {"router": False, "internet": False}, {}

    def emit(self, level: str, kind: str, message: str) -> None:
        e = {"time": datetime.now().isoformat(timespec="seconds"), "level": level, "kind": kind, "message": message}
        self.events.append(e)
        self.new.append(e)
        if self.log_path:
            try:
                self.log_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.log_path, "a", encoding="utf-8") as f:
                    f.write(f"{e['time']}\t{level}\t{kind}\t{message}\n")
            except OSError:
                pass
        if self.toasts and time.time() - self.last_toast.get(kind, 0) > TOAST_GAP:
            self.last_toast[kind] = time.time()
            notify.toast(f"homenet: {kind}", message)

    def update(self, ifaces: list[dict], pinger=None) -> list[dict]:
        """Compare with the previous sample. Returns this sample's new events."""
        self.new = []
        link = connected(ifaces)
        cur = None
        if link:
            cur = {"ssid": link.get("SSID", ""), "bssid": link.get("AP BSSID", "").lower(),
                   "ch": link.get("Channel", "?"), "rssi": link["rssi"]}
        prev = self.prev

        if prev and not cur:
            self.emit("warn", "disconnected", f"Disconnected from {prev['ssid']} (last {prev['rssi']} dBm)")
        elif cur and not prev and not self.first:
            self.emit("info", "connected", f"Connected to {cur['ssid']} ({cur['bssid']}, ch {cur['ch']}, {cur['rssi']} dBm)")
        elif cur and prev and cur["ssid"] != prev["ssid"]:
            self.emit("warn", "network change", f"Switched network {prev['ssid']} → {cur['ssid']} (ch {cur['ch']})")
        elif cur and prev and cur["bssid"] != prev["bssid"]:
            self.emit("info", "roamed", f"Roamed {prev['bssid']} ch {prev['ch']} ({prev['rssi']} dBm) → "
                                        f"{cur['bssid']} ch {cur['ch']} ({cur['rssi']} dBm)")

        if cur and cur["rssi"] is not None:
            self.weak_count = self.weak_count + 1 if cur["rssi"] < self.threshold else 0
            if not self.weak and self.weak_count >= 2:  # two samples in a row, so one blip doesn't alert
                self.weak = True
                self.emit("warn", "weak signal", f"Signal {cur['rssi']} dBm, below {self.threshold} dBm on {cur['ssid']}")
            elif self.weak and cur["rssi"] >= self.threshold + 3:
                self.weak = False
                self.emit("info", "signal recovered", f"Signal back to {cur['rssi']} dBm on {cur['ssid']}")

        if pinger:
            for name in ("router", "internet"):
                s = pinger.stats(name, last=10)
                if s["n"] < 10:
                    continue
                if not self.lossy[name] and s["loss"] >= 30:
                    self.lossy[name] = True
                    where = pinger.gateway if name == "router" else pinger.target
                    self.emit("warn", f"{name} loss", f"{s['loss']}% packet loss to the {name} ({where}) over 10 s")
                elif self.lossy[name] and s["loss"] == 0:
                    self.lossy[name] = False
                    self.emit("info", f"{name} ok", f"Pings to the {name} are back to 0% loss")

        self.prev, self.first = cur, False
        return self.new
