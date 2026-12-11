from ctxlens.analyze import analyze, composition, duplicates, stream_summary
from ctxlens.report import build_report
from ctxlens.repository import summarize
from ctxlens.tree import build_tree


def test_composition_sums_to_root(body, doc):
    tree = build_tree(body, model="test-model")
    data = composition(tree)
    assert data["total_tokens"] > 0
    assert abs(data["total_tokens"] - tree.nodes[tree.root_id]["tokens"]) <= 5
    assert data["items"][0]["tokens"] > 0


def test_cumulative_growth(body, doc):
    tree = build_tree(body, model="test-model")
    data = analyze(tree, doc)
    points = data["cumulative"]
    assert len(points) == 9
    assert points[-1]["cumulative"] >= points[0]["cumulative"]
    assert points[0]["node_id"].startswith("n")


def test_top_nodes_and_depths(body, doc):
    tree = build_tree(body, model="test-model")
    data = analyze(tree, doc)
    assert data["top_nodes"]
    assert data["top_nodes"][0]["tokens"] >= data["top_nodes"][-1]["tokens"]
    assert data["totals"]["max_depth"] >= 4
    assert data["kinds"]


def test_duplicates_within_request(body, doc):
    tree = build_tree(body, model="test-model")
    groups = duplicates(tree)
    assert groups
    assert any(group["occurrences"] >= 2 for group in groups)


def test_cross_request_repeats(body, doc):
    tree = build_tree(body, model="test-model")
    hashes = tree.long_text_hashes()
    digest = next(iter(hashes))
    cross = {"scanned": 3, "blocks": {digest: {"count": 3, "requests": 3}}}
    groups = duplicates(tree, cross)
    target = next(group for group in groups if group["digest"] == digest)
    assert target["cross_requests"] == 3


def test_anomalies_and_marker(body, doc):
    tree = build_tree(body, model="test-model", marker="CTXLENS-TESTMARKER01")
    data = analyze(tree, doc, marker="CTXLENS-TESTMARKER01")
    titles = [item["title"] for item in data["anomalies"]]
    assert "工具结果被外置" in titles
    assert data["marker_hits"]
    assert data["marker_hits"][0]["path"]


def test_stream_summary(doc):
    summary = stream_summary(doc)
    assert summary["events"] == 4
    assert summary["text_deltas"] == 1
    assert summary["reasoning_deltas"] == 1
    assert summary["tool_call_deltas"] == 1
    assert summary["finish_reason"] == "stop"
    assert summary["usage"]["total_tokens"] == 42


def test_report_markdown(body, doc):
    tree = build_tree(body, model="test-model")
    text = build_report(tree, doc, summarize(doc), marker="CTXLENS-TESTMARKER01")
    assert text.startswith("# Context Lens report")
    assert "## Composition" in text
    assert "## Top contributors" in text
    assert "## Findings" in text


def test_stream_summary_responses_events():
    doc = {
        "raw_events": [
            {"type": "response.output_text.delta", "delta": "hi"},
            {"type": "response.reasoning_summary_text.delta", "delta": "think"},
            {"type": "response.function_call_arguments.delta", "delta": "{}"},
            {"type": "response.completed", "response": {"status": "completed", "usage": {"total_tokens": 7}}},
        ]
    }
    summary = stream_summary(doc)
    assert summary["text_deltas"] == 1
    assert summary["reasoning_deltas"] == 1
    assert summary["tool_call_deltas"] == 1
    assert summary["finish_reason"] == "completed"
    assert summary["usage"]["total_tokens"] == 7
