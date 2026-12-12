"""Build a self-contained static demo of the viewer.

The demo answers one question for someone who just cloned the repo: *what does
this thing actually show?* It cannot ship a real captured request -- raw bodies
carry the operator's own instructions, paths and notes -- so it ships a
synthetic corpus with the same shape: a large injected instruction document, a
memory document, tool definitions, and a long tool-heavy conversation.

Everything the API would compute at request time is precomputed here and written
into ``demo-data.js`` as ``window.CTXLENS_DEMO``. The frontend then runs from
``file://`` with no server, no MongoDB and no network.
"""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .analyze import analyze
from .config import WEB_DIR
from .report import build_report
from .repository import summarize
from .tree import build_tree

# --------------------------------------------------------------------------- #
# Synthetic corpus
# --------------------------------------------------------------------------- #

_AGENTS_SECTIONS = [
    ("Repository layout", 16),
    ("Build and test commands", 14),
    ("Coding conventions", 18),
    ("Error handling policy", 12),
    ("Logging and telemetry", 11),
    ("Database migrations", 15),
    ("Deployment pipeline", 14),
    ("Feature flags", 10),
    ("Access control", 12),
    ("Caching strategy", 11),
    ("Background jobs", 14),
    ("API versioning", 10),
    ("Test data fixtures", 12),
    ("Performance budgets", 11),
    ("Accessibility requirements", 9),
    ("Localization", 10),
    ("Security review checklist", 16),
    ("Incident response", 14),
    ("Release checklist", 12),
    ("Ownership map", 9),
    ("Deprecation policy", 10),
    ("Third-party dependencies", 11),
    ("Observability dashboards", 12),
    ("Runbook: elevated error rate", 14),
    ("Runbook: queue backlog", 12),
    ("Runbook: failed migration", 11),
    ("Data retention", 10),
    ("Privacy review", 11),
    ("On-call rotation", 9),
    ("Postmortem template", 12),
]

_MEMORY_ENTRIES = [
    "Build cache is keyed by lockfile hash; a stale cache silently reuses old wheels.",
    "The staging database is a nightly logical dump, not a replica; timestamps drift.",
    "Integration tests bind a fixed port range; two concurrent runs collide.",
    "Feature flag reads are cached for 30s per worker, so rollouts lag by that much.",
    "The queue consumer acks after the transaction commits, not before.",
    "Migration 0042 adds an index concurrently; never run it inside a transaction.",
    "Local dev uses sqlite for speed, so JSON operator differences only appear in CI.",
    "The vendored schema validator is two minor versions behind upstream.",
    "Sentry grouping keys on the exception class, not the message.",
    "Deploys are blue/green; the old colour drains for 90 seconds.",
    "The retry policy caps at three attempts with jitter, no exponential backoff.",
    "Cron jobs are declared in code, so editing the dashboard has no effect.",
    "Structured logs are sampled at 10% above INFO in production.",
    "The admin UI bypasses the API and writes directly; audit trails differ.",
    "Session cookies are signed with a key that rotates every 90 days.",
    "The object store lifecycle rule deletes temp uploads after 24 hours.",
    "Health checks hit the read path only, so a broken write path stays green.",
    "The frontend bundle budget is 220KB gzipped; the router alone is 40KB.",
    "Trace sampling is head-based at 5%, so rare slow requests are often dropped.",
    "The nightly reconciliation job is idempotent but not concurrency-safe.",
    "Secrets are mounted from the orchestrator, never baked into images.",
    "The CSV importer tolerates BOM but not CRLF line endings.",
]

_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "Bash",
            "description": "Run a shell command in the workspace and return stdout, stderr and the exit code.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Command to execute."},
                    "timeout": {"type": "integer", "description": "Milliseconds before the command is killed."},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Read",
            "description": "Read a file from the workspace, optionally a line range.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "offset": {"type": "integer"},
                    "limit": {"type": "integer"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Edit",
            "description": "Replace an exact string in a file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                },
                "required": ["path", "old_string", "new_string"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "Grep",
            "description": "Search file contents with a regular expression.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string"},
                    "glob": {"type": "string"},
                    "case_insensitive": {"type": "boolean"},
                },
                "required": ["pattern"],
            },
        },
    },
]

