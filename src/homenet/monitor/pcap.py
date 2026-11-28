"""Reading the .pcapng files pktmon writes: fix how they're labelled, drop pktmon's duplicate copies, and summarise
what's in them. Pure Python, so it works without Wireshark; if Wireshark's tshark is installed it adds a cross-check.

Two pktmon quirks this deals with:
- On Wi-Fi it saves 802.11 data frames but labels the file Ethernet, so Wireshark shows garbage. clean() relabels it.
- It logs each packet at several points in Windows' network stack, so most packets appear two or three times a few
  microseconds apart (Wireshark then reports them as retransmissions). clean() keeps one copy.
"""

from __future__ import annotations

import ipaddress
import os
import shutil
import struct
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from homenet.monitor import system

LINKTYPE_ETHERNET, LINKTYPE_80211 = 1, 105
SHB, IDB, EPB = 0x0A0D0D0A, 1, 6
DUP_WINDOW = 0.010     # identical bytes within 10 ms on the same interface are pktmon's copies, not a resend
RESEND_AFTER = 0.010   # the same TCP data again after 10 ms is a real retransmission
ETHERTYPES = {0x0800, 0x86DD, 0x0806, 0x8100}
SNAP = b"\xaa\xaa\x03"


# ------------------------------------------------------------------ the file format

def _blocks(f):
    """(type, endian, raw block bytes) for each pcapng block, stopping quietly at a truncated end."""
    endian = "<"
    while True:
        head = f.read(8)
        if len(head) < 8:
            return
        if struct.unpack("<I", head[:4])[0] == SHB:
            magic = f.read(4)
            endian = "<" if magic == b"\x4d\x3c\x2b\x1a" else ">"
            blen = struct.unpack(endian + "I", head[4:])[0]
            rest = magic + f.read(max(0, blen - 12))
            btype = SHB
        else:
            btype, blen = struct.unpack(endian + "II", head)
            rest = f.read(max(0, blen - 8))
        if blen < 12 or len(rest) != blen - 8:
            return
        yield btype, endian, head + rest


def _ts_unit(idb_body: bytes, endian: str) -> float:
    """Seconds per timestamp tick, from the interface's if_tsresol option (default microseconds)."""
    i = 8
    while i + 4 <= len(idb_body):
        code, length = struct.unpack_from(endian + "HH", idb_body, i)
        if code == 0:
            break
        if code == 9 and length >= 1:
            v = idb_body[i + 4]
            return 2.0 ** -(v & 0x7F) if v & 0x80 else 10.0 ** -v
        i += 4 + (length + 3) // 4 * 4
    return 1e-6


def _epb(block: bytes, endian: str):
    iface, hi, lo, caplen = struct.unpack_from(endian + "IIII", block, 8)
    return iface, (hi << 32) | lo, block[28:28 + caplen]


def dot11(f: bytes):
    """An 802.11 data frame with an LLC/SNAP header -> (ethertype, payload offset, retry, from the access point).
    None for anything else (management frames, null data, still-encrypted frames)."""
    if len(f) < 24 or (f[0] & 0x0C) != 0x08:
        return None
    fc1, h = f[1], 24
    if fc1 & 0x40:
        return None
    if fc1 & 0x03 == 0x03:
        h += 6
    if f[0] & 0x80:
        h += 2
        if fc1 & 0x80:
            h += 4
    if len(f) < h + 8 or f[h:h + 3] != SNAP:
        return None
    return struct.unpack_from(">H", f, h + 6)[0], h + 8, bool(fc1 & 0x08), fc1 & 0x03 == 0x02


def _looks_80211(f: bytes) -> bool:
    return len(f) >= 14 and struct.unpack_from(">H", f, 12)[0] not in ETHERTYPES and dot11(f) is not None


def _l3(f: bytes, linktype: int):
    """(ethertype, offset of the IP header, retry flag or None, from-AP or None), or None."""
    if linktype == LINKTYPE_80211 or (linktype == LINKTYPE_ETHERNET and _looks_80211(f)):
        return dot11(f)
    if linktype == LINKTYPE_ETHERNET and len(f) >= 14:
        et, off = struct.unpack_from(">H", f, 12)[0], 14
        if et == 0x8100 and len(f) >= 18:
            et, off = struct.unpack_from(">H", f, 16)[0], 18
        return et, off, None, None
    return None


