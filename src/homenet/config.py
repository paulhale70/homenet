"""Settings, read from environment variables or a .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from dotenv import dotenv_values

HOME_VAR = "HOMENET_HOME"
LEGACY_PREFIX = "HOME_PRESENCE_"   # settings from before the rename still work


def default_home() -> Path:
    return Path.home() / ".homenet"


def legacy_home() -> Path:
    """The data folder's name before home-presence became homenet."""
    return Path.home() / ".home-presence"


def with_legacy_names(env: Mapping[str, str]) -> dict[str, str]:
    """HOME_PRESENCE_X counts as HOMENET_X unless HOMENET_X is set too."""
    out = dict(env)
    for key, value in env.items():
        if key.startswith(LEGACY_PREFIX):
            out.setdefault("HOMENET_" + key[len(LEGACY_PREFIX):], value)
    return out


def migrate_home(home: Path) -> Path:
    """Move the old .home-presence folder to the default .homenet on first use. Returns the folder to use.

    Only the default location moves; a custom HOMENET_HOME is left alone. If the move fails (a file in use by a
    check running right now, say) the old folder keeps being used, and the move is tried again next time.
    """
    old = legacy_home()
    if home != default_home() or home.exists() or not old.is_dir():
        return home
    try:
        old.rename(home)
        return home
    except OSError:
        return old


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    value = (env.get(name) or "").strip()
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        raise ValueError(f"{name} should be a whole number, not {value!r}") from None


def _float(env: Mapping[str, str], name: str, default: float) -> float:
    value = (env.get(name) or "").strip()
    if not value:
        return default
    try:
        return float(value)
    except ValueError:
        raise ValueError(f"{name} should be a number, not {value!r}") from None


def _bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    value = (env.get(name) or "").strip().lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "on")


def _values(path: Path) -> dict[str, str]:
    return {k: v for k, v in dotenv_values(path).items() if v is not None} if path.is_file() else {}


@dataclass
class Config:
    home: Path
    away_minutes: int = 15          # unseen this long = away (phones nap their Wi-Fi)
    unknown_days: int = 3           # flag an unknown device seen on this many separate days...
    unknown_min_sightings: int = 3  # ...and at least this many times in total
    every_minutes: int = 5          # how often 'run' checks
    sweep: bool = True              # ping the local /24 first so sleeping phones answer ARP
    ble: bool = True                # scan Bluetooth LE too (needs the [ble] extra)
    ble_seconds: int = 10
    ble_min_rssi: int = -70         # ignore weaker BLE signals (probably the neighbours)
    toasts: bool = True
    oui_download: bool = True       # fetch the full vendor list, then refresh it monthly, if online
    maclookup: bool = False         # ask maclookup.app about prefixes the offline list doesn't know (opt-in)
    maclookup_key: str = ""         # optional maclookup.app API key (higher limits)
    port: int = 8765
    lan: bool = False               # let phones on the home network open the page (with the access key)
    # live monitor (the web page's Wi-Fi, Bluetooth and network health tabs)
    interval: float = 3.0           # seconds between monitor refreshes
    ping_target: str = "1.1.1.1"    # internet host pinged every second (the router is found automatically)
    ping: bool = True
    alert_dbm: int = -75            # "weak signal" below this, two refreshes in a row
    monitor_ble: bool = True        # keep listening for Bluetooth LE while the page's server runs
    event_toasts: bool = False      # a Windows notification for each monitor event (signal, roaming, loss)
    scan_mode: str = "normal"       # Wi-Fi scans: normal (every refresh), quiet (every 30 s) or paused

    @property
    def captures(self) -> Path:
        return self.home / "captures"

    @property
    def surveys(self) -> Path:
        return self.home / "surveys"

    @property
    def phone_logs(self) -> Path:
        return self.home / "phone"

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Config":
        env = with_legacy_names(env)
        home = (env.get(HOME_VAR) or "").strip()
        return cls(
            home=Path(home) if home else default_home(),
            away_minutes=_int(env, "HOMENET_AWAY_MINUTES", 15),
            unknown_days=_int(env, "HOMENET_UNKNOWN_DAYS", 3),
            unknown_min_sightings=_int(env, "HOMENET_UNKNOWN_SIGHTINGS", 3),
            every_minutes=_int(env, "HOMENET_EVERY_MINUTES", 5),
            sweep=_bool(env, "HOMENET_SWEEP", True),
            ble=_bool(env, "HOMENET_BLE", True),
            ble_seconds=_int(env, "HOMENET_BLE_SECONDS", 10),
            ble_min_rssi=_int(env, "HOMENET_BLE_MIN_RSSI", -70),
            toasts=_bool(env, "HOMENET_TOASTS", True),
            oui_download=_bool(env, "HOMENET_OUI_DOWNLOAD", True),
            maclookup=_bool(env, "HOMENET_MACLOOKUP", False),
            maclookup_key=(env.get("HOMENET_MACLOOKUP_KEY") or "").strip(),
            port=_int(env, "HOMENET_PORT", 8765),
            lan=_bool(env, "HOMENET_LAN", False),
            interval=max(1.0, _float(env, "HOMENET_INTERVAL", 3.0)),
            ping_target=(env.get("HOMENET_PING_TARGET") or "1.1.1.1").strip(),
            ping=_bool(env, "HOMENET_PING", True),
            alert_dbm=_int(env, "HOMENET_ALERT_DBM", -75),
            monitor_ble=_bool(env, "HOMENET_MONITOR_BLE", True),
            event_toasts=_bool(env, "HOMENET_EVENT_TOASTS", False),
            scan_mode=(env.get("HOMENET_SCAN_MODE") or "normal").strip().lower(),
        )

    @classmethod
    def load(cls, env_file: str | None = None) -> "Config":
        """The data folder's .env, then .env in the current folder; real environment variables win."""
        merged: dict[str, str] = {}
        if env_file:
            merged.update(_values(Path(env_file)))
        else:
            local = with_legacy_names(_values(Path(".env")))
            real = with_legacy_names(os.environ)
            chosen = real.get(HOME_VAR) or local.get(HOME_VAR)
            home = Path(chosen) if chosen else migrate_home(default_home())
            merged.update(_values(home / ".env"))
            merged.update(local)
            if not chosen and home != default_home():   # the old folder is still in use (move failed)
                merged[HOME_VAR] = str(home)
        merged.update(os.environ)
        return cls.from_env(merged)


