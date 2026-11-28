"""homenet: who's home, unknown devices, and a live Wi-Fi / Bluetooth / network monitor on one web page."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import click

from homenet import __version__, ble, menus, notify, oui, store
from homenet import autorun as autorun_task
from homenet.board import board_data, render_text, unknown_summary, when
from homenet.config import ENV_TEMPLATE, Config
from homenet.macs import is_randomized, normalize
from homenet.poll import PollResult, local_now, poll
from homenet.presence import host_key, label, new_device, unknown_devices, update_people

RANDOM_NOTE = ("This is a private (randomised) address. It stays the same on this Wi-Fi unless the phone is set to "
               "rotate it. See the README: 'Finding your phone's address'.")


def _config(ctx: click.Context) -> Config:
    try:
        return Config.load(ctx.obj.get("env_file") if ctx.obj else None)
    except ValueError as e:
        raise click.ClickException(str(e)) from None


def _load(cfg: Config) -> dict:
    try:
        return store.load(cfg.home)
    except RuntimeError as e:
        raise click.ClickException(str(e)) from None


def resolve(state: dict, cfg: Config, ref: str) -> str:
    """A MAC, a number from 'python -m homenet unknown', a hostname, or a device name -> the device key."""
    devices = state.get("devices", {})
    ref = ref.strip()
    mac = normalize(ref)
    if mac:
        if mac in devices:
            return mac
        raise click.ClickException(f"{mac} hasn't been seen yet. Use 'python -m homenet add {mac} \"Name\"' to name it anyway.")
    number = ref.lstrip("#")
    if number.isdigit():
        items = unknown_devices(state, cfg, include_all=True)
        i = int(number)
        if 1 <= i <= len(items):
            return items[i - 1][0]
        raise click.ClickException(f"There's no unknown device #{i}. See 'python -m homenet unknown --all'.")
    if ref in devices:
        return ref
    low = ref.lower()
    matches = [k for k, d in devices.items()
               if low in {(d.get("name") or "").lower(), (d.get("hostname") or "").lower(),
                          (d.get("hostname") or "").split(".")[0].lower(), (d.get("host") or "").lower()}]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise click.ClickException(f"'{ref}' matches {len(matches)} devices. Use the MAC address instead.")
    raise click.ClickException(f"No device matches '{ref}'.")


def _name_device(state: dict, key: str, name: str, person: str | None) -> dict:
    dev = state["devices"][key]
    dev.update(name=name, person=person or None, ignored=False, home=None, home_since=None)
    return dev


def _save(cfg: Config, state: dict) -> None:
    """Save after naming, ignoring or forgetting, with Home/Away worked out straight away instead of at the next
    check. A person's first look never raises an arrival, so nothing is announced or lost by doing it here."""
    update_people(state, local_now(), cfg)
    store.save(cfg.home, state)


def _people(state: dict) -> list[str]:
    names = set(state.get("people", {})) | {d["person"] for d in state.get("devices", {}).values() if d.get("person")}
    return sorted(names, key=str.lower)


def _named_message(name: str, person: str | None) -> str:
    return click.style(f"  Named '{name}'" + (f" for {person}." if person else "."), fg="green")


@click.group()
@click.version_option(__version__, prog_name="homenet")
@click.option("--env-file", "-e", type=click.Path(dir_okay=False),
              help="Settings file (default: .env here, then ~/.homenet/.env)")
@click.pass_context
def main(ctx: click.Context, env_file):
    """Your home network: who's home, unknown devices, and a live Wi-Fi / Bluetooth monitor ('web')."""
    ctx.ensure_object(dict)
    ctx.obj["env_file"] = env_file


# ------------------------------------------------------------------ scanning