class _Dedupe:
    def __init__(self):
        self.recent: dict[tuple, float] = {}
        self.count = 0

    def seen(self, iface: int, t: float, data: bytes) -> bool:
        key = (iface, hash(data))
        last = self.recent.get(key)
        self.recent[key] = t
        if len(self.recent) > 20000:  # forget old ones now and then
            self.recent = {k: v for k, v in self.recent.items() if t - v <= DUP_WINDOW}
        if last is not None and 0 <= t - last <= DUP_WINDOW:
            self.count += 1
            return True
        return False


# ------------------------------------------------------------------ clean

def clean(path: Path) -> dict:
    """Relabel 802.11 data saved as Ethernet and drop pktmon's duplicate copies, rewriting the file in place.

    Returns {"relabelled": bool, "duplicates": int}. Raises OSError if the file can't be rewritten."""
    path = Path(path)
    relabel: set[int] = set()
    with open(path, "rb") as f:  # first pass: which Ethernet-labelled interfaces really carry 802.11?
        links, votes = [], defaultdict(lambda: [0, 0])
        for btype, endian, block in _blocks(f):
            if btype == SHB:
                links = []
            elif btype == IDB:
                links.append(struct.unpack_from(endian + "H", block, 8)[0])
            elif btype == EPB:
                iface, _, data = _epb(block, endian)
                if iface < len(links) and links[iface] == LINKTYPE_ETHERNET and votes[iface][0] < 200:
                    votes[iface][0] += 1
                    votes[iface][1] += _looks_80211(data)
        relabel = {i for i, (n, yes) in votes.items() if n and yes >= 0.8 * n}

    tmp = path.with_name(path.name + ".tmp")
    dedupe, iface_no, units = _Dedupe(), -1, []
    try:
        with open(path, "rb") as src, open(tmp, "wb") as out:
            for btype, endian, block in _blocks(src):
                if btype == SHB:
                    iface_no, units = -1, []
                elif btype == IDB:
                    iface_no += 1
                    units.append(_ts_unit(block[8:-4], endian))
                    if iface_no in relabel:
                        block = block[:8] + struct.pack(endian + "H", LINKTYPE_80211) + block[10:]
                elif btype == EPB:
                    iface, ts, data = _epb(block, endian)
                    unit = units[iface] if iface < len(units) else 1e-6
                    if dedupe.seen(iface, ts * unit, data):
                        continue
                out.write(block)
        if not relabel and not dedupe.count:
            tmp.unlink()
        else:
            os.replace(tmp, path)
    except OSError:
        tmp.unlink(missing_ok=True)
        raise
    return {"relabelled": bool(relabel), "duplicates": dedupe.count}


# ------------------------------------------------------------------ analyse

def _dns_name(p: bytes, off: int) -> tuple[str, int]:
    """A (possibly compressed) DNS name at off -> (name, offset just after it)."""
    labels, end, jumps = [], None, 0
    while off < len(p) and jumps < 16:
        n = p[off]
        if n == 0:
            off += 1
            break
        if n & 0xC0 == 0xC0:
            if off + 1 >= len(p):
                break
            end = off + 2 if end is None else end
            off, jumps = ((n & 0x3F) << 8) | p[off + 1], jumps + 1
            continue
        labels.append(p[off + 1:off + 1 + n].decode("ascii", "replace"))
        off += 1 + n
    return ".".join(labels), (end if end is not None else off)


