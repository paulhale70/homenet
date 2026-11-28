"""Packet capture of this PC's own traffic with Windows' built-in pktmon, saved as .pcapng for Wireshark.

A normal Wi-Fi card only hands Windows the frames to and from this PC (as Ethernet frames), so this is not monitor
mode: it never sees other devices' traffic or 802.11 management frames. pktmon needs an administrator.

A marker file in %TEMP% records a running capture, so if homenet is killed mid-capture the next start stops pktmon
and converts what was recorded (recover_stale).
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path

from homenet.monitor import system

MARKER = Path(tempfile.gettempdir()) / "homenet_capture.json"
OLD_MARKER = Path(tempfile.gettempdir()) / "rfmon_capture.json"  # left by rfmon before it became part of homenet
DEFAULT_MAX_MB = 512


def pktmon_running() -> bool:
    return "not running" not in system.run(["pktmon", "status"]).lower()


def _clip(text: str, n: int = 160) -> str:
    return " ".join(text.split())[:n]


def recover_stale(markers=(MARKER, OLD_MARKER)) -> str | None:
    """If an earlier homenet (or rfmon) died mid-capture, stop its pktmon session and convert what it recorded.

    Returns a message, or None if there was nothing to recover (or that program is still running)."""
    for marker in markers:
        try:
            m = json.loads(Path(marker).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(m, dict) or system.pid_alive(int(m.get("pid") or 0)):
            continue
        if not system.is_admin():
            return ("An earlier packet capture was left running. Restart homenet as administrator "
                    "to stop it and recover what it recorded.")
        if pktmon_running():
            system.run(["pktmon", "stop"])
        msg = "Cleaned up a capture marker from an earlier run."
        etl, out = m.get("etl") or "", m.get("pcapng") or ""
        if etl and os.path.exists(etl):
            if not out or os.path.exists(out):
                base = os.path.splitext(out or etl)[0]
                out = f"{base}_recovered_{datetime.now():%Y%m%d_%H%M%S}.pcapng"
            system.run(["pktmon", "etl2pcap", etl, "--out", out])
            if os.path.exists(out):
                os.remove(etl)
                msg = f"Recovered an interrupted capture: {out}"
            else:
                msg = f"Stopped an interrupted capture; the raw trace is kept at {etl}"
        try:
            os.remove(marker)
        except OSError:
            pass
        return msg
    return None


class PacketCapture:
    def __init__(self, folder: Path, max_mb: int = DEFAULT_MAX_MB, marker: Path = MARKER):
        self.folder, self.max_mb, self.marker = Path(folder), max_mb, Path(marker)
        self.running, self.started, self.message = False, None, ""
        self.path: Path | None = None
        self.etl: Path | None = None

    def start(self, path: Path | None = None) -> bool:
        if self.running:
            self.message = "Already capturing."
            return False
        if not system.is_admin():
            self.message = "Packet capture needs administrator rights: restart homenet with --admin."
            return False
        if self.marker.exists() or OLD_MARKER.exists():
            self.message = "Another homenet (or rfmon) is already capturing; stop it first."
            return False
        if pktmon_running():
            self.message = "pktmon is already running (not started by homenet); run 'pktmon stop' first."
            return False
        self.path = Path(path) if path else self.folder / f"capture_{datetime.now():%Y-%m-%d_%H%M%S}.pcapng"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.etl = self.path.with_suffix(".etl")
        out = system.run(["pktmon", "start", "--capture", "--comp", "nics", "--pkt-size", "0",
                          "--file-name", str(self.etl), "--file-size", str(self.max_mb)])
        if "error" in out.lower() or not pktmon_running():
            self.message = "pktmon would not start: " + _clip(out)
            return False
        self.marker.write_text(json.dumps({"pid": os.getpid(), "etl": str(self.etl), "pcapng": str(self.path)}),
                               encoding="utf-8")
        self.running, self.started = True, time.time()
        self.message = f"Capturing to {self.path.name}."
        return True

    def stop(self) -> None:
        """Stop pktmon and convert the trace to pcapng (takes a few seconds for a big capture)."""
        if not self.running:
            return
        self.running = False
        system.run(["pktmon", "stop"])
        out = system.run(["pktmon", "etl2pcap", str(self.etl), "--out", str(self.path)], timeout=300)
        if self.path.exists():
            try:
                self.etl.unlink()
            except OSError:
                pass
            self.message = f"Saved {self.path} ({self.path.stat().st_size / 1e6:.1f} MB). Open it in Wireshark."
        else:
            self.message = f"Conversion failed; the raw trace is kept at {self.etl}: " + _clip(out)
        try:
            self.marker.unlink()
        except OSError:
            pass

    def stop_fast(self) -> None:
        """Only seconds left (logoff, shutdown): stop pktmon now and leave the marker, so the next start converts it."""
        if self.running:
            self.running = False
            system.run(["pktmon", "stop"])
            self.marker.write_text(json.dumps({"pid": 0, "etl": str(self.etl), "pcapng": str(self.path)}),
                                   encoding="utf-8")

    def status(self) -> dict:
        size = self.etl.stat().st_size / 1e6 if self.running and self.etl and self.etl.exists() else 0
        return {"running": self.running, "file": str(self.path) if self.path else None,
                "seconds": int(time.time() - self.started) if self.running else 0,
                "raw_mb": round(size, 1), "message": self.message}