_EXTRA_TOOL_NAMES = [
    "Write",
    "Glob",
    "ListDir",
    "WebFetch",
    "WebSearch",
    "TodoWrite",
    "TodoRead",
    "Task",
    "NotebookEdit",
    "GitStatus",
    "GitDiff",
    "GitCommit",
    "GitLog",
    "TestRunner",
    "LintRunner",
    "TypeCheck",
    "PackageInstall",
    "DockerBuild",
    "DockerCompose",
    "Kubectl",
    "HelmDeploy",
    "SqlQuery",
    "CacheInspect",
    "QueuePeek",
    "MetricsQuery",
    "LogTail",
    "TraceLookup",
    "FeatureFlagRead",
    "SecretRead",
    "SchemaDump",
]


_SUBJECTS = [
    "the reviewer", "the on-call engineer", "the migration author", "whoever lands the change",
    "the service owner", "the next person on the rotation", "the release manager", "the test author",
    "the platform team", "the incident commander", "the schema owner", "the dependency owner",
    "the dashboard owner", "the API consumer", "the queue operator", "the build maintainer",
]

_ACTIONS = [
    "writes the rollback note", "adds the failing test first", "re-measures before quoting a number",
    "lands the contract change ahead of the callers", "pins the version and records why",
    "checks the dashboard before trusting the alert", "deletes the fallback after a clean cycle",
    "keeps the default in one place", "rehearses the change against production-shaped data",
    "logs the identifier instead of the payload", "caps the blast radius behind a flag",
    "asks what happens when the path is slow", "pairs on the first change of the quarter",
    "documents the decision where the next person looks", "escalates instead of guessing",
    "times the change out after an afternoon", "prefers the reversible option",
    "re-runs the suite on a clean checkout", "reads the runbook before the alert fires",
    "records the measurement in the review thread", "keeps the hot path free of the check",
    "splits the change into deployable steps", "names the owner in the pull request",
]

_REASONS = [
    "because a fix without a failing test only proves the code compiles",
    "because the commit message is read by people who already know what changed",
    "because an empty table hides every ordering and cardinality bug",
    "because a stale dashboard is worse than no dashboard",
    "because the failure mode is quiet and needs an explicit check",
    "because the cost of an unnecessary alert is minutes and a silent failure is a weekend",
    "because a change nobody dares to ship on a Friday is not a change",
    "because the opposite was tried once and reverted",
    "because duplication is how the two environments drift apart",
    "because an alert without a next step trains people to ignore alerts",
    "because the numbers were last taken a quarter ago",
    "because the two readings differed and nobody noticed for a week",
    "because the reviewer, not the author, decides whether it is done",
    "because the rule exists in a document nobody opens",
    "because a one-line fix turned into a two-day investigation",
    "because the intermediate state has to be deployable on its own",
    "because timeouts and partial writes are where the interesting bugs live",
    "because the log line becomes a data-retention problem",
    "because complexity needs a reason in the description",
    "because the boring option was the one that worked",
    "because the reversible option was the one that worked",
    "because the check runs on every request and buys nothing when idle",
    "because the changelog is how the deletion gets remembered",
    "because guessing costs more than asking",
]

_CONNECTORS = [
    "", " In practice, ", " On this codebase, ", " For anything user-facing, ",
    " When the change is small, ", " During a release, ", " Outside business hours, ",
    " If the two readings differ, ", " Where the data is shared, ", " In the staging environment, ",
]