def dns_answers(p: bytes) -> tuple[str | None, list[str]]:
    """A DNS message -> (question name, IPv4/IPv6 addresses in its answers)."""
    try:
        qd, an = struct.unpack_from(">HH", p, 4)
        if qd < 1:
            return None, []
        q, off = _dns_name(p, 12)
        off += 4
        for _ in range(qd - 1):
            off = _dns_name(p, off)[1] + 4
        ips = []
        for _ in range(an):
            off = _dns_name(p, off)[1]
            rtype, _, _, rdlen = struct.unpack_from(">HHIH", p, off)
            off += 10
            if rtype == 1 and rdlen == 4:
                ips.append(str(ipaddress.IPv4Address(p[off:off + 4])))
            elif rtype == 28 and rdlen == 16:
                ips.append(str(ipaddress.IPv6Address(p[off:off + 16])))
            off += rdlen
        return q, ips
    except (struct.error, ValueError):
        return None, []


def tls_sni(p: bytes) -> str | None:
    """The server name in a TLS ClientHello (the site being visited), if p starts with one."""
    try:
        if len(p) < 44 or p[0] != 0x16 or p[5] != 1:
            return None
        o = 43
        o += 1 + p[o]
        o += 2 + struct.unpack_from(">H", p, o)[0]
        o += 1 + p[o]
        end = o + 2 + struct.unpack_from(">H", p, o)[0]
        o += 2
        while o + 4 <= min(end, len(p)):
            etype, elen = struct.unpack_from(">HH", p, o)
            o += 4
            if etype == 0:
                n = struct.unpack_from(">H", p, o + 3)[0]
                return p[o + 5:o + 5 + n].decode("ascii") or None
            o += elen
    except (struct.error, UnicodeDecodeError, IndexError):
        return None
    return None


def _pct(values: list[float], q: float):
    if not values:
        return None
    values = sorted(values)
    return round(values[min(len(values) - 1, int(q * len(values)))])


def _local(addr) -> bool:
    return addr.is_private or addr.is_link_local or addr.is_multicast or addr.is_loopback


