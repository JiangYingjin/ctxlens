"""Command line interface."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import repository
from .analyze import analyze
from .config import DEFAULT_WINDOW_MINUTES, EXPORT_DIR
from .markers import generate_marker, latest_marker, remember_marker
from .report import build_report
from .tree import build_tree


def _fmt_int(value) -> str:
    try:
        return f"{int(value or 0):,}"
    except Exception:
        return "0"


def _fmt_time(value: str) -> str:
    if not value:
        return "-"
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone().strftime("%m-%d %H:%M:%S")
    except Exception:
        return value


def _parse_window(value: str | int | None) -> int:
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
        raise SystemExit(f"invalid time window: {value}") from exc


def _doc_or_exit(identifier: str) -> dict:
    doc = repository.get_document(identifier)
    if not doc:
        raise SystemExit(f"request not found: {identifier}")
    return doc


def cmd_mark(args) -> int:
    marker = generate_marker()
    remember_marker(marker, args.note or "")
    if args.json:
        print(json.dumps({"marker": marker, "note": args.note or ""}, ensure_ascii=False))
    else:
        print(marker)
        if args.print_prompt:
            print()
            print(f"把标记 {marker} 放进本次请求的 user prompt，或让一次工具调用的输出包含它。")
            print(f"下一次请求落库后运行：ctxlens find {marker} --since {args.since}")
    return 0


def cmd_find(args) -> int:
    marker = (args.marker or latest_marker()).strip()
    if not marker:
        raise SystemExit("no marker: pass one or run `ctxlens mark` first")
    window = _parse_window(args.since)
    result = repository.find_marker(marker, window)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    matches = result["matches"]
    suffix = "+" if result.get("truncated") or len(matches) >= 50 else ""
    print(f"marker {marker} · window {window}m · matches {len(matches)}{suffix}")
    if not matches:
        print("没有找到包含该标记的请求。确认标记已进入下一次请求，且窗口覆盖该时间。")
        return 1
    target = result["latest"] if args.latest else result["first"]
    for item in matches:
        flag = "→" if target and item["id"] == target["id"] else " "
        print(
            f"{flag} {_fmt_time(item['created_at'])}  {item['model'] or '-':<34} "
            f"{item['messages']:>3} msgs  ~{_fmt_int(item['tokens']):>9} tok  {item['id']}"
        )
        hit = item.get("first_hit") or {}
        if hit:
            print(f"    {hit.get('field', 'request_body')} {hit.get('path', '')}: {hit.get('snippet', '')[:120]}")
    if target:
        print()
        print(f"open: http://127.0.0.1:8058/#/r/{target['id']}")
        print(f"report: ctxlens report {target['id']}")
    return 0


def cmd_list(args) -> int:
    window = _parse_window(args.since)
    payload = repository.recent(window, args.limit, args.q or "")
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(f"window {window}m · {len(payload['items'])} requests")
    for item in payload["items"]:
        print(
            f"{_fmt_time(item['created_at'])}  {item['model'] or '-':<34} "
            f"{item['messages']:>3} msgs  ~{_fmt_int(item['tokens']):>9} tok  {item['id']}"
        )
    return 0


def _print_outline(tree, node_id: str, depth: int = 0, max_depth: int = 3) -> None:
    node = tree.nodes.get(node_id)
    if not node:
        return
    if depth > max_depth:
        return
    indent = "  " * depth
    print(
        f"{indent}{node['label']}  [{node['kind']}"
        f"{' · ' + node['role'] if node.get('role') else ''}]  "
        f"{node['chars']:,} chars · ~{node['tokens']:,} tok"
    )
    for child_id in node["children"]:
        _print_outline(tree, child_id, depth + 1, max_depth)


def cmd_show(args) -> int:
    doc = _doc_or_exit(args.request)
    summary = repository.summarize(doc)
    tree = build_tree(doc.get("request_body") or {}, model=doc.get("model") or "", marker=args.marker or "")
    if args.path:
        node = tree.find_path(args.path)
        if not node:
            raise SystemExit(f"path not found: {args.path}")
        text = tree.content(node["id"])
        if args.json:
            print(json.dumps({"node": node, "text": text[: args.max_chars]}, ensure_ascii=False, indent=2))
        else:
            print(text[: args.max_chars])
        return 0
    if args.json:
        print(json.dumps({"summary": summary, "root": tree.root(include_children=True)}, ensure_ascii=False, indent=2))
        return 0
    print(f"request {summary['id']}  {_fmt_time(summary['created_at'])}")
    print(f"model   {summary['model']} · {summary['provider']} · status {summary['status_code']}")
    print(
        f"size    {_fmt_int(summary['chars'])} chars · ~{_fmt_int(summary['tokens'])} tokens · "
        f"{summary['messages']} messages · {summary['tools']} tools"
    )
    if summary["error"]:
        print(f"error   {summary['error']}")
    print()
    _print_outline(tree, tree.root_id, max_depth=args.depth)
    return 0


def cmd_report(args) -> int:
    doc = _doc_or_exit(args.request)
    summary = repository.summarize(doc)
    tree = build_tree(doc.get("request_body") or {}, model=doc.get("model") or "", marker=args.marker or "")
    cross = None
    if args.cross:
        cross = repository.cross_repeats(set(tree.long_text_hashes()), _parse_window(args.since))
    print(build_report(tree, doc, summary, marker=args.marker or "", cross=cross))
    return 0


def cmd_export(args) -> int:
    doc = _doc_or_exit(args.request)
    summary = repository.summarize(doc)
    tree = build_tree(doc.get("request_body") or {}, model=doc.get("model") or "")
    payload = {
        "exported_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "summary": summary,
        "request_body": doc.get("request_body"),
        "raw_events": doc.get("raw_events"),
        "error_message": doc.get("error_message") or "",
        "analysis": analyze(tree, doc),
        "tree": tree.root(include_children=True),
    }
    if args.out:
        path = Path(args.out).expanduser()
    else:
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = EXPORT_DIR / f"{stamp}-{summary['id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(path)
    return 0


def cmd_demo(args) -> int:
    from .demo import write_static

    result = write_static(Path(args.out))
    print(f"{result['out_dir']}  ({result['requests']} requests, {result['bytes'] / 1024:.0f} KB)")
    if not args.serve:
        print(f"open {Path(result['out_dir']) / 'index.html'}")
        return 0
    # Serving over HTTP matters for two reasons: some browsers restrict
    # file:// more than others, and a container has no file manager to open.
    import uvicorn
    from starlette.applications import Starlette
    from starlette.staticfiles import StaticFiles

    app = Starlette()
    app.mount("/", StaticFiles(directory=str(Path(result["out_dir"])), html=True))
    print(f"serving {result['out_dir']} on http://{args.host}:{args.port}/")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_serve(args) -> int:
    import uvicorn

    if args.reload:
        uvicorn.run("ctxlens.api:app", host=args.host, port=args.port, reload=True)
    else:
        from .api import app

        uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ctxlens",
        description="Inspect nested LLM agent context from llm-gateway raw logs.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    mark = sub.add_parser("mark", help="generate a locator marker")
    mark.add_argument("--note", default="", help="optional note stored with the marker")
    mark.add_argument("--json", action="store_true")
    mark.add_argument("--print-prompt", action="store_true", help="print a ready-to-paste instruction")
    mark.add_argument("--since", default="3m")
    mark.set_defaults(func=cmd_mark)

    find = sub.add_parser("find", help="find requests containing a marker")
    find.add_argument("marker", nargs="?", default="")
    find.add_argument("--since", default="3m")
    find.add_argument("--latest", action="store_true", help="prefer the latest match instead of the first")
    find.add_argument("--json", action="store_true")
    find.set_defaults(func=cmd_find)

    listing = sub.add_parser("list", help="list recent requests")
    listing.add_argument("--since", default="30m")
    listing.add_argument("--limit", type=int, default=20)
    listing.add_argument("--q", default="", help="substring filter")
    listing.add_argument("--json", action="store_true")
    listing.set_defaults(func=cmd_list)

    show = sub.add_parser("show", help="show a request or a node")
    show.add_argument("request")
    show.add_argument("--path", default="", help="node path, e.g. '$.messages[7].content'")
    show.add_argument("--depth", type=int, default=3)
    show.add_argument("--max-chars", type=int, default=20000)
    show.add_argument("--marker", default="")
    show.add_argument("--json", action="store_true")
    show.set_defaults(func=cmd_show)

    report = sub.add_parser("report", help="print a compact Markdown report")
    report.add_argument("request")
    report.add_argument("--marker", default="")
    report.add_argument("--cross", action="store_true", help="include cross-request repetition scan")
    report.add_argument("--since", default=str(DEFAULT_WINDOW_MINUTES))
    report.set_defaults(func=cmd_report)

    export = sub.add_parser("export", help="export a request snapshot")
    export.add_argument("request")
    export.add_argument("--out", default="")
    export.set_defaults(func=cmd_export)

    demo = sub.add_parser("demo", help="write a self-contained static demo (synthetic corpus)")
    demo.add_argument("--out", default="demo", help="output directory (default: ./demo)")
    demo.add_argument("--serve", action="store_true", help="serve the bundle over HTTP instead of exiting")
    demo.add_argument("--host", default="127.0.0.1")
    demo.add_argument("--port", type=int, default=8080)
    demo.set_defaults(func=cmd_demo)

    serve = sub.add_parser("serve", help="run the web UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8058)
    serve.add_argument("--reload", action="store_true")
    serve.add_argument("--log-level", default="info")
    serve.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"ctxlens: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