def _paragraph(topic: str, seed: int, sentences: int) -> str:
    """Deterministic filler that reads like real project documentation.

    Sentences are assembled from independent subject / action / reason /
    connector slots, so a long document does not visibly repeat itself --
    repeated boilerplate would make the demo look synthetic in the worst way.
    """
    picked: list[str] = []
    seen: set[str] = set()
    step = 0
    while len(picked) < sentences:
        subject = _SUBJECTS[(seed * 7 + step * 5) % len(_SUBJECTS)]
        action = _ACTIONS[(seed * 11 + step * 3) % len(_ACTIONS)]
        reason = _REASONS[(seed * 13 + step * 17) % len(_REASONS)]
        connector = _CONNECTORS[(seed * 19 + step * 23) % len(_CONNECTORS)]
        sentence = f"{connector}{subject} {action} when it comes to {topic}, {reason}."
        sentence = sentence[0].upper() + sentence[1:]
        step += 1
        if sentence in seen:
            continue
        seen.add(sentence)
        picked.append(sentence)
    return " ".join(picked)


def _agents_document() -> str:
    parts: list[str] = []
    for index, (title, count) in enumerate(_AGENTS_SECTIONS):
        parts.append(f"## {title}\n")
        parts.append(_paragraph(title.lower(), index, count))
        parts.append("")
        if index % 3 == 0:
            parts.append("```bash\n$ make check\n$ make test\n```\n")
    return "\n".join(parts)


def _memory_document() -> str:
    lines = ["# Project memory\n"]
    for index, entry in enumerate(_MEMORY_ENTRIES):
        lines.append(f"- [{entry[:48]}](entry-{index:02d}.md) — {entry}")
    lines.append("")
    for section in ("Decisions", "Open questions", "Environment quirks"):
        lines.append(f"## {section}\n")
        lines.append(_paragraph(section.lower(), len(section), 10))
        lines.append("")
    return "\n".join(lines)


def _system_prompt() -> str:
    return (
        "You are a coding agent working inside a repository.\n\n"
        "Follow the project instructions shown below. Prefer reading the code over guessing. "
        "Run the tests after every change. Keep answers short and cite the files you touched.\n\n"
        + _paragraph("tool use", 1, 40)
        + "\n\n"
        + _paragraph("reporting", 4, 34)
        + "\n"
    )


def _tool_definitions() -> list[dict[str, Any]]:
    tools = list(_TOOLS)
    for index, name in enumerate(_EXTRA_TOOL_NAMES):
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": _paragraph(name.lower(), index, 3),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "target": {"type": "string", "description": "What to operate on."},
                            "options": {
                                "type": "object",
                                "properties": {
                                    "dry_run": {"type": "boolean"},
                                    "verbose": {"type": "boolean"},
                                },
                            },
                        },
                        "required": ["target"],
                    },
                },
            }
        )
    return tools


