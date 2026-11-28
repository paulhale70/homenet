"""Floor plans for the survey: one picture per floor, rooms placed on it, and a heat map of the signal.

Pictures live in the data folder's floorplans/ (shared by every survey) with floors.json listing them. Where each
room sits is saved in the survey itself (see Survey.place), as fractions of the picture's width and height, so a
replaced picture of the same floor keeps the rooms roughly in place.

The heat map is plain SVG drawn over the picture: each grid cell takes the signal of the measured rooms weighted by
1/distance², coloured by the usual bands, and fades out away from any measured room so the map never claims to know
the signal where nobody stood.
"""

from __future__ import annotations

import base64
import html
import json
import os
import re
import struct
import threading
import uuid
from pathlib import Path

MAX_IMAGE = 8 * 1024 * 1024
MAX_FLOORS = 10
TYPES = {"png": "image/png", "jpg": "image/jpeg"}
FLOOR_ID = re.compile(r"^[0-9a-f]{8}$")
GRID = 48        # heat map cells across the picture
REACH = 0.3      # beyond this fraction of the picture's width from any room, the heat map fades to nothing
COLOURS = {"great": "#1f8a4c", "good": "#4caf6e", "weak": "#d49a12", "poor": "#c8442f", "none": "#888888"}


def band_class(dbm: float | None) -> str:
    """The CSS class of survey.rssi_verdict, without importing it (survey imports this module)."""
    if dbm is None:
        return "none"
    return "great" if dbm >= -60 else "good" if dbm >= -70 else "weak" if dbm >= -80 else "poor"


