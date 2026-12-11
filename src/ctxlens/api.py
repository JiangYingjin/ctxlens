"""HTTP API and static UI."""

from __future__ import annotations

import json
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import repository
from .analyze import analyze
from .config import DEFAULT_WINDOW_MINUTES, WEB_DIR
from .markers import generate_marker, list_markers, remember_marker
from .report import build_report
from .tokens import tokenizer_available
from .tree import Tree, build_tree


class TreeCache:
    def __init__(self, maxsize: int = 8):
        self.maxsize = maxsize
        self._items: OrderedDict[tuple[str, str], Tree] = OrderedDict()

    def get(self, doc: dict) -> Tree:
        key = (repository.doc_id(doc), repository.iso(doc.get("created_at")))
        cached = self._items.get(key)
        if cached is not None:
            self._items.move_to_end(key)
            return cached
        body = doc.get("request_body") or {}
        tree = build_tree(body, model=doc.get("model") or "")
        self._items[key] = tree
        while len(self._items) > self.maxsize:
            self._items.popitem(last=False)
        return tree


CACHE = TreeCache()


def _json(payload: Any, status: int = 200) -> Response:
    return Response(
        json.dumps(payload, ensure_ascii=False, default=str),
        status_code=status,
        media_type="application/json; charset=utf-8",
    )


def _error(message: str, status: int = 400) -> Response:
    return _json({"error": message}, status=status)


async def _load_doc(identifier: str) -> dict | None:
    return await run_in_threadpool(repository.get_document, identifier)


async def _load_tree(doc: dict) -> Tree:
    return await run_in_threadpool(CACHE.get, doc)


async def health(request: Request) -> Response:
    def probe() -> dict:
        collection = repository.collection()
        collection.database.client.admin.command("ping")
        since = repository.window_start(DEFAULT_WINDOW_MINUTES)
        count = collection.count_documents({"created_at": {"$gte": since}})
        return {
            "ok": True,
            "database": repository.collection().database.name,
            "collection": repository.collection().name,
            "requests_in_window": count,
            "window_minutes": DEFAULT_WINDOW_MINUTES,
            "tokenizer": tokenizer_available(),
            "now": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        }

    try:
        payload = await run_in_threadpool(probe)
        return _json(payload)
    except Exception as exc:  # noqa: BLE001
        return _json({"ok": False, "error": str(exc)}, status=503)


async def list_requests(request: Request) -> Response:
    params = request.query_params
    since = params.get("since_minutes") or params.get("since") or DEFAULT_WINDOW_MINUTES
    limit = params.get("limit") or 50
    q = (params.get("q") or "").strip()
    try:
        since_value = _parse_since(since)
    except ValueError as exc:
        return _error(str(exc))
    try:
        limit_value = int(limit)
    except (TypeError, ValueError):
        return _error("limit must be an integer")
    payload = await run_in_threadpool(repository.recent, since_value, limit_value, q)
    return _json(payload)


async def get_request(request: Request) -> Response:
    doc = await _load_doc(request.path_params["doc_id"])
    if not doc:
        return _error("request not found", 404)
    tree = await _load_tree(doc)
    marker = (request.query_params.get("marker") or "").strip()
    summary = await run_in_threadpool(repository.summarize, doc)
    analysis = await run_in_threadpool(analyze, tree, doc, marker=marker)
    return _json(
        {
            "summary": summary,
            "root": tree.root(include_children=True),
            "analysis": analysis,
            "tokenizer": tokenizer_available(),
        }
    )


async def get_analysis(request: Request) -> Response:
    doc = await _load_doc(request.path_params["doc_id"])
    if not doc:
        return _error("request not found", 404)
    tree = await _load_tree(doc)
    marker = (request.query_params.get("marker") or "").strip()
    cross_enabled = request.query_params.get("cross") in {"1", "true", "yes"}
    try:
        since = _parse_since(request.query_params.get("since_minutes") or DEFAULT_WINDOW_MINUTES)
    except ValueError as exc:
        return _error(str(exc))

    def compute() -> dict:
        cross = None
        if cross_enabled:
            hashes = set(tree.long_text_hashes())
            cross = repository.cross_repeats(hashes, since)
        return analyze(tree, doc, marker=marker, cross=cross)

    payload = await run_in_threadpool(compute)
    return _json(payload)


async def get_nodes(request: Request) -> Response:
    doc = await _load_doc(request.path_params["doc_id"])
    if not doc:
        return _error("request not found", 404)
    tree = await _load_tree(doc)
    parent = request.query_params.get("parent") or tree.root_id
    return _json({"parent": parent, "children": tree.children(parent)})


async def search_nodes(request: Request) -> Response:
    doc = await _load_doc(request.path_params["doc_id"])
    if not doc:
        return _error("request not found", 404)
    tree = await _load_tree(doc)
    q = (request.query_params.get("q") or "").strip().lower()
    if not q:
        return _json({"q": "", "matches": [], "total": 0})
    try:
        limit = max(1, min(int(request.query_params.get("limit") or 200), 500))
    except (TypeError, ValueError):
        return _error("limit must be an integer")
    matches = []
    for node in tree.nodes.values():
        text = node.get("text") or node["preview"]
        haystack = f"{node['label']} {node['path']} {node.get('role') or ''} {text}".lower()
        if q in haystack:
            matches.append(tree.skeleton(node["id"]))
            if len(matches) >= limit:
                break
    return _json({"q": q, "matches": matches, "total": len(matches)})


