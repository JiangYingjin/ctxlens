"""Node-model split statistics: the acceptance probe for ctxlens tree v2.

Definitions (kept stable across iterations so before/after compare cleanly):

* ``tiny leaf``      - leaf node with ``chars <= 12`` (a node you must click to
  see almost nothing);
* ``scalar node``    - kind ``scalar`` (metadata rendered as a content node);
* ``single-child``   - container with exactly one child, reported in three
  tiers: *packaging* (``content_blocks``/``reminder_group``/``tool_calls``/
  ``text_group``/``markdown_doc``/``section`` - nodes that exist only to nest),
  *structural* (``tool_call``/``tool_def``/``embedded_json``/``object``/
  ``array``/``persisted_ref`` - the target model prescribes these parents, e.g.
  ``tool_call -> arguments``), and *legacy* (every container incl. ``message``);
  the acceptance target (<= 1%) applies to packaging chains;
* ``title-only``     - ``markdown_section`` whose body (text after the first
  heading line) has no non-whitespace characters;
* ``max depth``      - deepest node, root is depth 0.

Usage::

    .venv/bin/python scripts/splitting_stats.py
    .venv/bin/python scripts/splitting_stats.py <request_id> ...
    .venv/bin/python scripts/splitting_stats.py --list --since 180
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter

from ctxlens import repository
from ctxlens.tree import build_tree

try:  # tree v1 had no depth cap; keep the probe usable against old checkouts
    from ctxlens.tree import MAX_DEPTH
except ImportError:  # pragma: no cover
    MAX_DEPTH = 0

# Default samples: the 2026-12-12 batch (the 12-11 batch has passed the 2h TTL).
# `--list` prints candidates when these expire too.
DEFAULT_IDS = [
    "6b1c9c0cad1bc35660c6d634",  # 347 msgs, 2.2MB body
    "6b1c9be6ad1bc35660c6d628",  # 341 msgs
    "6b1c91cead1bc35660c6d614",  # 209 msgs, 487KB body
    "6b1c90d1ad1bc35660c6d548",  # 95 msgs
]

SEMANTIC_KINDS = {"request", "section", "message", "tool_result"}
PACKAGING_KINDS = {"content_blocks", "reminder_group", "reminder", "tool_calls", "text_group",
                   "markdown_doc", "section", "request"}
STRUCTURAL_KINDS = {"tool_call", "tool_def", "embedded_json", "embedded_xml", "object", "array",
                    "persisted_ref"}
CONTAINER_KINDS = SEMANTIC_KINDS | PACKAGING_KINDS | STRUCTURAL_KINDS
WRAPPER_KINDS = CONTAINER_KINDS - SEMANTIC_KINDS


def _title_only(node: dict) -> bool:
    if node["kind"] != "markdown_section" or node.get("text") is None:
        return False
    body = node["text"].split("\n", 1)[1] if "\n" in node["text"] else ""
    return not body.strip()


def measure(doc: dict) -> dict:
    body = doc.get("request_body") or {}
    tree = build_tree(body, model=doc.get("model") or "")
    nodes = list(tree.nodes.values())
    leaves = [node for node in nodes if not node["children"]]
    tiny = [node for node in leaves if node["chars"] <= 12]
    tiny30 = [node for node in leaves if node["chars"] <= 30]
    single_packaging = [
        node for node in nodes
        if len(node["children"]) == 1 and node["kind"] in PACKAGING_KINDS
    ]
    single_structural = [
        node for node in nodes
        if len(node["children"]) == 1 and node["kind"] in STRUCTURAL_KINDS
    ]
    single_all = [
        node for node in nodes
        if len(node["children"]) == 1 and node["kind"] in CONTAINER_KINDS
    ]
    root = tree.nodes[tree.root_id]
    return {
        "request": repository.doc_id(doc),
        "messages": len(body.get("messages") or body.get("input") or []),
        "nodes": len(nodes),
        "leaves": len(leaves),
        "chars": root["chars"],
        "tokens": root["tokens"],
        "tiny12": len(tiny),
        "tiny12_share": round(len(tiny) / max(1, len(leaves)), 4),
        "tiny30": len(tiny30),
        "tiny30_share": round(len(tiny30) / max(1, len(leaves)), 4),
        "scalars": sum(1 for node in nodes if node["kind"] == "scalar"),
        "single_packaging": len(single_packaging),
        "single_packaging_share": round(len(single_packaging) / max(1, len(nodes)), 4),
        "single_structural": len(single_structural),
        "single_structural_share": round(len(single_structural) / max(1, len(nodes)), 4),
        "single_all": len(single_all),
        "single_all_share": round(len(single_all) / max(1, len(nodes)), 4),
        "title_only": sum(1 for node in nodes if _title_only(node)),
        "injected_blocks": sum(1 for node in nodes if node["kind"] == "injected_block"),
        "markdown_sections": sum(1 for node in nodes if node["kind"] == "markdown_section"),
        "empty": sum(1 for node in nodes if node["chars"] == 0),
        "max_depth": max((node["depth"] for node in nodes), default=0),
        "deep": sum(1 for node in nodes if node["depth"] >= 8),
        "tiny_kinds": Counter(node["kind"] for node in tiny).most_common(6),
        "kinds": Counter(node["kind"] for node in nodes).most_common(),
    }


def _print(result: dict, limit: int = 0) -> None:
    print("=" * 96)
    print(
        f"{result['request']}  msgs={result['messages']}  nodes={result['nodes']}  "
        f"leaves={result['leaves']}  max_depth={result['max_depth']}"
        + (f"  (limit {limit})" if limit and result["max_depth"] > limit else "")
    )
    print(
        f"  tiny<=12: {result['tiny12']} ({result['tiny12_share']:.1%})  "
        f"tiny<=30: {result['tiny30']} ({result['tiny30_share']:.1%})  "
        f"scalars: {result['scalars']}  empty: {result['empty']}"
    )
    print(
        f"  single-child: packaging {result['single_packaging']} ({result['single_packaging_share']:.1%})  "
        f"structural {result['single_structural']} ({result['single_structural_share']:.1%})  "
        f"legacy {result['single_all']} ({result['single_all_share']:.1%})"
    )
    print(
        f"  title-only sections: {result['title_only']}  depth>=8: {result['deep']}  "
        f"markdown sections: {result['markdown_sections']}  injected blocks: {result['injected_blocks']}"
    )
    print(f"  chars={result['chars']:,}  tokens~{result['tokens']:,}")
    print(f"  tiny leaf kinds: {result['tiny_kinds']}")
    print(f"  kinds: {result['kinds']}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids", nargs="*", default=[])
    parser.add_argument("--list", action="store_true", help="list recent requests")
    parser.add_argument("--since", type=int, default=180, help="window in minutes for --list")
    parser.add_argument("--limit", type=int, default=20, help="requests to list")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.list:
        for doc in repository.recent(args.since, args.limit):
            summary = repository.summarize(doc)
            print(
                f"{summary['id']}  {summary['created_at']}  {summary['model']}  "
                f"msgs={summary['messages']}  chars={summary['chars']:,}"
            )
        return 0

    ids = args.ids or DEFAULT_IDS
    results = []
    missing = []
    for request_id in ids:
        doc = repository.get_document(request_id)
        if not doc:
            missing.append(request_id)
            continue
        results.append(measure(doc))

    if args.json:
        print(json.dumps({"results": results, "missing": missing}, ensure_ascii=False, indent=2))
        return 0 if not missing else 1
    for result in results:
        _print(result, MAX_DEPTH)
    if missing:
        print("MISSING (TTL expired?):", ", ".join(missing))
    if results:
        total_nodes = sum(item["nodes"] for item in results)
        total_leaves = sum(item["leaves"] for item in results)
        tiny = sum(item["tiny12"] for item in results)
        print("=" * 96)
        print(
            f"TOTAL nodes={total_nodes}  leaves={total_leaves}  "
            f"tiny<=12={tiny} ({tiny / max(1, total_leaves):.1%})  "
            f"scalars={sum(item['scalars'] for item in results)}  "
            f"single_packaging={sum(item['single_packaging'] for item in results)}  "
            f"title_only={sum(item['title_only'] for item in results)}  "
            f"max_depth={max(item['max_depth'] for item in results)}"
        )
    return 0 if not missing else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