def _log_excerpt() -> str:
    lines = []
    for index in range(40):
        payment = 90_000 + (index // 2) * 7
        second = index * 2
        lines.append(
            f"2026-12-11T03:1{second // 60}:{second % 60:02d}Z INFO  reconcile "
            f"payment_id={payment} attempt={index % 3} charge_id=ch_{payment:06d} "
            f"status=charged amount=149.00 currency=USD"
        )
        if index % 2 == 1:
            lines.append(
                f"2026-12-11T03:1{second // 60}:{second % 60:02d}Z WARN  reconcile "
                f"duplicate charge detected payment_id={payment} charge_id=ch_{payment:06d} "
                f"previous_attempt={index % 3}"
            )
    return "\n".join(lines) + "\n"


def _conversation() -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = []

    messages.append(
        {
            "role": "user",
            "content": (
                "# Environment\n"
                "- Workspace: /workspace/billing\n"
                "- Branch: feature/retry-policy\n"
                "- Python 3.11, PostgreSQL 16\n\n"
                "The nightly reconciliation job retries failed payments, but support reports "
                "duplicate charges. Find the cause and fix it."
            ),
        }
    )

    steps = [
        (
            "Grep",
            {"pattern": "retry_payment|reconcile", "glob": "**/*.py"},
            "src/jobs/reconcile.py:41:def retry_failed_payments(session):\n"
            "src/jobs/reconcile.py:88:        retry_failed_payments(session)\n"
            "src/payments/retry.py:12:def schedule_retry(payment_id, attempt):\n"
            "tests/test_reconcile.py:30:def test_retry_failed_payments(...):\n",
            "Four call sites. Reading the retry helper first.",
        ),
        (
            "Read",
            {"path": "src/payments/retry.py", "offset": 1, "limit": 120},
            "\n".join(
                [
                    "from __future__ import annotations",
                    "",
                    "import logging",
                    "",
                    "log = logging.getLogger(__name__)",
                    "",
                    "MAX_ATTEMPTS = 3",
                    "",
                    "def schedule_retry(payment_id, attempt):",
                    "    if attempt >= MAX_ATTEMPTS:",
                    "        log.warning('giving up on %s after %s attempts', payment_id, attempt)",
                    "        return False",
                    "    queue.enqueue('retry_payment', payment_id, attempt + 1)",
                    "    return True",
                ]
            )
            + "\n",
            "The guard is checked before enqueueing, so a retry that succeeds is never recorded.",
        ),
        (
            "Read",
            {"path": "src/jobs/reconcile.py", "offset": 30, "limit": 90},
            "\n".join(
                [
                    "def retry_failed_payments(session):",
                    "    rows = session.execute(SELECT_FAILED_PAYMENTS)",
                    "    for row in rows:",
                    "        if not row.retry_count:",
                    "            schedule_retry(row.id, 0)",
                    "        else:",
                    "            schedule_retry(row.id, row.retry_count)",
                ]
            )
            + "\n",
            "The job never writes back `retry_count`, so every night re-enqueues the same rows.",
        ),
        (
            "Bash",
            {"command": "python -m pytest tests/test_reconcile.py -q", "timeout": 120000},
            "....F                                                                    [100%]\n"
            "FAILED tests/test_reconcile.py::test_retry_is_idempotent - AssertionError: 2 != 1\n"
            "1 failed, 4 passed in 0.82s\n",
            "The existing test already encodes the expected behaviour.",
        ),
        (
            "Edit",
            {
                "path": "src/payments/retry.py",
                "old_string": "    queue.enqueue('retry_payment', payment_id, attempt + 1)\n    return True",
                "new_string": "    queue.enqueue('retry_payment', payment_id, attempt + 1)\n    mark_attempt(payment_id, attempt + 1)\n    return True",
            },
            "Applied 1 edit to src/payments/retry.py\n",
            "Record the attempt where the retry is scheduled, not in the caller.",
        ),
        (
            "Edit",
            {
                "path": "src/jobs/reconcile.py",
                "old_string": "        if not row.retry_count:\n            schedule_retry(row.id, 0)\n        else:\n            schedule_retry(row.id, row.retry_count)",
                "new_string": "        schedule_retry(row.id, row.retry_count or 0)",
            },
            "Applied 1 edit to src/jobs/reconcile.py\n",
            "The caller had the same branch twice; the helper owns the decision.",
        ),
        (
            "Bash",
            {"command": "python -m pytest tests/test_reconcile.py tests/test_retry.py -q", "timeout": 120000},
            "........                                                                 [100%]\n8 passed in 1.24s\n",
            "Green. Now checking the payment ledger for the duplicate-charge path.",
        ),
        (
            "Grep",
            {"pattern": "def charge|idempotency", "glob": "src/payments/*.py"},
            "src/payments/ledger.py:18:def charge(account_id, amount, idempotency_key=None):\n"
            "src/payments/ledger.py:61:    if idempotency_key and seen(idempotency_key):\n",
            "The ledger already supports an idempotency key; the retry path does not pass one.",
        ),
        (
            "Read",
            {"path": "src/payments/ledger.py", "offset": 55, "limit": 40},
            "\n".join(
                [
                    "def charge(account_id, amount, idempotency_key=None):",
                    "    if idempotency_key and seen(idempotency_key):",
                    "        log.info('duplicate charge suppressed for %s', account_id)",
                    "        return LedgerResult(duplicate=True)",
                    "    with transaction() as tx:",
                    "        tx.insert(Charge(account_id=account_id, amount=amount))",
                    "    return LedgerResult(duplicate=False)",
                ]
            )
            + "\n",
            "Pass the payment id as the key and the duplicate window closes.",
        ),
        (
            "Edit",
            {
                "path": "src/payments/retry.py",
                "old_string": "    queue.enqueue('retry_payment', payment_id, attempt + 1)",
                "new_string": "    queue.enqueue('retry_payment', payment_id, attempt + 1, idempotency_key=payment_id)",
            },
            "Applied 1 edit to src/payments/retry.py\n",
            "Queue payload now carries the key through to the charge call.",
        ),
        (
            "Bash",
            {"command": "python -m pytest -q", "timeout": 300000},
            "......................................................                   [100%]\n54 passed in 6.10s\n",
            "Full suite green.",
        ),
        (
            "Bash",
            {"command": "rg -n 'duplicate charge' --glob '*.log' logs/ | head -40", "timeout": 60000},
            _log_excerpt(),
            "The production log confirms the same payment id was charged twice, 4 seconds apart.",
        ),
        (
            "Read",
            {"path": "src/jobs/reconcile.py", "offset": 1, "limit": 30},
            "\n".join(
                [
                    "from __future__ import annotations",
                    "",
                    "import logging",
                    "",
                    "from payments.retry import schedule_retry",
                    "from payments.queries import SELECT_FAILED_PAYMENTS",
                    "",
                    "log = logging.getLogger(__name__)",
                    "",
                    "def retry_failed_payments(session):",
                    "    rows = session.execute(SELECT_FAILED_PAYMENTS)",
                    "    for row in rows:",
                    "        schedule_retry(row.id, row.retry_count or 0)",
                ]
            )
            + "\n",
            "Imports are still minimal after the change.",
        ),
        (
            "Grep",
            {"pattern": "mark_attempt", "glob": "src/**/*.py"},
            "src/payments/retry.py:31:    mark_attempt(payment_id, attempt + 1)\n"
            "src/payments/attempts.py:9:def mark_attempt(payment_id, attempt):\n"
            "tests/test_retry.py:44:    mark_attempt.assert_called_once()\n",
            "The new call is covered by an assertion in the retry test.",
        ),
        (
            "Bash",
            {"command": "git diff --stat", "timeout": 30000},
            " src/jobs/reconcile.py   | 6 ++----\n src/payments/retry.py   | 3 ++-\n 2 files changed, 5 insertions(+), 4 deletions(-)\n",
            "Small, reviewable diff.",
        ),
    ]

    for index, (tool, args, output, note) in enumerate(steps):
        call_id = f"call_{index:03d}"
        messages.append(
            {
                "role": "assistant",
                "content": "",
                "reasoning_content": note,
                "tool_calls": [
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {"name": tool, "arguments": json.dumps(args, ensure_ascii=False)},
                    }
                ],
            }
        )
        messages.append({"role": "tool", "tool_call_id": call_id, "content": output})

    messages.append(
        {
            "role": "assistant",
            "content": (
                "Root cause: `reconcile.py` re-enqueued every failed payment on every run because "
                "`retry_count` was never written back, and the retry path called `charge()` without "
                "an idempotency key.\n\n"
                "Changes:\n"
                "- `retry.py` records the attempt when it schedules one, and forwards the payment id "
                "as the idempotency key.\n"
                "- `reconcile.py` lets the helper decide whether to retry instead of branching twice.\n\n"
                "`tests/test_reconcile.py::test_retry_is_idempotent` now passes; full suite 54 passed."
            ),
        }
    )
    return messages