def analyse(path: Path) -> dict:
    """Summarise a capture: what it talked to, how much, and how healthy the connection looked."""
    path = Path(path)
    links, units, iface_no = [], [], -1
    dedupe = _Dedupe()
    packets = total = 0
    t_first = t_last = None
    proto_bytes: Counter = Counter()
    remote_bytes: Counter = Counter()
    remote_packets: Counter = Counter()
    local_seen: Counter = Counter()
    names: dict[str, str] = {}       # remote IP -> site name (TLS SNI beats DNS)
    sites: Counter = Counter()
    sent: dict[tuple, float] = {}    # (flow, seq, len) -> first time, for resends
    segments = resends = 0
    resend_by: Counter = Counter()
    syn: dict[tuple, float] = {}
    rtts: list[float] = []
    ap_frames = ap_retries = 0
    plain_http = 0

    with open(path, "rb") as f:
        for btype, endian, block in _blocks(f):
            if btype == SHB:
                links, units, iface_no = [], [], -1
                continue
            if btype == IDB:
                links.append(struct.unpack_from(endian + "H", block, 8)[0])
                units.append(_ts_unit(block[8:-4], endian))
                continue
            if btype != EPB:
                continue
            iface, ts, frame = _epb(block, endian)
            t = ts * (units[iface] if iface < len(units) else 1e-6)
            if dedupe.seen(iface, t, frame):
                continue
            packets += 1
            total += len(frame)
            t_first = t if t_first is None else t_first
            t_last = t
            l3 = _l3(frame, links[iface] if iface < len(links) else LINKTYPE_ETHERNET)
            if l3 is None:
                proto_bytes["Other"] += len(frame)
                continue
            et, b, retry, from_ap = l3
            if from_ap:
                ap_frames += 1
                ap_retries += bool(retry)
            if et == 0x0800 and len(frame) >= b + 20:
                ihl, proto = (frame[b] & 15) * 4, frame[b + 9]
                src, dst = ipaddress.IPv4Address(frame[b + 12:b + 16]), ipaddress.IPv4Address(frame[b + 16:b + 20])
                l4 = b + ihl
            elif et == 0x86DD and len(frame) >= b + 40:
                proto = frame[b + 6]
                src, dst = ipaddress.IPv6Address(frame[b + 8:b + 24]), ipaddress.IPv6Address(frame[b + 24:b + 40])
                l4 = b + 40
            else:
                proto_bytes["ARP" if et == 0x0806 else "Other"] += len(frame)
                continue
            for a in (src, dst):
                if a.is_private and not a.is_multicast:
                    local_seen[str(a)] += 1
            remote = next((str(a) for a in (src, dst) if not _local(a)), None)
            if remote:
                remote_bytes[remote] += len(frame)
                remote_packets[remote] += 1
            if proto not in (6, 17) or len(frame) < l4 + 8:
                proto_bytes["ICMP" if proto in (1, 58) else "Other"] += len(frame)
                continue
            sp, dp = struct.unpack_from(">HH", frame, l4)
            if proto == 17:
                pay = frame[l4 + 8:]
                if 53 in (sp, dp) or 5353 in (sp, dp):
                    proto_bytes["mDNS" if 5353 in (sp, dp) else "DNS"] += len(frame)
                    if len(pay) > 12 and pay[2] & 0x80:  # a response: learn which name each address belongs to
                        q, ips = dns_answers(pay)
                        if q and 53 in (sp, dp):
                            sites[q] += 1
                            for ip in ips:
                                names.setdefault(ip, q)
                else:
                    proto_bytes["QUIC (encrypted, UDP 443)" if 443 in (sp, dp) else "Other UDP"] += len(frame)
                continue
            # TCP
            if len(frame) < l4 + 20:
                continue
            seq = struct.unpack_from(">I", frame, l4 + 4)[0]
            flags = frame[l4 + 13]
            pay = frame[l4 + (frame[l4 + 12] >> 4) * 4:]
            if et == 0x0800:  # trailing padding on tiny frames isn't payload
                pay = pay[:max(0, struct.unpack_from(">H", frame, b + 2)[0] - ihl - (frame[l4 + 12] >> 4) * 4)]
            proto_bytes["HTTPS (encrypted)" if 443 in (sp, dp) else
                        "Plain HTTP (unencrypted)" if 80 in (sp, dp) else "Other TCP"] += len(frame)
            flow = (str(src), sp, str(dst), dp)
            if flags & 0x02 and not flags & 0x10:      # SYN
                syn.setdefault(flow, t)
            elif flags & 0x12 == 0x12:                  # SYN-ACK: the reply to our SYN
                back = (str(dst), dp, str(src), sp)
                if back in syn:
                    rtts.append((t - syn.pop(back)) * 1000)
            if len(pay) == 1 and flags & 0x10 and not flags & 0x08:
                continue  # a keep-alive: one old byte resent on purpose to keep an idle connection open
            if pay:
                segments += 1
                if 80 in (sp, dp):
                    plain_http += 1
                key = (flow, seq, len(pay))
                first = sent.get(key)
                if first is None:
                    sent[key] = t
                elif t - first > RESEND_AFTER:
                    resends += 1
                    if remote:
                        resend_by[remote] += 1
                if dp == 443:
                    sni = tls_sni(pay)
                    if sni:
                        sites[sni] += 1
                        names[str(dst)] = sni

    seconds = round((t_last - t_first), 1) if packets > 1 else 0
    proto_total = sum(proto_bytes.values()) or 1
    servers = [{"ip": ip, "name": names.get(ip), "kb": round(n / 1024), "packets": remote_packets[ip],
                "resent": resend_by.get(ip, 0)} for ip, n in remote_bytes.most_common(15)]
    report = {
        "file": path.name,
        "analysed": datetime.now().isoformat(timespec="seconds"),
        "packets": packets,
        "duplicates_skipped": dedupe.count,
        "seconds": seconds,
        "mb": round(total / 1e6, 1),
        "mbit_s": round(total * 8 / 1e6 / seconds, 1) if seconds else None,
        "this_pc": local_seen.most_common(1)[0][0] if local_seen else None,
        "protocols": [{"name": k, "kb": round(v / 1024), "pct": round(100 * v / proto_total)}
                      for k, v in proto_bytes.most_common()],
        "servers": servers,
        "sites": [{"name": k, "count": v} for k, v in sites.most_common(40)],
        "tcp": {"segments": segments, "resent": resends,
                "resent_pct": round(100 * resends / segments, 2) if segments else None,
                "connections": len(rtts),
                "setup_ms": {"p50": _pct(rtts, .5), "p90": _pct(rtts, .9), "max": _pct(rtts, 1)}},
        "wifi": ({"frames": ap_frames, "retries": ap_retries, "retry_pct": round(100 * ap_retries / ap_frames, 1)}
                 if ap_frames else None),
        "plain_http_segments": plain_http,
    }
    report["findings"] = findings(report)
    return report


