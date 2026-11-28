"""Devices on the home network, from the Windows neighbour (ARP) table.

Only the PC's own local /24 is touched: an optional, gentle ping sweep (a few at a time) makes
sleeping phones answer ARP, then the neighbour table is read. No ports and no other networks.
"""

from __future__ import annotations

import csv
import io
import ipaddress
import re
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable

from homenet.macs import is_usable, normalize

# Neighbour states that mean "answered recently". 'Stale' entries can linger for hours, so they don't count.
PRESENT_STATES = {"reachable", "delay", "probe", "dynamic"}
SWEEP_WORKERS = 8
PING_TIMEOUT_MS = 300

NETNEIGHBOR_PS = ("Get-NetNeighbor -AddressFamily IPv4 | "
                  "Select-Object IPAddress,LinkLayerAddress,State | ConvertTo-Csv -NoTypeInformation")

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class Neighbor:
    ip: str
    mac: str
    state: str  # lower case: reachable, stale, dynamic, static, ...

    @property
    def present(self) -> bool:
        return self.state in PRESENT_STATES


def _keep(ip: str, mac_text: str, state: str) -> Neighbor | None:
    mac = normalize(mac_text)
    try:
        addr = ipaddress.IPv4Address(ip.strip())
    except ValueError:
        return None
    if not is_usable(mac) or addr.is_multicast or str(addr).endswith(".255"):
        return None
    return Neighbor(str(addr), mac, state.strip().lower())


def parse_netneighbor_csv(text: str) -> list[Neighbor]:
    """Output of Get-NetNeighbor ... | ConvertTo-Csv."""
    out = []
    for row in csv.DictReader(io.StringIO(text.strip())):
        n = _keep(row.get("IPAddress") or "", row.get("LinkLayerAddress") or "", row.get("State") or "")
        if n:
            out.append(n)
    return out


_ARP_LINE = re.compile(r"^\s*(\d{1,3}(?:\.\d{1,3}){3})\s+([0-9a-fA-F]{2}(?:[-:][0-9a-fA-F]{2}){5})\s+(\S+)\s*$")


def parse_arp_a(text: str) -> list[Neighbor]:
    """Output of 'arp -a'. The type column is 'dynamic' or 'static' (translated on non-English Windows)."""
    out = []
    for line in text.splitlines():
        m = _ARP_LINE.match(line)
        if m:
            kind = m.group(3).lower()
            n = _keep(m.group(1), m.group(2), "static" if kind.startswith("stat") else "dynamic")
            if n:
                out.append(n)
    return out


def _run(cmd: list[str], timeout: float = 30) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, encoding="mbcs" if sys.platform == "win32" else "utf-8",
                           errors="replace", creationflags=_NO_WINDOW, timeout=timeout)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def read_neighbors(run: Callable[[list[str]], str] | None = None) -> list[Neighbor]:
    """Get-NetNeighbor (has proper states), falling back to 'arp -a'."""
    run = run or _run
    text = run(["powershell", "-NoProfile", "-NonInteractive", "-Command", NETNEIGHBOR_PS])
    found = parse_netneighbor_csv(text) if "LinkLayerAddress" in text else []
    if found:
        return found
    return parse_arp_a(run(["arp", "-a"]))


def local_ipv4() -> str | None:
    """The PC's address on the network that has the default route. A UDP 'connect' sends nothing."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))  # TEST-NET address: only used to pick the outgoing interface
        return s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()


def home_subnet(ip: str | None) -> ipaddress.IPv4Network | None:
    """The /24 around the PC's own private address, or None if it isn't a normal private home address."""
    if not ip:
        return None
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return None
    if not addr.is_private or addr.is_loopback or addr.is_link_local:
        return None
    return ipaddress.IPv4Network(f"{ip}/24", strict=False)


def _ping(ip: str) -> None:
    _run(["ping", "-n", "1", "-w", str(PING_TIMEOUT_MS), ip], timeout=5)


def sweep(network: ipaddress.IPv4Network, own_ip: str | None = None,
          ping: Callable[[str], None] | None = None, workers: int = SWEEP_WORKERS) -> int:
    """One ping to each address in the local /24, a few at a time. Refuses anything that isn't a private /24."""
    ping = ping or _ping
    if network.prefixlen != 24 or not network.is_private:
        raise ValueError("only the PC's own private /24 is swept")
    targets = [str(h) for h in network.hosts() if str(h) != own_ip]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(ping, targets))
    return len(targets)


def _reverse(ip: str) -> str | None:
    try:
        name = socket.gethostbyaddr(ip)[0]
    except (OSError, UnicodeError):
        return None
    return name if name and name != ip else None


def resolve_hostnames(ips: list[str], lookup: Callable[[str], str | None] | None = None) -> dict[str, str]:
    """Reverse-DNS names (your router usually knows them), a few at a time."""
    lookup = lookup or _reverse
    if not ips:
        return {}
    with ThreadPoolExecutor(max_workers=SWEEP_WORKERS) as pool:
        names = list(pool.map(lookup, ips))
    return {ip: n for ip, n in zip(ips, names) if n}


def in_subnet(ip: str, network: ipaddress.IPv4Network | None) -> bool:
    return network is None or ipaddress.IPv4Address(ip) in network
