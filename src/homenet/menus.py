"""The interactive bits: picking from a numbered list and naming or sorting out devices one at a time."""

from __future__ import annotations

import click

from homenet.macs import is_randomized

SKIP = object()  # the user pressed Enter: leave this one alone


def parse_selection(text: str, count: int) -> tuple[list[int], list[str]]:
    """'1 4, 6-8' or 'all' -> ([1, 4, 6, 7, 8], problems). Numbers are 1-based, in the order given, no repeats."""
    chosen: list[int] = []
    problems: list[str] = []
    for part in text.replace(",", " ").split():
        if part.lower() in ("all", "*"):
            numbers = range(1, count + 1)
        elif "-" in part.strip("-"):
            lo, _, hi = part.partition("-")
            if not (lo.isdigit() and hi.isdigit()) or int(lo) > int(hi):
                problems.append(f"'{part}' isn't a range like 3-6")
                continue
            numbers = range(int(lo), int(hi) + 1)
        elif part.lstrip("#").isdigit():
            numbers = [int(part.lstrip("#"))]
        else:
            problems.append(f"'{part}' isn't a number")
            continue
        outside = [n for n in numbers if not 1 <= n <= count]
        if outside:
            problems.append(f"{part} is outside 1-{count}")
            continue
        chosen += [n for n in numbers if n not in chosen]
    return chosen, problems


def ask_selection(prompt: str, count: int, default: list[int] | None = None) -> list[int]:
    """Ask until the answer makes sense. Enter means the default (none, unless given); q means none."""
    while True:
        text = click.prompt(prompt, default="", show_default=False).strip()
        if not text:
            return list(default or [])
        if text.lower() in ("q", "quit", "none"):
            return []
        chosen, problems = parse_selection(text, count)
        if not problems:
            return chosen
        click.secho("  " + "; ".join(problems) + f". Use numbers from 1 to {count}, e.g. 1 4 6-8, or 'all'.",
                    fg="yellow")


def heading(text: str, n: int | None = None, total: int | None = None) -> None:
    step = click.style(f"[{n}/{total}] ", fg="cyan") if n and total and total > 1 else ""
    click.echo("\n" + step + click.style(text, bold=True))


def describe(dev: dict, mac: str | None = None, ip: str | None = None) -> list[str]:
    """Short facts that help someone recognise a device."""
    mac = mac or dev.get("mac")
    facts = []
    maker = "private address (no maker)" if mac and is_randomized(mac) else dev.get("vendor")
    for title, value in (("Address", mac or dev.get("host")), ("Maker", maker),
                         ("Hostname", dev.get("hostname")), ("Bluetooth name", dev.get("ble_name")),
                         ("IP", ip or dev.get("ip"))):
        if value:
            facts.append(f"  {title + ':':<16}{value}")
    if dev.get("sightings"):
        facts.append(f"  {'Seen:':<16}{dev['sightings']}x on {dev.get('days_seen', 0)} day(s)")
    return facts


def suggest_name(dev: dict) -> str:
    """A starting point for the name: the device's own name, if it has one."""
    if dev.get("name"):
        return dev["name"]
    host = (dev.get("hostname") or "").split(".")[0]
    return host or dev.get("ble_name") or ""


def ask_name(dev: dict) -> object:
    """A name, or SKIP when the user just presses Enter with nothing suggested."""
    suggestion = suggest_name(dev)
    hint = " (Enter to keep it)" if dev.get("name") else (" (Enter to use it)" if suggestion else " (Enter to skip)")
    text = click.prompt("  Name" + hint, default=suggestion, show_default=bool(suggestion)).strip()
    return text or SKIP


def ask_person(people: list[str], current: str | None = None) -> str | None:
    """Who it belongs to. Offers the people already known; '-' clears it."""
    if people:
        click.echo(click.style("  People so far: ", fg="bright_black") + ", ".join(people))
    hint = "Enter keeps it, - for nobody" if current else "Enter for nobody, e.g. the TV"
    text = click.prompt(f"  Whose is it? ({hint})", default=current or "", show_default=bool(current)).strip()
    if text == "-":
        return None
    match = next((p for p in people if p.lower() == text.lower()), None)
    return match or text or None


ACTIONS = {"n": "name it", "i": "ignore it", "f": "forget it", "s": "skip", "q": "stop here"}


def ask_action() -> str:
    menu = "  ".join(click.style(f"[{k}]", fg="cyan") + " " + label for k, label in ACTIONS.items())
    click.echo("  " + menu)
    return click.prompt("  Choose", type=click.Choice(list(ACTIONS), case_sensitive=False),
                        default="s", show_choices=False).lower()