def _show_scan(result: PollResult, state: dict) -> list:
    rows = []
    click.echo(f"{result.lan_count} on the network" + (f" (pinged {result.swept} addresses first)" if result.swept else "")
               + f", {result.ble_count} Bluetooth nearby.")
    for problem in result.problems:
        click.secho(f"  ! {problem}", fg="yellow")
    devices = state.get("devices", {})
    extra_ips: dict[str, int] = {}
    for s in result.sightings:
        if any(r[1].mac == s.mac and r[1].kind == s.kind for r in rows):  # e.g. a mesh unit answering for several IPs
            extra_ips[s.mac] = extra_ips.get(s.mac, 0) + 1
            continue
        key = s.mac
        dev = devices.get(key)
        if dev is None:  # followed by hostname
            key, dev = next(((k, d) for k, d in devices.items() if d.get("host") and d.get("mac") == s.mac), (key, {}))
        rows.append((key, s, dev))
    if rows:
        click.secho(f"\n  {'#':>3}  {'Type':<4} {'Address':<17}  {'IP / signal':<15} {'Device':<30} Named", dim=True)
    for i, (key, s, dev) in enumerate(rows, 1):
        known = click.style(dev["name"], fg="green") if dev.get("name") else (
            click.style("ignored", fg="bright_black") if dev.get("ignored") else "")
        what = (s.hostname or s.name or ("private address" if is_randomized(s.mac) else dev.get("vendor"))
                or "unknown maker")
        what = what if len(what) <= 30 else what[:29] + "~"
        where = s.ip or (f"{s.rssi} dBm" if s.rssi is not None else "")
        if extra_ips.get(s.mac):
            where += f" +{extra_ips[s.mac]}"
        kind = "BLE" if s.kind == "ble" else "LAN"
        click.echo(f"  {i:>3}  {kind:<4} {s.mac:<17}  {where:<15} {what:<30} {known}")
    return rows


def _pick_and_name(cfg: Config, state: dict, rows: list) -> None:
    """Name devices chosen from the scan list, one at a time, saving after each."""
    unnamed = sum(1 for _, _, d in rows if not d.get("name"))
    chosen = menus.ask_selection(
        f"\nWhich ones to name? Numbers like 1 4 6-8, 'all', or Enter to finish ({unnamed} not named yet)", len(rows))
    named = 0
    try:
        for step, i in enumerate(chosen, 1):
            key, s, _ = rows[i - 1]
            dev = state["devices"].setdefault(key, new_device(s.kind, mac=s.mac))
            menus.heading(f"#{i}  {label(dev)}", step, len(chosen))
            for line in menus.describe(dev, s.mac, s.ip):
                click.secho(line, fg="bright_black")
            name = menus.ask_name(dev)
            if name is menus.SKIP:
                click.secho("  Skipped.", fg="bright_black")
                continue
            person = menus.ask_person(_people(state), dev.get("person"))
            _name_device(state, key, name, person)
            _save(cfg, state)
            named += 1
            click.echo(_named_message(name, person))
            if is_randomized(s.mac) and s.kind == "lan":
                click.secho(f"  {RANDOM_NOTE}", fg="bright_black")
    except click.Abort:
        click.echo("\nStopped. Everything named so far is saved.")
    if chosen:
        click.secho(f"\n{named} named and saved." if named else "\nNothing changed.", fg="green" if named else None)


@main.command()
@click.option("--no-ble", is_flag=True, help="Skip the Bluetooth scan")
@click.option("--no-sweep", is_flag=True, help="Just read the neighbour table; don't ping the local network first")
@click.option("--pick", is_flag=True, help="Choose devices from the list to name")
@click.pass_context
def scan(ctx, no_ble, no_sweep, pick):
    """Check once now and list what's around."""
    cfg = _config(ctx)
    click.echo("Checking" + ("" if no_sweep or not cfg.sweep else " (pinging your local network)")
               + ("" if no_ble or not cfg.ble else f" and listening for Bluetooth for {cfg.ble_seconds}s") + "...")
    result = poll(cfg, sweep=False if no_sweep else None, use_ble=False if no_ble else None)
    state = _load(cfg)
    rows = _show_scan(result, state)
    if rows and pick:
        _pick_and_name(cfg, state, rows)
    elif rows:
        click.echo("\nName one with: python -m homenet add <mac> \"Paul's phone\" --person Paul   (or scan --pick)")