def _raw_events(text: str) -> list[dict[str, Any]]:
    """A short but realistic chat-completion stream: deltas then a stop event."""
    chunks = [text[i : i + 120] for i in range(0, min(len(text), 1200), 120)]
    events: list[dict[str, Any]] = []
    for index, chunk in enumerate(chunks):
        delta: dict[str, Any] = {"content": chunk}
        if index == 0:
            delta["role"] = "assistant"
        events.append({"choices": [{"index": 0, "delta": delta}]})
    events.append(
        {
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 118_400, "completion_tokens": 640, "total_tokens": 119_040},
        }
    )
    return events


def _documents(now: datetime) -> list[dict[str, Any]]:
    body = {
        "model": "deepseek-v4.1-flash",
        "stream": True,
        "stream_options": {"include_usage": True},
        "max_tokens": 8192,
        "reasoning_effort": "medium",
        "tools": _tool_definitions(),
        "messages": [
            {"role": "system", "content": _system_prompt()},
            {
                "role": "user",
                "content": (
                    "<system-reminder>\n"
                    "Contents of /workspace/billing/AGENTS.md (project instructions, checked into the repo):\n\n"
                    + _agents_document()
                    + "\n</system-reminder>"
                ),
            },
            {
                "role": "user",
                "content": (
                    "Contents of /workspace/billing/MEMORY.md (user's project memory, persists across sessions):\n\n"
                    + _memory_document()
                ),
            },
            *_conversation(),
        ],
    }
    answer = body["messages"][-1]["content"]

    first = {
        "_id": "64f2a1c8e0b4d5f6a7b8c9d0",
        "provider": "openai-chat-completions",
        "model": "deepseek-v4.1-flash",
        "stream_type": "chat",
        "status_code": 200,
        "request_id": "demo-20261212-101500-0001",
        "created_at": now - timedelta(minutes=42),
        "request_body": body,
        "raw_events": _raw_events(answer),
        "error_message": "",
        "upstream_url": "https://upstream.example.invalid/v1/chat/completions",
    }

    # A second, earlier request from the same session: shorter history, same
    # shape. It exists so the list has more than one row and the cross-request
    # duplicate scan has something to compare against.
    early_body = dict(body)
    early_body["messages"] = body["messages"][:9]
    second = {
        "_id": "64f2a1c8e0b4d5f6a7b8c9d1",
        "provider": "openai-chat-completions",
        "model": "deepseek-v4.1-flash",
        "stream_type": "chat",
        "status_code": 200,
        "request_id": "demo-20261212-101402-0002",
        "created_at": now - timedelta(minutes=58),
        "request_body": early_body,
        "raw_events": [],
        "error_message": "",
        "upstream_url": "https://upstream.example.invalid/v1/chat/completions",
    }

    # A failed request, so the UI shows the error path rather than only happy
    # output. It is the last row and the UI labels it as a sample: a demo that
    # opens on a failure reads as "the tool is broken".
    failed_body = dict(body)
    failed_body["messages"] = body["messages"][:6]
    third = {
        "_id": "64f2a1c8e0b4d5f6a7b8c9d2",
        "provider": "openai-chat-completions",
        "model": "deepseek-v4.1-pro",
        "stream_type": "chat",
        "status_code": 429,
        "request_id": "demo-20261212-101355-0003",
        "created_at": now - timedelta(minutes=65),
        "request_body": failed_body,
        "raw_events": [
            {"error": {"code": "rate_limit_exceeded", "message": "upstream rate limit exceeded, retry after 20s"}}
        ],
        "error_message": "upstream returned 429: rate limit exceeded (retry after 20s)",
        "upstream_url": "https://upstream.example.invalid/v1/chat/completions",
    }
    return [first, second, third]


