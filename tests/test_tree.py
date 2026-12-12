import json

from ctxlens.tree import MAX_DEPTH, build_tree


def test_tree_semantic_kinds(body):
    tree = build_tree(body, model="test-model", marker="CTXLENS-TESTMARKER01")
    kinds = {node["kind"] for node in tree.nodes.values()}
    assert {"request", "section", "message", "tool_result", "tool_call", "tool_def"} <= kinds
    assert "binary" in kinds
    assert "markdown_section" in kinds
    assert "scalar" not in kinds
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
    assert binary[0]["meta"]["attrs"]["mime"] == "image/png"


def test_tree_paths_and_content(body):
    tree = build_tree(body, model="test-model")
    # A message with one reminder absorbs the wrapper: the path resolves to the
    # message itself and the reminder text is right there.
    message = tree.find_path("$.messages[1].content")
    assert message is not None
    assert message["kind"] == "message"
    assert "host: server" in tree.content(message["id"])
    markdown = tree.find_path("$.messages[5].content")
    assert markdown is not None
    assert markdown["kind"] == "message"
    assert "Section A" in tree.content(markdown["id"])
    assert "Section B" in tree.content(markdown["id"])


def test_tree_tool_arguments_are_json(body):
    tree = build_tree(body, model="test-model")
    call = next(node for node in tree.nodes.values() if node["kind"] == "tool_call")
    # Short scalar arguments become chips on the call, not one node per key.
    assert call["meta"]["attrs"]["command"] == "ls -la"
    assert "ls -la" in tree.content(call["id"])
    assert tree.find_path("$.messages[2].tool_calls[0].arguments") is not None


def test_tree_metadata_is_not_content(body):
    tree = build_tree(body, model="test-model")
    for node in tree.nodes.values():
        assert node["kind"] != "scalar"
        assert node["label"] not in {"role", "type", "name", "id", "tool_call_id"}
    messages = tree.message_nodes()
    assert all(message["meta"]["attrs"]["role"] for message in messages)
    tool_result = next(message for message in messages if message["kind"] == "tool_result")
    assert tool_result["meta"]["attrs"]["tool_call_id"] == "call_1"
    tool_call = next(node for node in tree.nodes.values() if node["kind"] == "tool_call")
    assert tool_call["meta"]["attrs"]["id"] == "call_1"
    assert tool_call["meta"]["attrs"]["name"] == "Bash"


def test_tree_plain_message_content_is_flat(body):
    tree = build_tree(body, model="test-model")
    message = tree.find_path("$.messages[0]")
    assert message["kind"] == "message"
    assert message["children_count"] == 0
    assert "helpful agent" in tree.content(message["id"])
    # The documented ``--path`` for the content still resolves.
    content = tree.find_path("$.messages[0].content")
    assert content is not None
    assert content["id"] == message["id"]


def test_tree_single_reminder_folds():
    tree = build_tree(
        {"messages": [{"role": "user", "content": "<system-reminder>\nhost: server\n</system-reminder>"}]},
        model="test-model",
    )
    kinds = {node["kind"] for node in tree.nodes.values()}
    assert "reminder_group" not in kinds
    message = tree.find_path("$.messages[0]")
    # One child: the message absorbs it, so there is nothing to click twice.
    assert message["children_count"] == 0
    assert message["meta"]["child_wrapper"] == "system-reminder"
    assert "host: server" in tree.content(message["id"])


def test_tree_single_content_block_folds():
    markdown = "## A\n" + "a" * 900 + "\n\n## B\n" + "b" * 900
    tree = build_tree(
        {"messages": [{"role": "user", "content": [{"type": "text", "text": markdown}]}]},
        model="test-model",
    )
    kinds = {node["kind"] for node in tree.nodes.values()}
    assert "content_blocks" not in kinds
    doc = tree.find_path("$.messages[0].content")
    assert doc["kind"] == "message"
    assert "## A" in tree.content(doc["id"])


def test_tree_markdown_heading_without_body_is_not_a_node():
    text = (
        "## Intro\n" + "intro body " * 40 + "\n\n"
        + "## README\n\n"
        + "## Usage\n" + "usage body " * 40 + "\n"
    )
    tree = build_tree({"messages": [{"role": "user", "content": text}]}, model="test-model")
    labels = {node["label"] for node in tree.nodes.values()}
    assert "README" not in labels
    assert "Intro" in labels
    assert "Usage" in labels
    doc = tree.find_path("$.messages[0].content")
    assert "## README" in doc["meta"]["attrs"]["headings_without_body"]
    sections = [node for node in tree.nodes.values() if node["kind"] == "markdown_section"]
    assert all(node["chars"] > len(node["label"]) for node in sections)


def test_tree_tool_schema_depth_is_limited():
    schema = {"type": "object"}
    cursor = schema
    for _ in range(8):
        child = {"type": "object", "properties": {}}
        cursor["properties"] = {"level": child}
        cursor = child
    body = {
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [{"type": "function", "function": {"name": "Deep", "parameters": schema}}],
    }
    tree = build_tree(body, model="test-model")
    assert max(node["depth"] for node in tree.nodes.values()) <= MAX_DEPTH
    folded = [node for node in tree.nodes.values() if node["meta"].get("folded") == "depth"]
    assert folded
    assert all(node["children_count"] == 0 for node in folded)