@main.command()
@click.argument("target")
@click.argument("name")
@click.option("--person", "-p", help="Who it belongs to; their Home/Away follows this device")
@click.option("--ble", "is_ble", is_flag=True, help="It's a Bluetooth address (for a device not seen yet)")
@click.pass_context
def add(ctx, target, name, person, is_ble):
    """Name a device by its MAC address (as used on this network) or by its hostname.

    \b
      python -m homenet add aa:bb:cc:dd:ee:ff "Paul's phone" --person Paul
      python -m homenet add pauls-iphone "Paul's phone" --person Paul   (by hostname)
    """
    cfg = _config(ctx)
    state = _load(cfg)
    devices = state["devices"]
    mac = normalize(target)
    if mac:
        key = mac
        if key not in devices:
            devices[key] = new_device("ble" if is_ble else "lan", mac=mac)
            devices[key]["vendor"] = oui.Vendors.for_config(cfg).lookup(mac, online=not is_ble)
    else:
        if is_ble:
            raise click.ClickException("Bluetooth devices are named by address, not hostname.")
        host = target.strip().lower()
        key = host_key(host)
        if key not in devices:
            devices[key] = new_device("lan", host=host)
        # an unnamed record already seen under this hostname is now covered by the rule
        for k, d in list(devices.items()):
            if k != key and not d.get("name") and (d.get("hostname") or "").lower().split(".")[0] == host.split(".")[0]:
                for f in ("first_seen", "last_seen", "ip", "hostname", "mac", "randomized", "vendor"):
                    devices[key][f] = devices[key].get(f) or d.get(f)
                del devices[k]
    _name_device(state, key, name, person)
    _save(cfg, state)
    click.secho(f"Named {target} '{name}'" + (f" for {person}." if person else "."), fg="green")
    if mac and is_randomized(mac) and not is_ble:
        click.secho(RANDOM_NOTE, fg="bright_black")


@main.command("name")
@click.argument("ref")
@click.argument("name")
@click.option("--person", "-p", help="Who it belongs to")
@click.pass_context
def name_cmd(ctx, ref, name, person):
    """Name a device you've seen: by MAC, or by its number in 'python -m homenet unknown'."""
    cfg = _config(ctx)
    state = _load(cfg)
    key = resolve(state, cfg, ref)
    dev = _name_device(state, key, name, person)
    _save(cfg, state)
    click.secho(f"Named {dev.get('mac') or key} '{name}'" + (f" for {person}." if person else "."), fg="green")


@main.command()
@click.argument("ref")
@click.option("--undo", is_flag=True, help="Stop ignoring it")
@click.pass_context
def ignore(ctx, ref, undo):
    """Stop listing an unknown device (a neighbour's, the router, ...). By MAC or number."""
    cfg = _config(ctx)
    state = _load(cfg)
    key = resolve(state, cfg, ref)
    dev = state["devices"][key]
    dev["ignored"] = not undo
    _save(cfg, state)
    click.echo(f"{'No longer ignoring' if undo else 'Ignoring'} {label(dev)}.")


@main.command()
@click.argument("ref")
@click.pass_context
def forget(ctx, ref):
    """Delete a device's record completely (named or not)."""
    cfg = _config(ctx)
    state = _load(cfg)
    key = resolve(state, cfg, ref)
    dev = state["devices"].pop(key)
    _save(cfg, state)
    click.echo(f"Forgot {label(dev)}.")


# ------------------------------------------------------------------ views

@main.command()
@click.pass_context
def people(ctx):
    """Each person: Home or Away, and since when."""
    cfg = _config(ctx)
    data = board_data(_load(cfg), local_now(), cfg)
    if not data["people"]:
        click.echo("No people yet. Name a device with: python -m homenet add <mac> \"Paul's phone\" --person Paul")
        return
    for p in data["people"]:
        mark = click.style("Home", fg="green", bold=True) if p["home"] else click.style("Away", fg="bright_black", bold=True)
        devices = ", ".join(d["name"] for d in p["devices"])
        click.echo(f"{p['name']:<16} {mark}  since {p['since']:<14} ({devices})")
    click.echo(f"\nLast check {data['last_poll']} ({data['last_poll_ago']}). "
               f"Away means not seen for {cfg.away_minutes} minutes.")


