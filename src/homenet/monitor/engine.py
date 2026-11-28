"""The live monitor: owns the background threads, refreshes every few seconds, and answers the page.

    m = Monitor(cfg); m.start(); ... m.live() ... m.action("snapshot"); m.stop()
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from homenet.monitor import capture as capture_mod
from homenet.monitor import channels, mesh, pcap, records, system, wifi
from homenet.monitor.alerts import AlertMonitor
from homenet.monitor.blescan import COMPANIES, BleScanner
from homenet.monitor.bluetooth import BluetoothPoller
from homenet.monitor.names import DeviceNames
from homenet.monitor.phone import PhoneFeed, PhoneLog
from homenet.monitor.ping import Pinger
from homenet.monitor.floorplan import Plans, decode_upload
from homenet.monitor.survey import SOURCES, WAITING_FOR_PHONE, Survey, default_path

LINK_HISTORY = 60
PROFILES_EVERY = 30
# seconds between the Wi-Fi scans homenet asks Windows for (0 = every refresh, None = never), and how long a scanned
# access point is kept in the list
SCAN_MODES = {"normal": (0.0, wifi.NET_TTL), "quiet": (30.0, 75.0), "paused": (None, 300.0)}
CAPTURE_NAME = re.compile(r"^capture_[\w-]{1,80}\.pcapng$")


class ActionError(Exception):
    """An action the page asked for that can't be done right now; the message is shown to the user."""


