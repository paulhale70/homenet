"""Paired Bluetooth devices (classic and LE) and whether each is connected, from Windows' device list."""

from __future__ import annotations

import json
import threading

from homenet.macs import normalize
from homenet.monitor import system

PS_BT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$out = foreach ($d in Get-PnpDevice -Class Bluetooth | Where-Object { $_.InstanceId -match '^(BTHENUM|BTHLE)\\DEV_' }) {
  $p = Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName 'DEVPKEY_Device_IsConnected','DEVPKEY_Bluetooth_DeviceAddress','DEVPKEY_Bluetooth_LastConnectedTime'
  $h = @{}; foreach ($x in $p) { $h[$x.KeyName] = $x.Data }
  [pscustomobject]@{
    name = $d.FriendlyName
    type = if ($d.InstanceId -like 'BTHLE*') { 'LE' } else { 'Classic' }
    address = "$($h['DEVPKEY_Bluetooth_DeviceAddress'])"
    connected = [bool]$h['DEVPKEY_Device_IsConnected']
    last = if ($h['DEVPKEY_Bluetooth_LastConnectedTime']) { $h['DEVPKEY_Bluetooth_LastConnectedTime'].ToString('yyyy-MM-dd HH:mm') } else { '' }
  }
}
$radio = Get-PnpDevice -Class Bluetooth | Where-Object { $_.FriendlyName -match 'Adapter|Radio|Wireless Bluetooth|Bluetooth\(R\)' -and $_.InstanceId -notmatch '^(BTHENUM|BTHLE)' } | Select-Object -First 1
[pscustomobject]@{ radio = "$($radio.FriendlyName)"; radioStatus = "$($radio.Status)"; devices = @($out) } | ConvertTo-Json -Depth 4 -Compress
"""


def fmt_mac(addr: str | None) -> str:
    """'AABBCCDDEEFF' -> 'aa:bb:cc:dd:ee:ff'; anything else comes back as it was."""
    return normalize(addr) or (addr or "")


def parse_paired(raw: str) -> dict:
    """The PowerShell JSON -> {radio, radio_status, devices: [{name, type, address, connected, last}]}."""
    try:
        data = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    devs = data.get("devices") or []
    if isinstance(devs, dict):  # ConvertTo-Json turns a one-item array into an object
        devs = [devs]
    out = []
    for d in devs:
        if isinstance(d, dict):
            out.append({"name": d.get("name") or "", "type": d.get("type") or "", "address": fmt_mac(d.get("address")),
                        "connected": bool(d.get("connected")), "last": d.get("last") or ""})
    return {"radio": data.get("radio") or "", "radio_status": data.get("radioStatus") or "", "devices": out}


class BluetoothPoller(threading.Thread):
    """Refreshes the paired-device list in the background (the PnP queries take a second or two)."""

    def __init__(self, every: float = 10, fetch=None):
        super().__init__(daemon=True, name="homenet-bluetooth")
        self.every = every
        self.fetch = fetch or (lambda: system.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", PS_BT]))
        self.data = {"radio": "", "radio_status": "", "devices": []}
        self.lock, self.ready, self.stopping = threading.Lock(), threading.Event(), threading.Event()

    def poll(self) -> None:
        data = parse_paired(self.fetch())
        with self.lock:
            self.data = data
        self.ready.set()

    def run(self) -> None:
        while not self.stopping.is_set():
            self.poll()
            self.stopping.wait(self.every)

    def stop(self) -> None:
        self.stopping.set()

    def snapshot(self) -> dict:
        with self.lock:
            return {"radio": self.data["radio"], "radio_status": self.data["radio_status"],
                    "devices": [dict(d) for d in self.data["devices"]], "ready": self.ready.is_set()}
