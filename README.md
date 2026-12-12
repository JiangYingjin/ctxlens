# Context Lens

**See what the model actually received.**

An LLM agent's context is not a flat list of messages. It is a stack: a system
prompt, injected instruction files, tool schemas, tool calls whose arguments are
JSON strings, tool results that may themselves contain JSON, XML or Markdown
documents, and system reminders wrapped around all of it. When a request costs
120K tokens, the interesting question is *which layer* they went to.

Context Lens reads the raw request bodies a gateway logs, rebuilds them into a
semantic node tree, and lets you walk that tree layer by layer — with a token
budget, a composition breakdown and a set of structural findings on top.

![Context Lens demo](docs/assets/demo.gif)

```
messages/input/system/tools
  └── message                      content blocks, tool calls
        ├── text / code / reasoning
        ├── tool_call              JSON-string arguments, parsed
        │     └── embedded_json
        ├── tool_result            matched back to its call
        └── injected_doc           "Contents of …" file blocks
              └── injected_block   one node per injected file
```

## Try it without a server

**Live demo: <https://ctxlens.jyj.cx/>** — no sign-up, no backend.

Or generate the same bundle locally. The repository ships a static demo with a
**synthetic** corpus — the structure mirrors a real captured request, every
sentence is generated:

```bash
uv sync --extra dev --extra tokens
.venv/bin/ctxlens demo --out demo
open demo/index.html          # file:// works: no server, no database
```

The demo opens on a 27K-token request: an injected instruction document
(66 KB), a project-memory document, 34 tool definitions and a long tool-calling
conversation, plus one rate-limited request at the end of the list so the error
path is visible too (flagged as an error, and the page explains why it is worth
opening).

## Run it in Docker

`docker run` with no arguments serves the demo — useful for a quick look, and
for environments that restrict `file://`:

```bash
docker build -t ctxlens .
docker run --rm -p 8080:8080 ctxlens
# http://127.0.0.1:8080/
```

To point it at a real collection instead, pass `serve` and a Mongo URL:

```bash
docker run --rm -p 8080:8080 \
  -e CTXLENS_MONGO_URL=mongodb://host.docker.internal:27017 \
  --add-host host.docker.internal:host-gateway \
  ctxlens serve --host 0.0.0.0 --port 8080
```

The container binds `0.0.0.0` because it is a container, not a host process:
publish it to `127.0.0.1` if the request bodies are sensitive. It runs as a
non-root user and reads only.

![Layers — one injected instruction file, one node](docs/assets/layers.png)

![Messages — every turn in order, with its token cost](docs/assets/messages.png)

## Two problems it solves

### 1. Which request am I looking at?

With several agents calling the same gateway concurrently, "the most recent
request" is not an identifier. Context Lens generates a high-entropy marker and
lets the *agent itself* close the loop:

```bash
ctxlens mark                       # CTXLENS-7F3A9C2E4B1D
# the marker lands in the next request — as a tool output or in the prompt
ctxlens find CTXLENS-7F3A9C2E4B1D --since 3m
ctxlens report <request-id>
```

`find` scans newest-first and stops at the first request that does *not* contain
the marker. Once a marker enters a session it stays in every later request's
history, so the match set is a contiguous suffix — only the requests after the
injection point need scanning. Measured at 180 minutes with 50+ hits: ~1.4s,
against 120s+ for a forward scan of the whole window.

### 2. Where did the tokens go?

- **Composition** — system / user / assistant / tool results / tool definitions
- **Assembly curve** — cumulative tokens per message, so the jump where a file
  got injected is visible
- **Top contributors** — leaves only, so a container does not double-count its
  children
- **Duplicates** — repeated blocks within a request, and across recent requests
  by content fingerprint
- **Findings** — oversized tool results, orphan calls, truncation markers,
  empty messages, non-JSON arguments, error responses

## The node model

Rebuilding the tree is where most of the judgement lives. The rules that
mattered:

