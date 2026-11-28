"""Everything is kept in one small JSON file in the data folder. Nothing leaves the PC."""

from __future__ import annotations

import json
import os
from pathlib import Path

STATE_FILE = "state.json"


def empty() -> dict:
    return {"version": 1, "devices": {}, "people": {}, "last_poll": None, "last_counts": {}}


def load(home: Path) -> dict:
    path = home / STATE_FILE
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return empty()
    except (OSError, ValueError) as e:
        raise RuntimeError(f"Can't read {path}: {e}") from e
    base = empty()
    base.update(state)
    return base


def save(home: Path, state: dict) -> None:
    home.mkdir(parents=True, exist_ok=True)
    path = home / STATE_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
