"""Channel congestion and the clearest channel per band. All plain functions of the scan results."""

from __future__ import annotations

import re
from collections import Counter

CH24_CANDIDATES = (1, 6, 11)
CH5_CANDIDATES = (36, 40, 44, 48, 149, 153, 157, 161, 165)
CH5_DFS = tuple(range(52, 65, 4)) + tuple(range(100, 145, 4))
CHANGE_MARGIN = 30  # suggest a different channel only when it's this much clearer


def band_for_channel(ch: int | None) -> str:
    if ch is None:
        return "?"
    return "2.4 GHz" if ch <= 14 else "5 GHz"


def ch5_block(ch: int) -> int:
    """80 MHz block a 5 GHz channel sits in (36-48, 52-64, ... 149-161), since neighbours often run wide channels."""
    return (ch - 36) // 16 if ch < 149 else 100 + (ch - 149) // 16


def interference(ch: int, band: str, others: list[dict]) -> int:
    """Signal-weighted interference score for `ch`: lower is clearer."""
    score = 0.0
    for n in others:
        if n["band"] != band or not n["channel"]:
            continue
        if band.startswith("2.4"):
            score += n["signal"] * max(0.0, 1 - abs(n["channel"] - ch) / 5)  # 20 MHz channels overlap +-4
        elif band.startswith("5"):
            score += n["signal"] * (1 if n["channel"] == ch else 0.5 if ch5_block(n["channel"]) == ch5_block(ch) else 0)
    return round(score)


def channel_recommendations(nets: list[dict], my_ssids: set) -> tuple[dict, list[dict]]:
    """({band: [(score, channel, is_dfs), ...] best first}, the other networks), ignoring your own network's APs."""
    others = [n for n in nets if n["ssid"] not in my_ssids]
    recs = {"2.4 GHz": sorted((interference(c, "2.4 GHz", others), c, False) for c in CH24_CANDIDATES),
            "5 GHz": sorted((interference(c, "5 GHz", others), c, c in CH5_DFS) for c in CH5_CANDIDATES + CH5_DFS)}
    return recs, others


def _band_order(band: str) -> float:
    return float(re.sub(r"[^\d.]", "", band) or 0)


def usage(nets: list[dict], ifaces: list[dict]) -> list[dict]:
    """Access points per channel, per band: [{band, channels: [{channel, count, level, mine}]}].
    level: 'busy' (4+ APs, or 2+ with a strong one), 'shared' (2-3) or 'clear'."""
    by_band: dict[str, Counter] = {}
    for n in nets:
        if n["channel"]:
            by_band.setdefault(n["band"], Counter())[n["channel"]] += 1
    mine = {str(i.get("Channel")) for i in ifaces if i.get("connected")}
    out = []
    for band in sorted(by_band, key=_band_order):
        cells = []
        for ch, count in sorted(by_band[band].items()):
            strongest = max(x["signal"] for x in nets if x["channel"] == ch and x["band"] == band)
            level = "busy" if count >= 4 or (strongest >= 70 and count >= 2) else "shared" if count >= 2 else "clear"
            cells.append({"channel": ch, "count": count, "level": level, "mine": str(ch) in mine})
        out.append({"band": band, "channels": cells})
    return out


def advice(nets: list[dict], ifaces: list[dict]) -> dict:
    """The clearest channels per band, and whether your own network should move: {clearest, yours}."""
    links = [i for i in ifaces if i.get("connected")]
    recs, others = channel_recommendations(nets, {i.get("SSID") for i in links})
    clearest = {band: [{"channel": ch, "score": score, "dfs": dfs} for score, ch, dfs in ranked]
                for band, ranked in recs.items()}
    yours = []
    for i in links:
        if not str(i.get("Channel", "")).isdigit():
            continue
        ch = int(i["Channel"])
        band = i.get("Band") or band_for_channel(ch)
        if band not in recs:
            yours.append({"level": "ok", "text": f"You're on {band} channel {ch}: 6 GHz is rarely crowded."})
            continue
        mine, (best, best_ch, best_dfs) = interference(ch, band, others), recs[band][0]
        if best_ch != ch and mine - best >= CHANGE_MARGIN:
            yours.append({"level": "warn", "text": (
                f"You're on {band} channel {ch} (score {mine}). Channel {best_ch}{' (DFS)' if best_dfs else ''} "
                f"is clearer (score {best}). Change it in your router's settings.")})
        else:
            yours.append({"level": "ok", "text": f"You're on {band} channel {ch} (score {mine}): "
                                                 "no clearly better channel."})
    return {"clearest": clearest, "yours": yours}
