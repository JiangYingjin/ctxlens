"""Marker generation and local state."""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime

from .config import STATE_DIR, ensure_state_dir

MARKER_PREFIX = "CTXLENS-"
MARKERS_FILE = STATE_DIR / "markers.jsonl"


def generate_marker() -> str:
    return MARKER_PREFIX + secrets.token_hex(6).upper()


def remember_marker(marker: str, note: str = "") -> None:
    ensure_state_dir()
    record = {
        "marker": marker,
        "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "note": note,
    }
    with MARKERS_FILE.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def latest_marker() -> str:
    if not MARKERS_FILE.exists():
        return ""
    last = ""
    try:
        with MARKERS_FILE.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    last = json.loads(line).get("marker") or last
                except Exception:
                    continue
    except Exception:
        return ""
    return last


def list_markers(limit: int = 20) -> list[dict]:
    if not MARKERS_FILE.exists():
        return []
    records: list[dict] = []
    try:
        with MARKERS_FILE.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except Exception:
                    continue
    except Exception:
        return []
    return records[-limit:][::-1]
