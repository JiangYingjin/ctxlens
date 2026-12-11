from ctxlens.tree import build_tree


def test_tree_semantic_kinds(body):
    tree = build_tree(body, model="test-model", marker="CTXLENS-TESTMARKER01")
    kinds = {node["kind"] for node in tree.nodes.values()}
    assert {"request", "section", "message", "tool_result", "tool_call", "tool_def"} <= kinds
    assert {"reminder_group", "reminder", "persisted_ref", "embedded_json", "markdown_doc"} <= kinds
    assert "binary" in kinds
    assert "markdown_section" in kinds
    assert len(tree.message_nodes()) == 9


def test_tree_tokens_ignore_inline_images(body):
    tree = build_tree(body, model="test-model")
    root = tree.nodes[tree.root_id]
    # The 4KB base64 image must not become text tokens.
    assert root["tokens"] > 0
    assert all("base64," not in (node.get("text") or "") for node in tree.nodes.values())
    binary = [node for node in tree.nodes.values() if node["kind"] == "binary"]
    assert len(binary) == 1
    assert binary[0]["tokens"] == 0
    assert binary[0]["meta"]["mime"] == "image/png"


def test_tree_paths_and_content(body):
    tree = build_tree(body, model="test-model")
    message = tree.find_path("$.messages[1].content")
    assert message is not None
    assert message["kind"] == "reminder_group"
    full = tree.content(message["id"])
    assert "host: server" in full
    markdown = tree.find_path("$.messages[5].content")
    assert markdown is not None
    assert markdown["kind"] == "markdown_doc"
    assert "Section A" in tree.content(markdown["id"])
    assert "Section B" in tree.content(markdown["id"])


def test_tree_tool_arguments_are_json(body):
    tree = build_tree(body, model="test-model")
    call = next(node for node in tree.nodes.values() if node["kind"] == "tool_call")
    children = [tree.nodes[child] for child in call["children"]]
    json_child = next(node for node in children if node["kind"] == "embedded_json")
    assert json_child["children_count"] > 0
    command = tree.find_path(json_child["path"] + "~json.command")
    assert command is not None
    assert "ls -la" in tree.content(command["id"])


def test_tree_deterministic(body):
    first = build_tree(body, model="test-model")
    second = build_tree(body, model="test-model")
    assert first.root_id == second.root_id
    assert list(first.nodes) == list(second.nodes)
    assert first.nodes[first.root_id]["tokens"] == second.nodes[second.root_id]["tokens"]


def test_long_text_hashes(body):
    tree = build_tree(body, model="test-model")
    hashes = tree.long_text_hashes(min_chars=200)
    assert hashes
    assert all(len(digest) == 24 for digest in hashes)
