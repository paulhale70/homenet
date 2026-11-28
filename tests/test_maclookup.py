import io
import json
import urllib.error
from dataclasses import replace
from datetime import timedelta

import pytest

from conftest import LAPTOP, PHONE, T0
from homenet import maclookup
from homenet.maclookup import Answer, MacLookupError, Online, prefix_of
from homenet.oui import Vendors

UNLISTED = "70:b3:d5:12:34:56"  # not in the small built-in list
REAL_FETCH = maclookup.fetch     # captured at import, before conftest swaps it for one that refuses


def fake_fetch(calls, answer=None, error=None):
    def fetch(prefix, api_key=None, timeout=5):
        calls.append((prefix, api_key))
        if error:
            raise MacLookupError(error)
        return answer or Answer(prefix=prefix, found=True, company="Acme Widgets", country="US", block_type="MA-L")
    return fetch


def test_only_the_prefix_of_a_real_address_is_ever_sent():
    assert prefix_of("70-B3-D5-12-34-56") == "70B3D5"
    assert prefix_of(PHONE) is None          # private address: nothing to send
    assert prefix_of("pauls-iphone") is None


def test_fetch_parses_the_reply_and_passes_the_key(monkeypatch):
    seen = {}

    def urlopen(request, timeout):
        seen["url"] = request.full_url
        body = {"success": True, "found": True, "macPrefix": "70B3D5", "company": "IEEE Registration Authority",
                "country": "US", "blockType": "MA-L", "updated": "2026-01-01", "isPrivate": False}
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(maclookup.urllib.request, "urlopen", urlopen)
    a = REAL_FETCH("70B3D5", api_key="k1")
    assert seen["url"] == "https://api.maclookup.app/v2/macs/70B3D5?apiKey=k1"
    assert a.vendor == "IEEE Registration Authority" and a.country == "US" and a.block_type == "MA-L"


def test_fetch_turns_rate_limits_into_a_clean_error(monkeypatch):
    def urlopen(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", {}, None)

    monkeypatch.setattr(maclookup.urllib.request, "urlopen", urlopen)
    with pytest.raises(MacLookupError, match="too many requests"):
        REAL_FETCH("70B3D5")
    with pytest.raises(ValueError):
        REAL_FETCH("70B3D5/../x")


def test_answers_and_misses_are_cached(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(maclookup, "fetch", fake_fetch(calls))
    assert Online(cfg.home, now=T0).lookup(UNLISTED) == "Acme Widgets"
    assert Online(cfg.home, now=T0 + timedelta(days=400)).lookup(UNLISTED) == "Acme Widgets"  # hits never expire
    assert calls == [("70B3D5", None)]

    calls.clear()
    monkeypatch.setattr(maclookup, "fetch", fake_fetch(calls, Answer(prefix="AABBCC", found=False)))
    assert Online(cfg.home, now=T0).lookup("a8:bb:cc:00:00:01") is None
    assert Online(cfg.home, now=T0 + timedelta(days=1)).lookup("a8:bb:cc:00:00:01") is None
    assert len(calls) == 1
    Online(cfg.home, now=T0 + timedelta(days=31)).lookup("a8:bb:cc:00:00:01")  # misses are re-asked monthly
    assert len(calls) == 2


def test_errors_pause_online_lookups_and_never_raise(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(maclookup, "fetch", fake_fetch(calls, error="maclookup.app: too many requests"))
    service = Online(cfg.home, now=T0)
    assert service.lookup(UNLISTED) is None
    assert service.problem == "maclookup.app: too many requests"
    assert Online(cfg.home, now=T0 + timedelta(minutes=10)).lookup(UNLISTED) is None
    assert len(calls) == 1  # paused
    Online(cfg.home, now=T0 + timedelta(hours=1)).lookup(UNLISTED)
    assert len(calls) == 2


def test_lookups_per_check_are_capped(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(maclookup, "fetch", fake_fetch(calls))
    service = Online(cfg.home, now=T0, limit=2)
    for i in range(5):
        service.lookup(f"70:b3:{i:02x}:00:00:01")
    assert len(calls) == 2


def test_vendors_use_the_service_only_when_switched_on_and_only_for_misses(cfg, monkeypatch):
    calls = []
    monkeypatch.setattr(maclookup, "fetch", fake_fetch(calls))
    assert Vendors.for_config(cfg).lookup(UNLISTED) is None  # default: off
    on = Vendors.for_config(replace(cfg, maclookup=True), T0)
    assert "Apple" in on.lookup(LAPTOP)    # offline list answers first
    assert on.lookup(PHONE) is None        # private address: never sent
    assert on.lookup(UNLISTED) == "Acme Widgets"
    assert calls == [("70B3D5", None)]


def test_cli_online_lookup(cfg, monkeypatch, tmp_path):
    from click.testing import CliRunner
    from homenet.cli import main
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOMENET_HOME", str(cfg.home))
    calls = []
    monkeypatch.setattr(maclookup, "fetch", fake_fetch(calls))
    out = CliRunner().invoke(main, ["oui", "lookup", UNLISTED], catch_exceptions=False).output
    assert "--online" in out and not calls
    out = CliRunner().invoke(main, ["oui", "lookup", UNLISTED, "--online"], catch_exceptions=False).output
    assert "Acme Widgets" in out and "US" in out and "MA-L" in out
    assert calls == [("70B3D5", None)]



def test_bluetooth_addresses_are_never_sent_online(cfg, monkeypatch):
    from conftest import blue
    from homenet.presence import record
    calls = []
    monkeypatch.setattr(maclookup, "fetch", fake_fetch(calls))
    vendors = Vendors.for_config(replace(cfg, maclookup=True), T0)
    state = {}
    record(state, [blue("55:2e:2e:00:b3:8a"), blue("cc:e5:20:61:65:b7")], T0, cfg, vendors, quiet=True)
    assert calls == []
    assert vendors.lookup(UNLISTED, online=False) is None and calls == []
