import json
from datetime import UTC, datetime

import pytest
from bson import ObjectId

MARKER = "CTXLENS-TESTMARKER01"


@pytest.fixture
def body():
    duplicate = "重复的上下文块。" * 80
    return {
        "model": "test-model",
        "stream": True,
        "messages": [
            {"role": "system", "content": "You are a helpful agent.\n\n## Rules\n- be concise"},
            {
                "role": "user",
                "content": (
                    "<system-reminder>\n# Environment\n- host: server\n- cwd: /home/dev/project\n</system-reminder>\n\n"
                    f"请分析这个问题，标记 {MARKER}"
                ),
            },
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "Bash",
                            "arguments": json.dumps({"command": "ls -la", "timeout": 30}, ensure_ascii=False),
                        },
                    }
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "call_1",
                "content": "<persisted-output>\nOutput too large (12.3KB). Full output saved to: /tmp/out.log\n</persisted-output>",
            },
            {
                "role": "assistant",
                "content": json.dumps({"todos": [{"content": "do it", "status": "pending"}]}, ensure_ascii=False),
            },
            {"role": "user", "content": "## Section A\n" + "a" * 1200 + "\n\n## Section B\n" + "b" * 1200},
            {"role": "user", "content": duplicate},
            {"role": "user", "content": duplicate},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "hello"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64," + "A" * 4000},
                    },
                ],
            },
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "Bash",
                    "description": "run a command",
                    "parameters": {
                        "type": "object",
                        "properties": {"command": {"type": "string"}},
                    },
                },
            }
        ],
    }


@pytest.fixture
def doc(body):
    return {
        "_id": ObjectId(),
        "created_at": datetime.now(UTC),
        "provider": "test-provider",
        "model": "test-model",
        "status_code": 200,
        "request_id": "req-test-1",
        "request_body": body,
        "raw_events": [
            {"choices": [{"delta": {"reasoning_content": "thinking"}}]},
            {"choices": [{"delta": {"content": "hi"}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0}]}}]},
            {"choices": [{"finish_reason": "stop"}], "usage": {"total_tokens": 42}},
        ],
        "error_message": "",
        "upstream_url": "http://upstream.test/v1/chat/completions",
        "stream_type": "",
    }
