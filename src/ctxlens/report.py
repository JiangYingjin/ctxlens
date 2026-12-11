"""Compact Markdown report for agents and humans."""

from __future__ import annotations

from .analyze import analyze
from .tree import Tree


def _fmt_int(value: int | float | None) -> str:
    try:
        return f"{int(value or 0):,}"
    except Exception:
        return "0"


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def build_report(tree: Tree, doc: dict, summary: dict, *, marker: str = "", cross: dict | None = None) -> str:
    data = analyze(tree, doc, marker=marker, cross=cross)
    totals = data["totals"]
    lines: list[str] = []
    lines.append("# Context Lens report")
    lines.append("")
    lines.append(f"- **Request**: `{summary.get('id', '')}`")
    lines.append(f"- **Time**: {summary.get('created_at', '')}")
    lines.append(f"- **Model**: `{summary.get('model', '')}` · provider `{summary.get('provider', '')}`")
    lines.append(f"- **Status**: {summary.get('status_code', 0)} · request_id `{summary.get('request_id', '')}`")
    lines.append(
        f"- **Size**: {_fmt_int(totals['chars'])} chars · ~{_fmt_int(totals['tokens'])} tokens · "
        f"{_fmt_int(summary.get('messages'))} messages · {_fmt_int(summary.get('tools'))} tools"
        f" (serialized body {_fmt_int(summary.get('chars'))} chars)"
    )
    lines.append(f"- **Tree**: {_fmt_int(totals['nodes'])} nodes · max depth {totals['max_depth']}")
    lines.append("")

    lines.append("## Composition")
    lines.append("")
    lines.append("| Layer | Tokens | Share |")
    lines.append("|---|---:|---:|")
    for item in data["composition"]["items"]:
        lines.append(f"| {item['label']} | {_fmt_int(item['tokens'])} | {_pct(item['share'])} |")
    lines.append("")

    lines.append("## Top contributors")
    lines.append("")
    lines.append("| Tokens | Kind | Role | Path | Preview |")
    lines.append("|---:|---|---|---|---|")
    for item in data["top_nodes"][:10]:
        preview = (item["preview"] or "").replace("|", "\\|")[:90]
        lines.append(
            f"| {_fmt_int(item['tokens'])} | {item['kind']} | {item['role'] or '-'} | "
            f"`{item['path']}` | {preview} |"
        )
    lines.append("")

    lines.append("## Context growth")
    lines.append("")
    lines.append("| # | Role | Tokens | Cumulative | Preview |")
    lines.append("|---:|---|---:|---:|---|")
    for point in data["cumulative"]:
        preview = (point["label"] or "").replace("|", "\\|")[:80]
        lines.append(
            f"| {point['index']} | {point['role'] or '-'} | {_fmt_int(point['tokens'])} | "
            f"{_fmt_int(point['cumulative'])} | {preview} |"
        )
    lines.append("")

    if data["duplicates"]:
        lines.append("## Repeated blocks")
        lines.append("")
        for item in data["duplicates"][:8]:
            lines.append(
                f"- `{item['kind']}` {_fmt_int(item['chars'])} chars / ~{_fmt_int(item['tokens'])} tokens · "
                f"in-request {item['occurrences']}× · across requests {item['cross_requests']}× · "
                f"`{item['paths'][0] if item['paths'] else ''}`"
            )
        lines.append("")

    if data["anomalies"]:
        lines.append("## Findings")
        lines.append("")
        for item in data["anomalies"]:
            path = f" · `{item['path']}`" if item.get("path") else ""
            lines.append(f"- **{item['level']}** {item['title']}: {item['detail']}{path}")
        lines.append("")

    if data["marker_hits"]:
        lines.append("## Marker")
        lines.append("")
        for hit in data["marker_hits"][:5]:
            lines.append(f"- `{hit['field']}` `{hit['path']}` — {hit['snippet']}")
        lines.append("")

    lines.append("## Stream")
    stream = data["stream"]
    lines.append(
        f"- {_fmt_int(stream['events'])} raw events · text {stream['text_deltas']} · "
        f"reasoning {stream['reasoning_deltas']} · tool {stream['tool_call_deltas']} · "
        f"finish `{stream['finish_reason'] or '-'}`"
    )
    if stream.get("usage"):
        lines.append(f"- usage: `{stream['usage']}`")
    lines.append("")
    return "\n".join(lines)