@main.command()
@click.pass_context
def devices(ctx):
    """Your named devices."""
    cfg = _config(ctx)
    data = board_data(_load(cfg), local_now(), cfg)
    if not data["devices"]:
        click.echo("No named devices yet.")
    for d in data["devices"]:
        state = click.style("home", fg="green") if d["home"] else "away"
        addr = d["mac"] or "-"
        by = f"(by hostname {d['host']})" if d["host"] else ""
        click.echo(f"{d['name']:<24} {d['person'] or '':<12} {state:<6} {addr:<18} seen {d['last_seen_ago']} {by}")


@main.command()
@click.option("--all", "show_all", is_flag=True, help="Include Bluetooth devices seen on only one day")
@click.option("--pick", is_flag=True, help="Go through them one at a time: name, ignore or forget each")
@click.pass_context
def unknown(ctx, show_all, pick):
    """Devices you haven't named. FLAG = seen on several separate days."""
    cfg = _config(ctx)
    state = _load(cfg)
    data = board_data(state, local_now(), cfg, all_unknown=show_all)
    if not data["unknown"]:
        click.echo("No unknown devices." + ("" if show_all else " (Try --all for passing Bluetooth devices.)"))
        return
    for u in data["unknown"]:
        flag = click.style("FLAG", fg="red", bold=True) if u["flagged"] else "    "
        click.echo(f"{flag} #{u['number']:<3} {unknown_summary(u)}  first {u['first_seen']}")
    click.echo(f"\nFlagged after {cfg.unknown_days} separate days and {cfg.unknown_min_sightings} sightings.")
    if pick:
        _sort_out_unknown(cfg, state, data["unknown"])
    else:
        click.echo("Next: python -m homenet unknown --pick   (or: python -m homenet name <#> \"Name\" -p Someone, "
                   "python -m homenet ignore <#>)")


def _sort_out_unknown(cfg: Config, state: dict, rows: list[dict]) -> None:
    """Walk through unknown devices: name, ignore, forget or skip each, saving after each change."""
    flagged = [u["number"] for u in rows if u["flagged"]]
    hint = f"Enter for the {len(flagged)} flagged" if flagged else "Enter to finish"
    chosen = menus.ask_selection(f"\nWhich ones to go through? Numbers like 1 4 6-8, 'all', or {hint}",
                                 len(rows), default=flagged)
    tally = {"named": 0, "ignored": 0, "forgotten": 0}
    try:
        for step, number in enumerate(chosen, 1):
            row = rows[number - 1]
            key, dev = row["key"], state["devices"].get(row["key"])
            if dev is None:
                continue
            menus.heading(f"#{number}  {label(dev)}", step, len(chosen))
            if row["flagged"]:
                click.echo("  " + click.style("FLAG", fg="red", bold=True)
                           + click.style("  seen on several separate days", fg="bright_black"))
            for line in menus.describe(dev):
                click.secho(line, fg="bright_black")
            action = menus.ask_action()
            if action == "q":
                break
            if action == "s":
                continue
            if action == "n":
                name = menus.ask_name(dev)
                if name is menus.SKIP:
                    click.secho("  Skipped.", fg="bright_black")
                    continue
                person = menus.ask_person(_people(state), dev.get("person"))
                _name_device(state, key, name, person)
                click.echo(_named_message(name, person))
                tally["named"] += 1
            elif action == "i":
                dev["ignored"] = True
                click.secho(f"  Ignored. Undo with: python -m homenet ignore {dev.get('mac') or key} --undo",
                            fg="bright_black")
                tally["ignored"] += 1
            elif action == "f":
                if not click.confirm("  Delete its record completely?", default=False):
                    continue
                del state["devices"][key]
                click.secho("  Forgotten.", fg="bright_black")
                tally["forgotten"] += 1
            _save(cfg, state)
    except click.Abort:
        click.echo("\nStopped. Changes so far are saved.")
    done = [f"{n} {what}" for what, n in tally.items() if n]
    if chosen:
        click.secho("\n" + (", ".join(done).capitalize() + ". Saved." if done else "Nothing changed."),
                    fg="green" if done else None)


@main.command()
@click.option("--watch", type=int, metavar="SECONDS", help="Redraw every few seconds (Ctrl+C to stop)")
@click.option("--all", "show_all", is_flag=True, help="Include passing Bluetooth devices")
@click.pass_context
def board(ctx, watch, show_all):
    """The who's-around board in the terminal (reads saved results; 'run' does the checking)."""
    cfg = _config(ctx)
    while True:
        text = render_text(board_data(_load(cfg), local_now(), cfg, all_unknown=show_all), style=click.style)
        if watch:
            click.clear()
        click.echo(text)
        if not watch:
            return
        try:
            time.sleep(watch)
        except KeyboardInterrupt:
            return