async def get_node(request: Request) -> Response:
    doc = await _load_doc(request.path_params["doc_id"])
    if not doc:
        return _error("request not found", 404)
    tree = await _load_tree(doc)
    node = tree.detail(request.path_params["node_id"])
    if not node:
        return _error("node not found", 404)
    return _json({"node": node})


async def get_content(request: Request) -> Response:
    doc = await _load_doc(request.path_params["doc_id"])
    if not doc:
        return _error("request not found", 404)
    tree = await _load_tree(doc)
    text = tree.content(request.path_params["node_id"])
    if text == "" and request.path_params["node_id"] not in tree.nodes:
        return _error("node not found", 404)
    try:
        offset = max(0, int(request.query_params.get("offset") or 0))
        limit = max(1, min(int(request.query_params.get("limit") or 400_000), 2_000_000))
    except (TypeError, ValueError):
        return _error("offset/limit must be integers")
    chunk = text[offset : offset + limit]
    return _json(
        {
            "text": chunk,
            "offset": offset,
            "limit": limit,
            "total": len(text),
            "truncated": offset + limit < len(text),
        }
    )


async def get_raw(request: Request) -> Response:
    doc = await _load_doc(request.path_params["doc_id"])
    if not doc:
        return _error("request not found", 404)
    summary = await run_in_threadpool(repository.summarize, doc)
    payload = {
        "summary": summary,
        "request_body": doc.get("request_body"),
        "raw_events": doc.get("raw_events"),
        "error_message": doc.get("error_message") or "",
        "upstream_url": doc.get("upstream_url") or "",
        "stream_type": doc.get("stream_type") or "",
    }
    return _json(payload)


async def get_report(request: Request) -> Response:
    doc = await _load_doc(request.path_params["doc_id"])
    if not doc:
        return _error("request not found", 404)
    tree = await _load_tree(doc)
    marker = (request.query_params.get("marker") or "").strip()
    summary = await run_in_threadpool(repository.summarize, doc)
    cross = None
    if request.query_params.get("cross") in {"1", "true", "yes"}:
        try:
            since = _parse_since(request.query_params.get("since_minutes") or DEFAULT_WINDOW_MINUTES)
        except ValueError as exc:
            return _error(str(exc))
        cross = await run_in_threadpool(repository.cross_repeats, set(tree.long_text_hashes()), since)
    text = await run_in_threadpool(build_report, tree, doc, summary, marker=marker, cross=cross)
    return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")


async def find(request: Request) -> Response:
    marker = (request.query_params.get("marker") or "").strip()
    if not marker:
        return _error("marker is required")
    try:
        since = _parse_since(request.query_params.get("since_minutes") or 3)
    except ValueError as exc:
        return _error(str(exc))
    payload = await run_in_threadpool(repository.find_marker, marker, since)
    return _json(payload)


async def new_marker(request: Request) -> Response:
    marker = generate_marker()
    await run_in_threadpool(remember_marker, marker, "web")
    return _json(
        {
            "marker": marker,
            "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "prompt": f"请把标记 {marker} 放进本次请求的 user prompt（或让工具输出包含它）。",
        }
    )


async def markers(request: Request) -> Response:
    return _json({"items": await run_in_threadpool(list_markers, 30)})


def _parse_since(value: Any) -> int:
    """Accept minutes (``3``), ``3m``, ``2h``, ``1d``."""
    if value is None or value == "":
        return DEFAULT_WINDOW_MINUTES
    if isinstance(value, (int, float)):
        return repository.clamp_window(value)
    text = str(value).strip().lower()
    try:
        if text.endswith("m"):
            return repository.clamp_window(float(text[:-1]))
        if text.endswith("h"):
            return repository.clamp_window(float(text[:-1]) * 60)
        if text.endswith("d"):
            return repository.clamp_window(float(text[:-1]) * 1440)
        return repository.clamp_window(float(text))
    except ValueError as exc:
        raise ValueError(f"invalid time window: {value}") from exc


routes = [
    Route("/api/health", health),
    Route("/api/requests", list_requests),
    Route("/api/requests/{doc_id:str}", get_request),
    Route("/api/requests/{doc_id:str}/analysis", get_analysis),
    Route("/api/requests/{doc_id:str}/nodes", get_nodes),
    Route("/api/requests/{doc_id:str}/search", search_nodes),
    Route("/api/requests/{doc_id:str}/node/{node_id:str}", get_node),
    Route("/api/requests/{doc_id:str}/content/{node_id:str}", get_content),
    Route("/api/requests/{doc_id:str}/raw", get_raw),
    Route("/api/requests/{doc_id:str}/report.md", get_report),
    Route("/api/find", find),
    Route("/api/marker", new_marker),
    Route("/api/markers", markers),
    Mount("/", app=StaticFiles(directory=str(WEB_DIR), html=True)),
]

app = Starlette(routes=routes)
