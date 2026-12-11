"""Read-only access to llm-gateway raw stream logs."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId

from .config import DEFAULT_WINDOW_MINUTES, MAX_WINDOW_MINUTES, collection
from .tokens import TokenCounter, estimate_text_heuristic

_LIST_PROJECTION = {
    "request_body": 1,
    "provider": 1,
    "model": 1,
    "upstream_url": 1,
    "status_code": 1,
    "created_at": 1,
    "request_id": 1,
    "stream_type": 1,
    "error_message": 1,
}


def clamp_window(minutes: int | float | None) -> int:
    try:
        value = int(minutes or DEFAULT_WINDOW_MINUTES)
    except (TypeError, ValueError):
        value = DEFAULT_WINDOW_MINUTES
    return max(1, min(value, MAX_WINDOW_MINUTES))


def window_start(minutes: int | float | None = None) -> datetime:
    return datetime.now(UTC) - timedelta(minutes=clamp_window(minutes))


def iso(value: Any) -> str:
    if not isinstance(value, datetime):
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def doc_id(doc: dict) -> str:
    return str(doc.get("_id", ""))


def parse_doc_id(value: str) -> ObjectId | None:
    try:
        return ObjectId(value)
    except (InvalidId, TypeError):
        return None


def iter_strings(value: Any, path: str = "$") -> Iterator[tuple[str, str]]:
    """Yield (path, string) for every string inside a BSON-ish value."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for key, child in value.items():
            yield from iter_strings(child, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            yield from iter_strings(child, f"{path}[{index}]")


def iter_long_strings(value: Any, min_len: int = 500, path: str = "$"):
    for item_path, text in iter_strings(value, path):
        if len(text) >= min_len:
            yield item_path, text


def search_strings(
    value: Any, needle: str, *, casefold: bool = True, limit: int = 20
) -> list[dict]:
    if not needle:
        return []
    target = needle.casefold() if casefold else needle
    hits: list[dict] = []
    for path, text in iter_strings(value):
        # Inline images are large, opaque and never contain the marker.
        if text.startswith("data:") and ";base64," in text[:120]:
            continue
        haystack = text.casefold() if casefold else text
        index = haystack.find(target)
        if index < 0:
            continue
        start = max(0, index - 70)
        end = min(len(text), index + len(needle) + 90)
        hits.append(
            {
                "path": path,
                "snippet": ("…" if start else "")
                + text[start:end].replace("\n", " ")
                + ("…" if end < len(text) else ""),
                "offset": index,
            }
        )
        if len(hits) >= limit:
            break
    return hits


def _fast_tokens(text: str) -> int:
    """Cheap list-view estimate: UTF-8 bytes / 3 (CJK 3 bytes, ASCII 1)."""
    if not text:
        return 0
    return max(1, len(text.encode("utf-8", "replace")) // 3)


def body_tokens(value, counter: TokenCounter | None = None, *, fast: bool = False) -> int:
    """Count only string content, mirroring the semantic tree (no JSON keys)."""
    if isinstance(value, str):
        # Inline images are represented by binary nodes in the tree and must
        # not inflate text token estimates.
        if value.startswith("data:") and ";base64," in value[:120]:
            return 0
        if fast:
            return _fast_tokens(value)
        return counter.text(value) if counter else estimate_text_heuristic(value)
    if isinstance(value, dict):
        return sum(body_tokens(child, counter, fast=fast) for child in value.values())
    if isinstance(value, (list, tuple)):
        return sum(body_tokens(child, counter, fast=fast) for child in value)
    return 0


def body_chars(value) -> int:
    if isinstance(value, str):
        return len(value)
    if isinstance(value, dict):
        return sum(body_chars(child) for child in value.values())
    if isinstance(value, (list, tuple)):
        return sum(body_chars(child) for child in value)
    return 0


def _message_count(body: dict) -> int:
    messages = body.get("messages")
    if isinstance(messages, list):
        return len(messages)
    items = body.get("input")
    if isinstance(items, list):
        return len(items)
    return 0


def _tool_count(body: dict) -> int:
    tools = body.get("tools")
    return len(tools) if isinstance(tools, list) else 0


_SUMMARY_CACHE: dict[tuple[str, str, bool], tuple[float, dict]] = {}


def summarize(doc: dict, *, exact_tokens: bool = True) -> dict:
    import time

    body = doc.get("request_body") or {}
    if not isinstance(body, dict):
        body = {"value": body}
    model = doc.get("model") or body.get("model") or ""
    cache_key = (doc_id(doc), iso(doc.get("created_at")), exact_tokens)
    cached = _SUMMARY_CACHE.get(cache_key)
    if cached and time.time() - cached[0] < 120:
        return dict(cached[1])
    if exact_tokens:
        try:
            serialized = json.dumps(body, ensure_ascii=False, default=str)
        except Exception:
            serialized = str(body)
        chars = len(serialized)
        tokens = body_tokens(body, TokenCounter(model))
    else:
        chars = body_chars(body)
        tokens = body_tokens(body, None, fast=True)
    error = doc.get("error_message") or ""
    summary = {
        "id": doc_id(doc),
        "created_at": iso(doc.get("created_at")),
        "provider": doc.get("provider") or "",
        "model": model,
        "stream_type": doc.get("stream_type") or "",
        "status_code": doc.get("status_code") or 0,
        "request_id": doc.get("request_id") or "",
        "chars": chars,
        "tokens": tokens,
        "messages": _message_count(body),
        "tools": _tool_count(body),
        "error": error[:300],
    }
    if len(_SUMMARY_CACHE) > 1500:
        _SUMMARY_CACHE.clear()
    _SUMMARY_CACHE[cache_key] = (time.time(), summary)
    return dict(summary)


def recent(
    since_minutes: int | float | None = DEFAULT_WINDOW_MINUTES,
    limit: int = 50,
    q: str = "",
) -> dict:
    limit = max(1, min(int(limit or 50), 200))
    query: dict[str, Any] = {"created_at": {"$gte": window_start(since_minutes)}}
    fetch_limit = min(limit * 4, 120) if q else limit
    cursor = (
        collection()
        .find(query, _LIST_PROJECTION)
        .sort("created_at", -1)
        .limit(fetch_limit)
    )
    items: list[dict] = []
    scanned = 0
    for doc in cursor:
        scanned += 1
        summary = summarize(doc, exact_tokens=False)
        if q:
            hits = search_strings(doc.get("request_body") or {}, q, limit=5)
            if not hits:
                continue
            summary["matches"] = len(hits)
            summary["first_match"] = hits[0]
        items.append(summary)
        if len(items) >= limit:
            break
    return {
        "items": items,
        "window_minutes": clamp_window(since_minutes),
        "scanned": scanned,
        "truncated": scanned >= fetch_limit and len(items) >= limit,
    }


def get_document(identifier: str) -> dict | None:
    oid = parse_doc_id(identifier)
    if oid is not None:
        doc = collection().find_one({"_id": oid})
        if doc:
            return doc
    # Convenience: allow lookup by gateway request_id as well.
    return collection().find_one(
        {"request_id": identifier}, sort=[("created_at", -1)]
    )


def find_marker(marker: str, since_minutes: int | float = 3) -> dict:
    marker = (marker or "").strip()
    if not marker:
        return {
            "marker": "",
            "matches": [],
            "first": None,
            "latest": None,
            "window_minutes": clamp_window(since_minutes),
        }
    query = {"created_at": {"$gte": window_start(since_minutes)}}
    projection = dict(_LIST_PROJECTION)
    projection["raw_events"] = 1
    # Scan newest -> oldest and stop at the first miss once we have matches.
    # A marker injected into an agent session persists in every later request,
    # so the matches form a contiguous suffix; this is the fast path. Scanning
    # the whole window (old -> new) is what made the first version take minutes
    # on a few hundred 1 MB requests.
    max_docs = 200
    cursor = (
        collection()
        .find(query, projection)
        .sort("created_at", -1)
        .limit(max_docs)
    )
    matches: list[dict] = []
    scanned = 0
    for doc in cursor:
        scanned += 1
        body_hits = search_strings(doc.get("request_body") or {}, marker)
        stream_hits = search_strings(doc.get("raw_events") or [], marker)
        if not body_hits and not stream_hits:
            if matches:
                break
            continue
        summary = summarize(doc, exact_tokens=False)
        summary["hits"] = body_hits + stream_hits
        summary["hit_count"] = len(body_hits) + len(stream_hits)
        summary["first_hit"] = (body_hits + stream_hits)[0]
        matches.append(summary)
        if len(matches) >= 50:
            break
    matches.reverse()
    return {
        "marker": marker,
        "matches": matches,
        "first": matches[0] if matches else None,
        "latest": matches[-1] if matches else None,
        "window_minutes": clamp_window(since_minutes),
        "scanned": scanned,
        "truncated": scanned >= max_docs,
    }


def cross_repeats(
    hashes: set[str], since_minutes: int | float = DEFAULT_WINDOW_MINUTES, max_docs: int = 20
) -> dict:
    """Count how often target long-text hashes appear across recent requests."""
    if not hashes:
        return {"scanned": 0, "blocks": {}}
    query = {"created_at": {"$gte": window_start(since_minutes)}}
    cursor = (
        collection()
        .find(query, {"request_body": 1, "created_at": 1})
        .sort("created_at", -1)
        .limit(max(1, min(max_docs, 60)))
    )
    counts: dict[str, int] = {h: 0 for h in hashes}
    per_request: dict[str, set[str]] = {h: set() for h in hashes}
    scanned = 0
    for doc in cursor:
        scanned += 1
        rid = doc_id(doc)
        for _path, text in iter_long_strings(doc.get("request_body") or {}):
            digest = hashlib.blake2b(
                text.encode("utf-8", "replace"), digest_size=12
            ).hexdigest()
            if digest in counts:
                counts[digest] += 1
                per_request[digest].add(rid)
    return {
        "scanned": scanned,
        "blocks": {
            digest: {"count": count, "requests": len(per_request[digest])}
            for digest, count in counts.items()
            if count
        },
    }
