import json
import time
from pathlib import Path

MAX_SYNC_BYTES = 20 * 1024 * 1024


def export_library(db, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"exported_at": int(time.time()), "library": db.export_sync_state()}
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return path


def import_library(db, path):
    path = Path(path)
    if path.stat().st_size > MAX_SYNC_BYTES:
        raise ValueError("Library sync file is too large.")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Invalid library sync file.")
    state = payload.get("library", payload)
    return db.import_sync_state(state)