- **Metadata is not a node.** `role`, `name`, `id`, `model` and friends become
  `meta.attrs` chips on the node that owns them. Before this, every scalar was
  its own node — the tree was ~59% larger and full of leaves shorter than 12
  characters.
- **Injected files are blocks, not headings.** A harness injects instruction
  files as `Contents of <path> (note):`. Those become one `injected_block` per
  file, which outranks Markdown heading splitting — a 94 KB instruction file is
  one navigable block instead of 155 heading sections.
- **Collapse single-child wrappers.** `content_blocks → text`,
  `reminder_group → reminder → text`, `tool_call → function → arguments` are
  packaging, not structure. The wrapper is folded and recorded in
  `meta.wrapper`; the semantic node absorbs it.
- **Calls and results are linked.** A tool result is only meaningful next to the
  call that produced it, so the detail view carries the counterpart.
- **Depth is capped at 7.** Deeper JSON collapses into a single folded node with
  `meta.folded = "depth"`, because nobody navigates 20 levels.
- **Images are metadata only.** Base64 payloads record MIME and byte size but
  never enter the token count.

Tree ids are deterministic for a given body; `path` (like
`$.messages[7].content`) is the stable reference across rebuilds.

## Architecture

```
raw request body (JSON)
        │
        ├── tree.py         semantic node tree, deterministic ids, lazy detail
        ├── analyze.py      composition, curve, top, duplicates, findings
        ├── repository.py   read-only access to the raw log collection
        ├── api.py          Starlette JSON API + static files
        ├── cli.py          mark / find / list / show / report / export / demo / serve
        └── web/            vanilla HTML/CSS/JS, no build step
```

- `GET /api/requests` list, `GET /api/requests/{id}` summary + root + analysis
- `GET /api/requests/{id}/nodes?parent=` lazy children
- `GET /api/requests/{id}/node/{node_id}` node detail, with `related`
- `GET /api/requests/{id}/search?q=` whole-tree search
- `GET /api/find?marker=` marker lookup; `GET /api/marker` generate

The frontend renders from those endpoints; in demo mode the same calls are
answered from `window.CTXLENS_DEMO`, which is why the static bundle needs no
backend at all.

## Data source

The tool reads a MongoDB collection written by a gateway that records each
upstream request (`request_body`, `raw_events`, `status_code`, `created_at`) with
a short TTL. Point it at your own:

```bash
export CTXLENS_MONGO_URL=mongodb://127.0.0.1:27017
export CTXLENS_DB=default
export CTXLENS_COLLECTION=chat_raw_stream_logs
```

Nothing is written back: the tool is read-only by construction, and the server
binds to `127.0.0.1` by default.

## Token counts

Counts are estimates, labelled as such in the UI. A tokenizer is used for nodes
of 800 characters or more; shorter nodes use a CJK-aware heuristic, because
running a real tokenizer over thousands of tiny nodes costs more than the
accuracy is worth. Metadata chips are excluded from the count — the number
answers "how much content", not "what was billed".

## Performance

| Scenario | Result |
|---|---|
| List 60 requests (warm) | ~0.23s |
| Detail, 3 MB body / 4,075 nodes | ~0.43s (first build ~0.9s) |
| Marker scan, 180 min / 50+ hits | ~1.4s |
| Whole-tree search, 312 messages | ~0.3s |

Known limits: a single request over ~5 MB takes more than a second to build the
first time; the cross-request duplicate scan looks at the 20 most recent
requests; the raw log TTL bounds how far back the UI can look.

## Development

```bash
uv sync --extra dev --extra tokens
.venv/bin/pytest -q          # 47 tests
.venv/bin/ruff check src tests
```

## Licence

MIT — see [LICENSE](LICENSE). The visual language is adapted from a trace
viewer released under Apache-2.0; fonts are Inter, Space Grotesk and Departure
Mono under the SIL Open Font Licence, with texts in
[`web/licenses/`](web/licenses/).