# ------------------------------------------------------------------ background

@main.command()
@click.option("--every", type=int, help="Minutes between checks (default from settings, 5)")
@click.option("--once", is_flag=True, help="Check once and exit (what the scheduled task does)")
@click.option("--log", "log_file", type=click.Path(dir_okay=False), help="Also append what happens to this file")
@click.option("--no-toasts", is_flag=True, help="Don't show Windows notifications")
@click.pass_context
def run(ctx, every, once, log_file, no_toasts):
    """Keep checking every few minutes, with a notification when someone comes or goes."""
    cfg = _config(ctx)
    every = every or cfg.every_minutes

    def log(message: str):
        line = f"{local_now():%Y-%m-%d %H:%M:%S} {message}"
        click.echo(line)
        if log_file:
            Path(log_file).parent.mkdir(parents=True, exist_ok=True)
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    if not once:
        click.echo(f"Checking every {every} minutes. Ctrl+C to stop. Data: {cfg.home}")
    while True:
        try:
            result = poll(cfg)
            log(f"checked: {result.lan_count} on the network, {result.ble_count} Bluetooth"
                + "".join(f"; {p}" for p in result.problems))
            for event in result.events:
                log(f"  {event.text}")
            notify.send(result.events, enabled=cfg.toasts and not no_toasts)
        except Exception as e:  # keep going; one bad check shouldn't stop the loop
            log(f"check failed: {e}")
            if once:
                sys.exit(1)
        if once:
            return
        try:
            time.sleep(every * 60)
        except KeyboardInterrupt:
            click.echo("Stopped.")
            return


@main.command()
@click.option("--log", "log_file", type=click.Path(dir_okay=False), help="Also append what happens to this file")
@click.option("--no-toasts", is_flag=True, help="Don't show Windows notifications")
@click.pass_context
def check(ctx, log_file, no_toasts):
    """Check who's home once and exit (what the scheduled task runs; same as 'run --once')."""
    ctx.invoke(run, every=None, once=True, log_file=log_file, no_toasts=no_toasts)


@main.group()
def autorun():
    """Check automatically in the background with Windows Task Scheduler."""


@autorun.command("install")
@click.option("--every", type=int, help="Minutes between checks (default from settings, 5)")
@click.pass_context
def autorun_install(ctx, every):
    """Check every few minutes while you're logged in, with no window."""
    cfg = _config(ctx)
    every = every or cfg.every_minutes
    log_file = cfg.home / "run.log"
    ok, message = autorun_task.install(every, log_file)
    if not ok:
        raise click.ClickException(message)
    click.secho(f"Installed: checks every {every} minutes.", fg="green")
    click.echo(f"What happens is logged to {log_file}")


@autorun.command("remove")
def autorun_remove():
    """Stop the automatic checks."""
    ok, message = autorun_task.remove()
    if not ok:
        raise click.ClickException(message or "Couldn't remove the task (maybe it isn't installed).")
    click.secho("Removed. Nothing runs in the background now.", fg="green")


@autorun.command("status")
def autorun_status():
    """Is the automatic check installed, and when did it last run?"""
    ok, message = autorun_task.status()
    click.echo(message)


# ------------------------------------------------------------------ web, setup

def _relaunch_as_admin(args: list[str]) -> bool:
    """Start this command again elevated (a UAC prompt appears). True when Windows started it."""
    import ctypes
    import subprocess
    params = subprocess.list2cmdline(["-m", "homenet", *args])
    result = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, str(Path.cwd()), 1)
    return result > 32