def test_tree_empty_text_produces_no_node():
    body = {
        "messages": [
            {"role": "assistant", "content": ""},
            {"role": "assistant", "content": "   \n\t "},
            {"role": "user", "content": "hello"},
        ]
    }
    tree = build_tree(body, model="test-model")
    first = tree.find_path("$.messages[0]")
    second = tree.find_path("$.messages[1]")
    assert first["children_count"] == 0
    assert first["meta"].get("empty") is True
    assert second["children_count"] == 0
    assert second["meta"].get("empty") is True
    assert not any(node["kind"] == "text" for node in tree.nodes.values())


def test_tree_deeply_nested_content_respects_max_depth():
    nested = {"leaf": "value"}
    for index in range(10):
        nested = {f"level{index}": nested}
    body = {"messages": [{"role": "user", "content": json.dumps(nested)}]}
    tree = build_tree(body, model="test-model")
    assert max(node["depth"] for node in tree.nodes.values()) <= MAX_DEPTH
    # Deep JSON folds into one node instead of a chain of object levels.
    folded = [node for node in tree.nodes.values() if node["meta"].get("child_kind") == "json"]
    assert folded
    assert '"level' in tree.content(folded[0]["id"])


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


def _injected_text():
    agents = "# Rules index\n\n" + "rule line\n\n" * 60
    memory = "- [entry](entry.md) — " + "memory note\n" * 60
    return (
        "Codebase and user instructions are shown below.\n\n"
        "Contents of /home/dev/project/AGENTS.md (project instructions, checked into the codebase):\n\n"
        + agents
        + "\nContents of /home/dev/.config/agent/MEMORY.md (user's auto-memory, persists across conversations):\n\n"
        + memory
    )


def test_tree_injected_files_are_one_block_each():
    tree = build_tree({"messages": [{"role": "user", "content": _injected_text()}]}, model="test-model")
    blocks = [node for node in tree.nodes.values() if node["kind"] == "injected_block"]
    assert [node["label"] for node in blocks] == ["AGENTS.md", "MEMORY.md"]
    assert blocks[0]["meta"]["attrs"]["path"] == "/home/dev/project/AGENTS.md"
    assert blocks[1]["meta"]["attrs"]["note"].startswith("user's auto-memory")
    # The injected files must NOT be shredded into one section per heading.
    assert not any(node["kind"] == "markdown_section" for node in tree.nodes.values())
    doc = tree.find_path("$.messages[0].content")
    # The message absorbs the injected_doc wrapper; its children are the blocks.
    assert doc["kind"] == "message"
    assert doc["children_count"] == 3  # preamble + 2 injected files
    full = tree.content(doc["id"])
    assert "Rules index" in full and "memory note" in full


def test_tree_injected_single_block_folds_into_the_block():
    text = "Contents of /home/dev/.config/agent/MEMORY.md (user's auto-memory):\n\n" + "- [entry](entry.md) — note\n" * 40
    tree = build_tree({"messages": [{"role": "user", "content": text}]}, model="test-model")
    kinds = {node["kind"] for node in tree.nodes.values()}
    assert "injected_doc" not in kinds
    # The single block replaces the wrapper and lands on the message itself.
    message = tree.find_path("$.messages[0]")
    assert message["kind"] == "message"
    assert message["meta"]["child_kind"] == "injected_block"
    assert "MEMORY.md" in message["label"] or "MEMORY.md" in str(message["meta"]["attrs"])


def test_tree_injected_header_without_body_is_skipped():
    text = (
        "Contents of /home/dev/project/AGENTS.md (project instructions):\n\n"
        "Contents of /home/dev/project/MEMORY.md (notes):\n\n"
        + "real body\n" * 20
    )
    tree = build_tree({"messages": [{"role": "user", "content": text}]}, model="test-model")
    blocks = [node for node in tree.nodes.values() if node["kind"] == "injected_block"]
    # The header line is kept even when nothing follows it: no text is dropped.
    assert [node["label"] for node in blocks] == ["AGENTS.md", "MEMORY.md"]
    assert "Contents of /home/dev/project/AGENTS.md" in tree.content(blocks[0]["id"])
    assert "real body" in tree.content(blocks[1]["id"])


def test_tree_tool_result_links_back_to_its_call(body):
    tree = build_tree(body, model="test-model")
    result = next(node for node in tree.nodes.values() if node["kind"] == "tool_result")
    detail = tree.detail(result["id"])
    related = detail["related"]
    assert related["kind"] == "tool_call"
    assert related["label"] == "Bash"
    assert related["attrs"]["id"] == "call_1"
    # The argument value must come along, otherwise the pairing adds no context.
    # (Short scalars live on the call itself after the single-child collapse.)
    assert "ls -la" in related["text"]

    call = next(node for node in tree.nodes.values() if node["kind"] == "tool_call")
    reverse = tree.detail(call["id"])["related"]
    assert reverse["kind"] == "tool_result"
    assert "persisted-output" in reverse["text"] or reverse["chars"] > 0