def findings(r: dict) -> list[dict]:
    """Plain-English verdicts, worst first: [{level: ok|warn|bad|info, text}]."""
    out = []
    tcp, wifi = r["tcp"], r["wifi"]
    if tcp["segments"]:
        pct = tcp["resent_pct"]
        level = "ok" if pct < 1 else "warn" if pct < 3 else "bad"
        out.append({"level": level, "text": f"{tcp['resent']} of {tcp['segments']} data packets had to be re-sent "
                    f"({pct}%)." + (" That's normal." if level == "ok" else " Something on the path is losing packets.")})
    if wifi:
        p = wifi["retry_pct"]
        level = "ok" if p < 10 else "warn" if p < 20 else "bad"
        out.append({"level": level, "text": f"{p}% of the frames from your router needed a Wi-Fi retry" +
                    (", which is fine." if level == "ok" else
                     ": the signal where this PC sits is marginal. A closer access point or a stronger band would help.")})
    s = tcp["setup_ms"]
    if tcp["connections"] >= 5:
        level = "ok" if s["p90"] < 200 else "warn" if s["p90"] < 500 else "bad"
        out.append({"level": level, "text": f"New connections took {s['p50']} ms typically to open, {s['p90']} ms for "
                    f"the slowest 1 in 10 (over {tcp['connections']} connections)."})
    if r["plain_http_segments"]:
        out.append({"level": "info", "text": f"{r['plain_http_segments']} packets of unencrypted web traffic (plain "
                    "HTTP, port 80). Anyone on the path could read those."})
    order = {"bad": 0, "warn": 1, "info": 2, "ok": 3}
    return sorted(out, key=lambda f: order[f["level"]])


# ------------------------------------------------------------------ Wireshark, if installed

def find_tshark() -> str | None:
    found = shutil.which("tshark")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")):
        p = Path(base) / "Wireshark" / "tshark.exe" if base else None
        if p and p.is_file():
            return str(p)
    return None


def tshark_check(path: Path, tshark: str | None = None) -> dict | None:
    """Wireshark's own count of real retransmissions (waited > 10 ms) and ACK round trips, or None without it."""
    tshark = tshark or find_tshark()
    if not tshark:
        return None
    resent = system.run([tshark, "-r", str(path), "-Y",
                         "tcp.analysis.retransmission && tcp.analysis.rto > 0.01 && tcp.len > 0",
                         "-T", "fields", "-e", "frame.number"], timeout=300)
    rtt = system.run([tshark, "-r", str(path), "-Y", "tcp.analysis.ack_rtt",
                      "-T", "fields", "-e", "tcp.analysis.ack_rtt"], timeout=300)
    values = []
    for line in rtt.splitlines():
        try:
            values.append(float(line.split(",")[0]) * 1000)
        except ValueError:
            pass
    if not values and not resent.strip():
        return None
    return {"resent": sum(1 for line in resent.splitlines() if line.strip().isdigit()),
            "ack_rtt_ms": {"p50": _pct(values, .5), "p90": _pct(values, .9), "p99": _pct(values, .99)}}


def report(path: Path) -> dict:
    """clean() then analyse() then tshark_check(): what the page's capture report shows."""
    try:
        cleaned = clean(path)
    except OSError as e:
        cleaned = {"error": f"Couldn't rewrite the file ({e.strerror or e}); analysed it as it is."}
    r = analyse(path)
    r["cleaned"] = cleaned
    r["tshark"] = tshark_check(path)
    return r
