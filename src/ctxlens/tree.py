"""Normalize an upstream request body into a navigable, semantic node tree.

The tree is deterministic: rebuilding the same body yields the same node ids,
so deep links (``#/r/<request>/n/<node>``) stay stable across restarts.

The important design choice is that this is not a generic JSON viewer. It knows
about the shapes agent clients actually send: chat messages, content blocks,
tool calls with JSON-string arguments, tool results containing persisted output
or system reminders, and long markdown documents such as AGENTS.md.

Node model v2 separates content from metadata:

* attributes (``role``/``type``/``name``/``id``/``tool_call_id``/request
  params) live in ``meta["attrs"]`` and render as chips, never as tree nodes;
* single-child wrappers (``reminder_group -> reminder -> text``,
  ``tool_call -> function -> arguments``, ``content_blocks -> text``) collapse
  into the node they wrapped, with ``meta["wrapper"]`` recording the chain;
* a markdown heading without a body is not a section - the title is kept in
  ``meta["attrs"]`` instead of becoming an empty node;
* tool parameter schemas expand at most :data:`SCHEMA_JSON_DEPTH` levels, the
  remainder is a single JSON node;
* empty or whitespace-only text produces no node;
* the content tree never exceeds :data:`MAX_DEPTH` levels; anything deeper is
  folded into one JSON/text node.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from typing import Any

from .tokens import TokenCounter

MAX_DEPTH = 7
SCHEMA_JSON_DEPTH = 2
MIN_CHILD_TEXT = 40

_WS = re.compile(r"\s+")
_REMINDER = re.compile(r"<system-reminder>\s*(.*?)\s*</system-reminder>", re.S)
_PERSISTED = re.compile(r"<persisted-output>(.*?)(?:</persisted-output>|$)", re.S)
_FENCE = re.compile(r"```([^\n`]*)\n(.*?)```", re.S)
_HEADING = re.compile(r"(?m)^(#{1,6})\s+(.+?)\s*$")
_XML = re.compile(r"^<([A-Za-z][\w:.-]*)(?:\s[^>]*)?>(.*)</\1>$", re.S)
_TRUNCATED = re.compile(r"(\[truncated\]|\(truncated\)|…\s*\(truncated\)|\.\.\.\s*\(truncated\))", re.I)

# Harnesses inject whole files with a header line:
#   Contents of /home/dev/project/AGENTS.md (project instructions, ...):
#   Contents of .../memory/MEMORY.md (user's auto-memory, ...):
# Such a header starts one big block; splitting it further by markdown headings
# is what made an 117KB message look like 143 unrelated sections.
_INJECTED = re.compile(
    r"(?m)^[ \t]*(?:[-*>][ \t]+)?Contents of[ \t]+(\S[^\n]*?)(?:[ \t]+\(([^()\n]*)\))?:[ \t]*$"
)

_MESSAGE_KEYS = ("content", "reasoning_content", "reasoning", "tool_calls", "function_call")
_FLAT_KEYS = {"content", "output", "reasoning_content", "reasoning"}
_EMPTY = (None, "", [], {})
# Kinds that mean something on their own: when such a node has exactly one
# child, it keeps its identity and absorbs the child instead of disappearing.
_SEMANTIC_KINDS = {"message", "tool_result", "tool_call", "tool_def", "injected_block"}
# Real objects that must keep their own node even as an only child: a tool call,
# a tool definition, a nested message, or an image (it has no text to absorb).
_ABSORB_EXEMPT = {"tool_call", "tool_def", "tool_result", "message", "section", "request", "binary"}


def _clip(text: str, limit: int = 180) -> str:
    text = _WS.sub(" ", text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _digest(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8", "replace"), digest_size=12).hexdigest()


def _compact_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))
    except (TypeError, ValueError):
        return str(value)


def _scalar_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, str)):
        return str(value)
    return _compact_json(value)


def _looks_json(text: str) -> bool:
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return False
    try:
        json.loads(stripped)
        return True
    except Exception:
        return False


def _plan_text(text: str, *, allow_markdown: bool = True, wrappers: bool = True) -> str:
    """Classify text so callers can decide before allocating nodes."""
    if wrappers and _REMINDER.search(text):
        return "reminder"
    if wrappers and "<persisted-output>" in text:
        return "persisted"
    # Injected whole files are one block each; splitting them by heading turns
    # one document into dozens of unrelated-looking sections.
    if allow_markdown and len(_INJECTED.findall(text)) >= 1:
        return "injected"
    # Long markdown documents win over fence splitting: AGENTS.md and similar
    # files are far easier to navigate by heading than by the few code fences
    # they contain.
    if allow_markdown and len(text) >= 800 and len(list(_HEADING.finditer(text))) >= 2:
        return "markdown"
    if _FENCE.search(text):
        return "fence"
    if _looks_json(text):
        return "json"
    stripped = text.strip()
    if len(stripped) >= 200:
        match = _XML.match(stripped)
        if match and match.group(1) not in {"system-reminder", "persisted-output"}:
            return "xml"
    return "text"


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
            "own_chars": 0,
            "own_tokens": 0,
            "preview": "",
            "flags": [],
            "meta": meta or {},
            "text": None,
            "children": [],
            "depth": (parent["depth"] + 1) if parent else 0,
        }
        node["meta"].setdefault("attrs", {})
        self.nodes[node_id] = node
        self.by_path.setdefault(path, node_id)
        if parent is not None:
            parent["children"].append(node_id)
        return node

    def _fill_text(self, node: dict, text: str) -> dict:
        """Attach the node's own text (never overwritten afterwards)."""
        node["text"] = text
        node["own_chars"] = len(text)
        node["own_tokens"] = self.counter.text(text) if text.strip() else 0
        node["preview"] = _clip(text)
        if self.marker and self.marker in text:
            node["flags"].append("marker")
        if _TRUNCATED.search(text):
            node["flags"].append("truncated")
        return node

    def _leaf(self, parent: dict, path: str, key: str, text: str, *, label: str | None = None,
              kind: str = "text", role: str = "", meta: dict | None = None) -> dict:
        node = self._new(parent, path, key, kind, label=label, role=role, meta=meta)
        return self._fill_text(node, text or "")

    def _set_attrs(self, node: dict, **attrs: Any) -> dict:
        target = node["meta"]["attrs"]
        for key, value in attrs.items():
            text = _clip(_scalar_text(value), 120)
            if text:
                target[key] = text
        return node

    def _add_wrapper(self, node: dict, name: str) -> dict:
        current = node["meta"].get("wrapper") or ""
        node["meta"]["wrapper"] = f"{name}→{current}" if current else name
        return node

    def _too_deep(self, parent: dict) -> bool:
        # A container needs at least one level for its children.
        return parent["depth"] + 1 >= MAX_DEPTH

    def _finalize(self, node: dict) -> None:
        chars = node["own_chars"]
        tokens = node["own_tokens"]
        for child_id in node["children"]:
            child = self.nodes[child_id]
            self._finalize(child)
            chars += child["chars"]
            tokens += child["tokens"]
        node["chars"] = chars
        node["tokens"] = tokens
        if not node["preview"] and node["children"]:
            first = self.nodes[node["children"][0]]
            node["preview"] = first["preview"] or f"{len(node['children'])} items"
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
        self._set_attrs(root, model=self.model)
        self.root = root
        self._build_request(root, self.body)
        self._absorb_single_child_wrappers()
        self._finalize(root)
        return Tree(self)

    # ------------------------------------------------------------- collapsing
    def _absorb_single_child_wrappers(self) -> None:
        """Remove one-child packaging layers so nothing needs two clicks.

        Only *packaging* collapses; real objects keep their own node:

        * ``message``/``tool_result``/``tool_call``/``tool_def`` with a single
          packaging child (``text``, ``markdown_doc``, ``embedded_json``,
          ``reminder_group``, ``content_blocks``, ``object``, ``array``,
          ``text_group``) **absorb** it: the message keeps its identity and takes
          over the child's text and grandchildren. The absorbed kind is recorded
          in ``meta.child_kind`` so nothing is lost.
        * a packaging node with a single child is **replaced** by that child; the
          chain survives in ``meta.wrapper`` and its label in
          ``meta.wrapper_label``.
        * a single ``tool_call``/``tool_def``/``tool_result``/``injected_block``
          child is a real object, not packaging: the layer stays.
        """
        for _ in range(MAX_DEPTH + 2):
            changed = False
            for node in list(self.nodes.values()):
                if node["id"] not in self.nodes:
                    continue  # collapsed earlier in this pass
                if node["text"] is not None or len(node["children"]) != 1:
                    continue
                if node["kind"] in {"section", "request"}:
                    continue
                child = self.nodes.get(node["children"][0])
                if child is None or child["kind"] in {"section", "request"}:
                    continue
                if node["kind"] in _SEMANTIC_KINDS:
                    if child["kind"] in _ABSORB_EXEMPT:
                        continue
                    self._absorb_child(node, child)
                else:
                    self._replace_with_child(node, child)
                changed = True
            if not changed:
                break

    def _absorb_child(self, node: dict, child: dict) -> None:
        """Fold ``child`` into ``node`` (node keeps id/path/kind/label)."""
        merged = dict(node["meta"])
        attrs = dict(merged.get("attrs") or {})
        attrs.update(child["meta"].get("attrs") or {})
        merged["attrs"] = attrs
        if child["meta"].get("wrapper"):
            merged["child_wrapper"] = child["meta"]["wrapper"]
        if child["kind"] != "text":
            merged["child_kind"] = child["kind"]
        # Keep the absorbed node's own meta (persisted size/saved_to, markdown
        # level/title, ...) so analysis and the UI can still report it.
        for key, value in child["meta"].items():
            if key in {"attrs", "wrapper", "index"} or key in merged:
                continue
            merged[key] = value
        node["meta"] = merged
        node["text"] = child["text"]
        node["own_chars"] = child.get("own_chars", 0)
        node["own_tokens"] = child.get("own_tokens", 0)
        node["preview"] = child["preview"] or node["preview"]
        node["flags"] = list(dict.fromkeys(node["flags"] + child["flags"]))
        # The absorbed node keeps its label/kind in meta, so search and analysis
        # can still tell "this message carried an injected AGENTS.md".
        if child["kind"] == "injected_block":
            merged.setdefault("child_label", child["label"])
        node["children"] = list(child["children"])
        for grandchild_id in node["children"]:
            grandchild = self.nodes[grandchild_id]
            grandchild["parent"] = node["id"]
            self._shift_depth(grandchild, node["depth"] + 1)
        for path, node_id in list(self.by_path.items()):
            if node_id == child["id"]:
                self.by_path[path] = node["id"]
        self.nodes.pop(child["id"], None)

    def _replace_with_child(self, node: dict, child: dict) -> None:
        """Put ``child`` where ``node`` was, remembering the packaging chain."""
        parent = self.nodes.get(node["parent"] or "")
        merged = dict(child["meta"])
        attrs = dict(node["meta"].get("attrs") or {})
        attrs.update(merged.get("attrs") or {})
        merged["attrs"] = attrs
        chain = node["meta"].get("wrapper") or node["kind"]
        if child["meta"].get("wrapper"):
            chain = f"{chain}→{child['meta']['wrapper']}"
        merged["wrapper"] = chain
        merged["wrapper_label"] = node["label"]
        for key, value in node["meta"].items():
            if key in {"attrs", "wrapper"} or key in merged:
                continue
            merged[key] = value
        child["meta"] = merged
        child["path"] = node["path"]
        child["key"] = node["key"]
        child["parent"] = node["parent"]
        self._shift_depth(child, node["depth"])
        if parent is not None and node["id"] in parent["children"]:
            siblings = parent["children"]
            siblings[siblings.index(node["id"])] = child["id"]
        elif parent is None:
            self.root = child
        for path, node_id in list(self.by_path.items()):
            if node_id == node["id"]:
                self.by_path[path] = child["id"]
        self.nodes.pop(node["id"], None)

    def _shift_depth(self, node: dict, depth: int) -> None:
        node["depth"] = depth
        for child_id in node["children"]:
            self._shift_depth(self.nodes[child_id], depth + 1)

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
            elif isinstance(value, (dict, list)):
                self._build_value(root, key, value, path)
            else:
                self._set_attrs(root, **{key: value})

    # --------------------------------------------------------------- messages
    def _build_messages(self, parent: dict, key: str, messages: list, path: str) -> None:
        section = self._new(
            parent, path, key, "section", label="messages",
            meta={"section": "messages"},
        )
        self._set_attrs(section, count=len(messages))
        for index, message in enumerate(messages):
            if isinstance(message, dict):
                self._build_message(section, index, message, f"{path}[{index}]")
            else:
                self._build_value(section, str(index), message, f"{path}[{index}]")

    def _build_input(self, parent: dict, key: str, value: Any, path: str) -> None:
        if isinstance(value, str):
            self._build_text(parent, key, value, path)
            return
        if not isinstance(value, list) or not value:
            self._build_value(parent, key, value, path)
            return
        section = self._new(
            parent, path, key, "section", label="input",
            meta={"section": "input"},
        )
        self._set_attrs(section, count=len(value))
        for index, item in enumerate(value):
            item_path = f"{path}[{index}]"
            if isinstance(item, dict) and (
                "role" in item or item.get("type") in {"message", "function_call_output", "tool_result"}
            ):
                self._build_message(section, index, item, item_path)
            elif isinstance(item, dict) and item.get("type") in {"function_call", "tool_use"}:
                self._build_tool_call(section, str(index), item, item_path)
            elif isinstance(item, dict):
                self._build_part(section, str(index), item, item_path)
            else:
                self._build_value(section, str(index), item, item_path)

    def _message_content_keys(self, message: dict) -> list[str]:
        keys = [key for key in _MESSAGE_KEYS if key in message and message[key] not in _EMPTY]
        if message.get("type") == "function_call_output" and message.get("output") not in _EMPTY:
            keys.append("output")
        return keys

    def _build_message(self, parent: dict, index: int, message: dict, path: str) -> None:
        role = str(message.get("role") or message.get("type") or "")
        kind = "tool_result" if (role == "tool" or message.get("type") in {"function_call_output", "tool_result"}) else "message"
        node = self._new(
            parent, path, str(index), kind,
            label=role or f"message[{index}]",
            role=role,
            meta={"index": index},
        )
        self._set_attrs(
            node,
            role=role,
            type=message.get("type"),
            name=message.get("name"),
            id=message.get("id"),
            tool_call_id=message.get("tool_call_id"),
            call_id=message.get("call_id"),
        )
        handled: set[str] = set()
        # A message whose only content is plain text IS that text: keeping a
        # separate ``content`` child would add a click without adding meaning.
        content_keys = self._message_content_keys(message)
        if len(content_keys) == 1 and content_keys[0] in _FLAT_KEYS:
            flat_key = content_keys[0]
            flat = self._flat_text(message[flat_key], allow_markdown=flat_key in {"content", "output"})
            if flat is not None:
                handled.add(flat_key)
                self._fill_text(node, flat)
                self.by_path.setdefault(f"{path}.{flat_key}", node["id"])
                if flat_key != "content":
                    node["meta"]["content"] = flat_key
        for key in _MESSAGE_KEYS:
            if key not in message or key in handled:
                continue
            handled.add(key)
            value = message[key]
            child_path = f"{path}.{key}"
            if key == "content":
                self._build_content(node, key, value, child_path)
            elif key in {"reasoning_content", "reasoning"}:
                if isinstance(value, str):
                    self._build_text(node, key, value, child_path, label="reasoning", kind="reasoning")
                else:
                    self._build_value(node, key, value, child_path)
            elif key == "tool_calls" and isinstance(value, list):
                self._build_tool_calls(node, key, value, child_path)
            elif key == "function_call" and isinstance(value, dict):
                self._build_tool_call(node, key, value, child_path)
            else:
                self._build_value(node, key, value, child_path)
        if message.get("type") == "function_call_output" and message.get("output") not in _EMPTY:
            handled.add("output")
            self._build_content(node, "output", message["output"], f"{path}.output")
        for key, value in message.items():
            if key in handled:
                continue
            child_path = f"{path}.{key}"
            if isinstance(value, (dict, list)):
                self._build_value(node, key, value, child_path)
            else:
                self._set_attrs(node, **{key: value})
        if not node["children"] and not node["own_chars"]:
            node["meta"]["empty"] = True
            node["flags"].append("empty")

    # ----------------------------------------------------------------- content
    def _build_content(self, parent: dict, key: str, value: Any, path: str) -> dict | None:
        if isinstance(value, str):
            return self._build_text(parent, key, value, path)
        if isinstance(value, dict):
            return self._build_part(parent, key, value, path)
        if value is None:
            return None
        if not isinstance(value, list):
            return self._build_value(parent, key, value, path)
        if not value:
            return None
        if len(value) == 1:
            part = value[0]
            if isinstance(part, dict):
                node = self._build_part(parent, key, part, path)
                if node is not None:
                    self._add_wrapper(node, "content_blocks")
                return node
            return self._build_text(parent, key, str(part), path)
        if self._too_deep(parent):
            return self._build_flat(parent, key, value, path)
        group = self._new(parent, path, key, "content_blocks", label=key)
        self._set_attrs(group, count=len(value))
        for index, part in enumerate(value):
            part_path = f"{path}[{index}]"
            if isinstance(part, dict):
                self._build_part(group, str(index), part, part_path)
            else:
                self._build_value(group, str(index), part, part_path)
        return group

    def _build_part(self, parent: dict, key: str, part: dict, path: str) -> dict | None:
        part_type = str(part.get("type") or "")
        if part_type in {"text", "input_text", "output_text"}:
            return self._build_text(parent, key, part.get("text") or "", path, label=part_type or "text")
        if part_type in {"image_url", "input_image", "image"}:
            return self._build_image(parent, key, part, path)
        if part_type in {"tool_use", "tool_call"}:
            return self._build_tool_call(parent, key, part, path)
        if part_type in {"tool_result", "function_call_output"}:
            node = self._new(parent, path, key, "tool_result", label="tool_result")
            self._set_attrs(
                node,
                tool_call_id=part.get("tool_use_id") or part.get("tool_call_id") or part.get("call_id"),
                type=part_type,
            )
            inner = part.get("content", part.get("output"))
            self._build_content(node, "content", inner, f"{path}.content")
            if not node["children"] and not node["own_chars"]:
                node["meta"]["empty"] = True
                node["flags"].append("empty")
            return node
        return self._build_value(parent, key, part, path)

    def _build_image(self, parent: dict, key: str, part: dict, path: str) -> dict:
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
        node = self._new(
            parent, path, key, "binary", label=mime or "image",
            meta={"mime": mime, "bytes": size},
        )
        self._set_attrs(node, type=part.get("type") or "image", mime=mime, bytes=size)
        return node

    # ------------------------------------------------------------------- tools
    def _build_tools(self, parent: dict, key: str, tools: list, path: str) -> dict | None:
        if not tools:
            return None
        section = self._new(
            parent, path, key, "section", label="tools",
            meta={"section": "tools"},
        )
        self._set_attrs(section, count=len(tools))
        for index, tool in enumerate(tools):
            tool_path = f"{path}[{index}]"
            if isinstance(tool, dict):
                self._build_tool_def(section, index, tool, tool_path)
            else:
                self._build_value(section, str(index), tool, tool_path)
        return section

    def _build_tool_def(self, parent: dict, index: int, tool: dict, path: str) -> dict:
        function = tool.get("function") if isinstance(tool.get("function"), dict) else {}
        source = function or tool
        name = source.get("name") or tool.get("name") or f"tool[{index}]"
        node = self._new(parent, path, str(index), "tool_def", label=str(name))
        self._set_attrs(node, name=name, type=tool.get("type"), kind=tool.get("kind"))
        if function:
            self._add_wrapper(node, "function")
        description = source.get("description") or tool.get("description") or ""
        if isinstance(description, str) and description.strip():
            self._fill_text(node, description.strip())
            node["meta"]["description"] = _clip(description, 160)
        for source_key, source_value in source.items():
            if source_key in {"name", "description"}:
                continue
            if source_key in {"parameters", "input_schema"}:
                self._build_json(node, source_value, f"{path}.{source_key}", label=source_key)
            elif isinstance(source_value, (dict, list)):
                self._build_value(node, source_key, source_value, f"{path}.{source_key}")
            else:
                self._set_attrs(node, **{source_key: source_value})
        for tool_key, tool_value in tool.items():
            if tool_key == "function" or tool_key in {"name", "description", "parameters", "input_schema"}:
                continue
            if isinstance(tool_value, (dict, list)):
                self._build_value(node, tool_key, tool_value, f"{path}.{tool_key}")
            else:
                self._set_attrs(node, **{tool_key: tool_value})
        return node

    # -------------------------------------------------------------- tool calls
    def _build_tool_calls(self, parent: dict, key: str, calls: list, path: str) -> dict | None:
        if not calls:
            return None
        if len(calls) == 1 and isinstance(calls[0], dict):
            node = self._build_tool_call(parent, key, calls[0], f"{path}[0]")
            if node is not None:
                self._add_wrapper(node, "tool_calls")
            return node
        if self._too_deep(parent):
            return self._build_flat(parent, key, calls, path)
        group = self._new(parent, path, key, "tool_calls", label="tool_calls")
        self._set_attrs(group, count=len(calls))
        for index, call in enumerate(calls):
            if isinstance(call, dict):
                self._build_tool_call(group, str(index), call, f"{path}[{index}]")
            else:
                self._build_value(group, str(index), call, f"{path}[{index}]")
        return group

    def _build_tool_call(self, parent: dict, key: str, call: dict, path: str) -> dict:
        function = call.get("function") if isinstance(call.get("function"), dict) else {}
        source = function or call
        name = source.get("name") or call.get("name") or "tool_call"
        node = self._new(parent, path, key, "tool_call", label=str(name))
        self._set_attrs(
            node,
            name=name,
            id=call.get("id") or call.get("tool_call_id"),
            type=call.get("type"),
        )
        if function:
            self._add_wrapper(node, "function")
        args_key = "arguments" if "arguments" in source else ("input" if "input" in source else "")
        if args_key:
            self._build_arguments(node, args_key, source[args_key], f"{path}.{args_key}")
        for source_key, source_value in source.items():
            if source_key in {"name", "arguments", "input"}:
                continue
            if isinstance(source_value, (dict, list)):
                self._build_value(node, source_key, source_value, f"{path}.{source_key}")
            else:
                self._set_attrs(node, **{source_key: source_value})
        if source is not call:
            for call_key, call_value in call.items():
                if call_key == "function" or call_key in {"id", "type", "name", "tool_call_id", args_key}:
                    continue
                if isinstance(call_value, (dict, list)):
                    self._build_value(node, call_key, call_value, f"{path}.{call_key}")
                else:
                    self._set_attrs(node, **{call_key: call_value})
        return node

    def _build_arguments(self, parent: dict, key: str, value: Any, path: str) -> dict | None:
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            if _looks_json(text):
                parsed = json.loads(text)
                return self._build_json(
                    parent, parsed, path, label=key, root_kind="embedded_json",
                )
            return self._build_text(parent, key, value, path, label=key)
        return self._build_json(parent, value, path, label=key, root_kind="embedded_json")

    # ------------------------------------------------------------------ values
    def _build_value(self, parent: dict, key: str, value: Any, path: str, *, depth: int = 0) -> dict | None:
        if isinstance(value, dict):
            if not value:
                return None
            if self._too_deep(parent) or depth >= SCHEMA_JSON_DEPTH + 1:
                return self._build_flat(parent, key, value, path)
            node = self._new(parent, path, key, "object", label=key)
            pending: dict[str, Any] = {}
            for child_key, child_value in value.items():
                if isinstance(child_value, (dict, list)):
                    self._build_value(node, child_key, child_value, f"{path}.{child_key}", depth=depth + 1)
                elif isinstance(child_value, str) and len(child_value.strip()) >= MIN_CHILD_TEXT:
                    self._build_text(node, child_key, child_value, f"{path}.{child_key}", label=child_key)
                else:
                    pending[child_key] = _scalar_text(child_value)
            pending = {key_: text for key_, text in pending.items() if text}
            if pending:
                self._set_attrs(node, **pending)
                self._fill_text(node, _compact_json(pending))
            return node
        if isinstance(value, list):
            if not value:
                return None
            if self._too_deep(parent) or depth >= SCHEMA_JSON_DEPTH + 1:
                return self._build_flat(parent, key, value, path)
            node = self._new(parent, path, key, "array", label=key)
            self._set_attrs(node, count=len(value))
            pending = {}
            for index, child_value in enumerate(value):
                if isinstance(child_value, (dict, list)):
                    self._build_value(node, str(index), child_value, f"{path}[{index}]", depth=depth + 1)
                elif isinstance(child_value, str) and len(child_value.strip()) >= MIN_CHILD_TEXT:
                    self._build_text(node, str(index), child_value, f"{path}[{index}]", label=str(index))
                else:
                    pending[str(index)] = _scalar_text(child_value)
            pending = {key_: text for key_, text in pending.items() if text}
            if pending:
                self._set_attrs(node, **pending)
                self._fill_text(node, _compact_json([value[i] for i in range(len(value)) if str(i) in pending]))
            return node
        text = _scalar_text(value)
        if text:
            self._set_attrs(parent, **{key: value})
        return None

    def _build_flat(self, parent: dict, key: str, value: Any, path: str) -> dict:
        """One node holding a whole subtree, used when depth or schema limits hit."""
        if isinstance(value, str):
            return self._leaf(parent, path, key, value, label=key, meta={"folded": "depth"})
        text = _compact_json(value)
        return self._leaf(parent, path, key, text, label=key, kind="json", meta={"folded": "depth"})

    # ------------------------------------------------------------------- text
    def _build_text(
        self,
        parent: dict,
        key: str,
        text: str,
        path: str,
        *,
        label: str | None = None,
        kind: str = "text",
        detect_wrappers: bool = True,
        allow_markdown: bool = True,
    ) -> dict | None:
        text = text or ""
        if not text.strip():
            return None
        plan = _plan_text(text, allow_markdown=allow_markdown, wrappers=detect_wrappers)
        if plan == "reminder":
            return self._build_reminders(parent, key, text, path, label=label)
        if plan == "persisted":
            return self._build_persisted(parent, key, text, path, label=label)
        if self._too_deep(parent):
            return self._leaf(parent, path, key, text, label=label or key, kind=kind, meta={"folded": "depth"})
        if plan == "injected":
            return self._build_injected(parent, key, text, path, label=label)
        if plan == "markdown":
            return self._build_markdown(parent, key, text, path, list(_HEADING.finditer(text)), label=label)
        if plan == "fence":
            return self._build_fenced(parent, key, text, path, label=label)
        if plan == "json":
            parsed = json.loads(text.strip())
            return self._build_json(
                parent, parsed, path, label=label or "json", root_kind="embedded_json",
            )
        if plan == "xml":
            match = _XML.match(text.strip())
            if match:
                node = self._new(
                    parent, path, key, "embedded_xml", label=match.group(1),
                    meta={"tag": match.group(1)},
                )
                self._build_text(
                    node, "content", match.group(2), f"{path}~xml",
                    label="content", detect_wrappers=False, allow_markdown=False,
                )
                return node
        return self._leaf(parent, path, key, text, label=label or key, kind=kind)

    def _flat_text(self, value: Any, *, allow_markdown: bool = True) -> str | None:
        """Text that can live on the message itself instead of a child node."""
        if isinstance(value, str):
            text = value
        elif isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
            part = value[0]
            if str(part.get("type") or "") not in {"text", "input_text", "output_text"}:
                return None
            text = part.get("text") or ""
        else:
            return None
        if not text.strip():
            return None
        if _plan_text(text, allow_markdown=allow_markdown) != "text":
            return None
        return text

    def _build_reminders(self, parent: dict, key: str, text: str, path: str, *, label: str | None) -> dict | None:
        matches = list(_REMINDER.finditer(text))
        outside = _REMINDER.sub("", text).strip()
        if len(matches) == 1 and not outside:
            node = self._build_text(
                parent, key, matches[0].group(1), path,
                label=label or "system-reminder", detect_wrappers=False,
            )
            if node is not None:
                self._add_wrapper(node, "system-reminder")
            return node
        if self._too_deep(parent):
            return self._build_flat(parent, key, text, path)
        group = self._new(
            parent, path, key, "reminder_group", label=label or "system reminders",
        )
        self._set_attrs(group, count=len(matches))
        for index, match in enumerate(matches):
            rpath = f"{path}#reminder[{index}]"
            node = self._build_text(
                group, "content", match.group(1), rpath,
                label=f"system-reminder {index + 1}", detect_wrappers=False,
            )
            if node is not None:
                self._add_wrapper(node, "system-reminder")
        if outside:
            self._leaf(group, f"{path}#outside", "outside", outside, label="outside reminder")
        return group

    def _build_persisted(self, parent: dict, key: str, text: str, path: str, *, label: str | None) -> dict:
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
        node = self._leaf(
            parent, path, key, inner, label=label or "persisted-output",
            kind="persisted_ref", meta={"size": size, "saved_to": saved_to},
        )
        self._set_attrs(node, size=size, saved_to=saved_to)
        outside = _PERSISTED.sub("", text).strip()
        if outside:
            self._leaf(node, f"{path}#outside", "outside", outside, label="outside")
        return node

    def _build_fenced(self, parent: dict, key: str, text: str, path: str, *, label: str | None) -> dict:
        matches = list(_FENCE.finditer(text))
        if len(matches) == 1:
            before = text[: matches[0].start()]
            tail = text[matches[0].end():]
            if not before.strip() and not tail.strip():
                language = (matches[0].group(1) or "").strip()
                node = self._leaf(
                    parent, path, key, matches[0].group(2),
                    label=language or label or "code", kind="code",
                    meta={"language": language},
                )
                self._set_attrs(node, language=language)
                self._add_wrapper(node, "fence")
                return node
        if self._too_deep(parent):
            return self._build_flat(parent, key, text, path)
        group = self._new(parent, path, key, "text_group", label=label or key)
        self._set_attrs(group, blocks=len(matches))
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
        return group

    def _build_injected(self, parent: dict, key: str, text: str, path: str, *, label: str | None) -> dict:
        """One node per ``Contents of <path> (...)`` block.

        Everything before the first header stays as a preamble. Each block keeps
        its full body - **including the ``Contents of ...`` header line itself**,
        because dropping it made the injected file look like it started mid-way.
        """
        matches = list(_INJECTED.finditer(text))
        preamble = text[: matches[0].start()]
        blocks = []
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
            body = text[match.start():end]
            if body.endswith("\n"):
                body = body[:-1]
            source = match.group(1).strip()
            note = (match.group(2) or "").strip()
            blocks.append((index, source, note, body))
        if not blocks:
            return self._leaf(parent, path, key, text, label=label or key)
        if self._too_deep(parent):
            return self._build_flat(parent, key, text, path)

        def block_node(host: dict, index: int, source: str, note: str, body: str) -> dict:
            name = source.rsplit("/", 1)[-1] or source
            node = self._leaf(
                host, f"{path}#block[{index}]", name, body,
                label=name, kind="injected_block",
            )
            self._set_attrs(node, path=source, note=note)
            return node

        if len(blocks) == 1 and not preamble.strip():
            index, source, note, body = blocks[0]
            node = block_node(parent, index, source, note, body)
            self._add_wrapper(node, "injected_doc")
            self.by_path.setdefault(path, node["id"])
            return node
        group = self._new(parent, path, key, "injected_doc", label="injected context")
        self._set_attrs(group, blocks=len(blocks))
        if preamble.strip():
            self._leaf(group, f"{path}#preamble", "preamble", preamble.strip(), label="preamble")
        for index, source, note, body in blocks:
            block_node(group, index, source, note, body)
        return group

    def _build_markdown(self, parent: dict, key: str, text: str, path: str,
                        headings: list[re.Match], *, label: str | None) -> dict:
        sections = []
        skipped: list[str] = []
        for index, match in enumerate(headings):
            start = match.start()
            end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
            section_text = text[start:end]
            title = match.group(2).strip()
            level = len(match.group(1))
            body = section_text.split("\n", 1)[1] if "\n" in section_text else ""
            if not body.strip():
                # A heading with no body is navigation noise, not content.
                skipped.append(f"{'#' * level} {title}")
                continue
            sections.append((index, title, level, section_text))
        if not sections:
            return self._leaf(parent, path, key, text, label=label or "markdown", kind="markdown_section")
        if self._too_deep(parent):
            return self._build_flat(parent, key, text, path)
        group = self._new(parent, path, key, "markdown_doc", label=label or "markdown")
        self._set_attrs(group, sections=len(sections), headings=len(headings))
        preamble = text[: headings[0].start()]
        if preamble.strip():
            self._leaf(group, f"{path}#preamble", "preamble", preamble, label="preamble")
        for index, title, level, section_text in sections:
            node = self._leaf(
                group, f"{path}#section[{index}]", "section", section_text,
                label=title[:80], kind="markdown_section", meta={"level": level},
            )
            self._set_attrs(node, level=level, title=title)
        if skipped:
            group["meta"]["attrs"]["headings_without_body"] = _clip(", ".join(skipped), 200)
        return group

    # ------------------------------------------------------------------- json
    def _build_json(self, parent: dict, value: Any, path: str, *, label: str | None = None,
                    depth: int = 0, root_kind: str | None = None) -> dict | None:
        if not isinstance(value, (dict, list)):
            if isinstance(value, str) and len(value.strip()) >= MIN_CHILD_TEXT:
                return self._build_text(
                    parent, label or "value", value, path,
                    label=label, detect_wrappers=False, allow_markdown=False,
                )
            text = _scalar_text(value)
            if text and isinstance(parent.get("meta"), dict):
                self._set_attrs(parent, **{label or "value": value})
            return None
        if not value:
            return None
        if depth > SCHEMA_JSON_DEPTH or self._too_deep(parent):
            return self._build_flat(parent, label or "value", value, path)
        kind = (root_kind or "object") if depth == 0 else "object"
        if isinstance(value, dict):
            node = self._new(parent, path, label or "object", kind, label=label or "object")
            node["meta"]["keys"] = len(value)
            pending: dict[str, Any] = {}
            for key, child in value.items():
                if isinstance(child, (dict, list)):
                    self._build_json(node, child, f"{path}.{key}", label=key, depth=depth + 1)
                elif isinstance(child, str) and len(child.strip()) >= MIN_CHILD_TEXT:
                    self._build_text(
                        node, key, child, f"{path}.{key}", label=key,
                        detect_wrappers=False, allow_markdown=False,
                    )
                else:
                    pending[key] = _scalar_text(child)
            pending = {key_: text for key_, text in pending.items() if text}
            if pending:
                self._set_attrs(node, **pending)
                self._fill_text(node, _compact_json(pending))
            if not node["children"] and node["text"] is None:
                node["meta"]["empty"] = True
            return node
        node = self._new(parent, path, label or "array", root_kind if depth == 0 and root_kind else "array",
                         label=label or "array")
        self._set_attrs(node, count=len(value))
        pending = {}
        for index, child in enumerate(value):
            if isinstance(child, (dict, list)):
                self._build_json(node, child, f"{path}[{index}]", label=str(index), depth=depth + 1)
            elif isinstance(child, str) and len(child.strip()) >= MIN_CHILD_TEXT:
                self._build_text(
                    node, str(index), child, f"{path}[{index}]", label=str(index),
                    detect_wrappers=False, allow_markdown=False,
                )
            else:
                pending[str(index)] = _scalar_text(child)
        pending = {key_: text for key_, text in pending.items() if text}
        if pending:
            self._set_attrs(node, **pending)
            self._fill_text(node, _compact_json(pending))
        if not node["children"] and node["text"] is None:
            node["meta"]["empty"] = True
        return node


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
            "own_chars": node.get("own_chars", 0),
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

    def detail(self, node_id: str, *, text_limit: int = 200_000) -> dict | None:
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
        # A tool result is only meaningful next to the call that produced it:
        # same reasoning, opposite direction (call -> its result).
        related = self._related_node(node)
        if related is not None:
            out["related"] = related
        return out

    def _related_node(self, node: dict) -> dict | None:
        """The counterpart of a tool call / tool result, if present."""
        attrs = node.get("meta", {}).get("attrs") or {}
        if node["kind"] == "tool_call":
            call_id = attrs.get("id")
            kind, other_id = "tool_result", call_id
        elif node["kind"] == "tool_result":
            call_id = attrs.get("tool_call_id")
            kind, other_id = "tool_call", call_id
        else:
            return None
        if not other_id:
            return None
        for candidate in self.nodes.values():
            if candidate["kind"] != kind:
                continue
            other = (candidate.get("meta", {}).get("attrs") or {})
            if kind == "tool_call" and other.get("id") == other_id:
                return self._related_projection(candidate)
            if kind == "tool_result" and other.get("tool_call_id") == other_id:
                return self._related_projection(candidate)
        return None

    def _related_projection(self, node: dict) -> dict:
        attrs = node.get("meta", {}).get("attrs") or {}
        children = []
        for child_id in node["children"]:
            child = self.nodes[child_id]
            skeleton = self._skeleton(child)
            skeleton["text"] = (child.get("text") or "")[:20_000]
            children.append(skeleton)
        return {
            "id": node["id"],
            "kind": node["kind"],
            "label": node["label"],
            "path": node["path"],
            "chars": node["chars"],
            "tokens": node["tokens"],
            "text": (node.get("text") or "")[:20_000],
            "attrs": attrs,
            "children": children,
        }

    def content(self, node_id: str) -> str:
        node = self.nodes.get(node_id)
        if not node:
            return ""
        return self._join_content(node)

    def _join_content(self, node: dict) -> str:
        # A node may carry its own text *and* children (e.g. a message with a
        # leading sentence plus tool calls); both are content.
        parts: list[str] = []
        if node.get("text") is not None:
            parts.append(node["text"])
        parts.extend(self._join_content(self.nodes[c]) for c in node["children"])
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