# --------------------------------------------------------------------------- #
# Static bundle
# --------------------------------------------------------------------------- #

_ASSET_FILES = ("style.css", "app.js", "favicon.svg")
_ASSET_DIRS = ("fonts", "licenses")


def _bundle_request(doc: dict) -> dict[str, Any]:
    """Everything the frontend asks for, precomputed for one request.

    Only each node's *own* text is stored. Full content (own text plus every
    descendant's) is reconstructed in the browser, because storing it per node
    would duplicate the request body once per ancestor.
    """
    summary = summarize(doc)
    tree = build_tree(doc.get("request_body") or {}, model=doc.get("model") or "")
    analysis = analyze(tree, doc)
    report = build_report(tree, doc, summary)

    nodes: dict[str, Any] = {}
    for node_id, node in tree.nodes.items():
        entry = dict(tree.skeleton(node_id) or {})
        entry["children"] = [tree.skeleton(child) for child in node["children"]]
        text = node.get("text")
        entry["text"] = text or ""
        entry["text_length"] = len(text) if text else 0
        detail = tree.detail(node_id, text_limit=0)
        if detail and detail.get("related"):
            entry["related"] = detail["related"]
        nodes[node_id] = entry

    return {
        "summary": summary,
        "analysis": analysis,
        "root_id": tree.root_id,
        "nodes": nodes,
        "report": report,
        "raw": {
            "summary": summary,
            "request_body": doc.get("request_body"),
            "raw_events": doc.get("raw_events") or [],
            "error_message": doc.get("error_message") or "",
            "upstream_url": doc.get("upstream_url") or "",
            "stream_type": doc.get("stream_type") or "",
        },
    }


