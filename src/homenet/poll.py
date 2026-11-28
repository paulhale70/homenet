"""One check: sweep and read the neighbour table, listen for Bluetooth, update the saved state."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable

from homenet import ble, lan, oui, store
from homenet.config import Config
from homenet.presence import Event, Sighting, iso, parse_time, record, update_people

HOSTNAME_RECHECK = timedelta(days=1)


@dataclass
class PollResult:
    sightings: list[Sighting] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    lan_count: int = 0
    ble_count: int = 0
    swept: int = 0
    problems: list[str] = field(default_factory=list)
    first_poll: bool = False


def local_now() -> datetime:
    return datetime.now().astimezone()


def gather_lan(cfg: Config, state: dict, now: datetime, sweep: bool,
               read: Callable[[], list[lan.Neighbor]] | None = None,
               own_ip: Callable[[], str | None] | None = None,
               do_sweep: Callable | None = None,
               resolve: Callable[[list[str]], dict[str, str]] | None = None) -> tuple[list[Sighting], int, str | None]:
    read, own_ip = read or lan.read_neighbors, own_ip or lan.local_ipv4
    do_sweep, resolve = do_sweep or lan.sweep, resolve or lan.resolve_hostnames
    ip = own_ip()
    subnet = lan.home_subnet(ip)
    swept = 0
    if sweep and subnet is not None:
        swept = do_sweep(subnet, own_ip=ip)
    neighbours = read()
    if not neighbours:
        return [], swept, "Couldn't read the network neighbour table"
    present = [n for n in neighbours if n.present and lan.in_subnet(n.ip, subnet)]

    devices = state.get("devices", {})
    to_resolve = []
    for n in present:
        dev = devices.get(n.mac) or {}
        checked = parse_time(dev.get("hostname_checked"))
        if not checked or now - checked > HOSTNAME_RECHECK or dev.get("ip") != n.ip:
            to_resolve.append(n.ip)
    names = resolve(to_resolve)
    sightings = []
    for n in present:
        hostname = names.get(n.ip)
        if n.ip in to_resolve and n.mac in devices:
            devices[n.mac]["hostname_checked"] = iso(now)
        sightings.append(Sighting("lan", n.mac, ip=n.ip, hostname=hostname or (devices.get(n.mac) or {}).get("hostname")))
    return sightings, swept, None


def gather_ble(cfg: Config, scan: Callable | None = None) -> tuple[list[Sighting], str | None]:
    adverts, problem = (scan or ble.scan)(cfg.ble_seconds, cfg.ble_min_rssi)
    return [Sighting("ble", a.address, rssi=a.rssi, name=a.name) for a in adverts], problem


def poll(cfg: Config, now: datetime | None = None, *, sweep: bool | None = None, use_ble: bool | None = None,
         lan_fn: Callable | None = None, ble_fn: Callable | None = None, vendors=None) -> PollResult:
    """Run one check and save it. lan_fn/ble_fn replace the real scanners (tests)."""
    now = now or local_now()
    state = store.load(cfg.home)
    result = PollResult(first_poll=state.get("last_poll") is None)
    sweep = cfg.sweep if sweep is None else sweep
    use_ble = cfg.ble if use_ble is None else use_ble

    if vendors is None:
        oui.ensure_full(cfg.home, now, download_ok=cfg.oui_download)
        vendors = oui.Vendors.for_config(cfg, now)

    if lan_fn:
        lan_sightings, problem = lan_fn(state, now)
    else:
        lan_sightings, result.swept, problem = gather_lan(cfg, state, now, sweep)
    if problem:
        result.problems.append(problem)

    ble_sightings: list[Sighting] = []
    ble_problem = None
    if use_ble:
        ble_sightings, ble_problem = (ble_fn or (lambda: gather_ble(cfg)))()
        if ble_problem:
            result.problems.append(ble_problem)

    result.lan_count, result.ble_count = len(lan_sightings), len(ble_sightings)
    result.sightings = lan_sightings + ble_sightings
    result.events = record(state, result.sightings, now, cfg, vendors, quiet=result.first_poll)
    lan_worked = problem is None
    ble_worked = use_ble and ble_problem is None
    if lan_worked or ble_worked:  # a failed scan shouldn't make everyone look away
        result.events += update_people(state, now, cfg)
    state["last_poll"] = iso(now)
    state["last_counts"] = {"lan": result.lan_count, "ble": result.ble_count, "problems": result.problems}
    store.save(cfg.home, state)
    return result