class Monitor:
    def __init__(self, cfg, *, scanner=None, bt=None, ble=None, pinger=None, names=None, wifi_source=None,
                 admin=None):
        self.cfg = cfg
        self.scanner = scanner if scanner is not None else wifi.WlanScanner()
        self.bt = bt if bt is not None else BluetoothPoller(every=max(10, cfg.interval * 3))
        self.ble = ble if ble is not None else (BleScanner() if cfg.monitor_ble else None)
        self.pinger = pinger if pinger is not None else (Pinger(cfg.ping_target) if cfg.ping else None)
        self.names = names if names is not None else DeviceNames(cfg.home)
        self.wifi_source = wifi_source or wifi  # anything with interfaces(), networks(), profiles()
        self.admin = system.is_admin() if admin is None else admin
        self.alerts = AlertMonitor(cfg.alert_dbm, cfg.event_toasts, cfg.home / "events.log")
        self.capture = capture_mod.PacketCapture(cfg.captures)
        self.survey: Survey | None = None
        self.plans = Plans(cfg.surveys.parent / "floorplans")  # floor plan pictures, shared by every survey
        self.phone = PhoneFeed(log=PhoneLog(cfg.phone_logs))  # readings from phone.py on an Android phone (web --lan)
        self.csv: records.CsvLog | None = None
        self.lock = threading.RLock()
        self.stopping = threading.Event()
        self.thread: threading.Thread | None = None
        self.notices: deque = deque(maxlen=5)
        self.state = {"ifaces": [], "nets": [], "profiles": [], "link_hist": {}, "new_events": []}
        self.net_cache = wifi.NetCache()
        self.profiles_at = 0.0
        self.scan_mode, self.last_scan = "normal", 0.0
        self.set_scan_mode(cfg.scan_mode if cfg.scan_mode in SCAN_MODES else "normal")
        self.link_log: deque = deque(maxlen=30)  # each time the link moved to another access point
        self.analysis = {"file": None, "running": False, "message": ""}
        self.report: dict | None = None  # the capture report on show
        self.started = datetime.now().isoformat(timespec="seconds")

    # ---------------------------------------------------------------- lifecycle
    def start(self) -> None:
        recovered = capture_mod.recover_stale()
        if recovered:
            self.notice(recovered)
        for t in (self.bt, self.ble, self.pinger):
            if t is not None:
                t.start()
        self._maybe_scan(time.time())
        self.thread = threading.Thread(target=self._loop, daemon=True, name="homenet-monitor")
        self.thread.start()

    def _loop(self) -> None:
        while not self.stopping.is_set():
            t0 = time.time()
            try:
                self.refresh()
            except Exception as e:  # keep monitoring; show what went wrong
                self.notice(f"Refresh failed: {e}")
            self.stopping.wait(max(0.2, self.cfg.interval - (time.time() - t0)))

    def stop(self) -> list[str]:
        """Stop everything; returns what was saved, for the console."""
        self.stopping.set()
        done = []
        for t in (self.bt, self.ble, self.pinger):
            if t is not None and hasattr(t, "stop"):
                t.stop()
        if self.capture.running:
            self.capture.stop()
            done.append(self.capture.message)
        with self.lock:
            if self.csv:
                self.csv.close()
                done.append(f"CSV recording saved to {self.csv.path}")
                self.csv = None
            if self.survey and self.survey.summaries():
                self.survey.save()
                done.append(f"Survey saved to {self.survey.path}; report {self.survey.write_report()}")
        if hasattr(self.scanner, "close"):
            self.scanner.close()
        return done

    def notice(self, text: str) -> None:
        self.notices.append({"time": datetime.now().isoformat(timespec="seconds"), "text": text})

    # ---------------------------------------------------------------- one refresh
    def refresh(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        src = self.wifi_source
        profiles = src.profiles() if now - self.profiles_at > PROFILES_EVERY else None
        ifaces = src.interfaces()
        nets = self.net_cache.update(src.networks(), now)
        with self.lock:
            if profiles is not None:
                self.state["profiles"], self.profiles_at = profiles, now
            self.state["ifaces"], self.state["nets"] = ifaces, nets
            for i in ifaces:
                if i.get("connected") and i.get("rssi") is not None:
                    self.state["link_hist"].setdefault(i["Name"], deque(maxlen=LINK_HISTORY)).append(i["rssi"])
            self._log_link(wifi.connected(ifaces))
            self.names.refresh()
            self.state["new_events"] = self.alerts.update(ifaces, self.pinger)
            if self.survey:
                self.survey.add_sample(ifaces, self.pinger, self.phone.fresh())
            if self.csv:
                self.csv.write(self.live())
        self._maybe_scan(now)  # results land before the next refresh

    def set_scan_mode(self, mode: str) -> None:
        if mode not in SCAN_MODES:
            raise ActionError(f"Unknown scan mode: {mode}")
        self.scan_mode = mode
        self.net_cache.ttl = SCAN_MODES[mode][1]

    def _maybe_scan(self, now: float) -> None:
        every = SCAN_MODES[self.scan_mode][0]
        if every is None or (every and now - self.last_scan < every):
            return
        self.last_scan = now
        if self.pinger is not None:
            self.pinger.scan_at = time.time()  # the pinger marks the samples taken while the radio is scanning
        self.scanner.scan()

    def _log_link(self, link: dict | None) -> None:
        bssid = ((link or {}).get("AP BSSID") or "").lower() or None
        if self.link_log and self.link_log[-1]["bssid"] == bssid:
            return
        link = link or {}
        self.link_log.append({"time": datetime.now().isoformat(timespec="seconds"), "bssid": bssid,
                              "unit": mesh.unit_key(bssid) if bssid else None, "ssid": link.get("SSID"),
                              "band": link.get("Band"), "channel": link.get("Channel"), "rssi": link.get("rssi")})

    # ---------------------------------------------------------------- what the page shows
    def _profiles(self, nets: list[dict], ifaces: list[dict]) -> list[dict]:
        visible: dict[str, int] = {}
        for n in nets:
            visible[n["ssid"]] = max(visible.get(n["ssid"], 0), n["signal"])
        current = {i.get("Profile") for i in ifaces if i.get("connected")}
        out = []
        for p in self.state["profiles"]:
            state = "connected" if p in current else "in range" if p in visible else "out of range"
            out.append({"name": p, "state": state, "signal": visible.get(p)})
        return out

    def _ble_devices(self, paired: set[str]) -> list[dict]:
        if self.ble is None:
            return []
        out = []
        for d in self.ble.snapshot():
            yours = self.names.label(d["address"])
            company = COMPANIES.get(d.get("mfr"))
            # the company ID a device advertises is the most reliable maker; the address prefix comes next, and only
            # for addresses Windows doesn't report as random
            maker = company or self.names.maker(d["address"], d.get("atype"))
            fallback = maker or (f"0x{d['mfr']:04X}" if d.get("mfr") is not None else None)
            out.append({
                "address": d["address"], "name": d.get("name") or None, "rssi": d["rssi"], "hist": d["hist"],
                "tx_power": d.get("tx"), "address_type": d.get("atype"),
                "company_id": f"0x{d['mfr']:04X}" if d.get("mfr") is not None else None, "company": company,
                "maker": maker, "yours": yours, "paired": d["address"] in paired,
                "label": yours or d.get("name") or (f"<{fallback}>" if fallback else "<unnamed>"),
            })
        # your named devices first, so they stay at the top however busy it gets
        out.sort(key=lambda d: (not d["yours"], -d["rssi"]))
        return out

    def _mesh(self, nets, ifaces) -> dict | None:
        m = mesh.mesh(nets, ifaces)
        if m is None:
            return None
        names = {u["key"]: u["name"] for u in m["units"]}
        m["switches"] = [dict(e, unit=names.get(e["unit"], "another unit") if e["bssid"] else None)
                         for e in list(self.link_log)[::-1]]
        return m

    def live(self) -> dict:
        with self.lock:
            ifaces = [dict(i) for i in self.state["ifaces"]]
            nets = sorted((dict(n) for n in self.state["nets"]), key=lambda n: -n["signal"])
            bt = self.bt.snapshot() if self.bt is not None else {"radio": "", "radio_status": "", "devices": [],
                                                                  "ready": True}
            paired = [dict(d, yours=self.names.label(d["address"])) for d in bt["devices"]]
            paired.sort(key=lambda d: (not d.get("connected"), d.get("name") or ""))
            ble_devices = self._ble_devices({d["address"] for d in paired})
            return {
                "time": datetime.now().isoformat(timespec="seconds"),
                "started": self.started,
                "interval": self.cfg.interval,
                "admin": self.admin,
                "wifi": {
                    "interfaces": ifaces,
                    "link_history": {k: list(v) for k, v in self.state["link_hist"].items()},
                    "networks": nets,
                    "usage": channels.usage(nets, ifaces),
                    "advice": channels.advice(nets, ifaces),
                    "profiles": self._profiles(nets, ifaces),
                    "mesh": self._mesh(nets, ifaces),
                    "scan_mode": self.scan_mode,
                },
                "bluetooth": {"radio": bt["radio"], "radio_status": bt["radio_status"], "ready": bt["ready"],
                              "paired": paired},
                "ble": {
                    "enabled": self.ble is not None,
                    "error": self.ble.error if self.ble is not None else None,
                    "devices": ble_devices,
                    "yours": sum(1 for d in ble_devices if d["yours"]),
                    "recording": ({"file": str(self.ble.recording), "count": self.ble.record_count}
                                  if self.ble is not None and self.ble.recording else None),
                },
                "ping": self.pinger.summary() if self.pinger is not None else None,
                "alert_dbm": self.cfg.alert_dbm,
                "events": list(self.alerts.events)[::-1],
                "new_events": list(self.state["new_events"]),
                "survey": self.survey.status() if self.survey else None,
                "floors": [dict(f, url=f"/plan/{f['id']}") for f in self.plans.floors()],
                "phone": self.phone.snapshot(),
                "capture": dict(self.capture.status(), available=self.admin, captures=self.capture_files(),
                                analysis=dict(self.analysis), report=self.report,
                                wireshark=pcap.find_tshark() is not None),
                "csv": {"file": str(self.csv.path), "rows": self.csv.rows} if self.csv else None,
                "notices": list(self.notices)[::-1],
                "files": self.saved_files(),
                "reports": [p.name for p in self.survey_reports()[:10]],
            }

    # ---------------------------------------------------------------- actions from the page
    ACTIONS = ("snapshot", "csv_start", "csv_stop", "ble_record_start", "ble_record_stop", "survey_start",
               "survey_pause", "survey_report", "capture_start", "capture_stop", "capture_report", "capture_open",
               "scan_mode", "open_folder", "plan_upload", "plan_place", "plan_unplace", "plan_delete")

    def action(self, name: str, params: dict | None = None) -> str:
        """Do something the page asked for. Returns a message; raises ActionError when it can't be done."""
        params = params or {}
        if name not in self.ACTIONS:
            raise ActionError(f"Unknown action: {name}")
        if name.startswith("capture_"):
            return self._capture(name, params)  # can take a while; not under the refresh lock
        with self.lock:
            message = getattr(self, "_" + name)(params)
        self.notice(message)
        return message

    def phone_room(self, room: str | None = None) -> dict:
        """For the phone's room button: start recording `room` with the phone (when given), then report the survey's
        state. Raises ActionError when the room can't start (for example, the phone feed isn't running)."""
        with self.lock:
            message = self._survey_start({"room": room, "source": "phone"}) if room else None
            s = self._survey().status()
        if message:
            self.notice(message)
        here = next((r for r in s["rooms"] if r["room"] == s["current"]), None)
        return {"rooms": [r["room"] for r in s["rooms"]], "current": s["current"], "recording": s["recording"],
                "source": s["source"], "session": s["session"], "target": s["target"],
                "message": message or s["message"],
                "result": {k: here[k] for k in ("avg", "verdict", "n", "frozen")} if here else None}

    def _snapshot(self, params) -> str:
        path = records.save_snapshot(self.live(), self.cfg.captures)
        return f"Saved snapshot {path} (all the data) and {path.with_suffix('.txt').name} (a summary)."

    def _csv_start(self, params) -> str:
        if self.csv:
            raise ActionError(f"Already recording to {self.csv.path}.")
        self.csv = records.CsvLog(self.cfg.captures / f"homenet_{datetime.now():%Y-%m-%d}.csv")
        return f"Recording every refresh to {self.csv.path}."

    def _csv_stop(self, params) -> str:
        if not self.csv:
            raise ActionError("Not recording.")
        path, rows = self.csv.path, self.csv.rows
        self.csv.close()
        self.csv = None
        return f"Stopped recording: {rows} rows saved to {path}."

    def _ble_record_start(self, params) -> str:
        if self.ble is None:
            raise ActionError("Bluetooth LE listening is off (HOMENET_MONITOR_BLE=false).")
        if self.ble.recording:
            raise ActionError(f"Already recording to {self.ble.recording}.")
        path = self.cfg.captures / f"ble_{datetime.now():%Y-%m-%d_%H%M%S}.jsonl"
        self.ble.start_recording(path)
        return f"Recording every Bluetooth LE advertisement to {path}."

    def _ble_record_stop(self, params) -> str:
        if self.ble is None or not self.ble.recording:
            raise ActionError("Not recording Bluetooth LE advertisements.")
        path, count = self.ble.stop_recording()
        return f"Saved {count} Bluetooth LE advertisements to {path}."

    def _survey(self) -> Survey:
        if self.survey is None:
            self.survey = Survey(default_path(self.cfg.surveys))
        return self.survey

    def _survey_start(self, params) -> str:
        room = str(params.get("room") or "").strip()[:60]
        source = str(params.get("source") or "pc")
        if source not in SOURCES:
            raise ActionError(f"Unknown device to measure with: {source}")
        if source == "phone" and self.phone.fresh() is None:
            raise ActionError(WAITING_FOR_PHONE)
        survey = self._survey()
        survey.start_room(room, source)
        if not survey.recording:
            raise ActionError(survey.message)
        return survey.message

    def _plan_upload(self, params) -> str:
        try:
            floor = self.plans.add(str(params.get("name") or ""), decode_upload(params.get("image")))
        except (ValueError, OSError) as e:
            raise ActionError(str(e)) from None
        return f"Added the floor plan {floor['name']}. Pick a room, then tap where it is on the plan."

    def _plan_place(self, params) -> str:
        survey = self._survey()
        room = str(params.get("room") or "")
        try:
            survey.place(room, str(params.get("floor") or ""), params.get("x"), params.get("y"))
        except ValueError as e:
            raise ActionError(str(e)) from None
        return f"Placed {room.strip()} on the plan."

    def _plan_unplace(self, params) -> str:
        survey = self._survey()
        room = str(params.get("room") or "")
        try:
            survey.unplace(room)
        except ValueError as e:
            raise ActionError(str(e)) from None
        return f"Took {room.strip()} off the plan."

    def _plan_delete(self, params) -> str:
        try:
            floor = self.plans.delete(str(params.get("floor") or ""))
        except ValueError as e:
            raise ActionError(str(e)) from None
        return f"Deleted the floor plan {floor['name']}."

    def _survey_pause(self, params) -> str:
        survey = self._survey()
        survey.toggle_pause()
        return survey.message

    def _survey_report(self, params) -> str:
        survey = self._survey()
        if not survey.summaries():
            raise ActionError("Record at least one room first.")
        survey.save()
        path = survey.write_report()
        survey.message = f"Report written: {path}"
        return survey.message

    def _capture(self, name: str, params: dict) -> str:
        if name == "capture_report":
            message = self.start_report(self._capture_file(params))
        elif name == "capture_open":
            path = self._capture_file(params)
            system.open_path(path)
            message = f"Opened {path.name}."
        elif name == "capture_start":
            if not self.capture.start():
                raise ActionError(self.capture.message)
            message = self.capture.message
        else:
            if not self.capture.running:
                raise ActionError("Not capturing.")
            self.capture.stop()
            message = self.capture.message
            if self.capture.path and self.capture.path.is_file():
                message += " " + self.start_report(self.capture.path)
        self.notice(message)
        return message

    def _scan_mode(self, params) -> str:
        mode = str(params.get("mode") or "")
        self.set_scan_mode(mode)
        return {"normal": "Scanning for networks every refresh again.",
                "quiet": "Quiet mode: one Wi-Fi scan every 30 s. Watch whether the router spikes go away.",
                "paused": "Wi-Fi scans paused: the nearby networks and channel advice only use what Windows "
                          "scans by itself."}[mode]

    # ---------------------------------------------------------------- capture reports
    def _capture_file(self, params) -> Path:
        name = str(params.get("file") or "")
        path = self.cfg.captures / name
        if not CAPTURE_NAME.match(name) or not path.is_file():
            raise ActionError("No such capture.")
        return path

    @staticmethod
    def report_path(capture: Path) -> Path:
        return capture.with_name(capture.stem + ".report.json")

    def capture_files(self, limit: int = 10) -> list[dict]:
        folder = self.cfg.captures
        if not folder.is_dir():
            return []
        files = [f for f in folder.glob("capture_*.pcapng") if CAPTURE_NAME.match(f.name)]
        files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        return [{"name": f.name, "mb": round(f.stat().st_size / 1e6, 1),
                 "modified": datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds"),
                 "report": self.report_path(f).is_file()} for f in files[:limit]]

    def start_report(self, path: Path) -> str:
        """Show a capture's report: the saved one if there is one, otherwise analyse it in the background."""
        saved = self.report_path(path)
        if saved.is_file():
            try:
                self.report = json.loads(saved.read_text(encoding="utf-8"))
                return f"Showing the report for {path.name}."
            except (OSError, ValueError):
                pass
        if self.analysis["running"]:
            raise ActionError(f"Already analysing {self.analysis['file']}; try again in a moment.")
        self.analysis = {"file": path.name, "running": True, "message": f"Analysing {path.name}..."}
        threading.Thread(target=self._analyse, args=(path,), daemon=True, name="homenet-pcap").start()
        return f"Analysing {path.name}; the report appears below in a few seconds."

    def _analyse(self, path: Path) -> None:
        try:
            r = pcap.report(path)
            self.report_path(path).write_text(json.dumps(r, indent=1), encoding="utf-8")
            self.report, message = r, f"Report ready for {path.name}."
        except Exception as e:  # show it rather than lose the thread
            message = f"Couldn't analyse {path.name}: {e}"
        self.analysis = {"file": path.name, "running": False, "message": message}
        self.notice(message)

    def _open_folder(self, params) -> str:
        folder = {"captures": self.cfg.captures, "surveys": self.cfg.surveys}.get(params.get("folder"))
        if folder is None:
            raise ActionError("Unknown folder.")
        folder.mkdir(parents=True, exist_ok=True)
        system.open_path(folder)
        return f"Opened {folder}."

    def saved_files(self, limit: int = 15) -> list[dict]:
        """The newest snapshots, recordings and captures."""
        folder = self.cfg.captures
        if not folder.is_dir():
            return []
        files = sorted((f for f in folder.iterdir() if f.is_file()), key=lambda f: f.stat().st_mtime, reverse=True)
        return [{"name": f.name, "kb": round(f.stat().st_size / 1024),
                 "modified": datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds")}
                for f in files[:limit]]

    def survey_reports(self) -> list[Path]:
        folder = self.cfg.surveys
        return sorted(folder.glob("survey_*.html"), reverse=True) if folder.is_dir() else []
