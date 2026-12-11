"""Normalize an upstream request body into a navigable, semantic node tree.

The tree is deterministic: rebuilding the same body yields the same node ids,
so deep links (``#/r/<request>/n/<node>``) stay stable across restarts.

The important design choice is that this is not a generic JSON viewer. It knows
about the shapes agent clients actually send: chat messages, content blocks,
tool calls with JSON-string arguments, tool results containing persisted output
or system reminders, and long markdown documents such as AGENTS.md.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from typing import Any

from .tokens import TokenCounter

_WS = re.compile(r"\s+")
_REMINDER = re.compile(r"<system-reminder>\s*(.*?)\s*</system-reminder>", re.S)
_PERSISTED = re.compile(r"<persisted-output>(.*?)(?:</persisted-output>|$)", re.S)
_FENCE = re.compile(r"```([^\n`]*)\n(.*?)```", re.S)
_HEADING = re.compile(r"(?m)^(#{1,6})\s+(.+?)\s*$")
_XML = re.compile(r"^<([A-Za-z][\w:.-]*)(?:\s[^>]*)?>(.*)</\1>$", re.S)
_TRUNCATED = re.compile(r"(\[truncated\]|\(truncated\)|…\s*\(truncated\)|\.\.\.\s*\(truncated\))", re.I)

_MESSAGE_KEYS = ("content", "reasoning_content", "reasoning", "tool_calls", "function_call")
_TOOL_KEYS = ("description", "parameters", "input_schema", "function", "type", "name")


def _clip(text: str, limit: int = 180) -> str:
    text = _WS.sub(" ", text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _digest(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8", "replace"), digest_size=12).hexdigest()


def _looks_json(text: str) -> bool:
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return False
    try:
        json.loads(stripped)
        return True
    except Exception:
        return False


class TreeBuilder:
    def __init__(self, body: Any, model: str = "", marker: str = ""):
        self.body = body if isinstance(body, dict) else {"value": body}
        self.model = model or str(self.body.get("model") or "")
        self.marker = marker
        self.counter = TokenCounter(self.model)
        self.nodes: dict[str, dict] = {}
        self.by_path: dict[str, str] = {}
        self.root: dict | None = None

    # ------------------------------------------------------------------ nodes
    def _new(
        self,
        parent: dict | None,
        path: str,
        key: str,
        kind: str,
        *,
        label: str | None = None,
        role: str = "",
        meta: dict | None = None,
    ) -> dict:
        node_id = f"n{len(self.nodes)}"
        node = {
            "id": node_id,
            "parent": parent["id"] if parent else None,
            "path": path,
            "key": key,
            "label": label or key or kind,
            "kind": kind,
            "role": role,
            "chars": 0,
            "bytes": 0,
            "tokens": 0,
            "preview": "",
            "flags": [],
            "meta": meta or {},
            "text": None,
            "children": [],
            "depth": (parent["depth"] + 1) if parent else 0,
        }
        self.nodes[node_id] = node
        self.by_path.setdefault(path, node_id)
        if parent is not None:
            parent["children"].append(node_id)
        return node

    def _leaf(self, parent: dict, path: str, key: str, text: str, *, label: str | None = None,
              kind: str = "text", role: str = "", meta: dict | None = None) -> dict:
        node = self._new(parent, path, key, kind, label=label, role=role, meta=meta)
        node["text"] = text or ""
        node["chars"] = len(node["text"])
        node["bytes"] = len(node["text"].encode("utf-8", "replace"))
        node["tokens"] = self.counter.text(node["text"])
        node["preview"] = _clip(node["text"])
        if node["chars"] >= 50_000:
            node["flags"].append("huge")
        elif node["chars"] >= 20_000:
            node["flags"].append("large")
        if self.marker and self.marker in node["text"]:
            node["flags"].append("marker")
        if _TRUNCATED.search(node["text"]):
            node["flags"].append("truncated")
        return node

    def _scalar(self, parent: dict, path: str, key: str, value: Any) -> dict:
        node = self._new(parent, path, key, "scalar", label=key, meta={"value": value})
        text = "" if value is None else str(value)
        node["text"] = text
        node["chars"] = len(text)
        node["bytes"] = len(text.encode("utf-8", "replace"))
        node["tokens"] = self.counter.text(text)
        node["preview"] = _clip(text)
        return node

    def _finalize(self, node: dict) -> None:
        if node["text"] is None:
            chars = 0
            tokens = 0
            for child_id in node["children"]:
                child = self.nodes[child_id]
                self._finalize(child)
                chars += child["chars"]
                tokens += child["tokens"]
            node["chars"] = chars
            node["tokens"] = tokens
            if not node["preview"]:
                if node["children"]:
                    first = self.nodes[node["children"][0]]
                    node["preview"] = first["preview"] or f"{len(node['children'])} items"
                else:
                    node["preview"] = ""
            if chars >= 50_000:
                node["flags"].append("huge")
            elif chars >= 20_000:
                node["flags"].append("large")
        node["children_count"] = len(node["children"])

    # ------------------------------------------------------------------ build
    def build(self) -> Tree:
        root = self._new(
            None,
            "$",
            "",
            "request",
            label=self.model or "request",
            meta={"model": self.model, "keys": list(self.body.keys())},
        )
        self.root = root
        self._build_request(root, self.body)
        self._finalize(root)
        return Tree(self)

    def _build_request(self, root: dict, body: dict) -> None:
        for key, value in body.items():
            path = f"$.{key}"
            if key == "messages" and isinstance(value, list):
                self._build_messages(root, key, value, path)
            elif key == "input":
                self._build_input(root, key, value, path)
            elif key in {"system", "instructions"}:
                self._build_content(root, key, value, path)
            elif key == "tools" and isinstance(value, list):
                self._build_tools(root, key, value, path)
            else:
                self._build_value(root, key, value, path)

    def _build_messages(self, parent: dict, key: str, messages: list, path: str) -> None:
        section = self._new(
            parent, path, key, "section", label="messages",
            meta={"section": "messages", "count": len(messages)},
        )
        for index, message in enumerate(messages):
            if isinstance(message, dict):
                self._build_message(section, index, message, f"{path}[{index}]")
            else:
                self._build_value(section, str(index), message, f"{path}[{index}]")

    def _build_input(self, parent: dict, key: str, value: Any, path: str) -> None:
        if isinstance(value, str):
            self._build_text(parent, key, value, path)
            return
        if not isinstance(value, list):
            self._build_value(parent, key, value, path)
            return
        section = self._new(
            parent, path, key, "section", label="input",
            meta={"section": "input", "count": len(value)},
        )
        for index, item in enumerate(value):
            item_path = f"{path}[{index}]"
            if isinstance(item, dict) and ("role" in item or item.get("type") in {"message", "function_call_output"}):
                self._build_message(section, index, item, item_path)
            elif isinstance(item, dict) and item.get("type") in {"function_call", "tool_use"}:
                self._build_tool_call(section, str(index), item, item_path)
            else:
                self._build_value(section, str(index), item, item_path)

    def _build_message(self, parent: dict, index: int, message: dict, path: str) -> None:
        role = str(message.get("role") or message.get("type") or "")
        kind = "tool_result" if (role == "tool" or message.get("type") == "function_call_output") else "message"
        node = self._new(
            parent, path, str(index), kind,
            label=role or f"message[{index}]",
            role=role,
            meta={
                "index": index,
                "role": role,
                "type": message.get("type") or "",
                "name": message.get("name") or "",
                "tool_call_id": message.get("tool_call_id") or message.get("call_id") or "",
            },
        )
        handled: set[str] = set()
        for key in _MESSAGE_KEYS:
            if key not in message:
                continue
            handled.add(key)
            value = message[key]
            child_path = f"{path}.{key}"
            if key == "content":
                if value is None:
                    continue
                self._build_content(node, key, value, child_path)
            elif key in {"reasoning_content", "reasoning"}:
                if isinstance(value, str):
                    self._leaf(node, child_path, key, value, label="reasoning", kind="reasoning")
                else:
                    self._build_value(node, key, value, child_path)
            elif key == "tool_calls" and isinstance(value, list):
                self._build_tool_calls(node, key, value, child_path)
            elif key == "function_call" and isinstance(value, dict):
                self._build_tool_call(node, key, value, child_path)
            else:
                self._build_value(node, key, value, child_path)
        if message.get("type") == "function_call_output" and "output" in message and "output" not in handled:
            handled.add("output")
            self._build_content(node, "output", message["output"], f"{path}.output")
        for key, value in message.items():
            if key in handled:
                continue
            child_path = f"{path}.{key}"
            if key in {"role", "name", "tool_call_id", "call_id", "id", "type"}:
                self._scalar(node, child_path, key, value)
            else:
                self._build_value(node, key, value, child_path)

    def _build_content(self, parent: dict, key: str, value: Any, path: str) -> None:
        if isinstance(value, str):
            self._build_text(parent, key, value, path)
            return
        if isinstance(value, list):
            group = self._new(
                parent, path, key, "content_blocks", label=key,
                meta={"count": len(value)},
            )
            for index, part in enumerate(value):
                part_path = f"{path}[{index}]"
                if not isinstance(part, dict):
                    self._build_value(group, str(index), part, part_path)
                    continue
                part_type = str(part.get("type") or "")
                if part_type in {"text", "input_text", "output_text"}:
                    self._build_text(
                        group, part_type or str(index), part.get("text") or "",
                        part_path, label=part_type or "text",
                    )
                elif part_type in {"image_url", "input_image", "image"}:
                    self._build_image(group, str(index), part, part_path)
                elif part_type in {"tool_use", "tool_call"}:
                    self._build_tool_call(group, str(index), part, part_path)
                elif part_type in {"tool_result", "function_call_output"}:
                    node = self._new(group, part_path, str(index), "tool_result", label="tool_result")
                    inner = part.get("content", part.get("output"))
                    self._build_content(node, "content", inner, f"{part_path}.content")
                else:
                    self._build_value(group, str(index), part, part_path)
            return
        self._build_value(parent, key, value, path)

    def _build_image(self, parent: dict, key: str, part: dict, path: str) -> None:
        url = ""
        source = part.get("image_url") or part.get("source") or {}
        if isinstance(source, dict):
            url = source.get("url") or source.get("data") or ""
        elif isinstance(source, str):
            url = source
        mime = ""
        size = 0
        if isinstance(url, str) and url.startswith("data:"):
            header, _, data = url.partition(",")
            mime = header[5:].split(";")[0]
            size = len(data) * 3 // 4
        self._new(
            parent, path, key, "binary", label=mime or "image",
            meta={"mime": mime, "bytes": size, "type": part.get("type") or "image"},
        )

    def _build_tools(self, parent: dict, key: str, tools: list, path: str) -> None:
        section = self._new(
            parent, path, key, "section", label="tools",
            meta={"section": "tools", "count": len(tools)},
        )
        for index, tool in enumerate(tools):
            tool_path = f"{path}[{index}]"
            if not isinstance(tool, dict):
                self._build_value(section, str(index), tool, tool_path)
                continue
            function = tool.get("function") if isinstance(tool.get("function"), dict) else {}
            name = function.get("name") or tool.get("name") or f"tool[{index}]"
            node = self._new(
                section, tool_path, str(index), "tool_def",
                label=str(name),
                meta={
                    "type": tool.get("type") or "",
                    "description": _clip(str(function.get("description") or tool.get("description") or ""), 120),
                },
            )
            if function:
                fn = self._new(node, f"{tool_path}.function", "function", "object", label="function")
                for fkey, fvalue in function.items():
                    fpath = f"{tool_path}.function.{fkey}"
                    if fkey == "description":
                        self._leaf(fn, fpath, fkey, str(fvalue), label="description")
                    elif fkey in {"parameters", "input_schema"}:
                        self._build_json(fn, fvalue, fpath, label=fkey)
                    else:
                        self._build_value(fn, fkey, fvalue, fpath)
            for tkey, tvalue in tool.items():
                if tkey == "function":
                    continue
                tpath = f"{tool_path}.{tkey}"
                if tkey in {"description"}:
                    self._leaf(node, tpath, tkey, str(tvalue), label="description")
                elif tkey in {"parameters", "input_schema"}:
                    self._build_json(node, tvalue, tpath, label=tkey)
                elif tkey in {"name", "type"}:
                    self._scalar(node, tpath, tkey, tvalue)
                else:
                    self._build_value(node, tkey, tvalue, tpath)

    def _build_tool_calls(self, parent: dict, key: str, calls: list, path: str) -> None:
        group = self._new(
            parent, path, key, "tool_calls", label="tool_calls",
            meta={"count": len(calls)},
        )
        for index, call in enumerate(calls):
            if isinstance(call, dict):
                self._build_tool_call(group, str(index), call, f"{path}[{index}]")
            else:
                self._build_value(group, str(index), call, f"{path}[{index}]")

    def _build_tool_call(self, parent: dict, key: str, call: dict, path: str) -> None:
        function = call.get("function") if isinstance(call.get("function"), dict) else {}
        name = function.get("name") or call.get("name") or "tool_call"
        node = self._new(
            parent, path, key, "tool_call", label=str(name),
            meta={
                "name": name,
                "id": call.get("id") or call.get("tool_call_id") or "",
                "type": call.get("type") or "",
            },
        )
        handled: set[str] = set()
        if function:
            handled.add("function")
            for fkey, fvalue in function.items():
                fpath = f"{path}.function.{fkey}"
                if fkey == "arguments":
                    if isinstance(fvalue, str):
                        self._build_text(node, "arguments", fvalue, fpath, label="arguments")
                    else:
                        self._build_json(node, fvalue, fpath, label="arguments")
                elif fkey == "name":
                    self._scalar(node, fpath, fkey, fvalue)
                else:
                    self._build_value(node, fkey, fvalue, fpath)
        for ckey, cvalue in call.items():
            if ckey in handled:
                continue
            cpath = f"{path}.{ckey}"
            if ckey in {"input", "arguments"}:
                if isinstance(cvalue, str):
                    self._build_text(node, ckey, cvalue, cpath, label=ckey)
                else:
                    self._build_json(node, cvalue, cpath, label=ckey)
            elif ckey in {"id", "type", "name", "tool_call_id"}:
                self._scalar(node, cpath, ckey, cvalue)
            else:
                self._build_value(node, ckey, cvalue, cpath)

    def _build_value(self, parent: dict, key: str, value: Any, path: str) -> None:
        if isinstance(value, dict):
            node = self._new(parent, path, key, "object", label=key)
            for child_key, child_value in value.items():
                self._build_value(node, child_key, child_value, f"{path}.{child_key}")
        elif isinstance(value, list):
            node = self._new(
                parent, path, key, "array", label=key, meta={"count": len(value)}
            )
            for index, child_value in enumerate(value):
                self._build_value(node, str(index), child_value, f"{path}[{index}]")
        elif isinstance(value, str):
            self._build_text(parent, key, value, path)
        else:
            self._scalar(parent, path, key, value)

    # ------------------------------------------------------------------- text
    def _build_text(
        self,
        parent: dict,
        key: str,
        text: str,
        path: str,
        *,
        label: str | None = None,
        detect_wrappers: bool = True,
        allow_markdown: bool = True,
    ) -> None:
        text = text or ""
        if not text:
            self._leaf(parent, path, key, "", label=label or key)
            return

        if detect_wrappers:
            if _REMINDER.search(text):
                self._build_reminders(parent, key, text, path, label=label)
                return
            if "<persisted-output>" in text:
                self._build_persisted(parent, key, text, path, label=label)
                return

        # Long markdown documents win over fence splitting: AGENTS.md and
        # similar files are far easier to navigate by heading than by the few
        # code fences they contain.
        if allow_markdown and len(text) >= 800:
            headings = list(_HEADING.finditer(text))
            if len(headings) >= 2:
                self._build_markdown(parent, key, text, path, headings, label=label)
                return

        if _FENCE.search(text):
            self._build_fenced(parent, key, text, path, label=label)
            return

        if _looks_json(text):
            parsed = json.loads(text.strip())
            node = self._new(
                parent, path, key, "embedded_json", label=label or "json",
                meta={"json_type": type(parsed).__name__},
            )
            self._build_json(node, parsed, f"{path}~json")
            return

        stripped = text.strip()
        if len(stripped) >= 200:
            match = _XML.match(stripped)
            if match and match.group(1) not in {"system-reminder", "persisted-output"}:
                node = self._new(
                    parent, path, key, "embedded_xml", label=match.group(1),
                    meta={"tag": match.group(1)},
                )
                self._build_text(
                    node, "content", match.group(2), f"{path}~xml",
                    label="content", detect_wrappers=False, allow_markdown=False,
                )
                return

        self._leaf(parent, path, key, text, label=label or key)

    def _build_reminders(self, parent: dict, key: str, text: str, path: str, *, label: str | None) -> None:
        matches = list(_REMINDER.finditer(text))
        group = self._new(
            parent, path, key, "reminder_group", label=label or "system reminders",
            meta={"count": len(matches)},
        )
        for index, match in enumerate(matches):
            rpath = f"{path}#reminder[{index}]"
            node = self._new(
                group, rpath, "system-reminder", "reminder",
                label=f"system-reminder {index + 1}",
            )
            self._build_text(
                node, "content", match.group(1), f"{rpath}.content",
                label="content", detect_wrappers=False, allow_markdown=True,
            )
        outside = _REMINDER.sub("", text).strip()
        if outside:
            self._leaf(group, f"{path}#outside", "outside", outside, label="outside reminder")

    def _build_persisted(self, parent: dict, key: str, text: str, path: str, *, label: str | None) -> None:
        match = _PERSISTED.search(text)
        inner = match.group(1).strip() if match else text
        size = ""
        saved_to = ""
        size_match = re.search(r"\(([\d.]+)\s*([KMG]B)\)", inner)
        if size_match:
            size = f"{size_match.group(1)}{size_match.group(2)}"
        path_match = re.search(r"saved to:\s*(\S+)", inner)
        if path_match:
            saved_to = path_match.group(1)
        node = self._new(
            parent, path, key, "persisted_ref", label=label or "persisted-output",
            meta={"size": size, "saved_to": saved_to},
        )
        self._leaf(node, f"{path}#preview", "preview", inner, label="preview")
        outside = _PERSISTED.sub("", text).strip()
        if outside:
            self._leaf(node, f"{path}#outside", "outside", outside, label="outside")

    def _build_fenced(self, parent: dict, key: str, text: str, path: str, *, label: str | None) -> None:
        matches = list(_FENCE.finditer(text))
        group = self._new(
            parent, path, key, "text_group", label=label or key,
            meta={"blocks": len(matches)},
        )
        cursor = 0
        for index, match in enumerate(matches):
            before = text[cursor:match.start()]
            if before.strip():
                self._leaf(group, f"{path}#text[{index}]", "text", before, label="text")
            language = (match.group(1) or "").strip()
            code = match.group(2)
            self._leaf(
                group, f"{path}#code[{index}]", "code", code,
                label=language or "code", kind="code", meta={"language": language},
            )
            cursor = match.end()
        tail = text[cursor:]
        if tail.strip():
            self._leaf(group, f"{path}#text[tail]", "text", tail, label="text")

    def _build_markdown(self, parent: dict, key: str, text: str, path: str,
                        headings: list[re.Match], *, label: str | None) -> None:
        group = self._new(
            parent, path, key, "markdown_doc", label=label or "markdown",
            meta={"sections": len(headings)},
        )
        preamble = text[:headings[0].start()]
        if preamble.strip():
            self._leaf(group, f"{path}#preamble", "preamble", preamble, label="preamble")
        for index, match in enumerate(headings):
            start = match.start()
            end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
            section_text = text[start:end]
            title = match.group(2).strip()
            self._leaf(
                group, f"{path}#section[{index}]", "section", section_text,
                label=title[:80], kind="markdown_section",
                meta={"level": len(match.group(1)), "title": title},
            )

    # ------------------------------------------------------------------- json
    def _build_json(self, parent: dict, value: Any, path: str, *, label: str | None = None,
                    depth: int = 0) -> None:
        if depth > 8:
            self._leaf(parent, path, label or "value", json.dumps(value, ensure_ascii=False, default=str),
                       label=label or "value")
            return
        if isinstance(value, dict):
            node = self._new(parent, path, label or "object", "object", label=label or "object",
                             meta={"keys": len(value)})
            for key, child in value.items():
                self._build_json(node, child, f"{path}.{key}", label=key, depth=depth + 1)
        elif isinstance(value, list):
            node = self._new(parent, path, label or "array", "array", label=label or "array",
                             meta={"count": len(value)})
            for index, child in enumerate(value):
                self._build_json(node, child, f"{path}[{index}]", label=str(index), depth=depth + 1)
        elif isinstance(value, str):
            if len(value) >= 2 and _looks_json(value) and depth < 4:
                self._build_text(parent, label or "value", value, path,
                                 label=label, detect_wrappers=False, allow_markdown=False)
            else:
                self._leaf(parent, path, label or "value", value, label=label or "value")
        else:
            self._scalar(parent, path, label or "value", value)


class Tree:
    def __init__(self, builder: TreeBuilder):
        self.nodes = builder.nodes
        self.by_path = builder.by_path
        self.root_id = builder.root["id"] if builder.root else ""
        self.body = builder.body
        self.model = builder.model

    # ------------------------------------------------------------- projections
    def _skeleton(self, node: dict) -> dict:
        return {
            "id": node["id"],
            "parent": node["parent"],
            "path": node["path"],
            "key": node["key"],
            "label": node["label"],
            "kind": node["kind"],
            "role": node["role"],
            "chars": node["chars"],
            "bytes": node["bytes"],
            "tokens": node["tokens"],
            "preview": node["preview"],
            "flags": node["flags"],
            "meta": node["meta"],
            "depth": node["depth"],
            "children_count": node.get("children_count", len(node["children"])),
        }

    def root(self, *, include_children: bool = True) -> dict:
        node = self.nodes[self.root_id]
        out = self._skeleton(node)
        if include_children:
            out["children"] = [self._skeleton(self.nodes[c]) for c in node["children"]]
        return out

    def skeleton(self, node_id: str) -> dict | None:
        node = self.nodes.get(node_id)
        return self._skeleton(node) if node else None

    def children(self, node_id: str) -> list[dict]:
        node = self.nodes.get(node_id)
        if not node:
            return []
        return [self._skeleton(self.nodes[c]) for c in node["children"]]

    def detail(self, node_id: str, *, text_limit: int = 8000) -> dict | None:
        node = self.nodes.get(node_id)
        if not node:
            return None
        out = self._skeleton(node)
        text = node.get("text")
        if text is not None:
            out["text"] = text[:text_limit]
            out["text_length"] = len(text)
            out["text_truncated"] = len(text) > text_limit
        else:
            out["text"] = ""
            out["text_length"] = 0
            out["text_truncated"] = False
        return out

    def content(self, node_id: str) -> str:
        node = self.nodes.get(node_id)
        if not node:
            return ""
        if node.get("text") is not None:
            return node["text"]
        return self._join_content(node)

    def _join_content(self, node: dict) -> str:
        if node.get("text") is not None:
            return node["text"]
        parts = [self._join_content(self.nodes[c]) for c in node["children"]]
        return "\n".join(part for part in parts if part)

    def find_path(self, path: str) -> dict | None:
        node_id = self.by_path.get(path)
        return self.skeleton(node_id) if node_id else None

    # ---------------------------------------------------------------- helpers
    def iter_nodes(self) -> Iterator[dict]:
        yield from self.nodes.values()

    def message_nodes(self) -> list[dict]:
        out: list[dict] = []
        for node in self.nodes.values():
            if node["kind"] not in {"message", "tool_result"}:
                continue
            parent = self.nodes.get(node["parent"] or "")
            if not parent or parent["kind"] != "section":
                continue
            if node["meta"].get("index") is not None:
                out.append(node)
        out.sort(key=lambda n: (n["depth"], n["meta"].get("index", 0), n["id"]))
        return out

    def section(self, name: str) -> dict | None:
        for node in self.nodes.values():
            if node["kind"] == "section" and node["meta"].get("section") == name:
                return node
        return None

    def long_text_hashes(self, min_chars: int = 500) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for node in self.nodes.values():
            text = node.get("text")
            if text is None or len(text) < min_chars:
                continue
            digest = _digest(text)
            current = out.get(digest)
            if current is None or len(text) > current["chars"]:
                out[digest] = {
                    "chars": len(text),
                    "tokens": node["tokens"],
                    "path": node["path"],
                    "label": node["label"],
                    "kind": node["kind"],
                }
        return out


def build_tree(body: Any, model: str = "", marker: str = "") -> Tree:
    return TreeBuilder(body, model=model, marker=marker).build()