def build_bundle(now: datetime | None = None) -> dict[str, Any]:
    """The whole demo as one JSON-serialisable object."""
    now = now or datetime.now(UTC).replace(microsecond=0)
    docs = _documents(now)
    bundles = [_bundle_request(doc) for doc in docs]
    return {
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "window_minutes": 180,
        "notice": (
            "Synthetic demo corpus. The structure mirrors a real captured request; "
            "every sentence is generated, not captured."
        ),
        "items": [
            {
                "id": bundle["summary"]["id"],
                "created_at": bundle["summary"]["created_at"],
                "provider": bundle["summary"]["provider"],
                "model": bundle["summary"]["model"],
                "stream_type": bundle["summary"]["stream_type"],
                "status_code": bundle["summary"]["status_code"],
                "request_id": bundle["summary"]["request_id"],
                "chars": bundle["summary"]["chars"],
                "tokens": bundle["summary"]["tokens"],
                "messages": bundle["summary"]["messages"],
                "tools": bundle["summary"]["tools"],
                "error": bundle["summary"].get("error") or "",
            }
            for bundle in bundles
        ],
        "requests": {bundle["summary"]["id"]: bundle for bundle in bundles},
    }


def write_static(out_dir: Path, *, now: datetime | None = None) -> dict[str, Any]:
    """Copy the web assets and write ``demo-data.js`` next to them."""
    out_dir = Path(out_dir).expanduser()
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)

    for name in _ASSET_FILES:
        shutil.copy2(WEB_DIR / name, out_dir / name)
    for name in _ASSET_DIRS:
        source = WEB_DIR / name
        if source.is_dir():
            shutil.copytree(source, out_dir / name)

    bundle = build_bundle(now)
    payload = json.dumps(bundle, ensure_ascii=False, separators=(",", ":"))
    (out_dir / "demo-data.js").write_text(
        "// Generated by `ctxlens demo`. Synthetic corpus -- no captured data.\n"
        f"window.CTXLENS_DEMO = {payload};\n",
        encoding="utf-8",
    )

    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    # `type="module"` is blocked under file:// (CORS on the null origin) and the
    # script has no imports, so the static copy loads it as a classic script.
    # `defer` keeps the original ordering guarantee: run after the DOM is parsed.
    html = html.replace(
        '<script type="module" src="./app.js"></script>',
        '<script defer src="./demo-data.js"></script>\n    <script defer src="./app.js"></script>',
    )
    (out_dir / "index.html").write_text(html, encoding="utf-8")

    size = sum(path.stat().st_size for path in out_dir.rglob("*") if path.is_file())
    return {
        "out_dir": str(out_dir),
        "requests": len(bundle["requests"]),
        "bytes": size,
    }
