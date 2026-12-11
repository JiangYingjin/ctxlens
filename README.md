# Context Lens (ctxlens)

Inspect how an LLM agent's context is assembled: locate a gateway request with a
marker, expand its nested messages / tool calls / embedded JSON layer by layer,
and see where the token budget actually goes.

- Raw data: llm-gateway MongoDB `default.chat_raw_stream_logs` (2h TTL).
- Locate: `ctxlens mark` → put the marker into a prompt → `ctxlens find <marker>`.
- Analyze: `ctxlens report <id>` or the web UI (`ctxlens serve`).
- UI: `https://lg.jyj.cx/context/` (Authelia) or `http://127.0.0.1:8058/` locally.
- Full design/ops notes: [`docs/README.md`](docs/README.md).

## Quick start

```bash
cd ~/proj/ctxlens
uv sync --extra dev --extra tokens
.venv/bin/ctxlens mark --print-prompt
.venv/bin/ctxlens list --since 30m
.venv/bin/ctxlens serve
```

## Marker workflow

The agent can locate its own next request without knowing any request id:

```text
ctxlens mark                       # prints CTXLENS-XXXXXXXXXXXX
# the marker lands in the next request (tool output or user prompt)
ctxlens find CTXLENS-XXXXXXXXXXXX --since 3m
ctxlens report <request-id>
```

The UI exposes the same flow: paste a marker into **LOCATE BY MARKER**, then
choose `first` (injection point) or `latest` (fullest context).

## What the tree knows

`messages` / `input` / `system` / `tools`, content blocks, `tool_calls` with
JSON-string arguments, tool results, `<system-reminder>`, `<persisted-output>`,
fenced code, embedded JSON/XML, images/base64 (metadata only), and long Markdown
documents split by heading (AGENTS.md becomes navigable sections).

## Analysis

Composition by layer, cumulative token curve, top contributors, depth/kind
histograms, duplicate blocks within and across requests, and structural findings
(oversized tool results, persisted refs, orphan calls, truncation, marker hits).
Token counts are estimates; the detail view uses the DeepSeek tokenizer when
available and a CJK-aware heuristic otherwise.

## Security

Raw request bodies contain prompts, paths and potentially credentials. The
process binds to `127.0.0.1` only. The public entry is
`https://lg.jyj.cx/context/`, protected by OpenResty + Authelia `one_factor`;
do not expose port 8058 directly. Use an SSH tunnel for local-only access.

## Visual language

Typography and color system are adapted from the AnySwarm trace viewer
(Apache-2.0); fonts are Inter, Space Grotesk and Departure Mono (OFL), with
license copies in `web/licenses/`.