ENV_TEMPLATE = """\
# homenet settings. Every line is optional; delete the # to change a value.
# HOMENET_HOME=C:/path/to/folder     (data folder; default %USERPROFILE%\\.homenet)
# HOMENET_AWAY_MINUTES=15            (unseen this long = away)
# HOMENET_UNKNOWN_DAYS=3             (flag unknown devices seen on this many separate days)
# HOMENET_UNKNOWN_SIGHTINGS=3        (and at least this many times)
# HOMENET_EVERY_MINUTES=5            (how often 'run' checks)
# HOMENET_SWEEP=true                 (ping your own /24 first so phones answer)
# HOMENET_BLE=true                   (Bluetooth LE scan, needs: pip install -e .[ble])
# HOMENET_BLE_SECONDS=10
# HOMENET_BLE_MIN_RSSI=-70           (ignore weaker Bluetooth signals)
# HOMENET_TOASTS=true
# HOMENET_OUI_DOWNLOAD=true          (download the full vendor list and refresh it monthly)
# HOMENET_MACLOOKUP=false            (ask maclookup.app about makers the list doesn't know; sends the prefix only)
# HOMENET_MACLOOKUP_KEY=             (optional maclookup.app API key)
# HOMENET_PORT=8765                  (for 'python -m homenet web')
# HOMENET_LAN=false                  (true: phones on your Wi-Fi can open the page with the access key, like --lan)
# Live monitor (runs while 'python -m homenet web' is open):
# HOMENET_INTERVAL=3                 (seconds between refreshes)
# HOMENET_PING=true                  (ping the router and an internet host every second)
# HOMENET_PING_TARGET=1.1.1.1        (the internet host)
# HOMENET_ALERT_DBM=-75              (weak-signal alert below this)
# HOMENET_MONITOR_BLE=true           (keep listening for Bluetooth LE)
# HOMENET_EVENT_TOASTS=false         (a notification for each monitor event)
# Old HOME_PRESENCE_... names still work.
"""
