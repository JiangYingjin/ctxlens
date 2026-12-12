"""Runtime configuration.

The tool reads a MongoDB collection that a gateway writes raw request logs to.
Credentials are resolved in this order:

1. ``CTXLENS_MONGO_URL`` / ``MONGO_URL`` environment variables.
2. A ``pass`` entry, named by ``CTXLENS_MONGO_PASS_PATH`` (default ``mongodb``;
   set it to an empty string to skip ``pass`` entirely).
3. A local unauthenticated ``mongodb://127.0.0.1:27017``.
"""

from __future__ import annotations

import os
import subprocess
import urllib.parse
from functools import lru_cache
from pathlib import Path

from pymongo import MongoClient

APP_DIR = Path(__file__).resolve().parent
PROJECT_DIR = APP_DIR.parent.parent
WEB_DIR = PROJECT_DIR / "web"

STATE_DIR = Path(os.environ.get("CTXLENS_STATE_DIR", "~/.local/state/ctxlens")).expanduser()
EXPORT_DIR = Path(os.environ.get("CTXLENS_EXPORT_DIR", "~/work/ctxlens/exports")).expanduser()

DB_NAME = os.environ.get("CTXLENS_DB", "default")
COLLECTION = os.environ.get("CTXLENS_COLLECTION", "chat_raw_stream_logs")

DEFAULT_WINDOW_MINUTES = 180
MAX_WINDOW_MINUTES = 24 * 60

# DeepSeek tokenizer shipped with the gateway. Optional: the tool falls back to
# a CJK-aware heuristic when ``tokenizers`` or the asset is unavailable.
TOKENIZER_PATH = os.environ.get(
    "CTXLENS_TOKENIZER",
    "~/proj/llm-gateway/gateway/assets/deepseek_v3_tokenizer.json",
)


def _pass_secret(path: str) -> str:
    if not path:
        return ""
    try:
        return subprocess.check_output(
            ["pass", "show", path], stderr=subprocess.DEVNULL, timeout=5
        ).decode().strip()
    except Exception:
        return ""


def _normalize_mongo_url(raw: str) -> str:
    """Ensure the auth database is explicit; pass stores ``.../admin`` already."""
    raw = raw.strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in {"mongodb", "mongodb+srv"}:
        return ""
    if parsed.path in {"", "/"}:
        raw = raw.rstrip("/") + "/admin"
    return raw


def mongo_uri() -> str:
    for env_name in ("CTXLENS_MONGO_URL", "MONGO_URL"):
        value = _normalize_mongo_url(os.environ.get(env_name, ""))
        if value:
            return value
    pass_path = os.environ.get("CTXLENS_MONGO_PASS_PATH", "mongodb")
    value = _normalize_mongo_url(_pass_secret(pass_path))
    if value:
        return value
    return "mongodb://127.0.0.1:27017"


@lru_cache(maxsize=1)
def mongo_client() -> MongoClient:
    return MongoClient(
        mongo_uri(),
        serverSelectionTimeoutMS=3000,
        connectTimeoutMS=3000,
        socketTimeoutMS=15000,
    )


def collection():
    return mongo_client()[DB_NAME][COLLECTION]


def ensure_state_dir() -> Path:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    return STATE_DIR