def image_info(data: bytes) -> tuple[str, int, int]:
    """('png' | 'jpg', width, height). Raises ValueError for anything else."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24 and data[12:16] == b"IHDR":
        w, h = struct.unpack(">II", data[16:24])
        return _checked("png", w, h)
    if data[:3] == b"\xff\xd8\xff":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                raise ValueError("That JPEG looks damaged.")
            marker = data[i + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            length = struct.unpack(">H", data[i + 2:i + 4])[0]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # start of frame: the size
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return _checked("jpg", w, h)
            i += 2 + length
        raise ValueError("Couldn't find the JPEG's size.")
    raise ValueError("Use a PNG or JPEG picture of the floor plan.")


def _checked(kind, w, h):
    if not (1 <= w <= 20000 and 1 <= h <= 20000):
        raise ValueError("That picture's size doesn't look right.")
    return kind, w, h


def decode_upload(value) -> bytes:
    """The picture from the page: a data: URL (what FileReader.readAsDataURL gives) or bare base64."""
    if not isinstance(value, str) or not value:
        raise ValueError("Choose a picture of the floor plan first.")
    if value.startswith("data:"):
        value = value.split(",", 1)[-1]
    try:
        data = base64.b64decode(value, validate=True)
    except ValueError:
        raise ValueError("That picture didn't arrive intact; try again.") from None
    if len(data) > MAX_IMAGE:
        raise ValueError(f"The picture is over {MAX_IMAGE // 1024 // 1024} MB; use a smaller one.")
    return data


class Plans:
    """The floor plan pictures in one folder, listed in floors.json."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.lock = threading.Lock()

    def floors(self) -> list[dict]:
        try:
            data = json.loads((self.folder / "floors.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        out = []
        for f in data.get("floors", []) if isinstance(data, dict) else []:
            if (isinstance(f, dict) and FLOOR_ID.match(str(f.get("id", ""))) and f.get("type") in TYPES
                    and isinstance(f.get("w"), int) and isinstance(f.get("h"), int)):
                out.append({"id": f["id"], "name": str(f.get("name") or "Floor")[:40], "type": f["type"],
                            "w": f["w"], "h": f["h"]})
        return out

    def _save(self, floors: list[dict]) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = self.folder / "floors.json.tmp"
        tmp.write_text(json.dumps({"floors": floors}, indent=1), encoding="utf-8")
        os.replace(tmp, self.folder / "floors.json")

    def path(self, floor: dict) -> Path:
        return self.folder / f"{floor['id']}.{floor['type']}"

    def get(self, floor_id: str) -> dict | None:
        return next((f for f in self.floors() if f["id"] == floor_id), None)

    def add(self, name: str, data: bytes) -> dict:
        kind, w, h = image_info(data)
        name = (name or "").strip()[:40] or "Floor"
        with self.lock:
            floors = self.floors()
            if len(floors) >= MAX_FLOORS:
                raise ValueError(f"homenet keeps up to {MAX_FLOORS} floor plans; delete one first.")
            floor = {"id": uuid.uuid4().hex[:8], "name": name, "type": kind, "w": w, "h": h}
            self.folder.mkdir(parents=True, exist_ok=True)
            self.path(floor).write_bytes(data)
            self._save(floors + [floor])
        return floor

    def delete(self, floor_id: str) -> dict:
        with self.lock:
            floors = self.floors()
            floor = next((f for f in floors if f["id"] == floor_id), None)
            if floor is None:
                raise ValueError("That floor plan is already gone.")
            self._save([f for f in floors if f["id"] != floor_id])
            try:
                self.path(floor).unlink()
            except OSError:
                pass
        return floor

    def image(self, floor_id: str) -> tuple[bytes, str] | None:
        floor = self.get(floor_id) if FLOOR_ID.match(floor_id or "") else None
        if floor is None:
            return None
        try:
            return self.path(floor).read_bytes(), TYPES[floor["type"]]
        except OSError:
            return None

    def data_url(self, floor: dict) -> str | None:
        got = self.image(floor["id"])
        return f"data:{got[1]};base64,{base64.b64encode(got[0]).decode()}" if got else None


def heat_cells(points: list[tuple[float, float, float]], aspect: float, grid: int = GRID) -> list[tuple]:
    """points: (x, y, dBm) with x and y as fractions of the picture. aspect = height / width.
    Returns (column, row, columns, rows, class, opacity) for every cell worth drawing."""
    if not points:
        return []
    cols, rows = grid, max(1, round(grid * aspect))
    cells = []
    for r in range(rows):
        cy = (r + 0.5) / rows * aspect  # distances in units of the picture's width
        for c in range(cols):
            cx = (c + 0.5) / cols
            total = weights = 0.0
            nearest = None
            for x, y, dbm in points:
                d2 = (cx - x) ** 2 + (cy - y * aspect) ** 2
                if d2 < 1e-9:
                    total, weights, nearest = dbm, 1.0, 0.0
                    break
                w = 1 / d2
                total += w * dbm
                weights += w
                nearest = d2 if nearest is None else min(nearest, d2)
            fade = 1 - (nearest ** 0.5) / REACH
            if fade <= 0:
                continue
            cells.append((c, r, cols, rows, band_class(total / weights), round(0.55 * fade, 2)))
    return cells


def heat_svg(floor: dict, rooms: list[dict], href: str | None) -> str:
    """The picture with the heat map and a labelled dot per room. rooms: {room, x, y, avg, cls}."""
    w, h = floor["w"], floor["h"]
    measured = [(r["x"], r["y"], r["avg"]) for r in rooms if r.get("avg") is not None]
    parts = [f'<svg class="plan" viewBox="0 0 {w} {h}" role="img" aria-label="{html.escape(floor["name"])} heat map" '
             f'xmlns="http://www.w3.org/2000/svg">']
    if href:
        parts.append(f'<image href="{html.escape(href)}" x="0" y="0" width="{w}" height="{h}"/>')
    else:
        parts.append(f'<rect width="{w}" height="{h}" fill="#f0f0ec"/>')
    parts.append('<g shape-rendering="crispEdges">')  # cells meet exactly: overlaps would show as darker lines
    for c, r, cols, rows, cls, alpha in heat_cells(measured, h / w):
        x0, x1 = round(c * w / cols, 2), round((c + 1) * w / cols, 2)
        y0, y1 = round(r * h / rows, 2), round((r + 1) * h / rows, 2)
        parts.append(f'<rect x="{x0}" y="{y0}" width="{round(x1 - x0, 2)}" height="{round(y1 - y0, 2)}" '
                     f'fill="{COLOURS[cls]}" fill-opacity="{alpha}"/>')
    parts.append("</g>")
    dot, font = max(6, w / 90), max(11, w / 55)
    for r in rooms:
        x, y = round(r["x"] * w, 1), round(r["y"] * h, 1)
        label = r["room"] + (f" {r['avg']} dBm" if r.get("avg") is not None else "")
        parts.append(f'<circle cx="{x}" cy="{y}" r="{round(dot, 1)}" fill="{COLOURS[r.get("cls") or "none"]}" '
                     f'stroke="#fff" stroke-width="{round(dot / 3, 1)}"/>')
        parts.append(f'<text x="{x}" y="{round(y - dot * 1.6, 1)}" font-size="{round(font, 1)}" text-anchor="middle" '
                     f'font-family="system-ui,sans-serif" font-weight="600" fill="#1d1d1b" stroke="#fff" '
                     f'stroke-width="{round(font / 4, 1)}" paint-order="stroke">{html.escape(label)}</text>')
    parts.append("</svg>")
    return "".join(parts)