def _on_console_close(monitor) -> None:
    """Closing the console window, logoff or shutdown give only a few seconds: stop pktmon so it never keeps
    recording in the background (the next start converts the trace)."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    def handler(event):
        if event in (2, 5, 6):  # CTRL_CLOSE, CTRL_LOGOFF, CTRL_SHUTDOWN
            monitor.capture.stop_fast()
            if monitor.ble is not None:
                monitor.ble.stop_recording()
            return True
        return False  # Ctrl+C / Ctrl+Break: Python's own handling

    _on_console_close.handler = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)(handler)  # must stay alive
    ctypes.windll.kernel32.SetConsoleCtrlHandler(_on_console_close.handler, True)


def _port_in_use(port: int) -> bool:
    """Would the page fail to start on this port? (The same exclusive bind the server uses.)"""
    import socket
    s = socket.socket()
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def _homenet_on(port: int) -> bool:
    """Is the program on this port another homenet?"""
    import json
    import urllib.request
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/live", timeout=2) as r:
            return "monitor" in json.loads(r.read(1_000_000))
    except (OSError, ValueError):
        return False


def _port_busy_message(port: int) -> str:
    if _homenet_on(port):
        return (f"homenet is already open at http://127.0.0.1:{port}/. Close that copy first (its window, or Stop on "
                f"\"homenet - dashboard\" in the Tool Launcher), then try again. Only one copy can use port {port}.")
    return (f"Port {port} is already in use by another program, so the page can't start there "
            f"(http://127.0.0.1:{port}/ would show that program instead). Stop it, or pick another port with --port "
            "or HOMENET_PORT in the settings file.")


@main.command()
@click.option("--port", type=int, help="Port (default 8765)")
@click.option("--open", "open_browser", is_flag=True, help="Open the page in your browser")
@click.option("--admin", is_flag=True, help="Restart as administrator so packet capture works (asks first)")
@click.option("--no-monitor", is_flag=True, help="Only the who's-home board: no live Wi-Fi/Bluetooth/ping monitor")
@click.option("--lan", is_flag=True, help="Let your phone open the page over the home Wi-Fi (with the access key)")
@click.option("--elevated", is_flag=True, hidden=True)  # set by --admin's relaunch: keep the window open on errors
@click.pass_context
def web(ctx, port, open_browser, admin, no_monitor, lan, elevated):
    """The homenet page at http://127.0.0.1:8765: who's home plus the live monitor.

    Only this PC can open it, unless --lan (or HOMENET_LAN=true) lets phones on your network in with the access key."""
    from homenet.monitor import system

    if admin and sys.platform == "win32" and not system.is_admin():
        cfg = _config(ctx)
        if _port_in_use(port or cfg.port):  # say so here, before the Windows prompt, where it can be read
            raise click.ClickException(_port_busy_message(port or cfg.port))
        args = ["web"] + (["--port", str(port)] if port else []) + (["--open"] if open_browser else []) + \
            (["--lan"] if lan else []) + ["--admin", "--elevated"]
        if ctx.obj and ctx.obj.get("env_file"):
            args = ["--env-file", ctx.obj["env_file"]] + args
        if not _relaunch_as_admin(args):
            raise click.ClickException("Windows didn't start the administrator copy (the prompt was declined?).")
        click.echo("Started homenet as administrator in a new window. This window can be closed.")
        return
    try:
        _serve(ctx, port, open_browser, no_monitor, lan)
    except (click.ClickException, Exception) as e:
        if not elevated:
            raise
        # the administrator window closes as soon as homenet exits, so keep the reason on screen
        if isinstance(e, click.ClickException):
            e.show()
        else:
            import traceback
            traceback.print_exc()
        input("\nhomenet couldn't start. Press Enter to close this window.")
        sys.exit(1)


def _serve(ctx, port, open_browser, no_monitor, lan=False) -> None:
    from homenet import remote
    from homenet.web import make_server

    cfg = _config(ctx)
    port = port or cfg.port
    access = remote.LanAccess(remote.load_key(cfg.home)) if (lan or cfg.lan) else None
    monitor = None
    if not no_monitor:
        from homenet.monitor.engine import Monitor
        monitor = Monitor(cfg)
    try:
        server = make_server(lambda: board_data(store.load(cfg.home), local_now(), cfg), port, monitor=monitor,
                             surveys=cfg.surveys, lan=access)
    except OSError:
        raise click.ClickException(_port_busy_message(port)) from None
    if monitor is not None:
        monitor.start()
        _on_console_close(monitor)
    url = f"http://127.0.0.1:{port}/"
    if access is None:
        click.echo(f"homenet at {url}  (only reachable from this PC). Ctrl+C or close this window to stop.")
    else:
        click.echo(f"homenet at {url}. Ctrl+C or close this window to stop.")
        click.echo(f"On your phone (same Wi-Fi), open:  {access.link(port)}")
        click.echo("If Windows Firewall asks about Python, allow it on Private networks only.")
    if monitor is not None and monitor.admin:
        click.echo("Running as administrator: packet capture is available on the Tools tab.")
    click.echo("Who's home comes from the scheduled check ('python -m homenet autorun install').")
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        click.echo("Stopping...")
    finally:
        server.server_close()
        if monitor is not None:
            for line in monitor.stop():
                click.echo(line)
        click.echo("Stopped.")
        if monitor is not None and monitor.ble is not None:
            import os
            os._exit(0)  # bleak's Windows watcher can otherwise hold up the exit


@main.command()
@click.option("--wait", type=float, default=6, show_default=True, help="Seconds to listen before saving")
@click.pass_context
def snapshot(ctx, wait):
    """Save one snapshot of Wi-Fi, Bluetooth and network health (JSON plus a text summary)."""
    from homenet.monitor import records
    from homenet.monitor.engine import Monitor

    cfg = _config(ctx)
    monitor = Monitor(cfg)
    click.echo(f"Listening for {wait:g} s...")
    monitor.start()
    time.sleep(wait)
    if monitor.bt is not None:
        monitor.bt.ready.wait(15)
    monitor.refresh()
    path = records.save_snapshot(monitor.live(), cfg.captures)
    monitor.stop()
    click.echo(records.text_summary(monitor.live()))
    click.secho(f"Saved {path} and {path.with_suffix('.txt').name}", fg="green")
    if monitor.ble is not None:
        import os
        sys.stdout.flush()
        os._exit(0)  # bleak's Windows watcher can otherwise hold up the exit


@main.group("survey")
def survey_group():
    """Wi-Fi site surveys (record rooms on the web page's Survey tab)."""


@survey_group.command("report")
@click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--open", "open_report", is_flag=True, help="Open the report afterwards")
def survey_report(file, open_report):
    """Write the HTML report for a survey .json file (saved next to it)."""
    from homenet.monitor.survey import Survey
    try:
        survey = Survey(file)
    except ValueError as e:
        raise click.ClickException(f"{file} isn't a survey file: {e}") from None
    if not survey.summaries():
        raise click.ClickException("That survey has no rooms recorded yet.")
    path = survey.write_report()
    click.secho(f"Report: {path}", fg="green")
    if open_report:
        import webbrowser
        webbrowser.open(path.as_uri())


@main.group("phone")
def phone_group():
    """Opening homenet from your phone (with 'web --lan')."""


@phone_group.command("key")
@click.option("--new", "rotate", is_flag=True, help="Make a new key; phones using the old one must open the new link")
@click.option("--port", type=int, help="Port for the link (default HOMENET_PORT, 8765)")
@click.pass_context
def phone_key(ctx, rotate, port):
    """Show the link (with the access key) to open on your phone."""
    from homenet import lan, remote
    cfg = _config(ctx)
    key = remote.load_key(cfg.home, new=rotate)
    click.echo(remote.link(lan.local_ipv4(), port or cfg.port, key))
    if rotate:
        click.echo("New key saved. Restart 'python -m homenet web --lan' so it uses it.")
    if not cfg.lan:
        click.echo("Start the page with 'python -m homenet web --lan' (or set HOMENET_LAN=true) so the phone can reach it.")


@main.group("oui")
def oui_group():
    """The offline list of device makers."""


@oui_group.command("update")
@click.pass_context
def oui_update(ctx):
    """Refresh the full maker list now: download it, or use the installed Wireshark's if that fails."""
    cfg = _config(ctx)
    try:
        count, source = oui.download(cfg.home), "downloaded"
    except Exception as e:
        try:
            count, source = oui.from_wireshark(cfg.home, force=True), "from the installed Wireshark"
            click.echo(f"Couldn't download it ({e}), so the installed Wireshark's list was used.")
        except Exception as e2:
            fallback = "the saved list" if (cfg.home / oui.FULL_FILE).is_file() else "the small built-in list"
            raise click.ClickException(f"Couldn't download it ({e}) or use Wireshark's ({e2}). "
                                       f"{fallback.capitalize()} still works.") from None
    click.secho(f"Saved {count:,} maker prefixes ({source}) to {cfg.home / oui.FULL_FILE}.", fg="green")


@oui_group.command("lookup")
@click.argument("mac")
@click.option("--online", is_flag=True,
              help="Also ask maclookup.app (sends only the 6-digit maker prefix) and show its details")
@click.pass_context
def oui_lookup(ctx, mac, online):
    """Who made a device, from its MAC address."""
    cfg = _config(ctx)
    norm = normalize(mac)
    if not norm:
        raise click.ClickException(f"'{mac}' isn't a MAC address.")
    if is_randomized(norm):
        click.echo("Private (randomised) address: the maker can't be told from it.")
        return
    vendors = oui.Vendors.load(cfg.home)
    local = vendors.lookup(norm)
    if not online:
        if local:
            click.echo(local)
        elif cfg.maclookup:
            found = oui.Vendors.for_config(cfg).lookup(norm)
            click.echo(found or "Not in the offline list, and maclookup.app didn't know it either.")
        else:
            click.echo(f"Not in the {vendors.source}. Try 'python -m homenet oui update', or add --online.")
        return
    from homenet.maclookup import Online
    service = Online(cfg.home, cfg.maclookup_key)
    answer = service.answer(norm, force=True)
    click.echo(f"Offline list:    {local or 'not listed'}")
    if answer is None:
        raise click.ClickException(f"maclookup.app couldn't answer: {service.problem or 'no reply'}")
    if not answer.found:
        click.echo(f"maclookup.app:   no maker registered for {answer.prefix}")
        return
    click.echo(f"maclookup.app:   {answer.vendor}")
    details = [x for x in (answer.country, answer.block_type and f"block {answer.block_type}",
                           answer.updated and f"updated {answer.updated}") if x]
    if details:
        click.echo(f"                 {', '.join(details)}")


@main.command()
@click.pass_context
def status(ctx):
    """Settings, data folder and what's working."""
    cfg = _config(ctx)
    state = _load(cfg)
    has_ble, why = ble.available()
    named = sum(1 for d in state["devices"].values() if d.get("name"))
    click.echo(f"Data folder:     {cfg.home}")
    click.echo(f"Last check:      {when(state.get('last_poll'), local_now())}")
    click.echo(f"Devices:         {named} named, {len(state['devices']) - named} others recorded")
    click.echo(f"Away after:      {cfg.away_minutes} min unseen; check every {cfg.every_minutes} min")
    click.echo(f"Unknown flag:    {cfg.unknown_days} separate days and {cfg.unknown_min_sightings} sightings")
    click.echo(f"Ping sweep:      {'on (your own /24 only)' if cfg.sweep else 'off'}")
    click.echo(f"Bluetooth:       {'on' if cfg.ble else 'off'}; {why}; keeps signals of {cfg.ble_min_rssi} dBm or stronger")
    click.echo(f"Maker list:      {oui.Vendors.load(cfg.home).source}")
    click.echo(f"Online makers:   {'maclookup.app for unknown prefixes (prefix only)' if cfg.maclookup else 'off'}"
               f"{'; API key set' if cfg.maclookup and cfg.maclookup_key else ''}")
    click.echo(f"Notifications:   {'on' if cfg.toasts else 'off'}")
    if sys.platform == "win32":
        click.echo(f"Autorun:         {'installed' if autorun_task.status()[0] else 'not installed'}")


@main.command()
@click.option("--force", is_flag=True, help="Overwrite an existing settings file")
@click.pass_context
def init(ctx, force):
    """Create a settings file (all optional) in the data folder."""
    cfg = _config(ctx)
    path = cfg.home / ".env"
    if path.exists() and not force:
        raise click.ClickException(f"{path} already exists (use --force to overwrite).")
    cfg.home.mkdir(parents=True, exist_ok=True)
    path.write_text(ENV_TEMPLATE, encoding="utf-8")
    click.echo(f"Wrote {path}. Edit it to change thresholds; everything has a sensible default.")
