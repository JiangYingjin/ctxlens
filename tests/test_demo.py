"""The static demo must stay self-contained and free of captured data."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

from ctxlens.demo import build_bundle, write_static

FIXED_NOW = datetime(2026, 12, 12, 10, 0, 0, tzinfo=UTC)


def _load_demo(path):
    text = path.read_text(encoding="utf-8")
    payload = text[text.index("{") : text.rindex(";")]
    return json.loads(payload)


def test_bundle_has_requests_with_analysis():
    bundle = build_bundle(FIXED_NOW)
    assert bundle["items"], "demo must ship at least one request"
    assert len(bundle["requests"]) == len(bundle["items"])
    for request_id, request in bundle["requests"].items():
        assert request["summary"]["id"] == request_id
        assert request["analysis"]["totals"]["nodes"] > 10
        assert request["analysis"]["composition"]["items"]
        assert request["root_id"] in request["nodes"]
        assert request["report"].startswith("# Context Lens report")


def test_bundle_nodes_carry_children_and_own_text_only():
    bundle = build_bundle(FIXED_NOW)
    request = next(iter(bundle["requests"].values()))
    nodes = request["nodes"]
    root = nodes[request["root_id"]]
    assert root["children"], "root must list its children"
    # Content is reconstructed in the browser; storing it per node would
    # duplicate the body once per ancestor.
    assert "full_text" not in root
    for child in root["children"]:
        assert nodes[child["id"]]["path"] == child["path"]


def test_bundle_includes_an_error_request():
    bundle = build_bundle(FIXED_NOW)
    statuses = {item["status_code"] for item in bundle["items"]}
    assert any(status >= 400 for status in statuses), "the error path must be visible in the demo"


def test_bundle_is_deterministic():
    first = json.dumps(build_bundle(FIXED_NOW), sort_keys=True)
    second = json.dumps(build_bundle(FIXED_NOW), sort_keys=True)
    assert first == second


def test_write_static_produces_a_runnable_directory(tmp_path):
    out = tmp_path / "demo"
    result = write_static(out, now=FIXED_NOW)
    assert result["requests"] >= 1
    for name in ("index.html", "app.js", "style.css", "demo-data.js", "favicon.svg"):
        assert (out / name).is_file(), name
    html = (out / "index.html").read_text(encoding="utf-8")
    # file:// blocks module scripts (null origin), so the static copy must not
    # use type="module" and must load the data before the app.
    assert 'type="module"' not in html
    assert html.index("demo-data.js") < html.index("app.js")
    assert "defer" in html


def test_static_bundle_contains_no_private_markers(tmp_path):
    out = tmp_path / "demo"
    write_static(out, now=FIXED_NOW)
    # The corpus is what could leak; the assets are the repo's own source.
    blob = (out / "demo-data.js").read_text(encoding="utf-8")
    for forbidden in (
        "jyj.cx",
        "/root/",
        "/home/",
        "127.0.0.1",
        "192.168.",
        "pass show",
        ".agents/",
        ".zcode/",
        "CTXLENS-",
    ):
        assert forbidden not in blob, f"demo leaked {forbidden!r}"


def test_generated_corpus_does_not_repeat_itself(tmp_path):
    out = tmp_path / "demo"
    write_static(out, now=FIXED_NOW)
    bundle = _load_demo(out / "demo-data.js")
    request = next(iter(bundle["requests"].values()))
    biggest = max(request["nodes"].values(), key=lambda node: len(node.get("text") or ""))
    text = biggest.get("text") or ""
    assert len(text) > 20_000, "expected one large injected document"
    sentences = [part.strip() for part in re.split(r"(?<=\.)\s+", text) if len(part.strip()) > 60]
    assert len(sentences) > 100
    # Boilerplate that visibly repeats makes the demo read as fake.
    repeats = len(sentences) - len(set(sentences))
    assert repeats == 0, f"{repeats} repeated sentences in the generated corpus"
