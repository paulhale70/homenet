"""Router and internet ping once a second with IcmpSendEcho (no admin needed), and what the numbers mean."""

from __future__ import annotations

import re
import socket
import struct
import sys
import threading
import time
from collections import deque

from homenet.monitor import system

WINDOW = 60  # seconds of history kept
SCAN_WINDOW = 4.0  # a Wi-Fi scan takes the radio off its channel for a few seconds
SPIKE_MS = 30  # a router ping slower than this (or lost) counts as a spike


def parse_gateway(route_text: str) -> str | None:
    """The default gateway with the lowest metric, from `route print -4 0.0.0.0`."""
    best = None
    for m in re.finditer(r"^\s*0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)\s+\S+\s+(\d+)", route_text, re.M):
        if best is None or int(m.group(2)) < best[1]:
            best = (m.group(1), int(m.group(2)))
    return best[0] if best else None


def find_gateway() -> str | None:
    return parse_gateway(system.run(["route", "print", "-4", "0.0.0.0"]))


def stats(history: list) -> dict:
    ok = [v for v in history if v is not None]
    return {"hist": list(history), "n": len(history),
            "avg": round(sum(ok) / len(ok)) if ok else None, "max": max(ok) if ok else None,
            "loss": round(100 * (len(history) - len(ok)) / len(history)) if history else None}


def scan_effect(router_hist: list, marks: list) -> dict | None:
    """Router pings during Wi-Fi scans vs the rest: {during: {n, avg, spikes}, other: {...}}, or None until both
    sides have at least 5 samples."""
    def side(values):
        ok = [v for v in values if v is not None]
        return {"n": len(values), "avg": round(sum(ok) / len(ok)) if ok else None,
                "spikes": sum(1 for v in values if v is None or v > SPIKE_MS)}
    pairs = list(zip(router_hist, marks))
    during = [v for v, m in pairs if m]
    other = [v for v, m in pairs if not m]
    if len(during) < 5 or len(other) < 5:
        return None
    return {"during": side(during), "other": side(other)}


def verdict(router: dict, internet: dict, has_gateway: bool) -> dict:
    """{level: 'none'|'bad'|'warn'|'ok', text}: is a problem the Wi-Fi/local link or the internet provider?"""
    if internet["n"] < 5:
        return {"level": "none", "text": "Measuring..."}
    if has_gateway and router["n"] and ((router["loss"] or 0) >= 10 or (router["avg"] or 0) > 50):
        return {"level": "bad", "text": "Wi-Fi / local link problem: the router itself is slow or dropping pings."}
    if (internet["loss"] or 0) >= 10 or (internet["avg"] or 0) > 150:
        return {"level": "warn", "text": "Internet / provider problem: the router answers fine, the outside world doesn't."}
    return {"level": "ok", "text": "OK: router and internet both responding normally."}


class IcmpPing:
    """One echo request with Windows' IcmpSendEcho. Returns the round trip in ms, or None for no reply."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class IP_OPTION_INFORMATION(ctypes.Structure):
            _fields_ = [("Ttl", ctypes.c_ubyte), ("Tos", ctypes.c_ubyte), ("Flags", ctypes.c_ubyte),
                        ("OptionsSize", ctypes.c_ubyte), ("OptionsData", ctypes.c_void_p)]

        class ICMP_ECHO_REPLY(ctypes.Structure):
            _fields_ = [("Address", ctypes.c_ulong), ("Status", ctypes.c_ulong), ("RoundTripTime", ctypes.c_ulong),
                        ("DataSize", ctypes.c_ushort), ("Reserved", ctypes.c_ushort), ("Data", ctypes.c_void_p),
                        ("Options", IP_OPTION_INFORMATION)]

        self._ctypes, self._reply = ctypes, ICMP_ECHO_REPLY
        self.api = ctypes.windll.iphlpapi
        self.api.IcmpCreateFile.restype = wintypes.HANDLE
        self.api.IcmpSendEcho.argtypes = [wintypes.HANDLE, ctypes.c_ulong, ctypes.c_void_p, wintypes.WORD,
                                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD]
        self.handle = self.api.IcmpCreateFile()

    def __call__(self, ip: str, timeout_ms: int = 1000) -> int | None:
        ctypes = self._ctypes
        try:
            addr = struct.unpack("<L", socket.inet_aton(ip))[0]
        except OSError:
            return None
        data = b"homenet-ping"
        reply = ctypes.create_string_buffer(ctypes.sizeof(self._reply) + len(data) + 8)
        if self.api.IcmpSendEcho(self.handle, addr, data, len(data), None, reply, len(reply), timeout_ms) == 0:
            return None
        r = self._reply.from_buffer(reply)
        return r.RoundTripTime if r.Status == 0 else None


class Pinger(threading.Thread):
    """Pings the default gateway (re-found every minute) and an internet host once a second."""

    def __init__(self, target: str, window: int = WINDOW, ping=None, gateway_fn=None):
        super().__init__(daemon=True, name="homenet-ping")
        self.target, self.gateway = target, None
        self.ping = ping or (IcmpPing() if sys.platform == "win32" else (lambda ip: None))
        self.gateway_fn = gateway_fn or find_gateway
        self.hist = {"router": deque(maxlen=window), "internet": deque(maxlen=window)}
        self.marks: deque = deque(maxlen=window)  # was a Wi-Fi scan running for each sample?
        self.scan_at = 0.0  # set by the monitor when it asks Windows to scan
        self.lock, self.stopping = threading.Lock(), threading.Event()

    def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        results = {"router": self.ping(self.gateway) if self.gateway else None, "internet": self.ping(self.target)}
        with self.lock:
            for k, v in results.items():
                if k == "internet" or self.gateway:
                    self.hist[k].append(v)
            self.marks.append(0 <= now - self.scan_at < SCAN_WINDOW)

    def run(self) -> None:
        checked = 0.0
        while not self.stopping.is_set():
            t0 = time.time()
            if t0 - checked > 60:
                self.gateway, checked = self.gateway_fn(), t0
            self.tick()
            self.stopping.wait(max(0.0, 1 - (time.time() - t0)))

    def stop(self) -> None:
        self.stopping.set()

    def stats(self, name: str, last: int | None = None) -> dict:
        with self.lock:
            h = list(self.hist[name])
        return stats(h[-last:] if last else h)

    def verdict(self) -> dict:
        return verdict(self.stats("router"), self.stats("internet"), bool(self.gateway))

    def summary(self) -> dict:
        with self.lock:
            marks, router = list(self.marks), list(self.hist["router"])
        return {"router": dict(self.stats("router"), target=self.gateway),
                "internet": dict(self.stats("internet"), target=self.target),
                "verdict": self.verdict(), "scans": marks,  # right-aligned with both histories
                "scan_effect": scan_effect(router, marks[-len(router):]) if router else None}
