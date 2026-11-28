"""Opening the homenet page from a phone on the home Wi-Fi (opt-in: 'web --lan' or HOMENET_LAN=true).

The PC keeps a short access key in the data folder. The phone opens http://<PC>:<port>/k/<KEY> once; that sets a
cookie (HttpOnly, SameSite=Lax, so links opened from other apps work) so later visits just work. The phone script sends the key in a header instead.
Wrong keys are rate-limited per address. Requests from this PC itself never need the key.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import socket
import threading
import time
from collections import defaultdict, deque
from pathlib import Path

KEY_FILE = "phone-key.txt"
KEY_HEADER = "X-Homenet-Key"
COOKIE = "homenet_key"
COOKIE_MAX_AGE = 400 * 24 * 3600
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L: easy to type on a phone
KEY_CHARS = 10
FAIL_LIMIT = 10        # wrong keys allowed per address...
FAIL_WINDOW = 60.0     # ...per this many seconds
HOSTS_EVERY = 60.0     # re-read the PC's addresses (DHCP can change them)


def normalize_key(text: str | None) -> str:
    return "".join(c for c in (text or "").upper() if c.isalnum())


def format_key(raw: str) -> str:
    return f"{raw[:5]}-{raw[5:]}"


def new_key() -> str:
    return format_key("".join(secrets.choice(ALPHABET) for _ in range(KEY_CHARS)))


def load_key(home: Path, new: bool = False) -> str:
    """The saved access key, made on first use (or replaced with new=True, which signs out every phone)."""
    path = home / KEY_FILE
    if not new:
        try:
            key = normalize_key(path.read_text(encoding="utf-8"))
            if len(key) == KEY_CHARS:
                return format_key(key)
        except OSError:
            pass
    key = new_key()
    home.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(key + "\n", encoding="utf-8")
    tmp.replace(path)
    return key


def cookie_value(key: str) -> str:
    """What the browser keeps: derived from the key, so the key itself isn't sent on every request."""
    return hmac.new(normalize_key(key).encode(), b"homenet page cookie", hashlib.sha256).hexdigest()[:32]


def pc_addresses() -> set[str]:
    """This PC's IPv4 addresses (not loopback), for the Host check and the link to show."""
    found: set[str] = set()
    from homenet import lan
    main = lan.local_ipv4()
    if main:
        found.add(main)
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    return {a for a in found if not a.startswith("127.") and not a.startswith("169.254.")}


def link(ip: str | None, port: int, key: str) -> str:
    return f"http://{ip or '<this PC>'}:{port}/k/{key}"


class LanAccess:
    """The key, the PC's addresses, and the wrong-key counter. Shared by all request threads."""

    def __init__(self, key: str, addresses=pc_addresses, clock=time.monotonic):
        self.key, self.cookie = key, cookie_value(key)
        self._addresses, self._clock = addresses, clock
        self._hosts: set[str] = set()
        self._hosts_at = -HOSTS_EVERY
        self._fails: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    @property
    def hosts(self) -> set[str]:
        now = self._clock()
        with self._lock:
            if now - self._hosts_at >= HOSTS_EVERY:
                try:
                    self._hosts = set(self._addresses())
                except Exception:
                    pass
                self._hosts_at = now
            return set(self._hosts)

    def link(self, port: int) -> str:
        from homenet import lan
        main = lan.local_ipv4()
        return link(main if main in self.hosts else next(iter(sorted(self.hosts)), None), port, self.key)

    def blocked(self, client: str) -> bool:
        now = self._clock()
        with self._lock:
            fails = self._fails[client]
            while fails and now - fails[0] > FAIL_WINDOW:
                fails.popleft()
            return len(fails) >= FAIL_LIMIT

    def key_ok(self, client: str, given: str | None) -> bool:
        """Checks a key someone typed or sent; wrong ones count towards the limit."""
        ok = hmac.compare_digest(normalize_key(given), normalize_key(self.key))
        if not ok:
            with self._lock:
                self._fails[client].append(self._clock())
        return ok

    def cookie_ok(self, cookie_header: str | None) -> bool:
        from http.cookies import CookieError, SimpleCookie
        jar = SimpleCookie()
        try:
            jar.load(cookie_header or "")
        except CookieError:
            return False
        morsel = jar.get(COOKIE)
        return bool(morsel) and hmac.compare_digest(morsel.value, self.cookie)
