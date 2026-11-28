"""Optional online maker lookup through the maclookup.app API (https://maclookup.app/api-v2/documentation).

Used only when the offline list has no answer, and only when switched on (HOMENET_MACLOOKUP=true) or asked
for with 'python -m homenet oui lookup MAC --online'. Only the first half of the address (the 6-digit maker prefix) is
sent, never the whole MAC, and never for private (randomised) addresses. Answers, including "not found", are cached
in the data folder so each prefix is asked about once. Free use without a key allows 10 requests a second; a 429
reply pauses online lookups for a while.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from homenet.macs import is_randomized, normalize

API_URL = "https://api.maclookup.app/v2/macs/"
CACHE_FILE = "maclookup-cache.json"
RECHECK_MISSES_AFTER = timedelta(days=30)   # new prefixes get registered; ask again about misses now and then
PAUSE_AFTER_ERROR = timedelta(minutes=30)   # offline, rate-limited or a bad key: don't hammer the service
MAX_PER_SESSION = 25                        # at most this many online questions per check
MAX_BYTES = 64 * 1024


class MacLookupError(OSError):
    """The service couldn't answer (offline, rate-limited, bad key, ...)."""


@dataclass
class Answer:
    prefix: str
    found: bool
    company: str = ""
    country: str = ""
    block_type: str = ""
    updated: str = ""
    private: bool = False

    @property
    def vendor(self) -> str | None:
        if not self.found:
            return None
        if self.private or not self.company:
            return "(private registration)"
        return self.company


def prefix_of(mac: str | None) -> str | None:
    """The 6 hex digits sent to the service, or None for anything that shouldn't be sent."""
    mac = normalize(mac)
    if not mac or is_randomized(mac):
        return None
    return mac.replace(":", "")[:6].upper()


def fetch(prefix: str, api_key: str | None = None, timeout: float = 5) -> Answer:
    """Ask maclookup.app about one 6-digit prefix. Raises MacLookupError when it can't answer."""
    if len(prefix) != 6 or any(c not in "0123456789ABCDEF" for c in prefix):
        raise ValueError(f"not a maker prefix: {prefix!r}")
    url = API_URL + prefix
    if api_key:
        url += "?" + urllib.parse.urlencode({"apiKey": api_key})
    request = urllib.request.Request(url, headers={"User-Agent": "homenet", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # fixed https host
            raw = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        reason = {401: "the API key was refused", 429: "too many requests"}.get(e.code, f"HTTP {e.code}")
        raise MacLookupError(f"maclookup.app: {reason}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise MacLookupError(f"maclookup.app unreachable ({getattr(e, 'reason', e)})") from None
    if len(raw) > MAX_BYTES:
        raise MacLookupError("maclookup.app sent an unexpectedly large reply")
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        raise MacLookupError("maclookup.app sent a reply that isn't JSON") from None
    if not isinstance(data, dict) or not data.get("success"):
        raise MacLookupError(f"maclookup.app: {data.get('error') if isinstance(data, dict) else 'bad reply'}")
    return Answer(prefix=prefix, found=bool(data.get("found")), company=str(data.get("company") or "").strip(),
                  country=str(data.get("country") or "").strip(), block_type=str(data.get("blockType") or ""),
                  updated=str(data.get("updated") or ""), private=bool(data.get("isPrivate")))


class Online:
    """Cached online lookups. Never raises from lookup(): a failure just means 'no answer this time'."""

    def __init__(self, home: Path, api_key: str | None = None, now: datetime | None = None,
                 limit: int = MAX_PER_SESSION):
        self.home, self.api_key, self.limit = home, api_key or None, limit
        self.now = (now or datetime.now()).replace(tzinfo=None)
        self.asked = 0
        self.problem: str | None = None
        self._cache = self._read()

    def _read(self) -> dict:
        try:
            data = json.loads((self.home / CACHE_FILE).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self) -> None:
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            tmp = self.home / (CACHE_FILE + ".tmp")
            tmp.write_text(json.dumps(self._cache, indent=1, sort_keys=True), encoding="utf-8")
            tmp.replace(self.home / CACHE_FILE)
        except OSError:
            pass

    def _paused(self) -> bool:
        until = self._cache.get("_paused_until")
        try:
            return bool(until) and self.now < datetime.fromisoformat(until)
        except ValueError:
            return False

    def cached(self, prefix: str) -> Answer | None:
        entry = self._cache.get(prefix)
        if not isinstance(entry, dict):
            return None
        if not entry.get("found"):
            try:
                if self.now - datetime.fromisoformat(entry.get("checked", "")) > RECHECK_MISSES_AFTER:
                    return None
            except ValueError:
                return None
        return Answer(prefix=prefix, found=bool(entry.get("found")), company=entry.get("company", ""),
                      country=entry.get("country", ""), block_type=entry.get("block_type", ""),
                      updated=entry.get("updated", ""), private=bool(entry.get("private")))

    def answer(self, mac: str | None, force: bool = False) -> Answer | None:
        """The cached or fresh answer for a MAC; None if it can't or shouldn't be asked. force skips pause and limit."""
        prefix = prefix_of(mac)
        if not prefix:
            return None
        hit = self.cached(prefix)
        if hit is not None:
            return hit
        if not force and (self.asked >= self.limit or self._paused()):
            return None
        self.asked += 1
        try:
            result = fetch(prefix, self.api_key)
        except MacLookupError as e:
            self.problem = str(e)
            self._cache["_paused_until"] = (self.now + PAUSE_AFTER_ERROR).isoformat()
            self._write()
            return None
        self._cache[prefix] = {"found": result.found, "company": result.company, "country": result.country,
                               "block_type": result.block_type, "updated": result.updated,
                               "private": result.private, "checked": self.now.isoformat()}
        self._cache.pop("_paused_until", None)
        self._write()
        return result

    def lookup(self, mac: str | None) -> str | None:
        found = self.answer(mac)
        return found.vendor if found else None
