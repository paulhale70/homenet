from datetime import timedelta

import pytest

from conftest import PHONE, ROUTER, STRANGER, T0, lan
from homenet import store
from homenet.menus import parse_selection
from homenet.oui import Vendors
from homenet.poll import poll
from test_cli_and_more import run_cli, seed  # noqa: F401  (fixture and helper)


@pytest.mark.parametrize("text, chosen, ok", [
    ("1 3", [1, 3], True),
    ("2-4, 1", [2, 3, 4, 1], True),
    ("#2 2 2", [2], True),
    ("all", [1, 2, 3, 4, 5], True),
    ("0", [], False),
    ("6", [], False),
    ("4-2", [], False),
    ("abc 2", [2], False),
])
def test_parse_selection(text, chosen, ok):
    got, problems = parse_selection(text, 5)
    assert got == chosen and (not problems) is ok


def fake_scan(monkeypatch, cfg, *sightings):
    vendors = Vendors.load(cfg.home)
    monkeypatch.setattr("homenet.cli.poll", lambda c, **kw: poll(
        c, T0, lan_fn=lambda s, n: (list(sightings), None), use_ble=False, vendors=vendors))


def test_scan_pick_reasks_after_a_bad_answer_and_suggests_the_hostname(cfg, run_cli, monkeypatch):
    fake_scan(monkeypatch, cfg, lan(ROUTER, hostname="eero.lan"), lan(PHONE))
    # bad selection -> asked again; #1: accept the suggested 'eero' with Enter, nobody; #2: named for Angela
    r = run_cli("scan", "--pick", input="9\n1-2\n\n\nAngela's phone\nAngela\n")
    assert r.exit_code == 0, r.output
    assert "Address" in r.output and "Named" in r.output        # table header
    assert "9 is outside 1-2" in r.output
    assert "[1/2]" in r.output and "[2/2]" in r.output
    assert "2 named and saved." in r.output
    devices = store.load(cfg.home)["devices"]
    assert devices[ROUTER]["name"] == "eero" and devices[ROUTER]["person"] is None
    assert devices[PHONE]["person"] == "Angela"


def test_scan_pick_offers_known_people_and_matches_their_spelling(cfg, run_cli, monkeypatch):
    fake_scan(monkeypatch, cfg, lan(PHONE), lan(STRANGER))
    run_cli("scan", "--pick", input="1\nPhone\nAngela\n")
    r = run_cli("scan", "--pick", input="2\nWatch\nangela\n")
    assert "People so far: Angela" in r.output
    assert store.load(cfg.home)["devices"][STRANGER]["person"] == "Angela"


def test_scan_pick_enter_skips_a_device_with_nothing_to_suggest(cfg, run_cli, monkeypatch):
    fake_scan(monkeypatch, cfg, lan(PHONE))
    r = run_cli("scan", "--pick", input="1\n\n")
    assert "Skipped." in r.output and "Nothing changed." in r.output
    assert not store.load(cfg.home)["devices"][PHONE]["name"]


def test_unknown_pick_walks_the_flagged_ones_by_default(cfg, run_cli):
    seed(cfg)
    numbers = {}
    for line in run_cli("unknown").output.splitlines():
        for mac in (ROUTER, PHONE, STRANGER):
            if mac in line:
                numbers[mac] = int(line.split("#")[1].split()[0])
    order = sorted(numbers, key=numbers.get)
    answers = {ROUTER: "n\nRouter\n\n", PHONE: "i\n", STRANGER: "f\ny\n"}
    r = run_cli("unknown", "--pick", input="\n" + "".join(answers[m] for m in order))
    assert r.exit_code == 0, r.output
    assert "[1/3]" in r.output and "[n] name it" in r.output
    assert "1 named, 1 ignored, 1 forgotten. Saved." in r.output
    devices = store.load(cfg.home)["devices"]
    assert devices[ROUTER]["name"] == "Router" and devices[PHONE]["ignored"] and STRANGER not in devices


def test_unknown_pick_quit_keeps_earlier_changes(cfg, run_cli):
    seed(cfg)
    r = run_cli("unknown", "--pick", input="all\ni\nq\n")
    assert "1 ignored. Saved." in r.output
    assert sum(1 for d in store.load(cfg.home)["devices"].values() if d.get("ignored")) == 1


def test_scan_lists_a_mac_seen_at_several_ips_once(cfg, run_cli, monkeypatch):
    fake_scan(monkeypatch, cfg, lan(ROUTER, ip="10.0.0.183"), lan(ROUTER, ip="10.0.0.153"), lan(PHONE))
    out = run_cli("scan").output
    assert out.count(ROUTER) == 1 and "10.0.0.183 +1" in out


def test_naming_shows_the_person_home_straight_away(cfg, run_cli, monkeypatch):
    fake_scan(monkeypatch, cfg, lan(PHONE))
    monkeypatch.setattr("homenet.cli.local_now", lambda: T0 + timedelta(minutes=1))
    run_cli("scan", "--pick", input="1\nPhone\nAngela\n")
    out = run_cli("people").output
    assert "Angela" in out and "Home" in out
