"""Your own network's access points, grouped into the physical units (router, mesh points, extenders) they belong to,
and which band and unit would serve this spot best.

A unit's radios all get addresses derived from one base address: usually only the first byte (the "locally
administered" variants for extra networks) and the low bits of the last byte differ, and some makers also change the
fourth byte per band. So radios are grouped by bytes 2, 3 and 5 plus the top half of byte 6. It's a heuristic, so the
page says "probably".
"""

from __future__ import annotations

from homenet.monitor.wifi import connected

BAND_ORDER = {"2.4 GHz": 0, "5 GHz": 1, "6 GHz": 2}
STRONGER_BAND = 8    # dB: another band on the same unit this much stronger is worth mentioning...
WEAK_LINK = -67      # ...when the link itself is weaker than this
STRONGER_UNIT = 10   # dB: another unit this much stronger on the same band and Windows hasn't moved


def unit_key(bssid: str) -> str:
    b = bssid.lower().split(":")
    if len(b) != 6:
        return bssid.lower()
    return f"{b[1]}:{b[2]}:{b[4]}:{b[5][0]}"


def mesh(nets: list[dict], ifaces: list[dict]) -> dict | None:
    """{ssid, units: [{name, key, current, radios: [...]}], advice: [{level, text}]}, or None when not connected."""
    link = connected(ifaces)
    if not link or not link.get("SSID"):
        return None
    ssid, cur = link["SSID"], (link.get("AP BSSID") or "").lower()
    radios = {n["bssid"]: dict(n) for n in nets if n["ssid"] == ssid}
    if cur and cur not in radios:  # not in the scan list yet: use what the link reports
        radios[cur] = {"ssid": ssid, "bssid": cur, "band": link.get("Band"), "radio": link.get("Radio type", ""),
                       "channel": int(link["Channel"]) if str(link.get("Channel", "")).isdigit() else None,
                       "rssi": link.get("rssi"), "signal": link.get("signal")}
    keys = {unit_key(b) for b in radios}
    for n in nets:  # hidden networks from the same units (backhaul links between mesh points, IoT networks)
        if n["ssid"] == "<hidden>" and unit_key(n["bssid"]) in keys:
            radios.setdefault(n["bssid"], dict(n))

    groups: dict[str, list[dict]] = {}
    for r in radios.values():
        groups.setdefault(unit_key(r["bssid"]), []).append({
            "bssid": r["bssid"], "band": r.get("band"), "channel": r.get("channel"), "rssi": r.get("rssi"),
            "radio": r.get("radio", ""), "hidden": r.get("ssid") == "<hidden>", "current": r["bssid"] == cur})
    units = []
    for n, key in enumerate(sorted(groups)):  # sorted by key, so the letters stay put as signals change
        rs = sorted(groups[key], key=lambda r: (r["hidden"], BAND_ORDER.get(r["band"], 9), -(r["rssi"] or -127)))
        units.append({"name": f"Unit {chr(65 + n)}" if n < 26 else f"Unit {n + 1}", "key": key, "radios": rs,
                      "current": any(r["current"] for r in rs),
                      "radio_types": sorted({r["radio"] for r in rs if r["radio"]}),
                      "best": max((r["rssi"] for r in rs if r["rssi"] is not None and not r["hidden"]), default=None)})
    return {"ssid": ssid, "units": units, "advice": advice(units, link)}


def _best(radios, band):
    rs = [r for r in radios if r["band"] == band and not r["hidden"] and r["rssi"] is not None]
    return max(rs, key=lambda r: r["rssi"]) if rs else None


def advice(units: list[dict], link: dict) -> list[dict]:
    mine = next((u for u in units if u["current"]), None)
    if not mine:
        return []
    here = next(r for r in mine["radios"] if r["current"])
    # compare scan readings with scan readings (the link's own RSSI is measured differently)
    now = here["rssi"] if here["rssi"] is not None else link.get("rssi")
    link_rssi = link.get("rssi") if link.get("rssi") is not None else now
    if now is None:
        return []
    out = []
    # 2.4 GHz is slow and crowded, so it's never the suggestion; only the single best other band is
    others = [o for o in (_best([r for r in mine["radios"] if not r["current"]], band)
                          for band in ("5 GHz", "6 GHz") if band != here["band"]) if o]
    other = max(others, key=lambda r: r["rssi"], default=None)
    if other:
        gain, band = other["rssi"] - now, other["band"]
        if gain >= STRONGER_BAND and link_rssi < WEAK_LINK:
            out.append({"level": "warn", "text": (
                f"{mine['name']}'s {band} radio is {gain} dB stronger here than the {here['band']} one you're on "
                f"({other['rssi']} vs {now} dBm in the scan). If this spot is slow or drops out, "
                f"prefer {band}: Device Manager → your Wi-Fi adapter → Advanced → "
                "Preferred Band, if your adapter has it.")})
    for u in units:
        if u is mine:
            continue
        other = _best(u["radios"], here["band"])
        if other and other["rssi"] - now >= STRONGER_UNIT:
            out.append({"level": "warn", "text": (
                f"{u['name']} is {other['rssi'] - now} dB stronger on {here['band']} ({other['rssi']} vs {now} dBm) "
                f"but Windows is staying on {mine['name']}. Turning Wi-Fi off and on makes it pick again; if it keeps "
                "happening, raise the adapter's Roaming Aggressiveness (Device Manager → Advanced).")})
    if not out:
        level = "ok" if link_rssi >= WEAK_LINK else "info"
        text = (f"You're on {mine['name']}'s {here['band']} radio, the best choice in range"
                + ("." if level == "ok" else f", though the signal ({link_rssi} dBm) is modest here."))
        out.append({"level": level, "text": text})
    return out
