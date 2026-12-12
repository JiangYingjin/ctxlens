"""Deterministic analysis of a context tree.

Everything here is computed from the request body alone (plus optional recent
requests for cross-request repetition). No model calls, no heuristics that
cannot be explained from the UI.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .repository import search_strings
from .tree import Tree

_ROLE_LAYER = {
    "system": "system",
    "developer": "system",
    "user": "user",
    "assistant": "assistant",
    "tool": "tool_results",
    "function": "tool_results",
    "function_call_output": "tool_results",
    "function_call": "assistant",
}

_LAYER_LABELS = {
    "system": "System prompt",
    "user": "User messages",
    "assistant": "Assistant turns",
    "tool_results": "Tool results",
    "tool_definitions": "Tool definitions",
    "other": "Other / request params",
}

_TOP_KINDS = {
    "text",
    "code",
    "markdown_section",
    "reasoning",
    "persisted_ref",
    "embedded_xml",
    "json",
    "injected_block",
}

# Messages whose own text is the content (v2 folds plain text onto the message).
_FLAT_KINDS = {"message", "tool_result"}


def _attr(node: dict, key: str) -> str:
    attrs = node.get("meta", {}).get("attrs") or {}
    value = attrs.get(key)
    if value:
        return str(value)
    return str(node.get("meta", {}).get(key) or "")


def _digest(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8", "replace"), digest_size=12).hexdigest()


def _first_text(node: dict, tree: Tree, limit: int = 120) -> str:
    if node.get("text"):
        return node["text"][:limit].replace("\n", " ")
    for child_id in node["children"]:
        text = _first_text(tree.nodes[child_id], tree, limit)
        if text:
            return text
    return ""


def _tool_names(node: dict, tree: Tree) -> list[str]:
    names: list[str] = []
    stack = [node["id"]]
    while stack:
        current = tree.nodes.get(stack.pop())
        if not current:
            continue
        if current["kind"] == "tool_call":
            name = _attr(current, "name") or current["label"]
            if name and name not in names:
                names.append(str(name))
        stack.extend(current["children"])
    return names


def composition(tree: Tree) -> dict:
    buckets = {key: 0 for key in _LAYER_LABELS}
    for message in tree.message_nodes():
        role = str(message.get("role") or "").lower()
        layer = "tool_results" if message["kind"] == "tool_result" else _ROLE_LAYER.get(role, "other")
        buckets[layer] += message["tokens"]
    tools = tree.section("tools")
    if tools:
        buckets["tool_definitions"] += tools["tokens"]

    messages_section = tree.section("messages") or tree.section("input")
    accounted = sum(buckets.values())
    root_tokens = tree.nodes[tree.root_id]["tokens"]
    remainder = max(0, root_tokens - accounted)
    if remainder:
        buckets["other"] += remainder

    total = max(1, sum(buckets.values()))
    items = []
    for key, tokens in buckets.items():
        items.append(
            {
                "key": key,
                "label": _LAYER_LABELS[key],
                "tokens": tokens,
                "share": round(tokens / total, 4),
            }
        )
    items.sort(key=lambda item: item["tokens"], reverse=True)
    return {
        "total_tokens": sum(buckets.values()),
        "root_tokens": root_tokens,
        "messages_section": messages_section["id"] if messages_section else "",
        "items": items,
    }


def cumulative(tree: Tree) -> list[dict]:
    points: list[dict] = []
    running = 0
    for message in tree.message_nodes():
        running += message["tokens"]
        points.append(
            {
                "index": message["meta"].get("index", 0),
                "role": message.get("role") or "",
                "tokens": message["tokens"],
                "cumulative": running,
                "chars": message["chars"],
                "label": _first_text(message, tree, 80),
                "tool_names": _tool_names(message, tree),
                "node_id": message["id"],
                "path": message["path"],
            }
        )
    return points


def top_nodes(tree: Tree, limit: int = 15) -> list[dict]:
    root_tokens = max(1, tree.nodes[tree.root_id]["tokens"])
    candidates = []
    for node in tree.nodes.values():
        flat_message = node["kind"] in _FLAT_KINDS and node.get("own_chars", 0) >= 200
        if node["kind"] not in _TOP_KINDS and not flat_message:
            continue
        if node["chars"] < 200:
            continue
        candidates.append(
            {
                "node_id": node["id"],
                "path": node["path"],
                "label": node["label"],
                "kind": node["kind"],
                "role": node.get("role") or "",
                "tokens": node["tokens"],
                "chars": node["chars"],
                "share": round(node["tokens"] / root_tokens, 4),
                "preview": node["preview"][:160],
            }
        )
    for item in candidates:
        if item["label"] in {"content", "text", "value", "arguments", "input"} and item["preview"]:
            item["label"] = item["preview"][:64]
    candidates.sort(key=lambda item: item["tokens"], reverse=True)
    return candidates[:limit]


def depth_histogram(tree: Tree) -> list[dict]:
    buckets: dict[int, dict] = {}
    for node in tree.nodes.values():
        depth = node["depth"]
        bucket = buckets.setdefault(depth, {"depth": depth, "nodes": 0, "tokens": 0})
        bucket["nodes"] += 1
        bucket["tokens"] += node["tokens"]
    return [buckets[key] for key in sorted(buckets)]


def kind_histogram(tree: Tree) -> list[dict]:
    buckets: dict[str, dict] = {}
    for node in tree.nodes.values():
        bucket = buckets.setdefault(node["kind"], {"kind": node["kind"], "nodes": 0, "tokens": 0})
        bucket["nodes"] += 1
        bucket["tokens"] += node["tokens"]
    return sorted(buckets.values(), key=lambda item: item["tokens"], reverse=True)


def duplicates(tree: Tree, cross: dict | None = None) -> list[dict]:
    groups: dict[str, dict] = {}
    for node in tree.nodes.values():
        text = node.get("text")
        if text is None or len(text) < 500:
            continue
        digest = _digest(text)
        group = groups.setdefault(
            digest,
            {
                "digest": digest,
                "chars": len(text),
                "tokens": node["tokens"],
                "paths": [],
                "labels": [],
                "kind": node["kind"],
                "preview": node["preview"][:140],
            },
        )
        group["paths"].append(node["path"])
        group["labels"].append(node["label"])

    cross_blocks = (cross or {}).get("blocks", {})
    out: list[dict] = []
    for digest, group in groups.items():
        occurrences = len(group["paths"])
        cross_info = cross_blocks.get(digest) or {}
        cross_count = int(cross_info.get("count") or 0)
        cross_requests = int(cross_info.get("requests") or 0)
        if occurrences < 2 and cross_requests < 2:
            continue
        wasted = group["tokens"] * max(0, occurrences - 1)
        out.append(
            {
                **group,
                "occurrences": occurrences,
                "cross_count": cross_count,
                "cross_requests": cross_requests,
                "wasted_tokens": wasted,
            }
        )
    out.sort(key=lambda item: (item["wasted_tokens"], item["cross_count"]), reverse=True)
    return out[:20]


def marker_hits(tree: Tree, doc: dict, marker: str) -> list[dict]:
    if not marker:
        return []
    hits = []
    for hit in search_strings(doc.get("request_body") or {}, marker):
        hits.append({**hit, "field": "request_body"})
    for hit in search_strings(doc.get("raw_events") or [], marker):
        hits.append({**hit, "field": "raw_events"})
    return hits[:20]


def stream_summary(doc: dict) -> dict:
    events = doc.get("raw_events") or []
    text_deltas = 0
    reasoning_deltas = 0
    tool_call_deltas = 0
    errors = 0
    finish_reason = ""
    usage: dict[str, Any] = {}
    for event in events:
        if isinstance(event, str):
            errors += 1
            continue
        if not isinstance(event, dict):
            continue
        event_type = str(event.get("type") or "")
        if event.get("error") or event_type in {"error", "response.failed"}:
            errors += 1
        if event_type == "response.output_text.delta":
            text_deltas += 1
        elif "reasoning" in event_type and "delta" in event_type:
            reasoning_deltas += 1
        elif "function_call_arguments.delta" in event_type:
            tool_call_deltas += 1
        if event_type in {"response.completed", "response.incomplete"}:
            response = event.get("response") or {}
            finish_reason = str(response.get("stop_reason") or response.get("status") or finish_reason)
            usage = response.get("usage") or usage
        choices = event.get("choices") or []
        if choices and isinstance(choices[0], dict):
            choice = choices[0]
            delta = choice.get("delta") or {}
            if delta.get("content"):
                text_deltas += 1
            if delta.get("reasoning_content") or delta.get("reasoning"):
                reasoning_deltas += 1
            if delta.get("tool_calls"):
                tool_call_deltas += 1
            if choice.get("finish_reason"):
                finish_reason = str(choice["finish_reason"])
        if event.get("usage"):
            usage = event["usage"]
    return {
        "events": len(events),
        "text_deltas": text_deltas,
        "reasoning_deltas": reasoning_deltas,
        "tool_call_deltas": tool_call_deltas,
        "errors": errors,
        "finish_reason": finish_reason,
        "usage": usage,
        "upstream_url": doc.get("upstream_url") or "",
        "stream_type": doc.get("stream_type") or "",
    }


def anomalies(tree: Tree, doc: dict, *, marker: str = "", cross: dict | None = None) -> list[dict]:
    out: list[dict] = []

    def add(level: str, title: str, detail: str, *, path: str = "", node_id: str = ""):
        out.append(
            {
                "level": level,
                "title": title,
                "detail": detail,
                "path": path,
                "node_id": node_id,
            }
        )

    status = int(doc.get("status_code") or 0)
    if status and status >= 400:
        add("error", "上游返回错误", f"HTTP {status}: {(doc.get('error_message') or '')[:200]}")

    tool_calls: dict[str, dict] = {}
    tool_results: dict[str, dict] = {}
    for node in tree.nodes.values():
        if node["kind"] == "tool_call":
            call_id = _attr(node, "id")
            if call_id:
                tool_calls[call_id] = node
        if node["kind"] == "tool_result":
            call_id = _attr(node, "tool_call_id")
            if call_id:
                tool_results[call_id] = node

        if node["kind"] in {"text", "markdown_section", "code"} or (
            node["kind"] in _FLAT_KINDS and node.get("own_chars", 0) > 0
        ):
            if node["chars"] >= 50_000:
                add(
                    "warn",
                    "超大文本块",
                    f"{node['chars']:,} 字符 / ~{node['tokens']:,} tokens",
                    path=node["path"],
                    node_id=node["id"],
                )
            if "truncated" in node["flags"]:
                add(
                    "info",
                    "内容被截断",
                    "文本中出现 truncated 标记，实际上下文可能更长",
                    path=node["path"],
                    node_id=node["id"],
                )
        if node["kind"] == "persisted_ref" or node["meta"].get("child_kind") == "persisted_ref":
            meta = node["meta"]
            add(
                "info",
                "工具结果被外置",
                f"persisted-output {meta.get('size') or ''} → {meta.get('saved_to') or '未知路径'}",
                path=node["path"],
                node_id=node["id"],
            )
        if node["kind"] == "binary":
            add(
                "info",
                "图片/二进制内容",
                f"{node['meta'].get('mime') or node['label']} · {node['meta'].get('bytes') or 0:,} bytes",
                path=node["path"],
                node_id=node["id"],
            )

    for message in tree.message_nodes():
        if message["kind"] == "message" and message["chars"] < 5 and not message["children"]:
            add("info", "空消息", f"role={message.get('role') or '?'}", path=message["path"], node_id=message["id"])
        if message["kind"] == "tool_result" and message["tokens"] >= 8_000:
            add(
                "warn",
                "工具结果过大",
                f"~{message['tokens']:,} tokens / {message['chars']:,} 字符",
                path=message["path"],
                node_id=message["id"],
            )

    for call_id, node in tool_calls.items():
        if call_id not in tool_results:
            add("info", "工具调用缺少结果", f"call_id={call_id}", path=node["path"], node_id=node["id"])
    for call_id, node in tool_results.items():
        if call_id not in tool_calls:
            add("info", "工具结果缺少调用", f"call_id={call_id}", path=node["path"], node_id=node["id"])

    for node in tree.nodes.values():
        if node["kind"] == "tool_call":
            for child_id in node["children"]:
                child = tree.nodes[child_id]
                if child["key"] == "arguments" and child["kind"] == "text" and child["chars"] > 0:
                    add(
                        "info",
                        "工具参数不是 JSON",
                        "arguments 无法解析为 JSON，已按纯文本展示",
                        path=child["path"],
                        node_id=child["id"],
                    )

    for duplicate in duplicates(tree, cross):
        if duplicate["cross_requests"] >= 3 and duplicate["tokens"] >= 2_000:
            add(
                "warn",
                "跨请求重复上下文",
                f"相同 {duplicate['chars']:,} 字符块出现在 {duplicate['cross_requests']} 个请求中"
                f"（~{duplicate['tokens']:,} tokens/次）",
                path=duplicate["paths"][0] if duplicate["paths"] else "",
            )
        elif duplicate["occurrences"] >= 2 and duplicate["tokens"] >= 2_000:
            add(
                "info",
                "请求内重复块",
                f"同一内容出现 {duplicate['occurrences']} 次，浪费 ~{duplicate['wasted_tokens']:,} tokens",
                path=duplicate["paths"][0],
            )

    for hit in marker_hits(tree, doc, marker):
        add("info", "标记命中", hit["path"], path=hit["path"])

    return out


def analyze(
    tree: Tree,
    doc: dict,
    *,
    marker: str = "",
    cross: dict | None = None,
) -> dict:
    return {
        "composition": composition(tree),
        "cumulative": cumulative(tree),
        "top_nodes": top_nodes(tree),
        "depth": depth_histogram(tree),
        "kinds": kind_histogram(tree),
        "duplicates": duplicates(tree, cross),
        "anomalies": anomalies(tree, doc, marker=marker, cross=cross),
        "marker_hits": marker_hits(tree, doc, marker),
        "stream": stream_summary(doc),
        "totals": {
            "tokens": tree.nodes[tree.root_id]["tokens"],
            "chars": tree.nodes[tree.root_id]["chars"],
            "nodes": len(tree.nodes),
            "max_depth": max((node["depth"] for node in tree.nodes.values()), default=0),
        },
    }
