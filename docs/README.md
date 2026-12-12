# Design notes

创建日期：2026-12-12
最后更新日期：2026-12-12

These notes cover the parts of Context Lens that are judgement calls rather
than code: how the tree is built, what the numbers mean, and where the tool
stops being useful.

## 1. Why a marker instead of a request id

An agent calling a gateway does not know its own request id — the id is assigned
after the body is sent, and the response does not echo it back in a form the
agent can read. Reading "the latest request" fails as soon as two agents run at
once.

The marker closes the loop from the inside:

1. `ctxlens mark` prints a high-entropy token and records it locally.
2. The token enters the next request, because the agent echoes a tool output or
   writes it into the prompt.
3. `ctxlens find` scans backwards from now.

The scan can stop early for a structural reason: once a marker is in a session's
history it is in *every* later request. So the set of requests containing the
marker is a contiguous suffix of the log, and scanning can stop at the first
request that lacks it. On a 180-minute window with 50+ hits this is ~1.4s; a
forward scan of the whole window took 120s+.

Two consequences worth knowing:

- `mark` and `find` must be separate tool calls. Chained in one command, the
  marker never reaches a new request before the scan runs.
- `--since` should leave room for write latency (10 minutes is comfortable).

## 2. The node model

The tree is a lossy, navigable projection of the request body — not a faithful
one. Every rule trades some fidelity for navigability.

### Metadata out of the tree

The first version turned every JSON scalar into a node: `role: "user"`,
`model: "…"`, `stream: true`. Those nodes carry no content and no tokens, but
they tripled the node count and buried the real structure. They now live in
`meta.attrs` and render as chips on the owning node.

Effect on a 347-message sample: node count −59%, leaves shorter than 12
characters 1.7%, scalar nodes 0.

### Injected documents

Agent harnesses inject instruction files as a single message containing
`Contents of <path> (note):` followed by the file. Heading-splitting such a
message produces a hundred sections from one file, and loses the fact that it is
one file.

`injected_block` outranks heading splitting: one node per injected file, with
`meta.attrs.path` and `note`. On the same sample, `markdown_section` nodes went
from 155 to 18.

### Single-child wrappers

`content_blocks → text`, `reminder_group → reminder → text`,
`tool_call → function → arguments` are packaging. `build()` folds a layer that
has exactly one child: a semantic node absorbs the wrapper, a wrapper is
replaced by its child. Real objects (a lone `tool_call`, `tool_result`,
`message`, `tool_def`, `binary`) are never folded away.

Effect: 1,723 → 1,479 nodes and max depth 7 → 6 on the same sample, with a
line-by-line comparison showing zero lost lines.

### Depth and schema limits

- Content depth is capped at 7; deeper JSON becomes one folded node.
- Tool `parameters` schemas expand at most 2 levels; deeper structure is one
  JSON node.
- Text under 40 characters inside tool arguments stays in chips, not a node.

These are the points where the tree stops being a faithful mirror on purpose.
The alternative — a fully faithful tree — is the JSON viewer the tool exists to
replace.

## 3. What the numbers mean

| Number | Meaning |
|---|---|
| `tokens` | Estimated content tokens (own + descendants) |
| `chars` | Serialized characters |
| `own_chars` | Characters carried by the node itself, not its children |
| Composition | Grouped by message role; `tools` counted separately |
| Top contributors | Leaves only, plus messages that carry their own text |

Token estimation is tiered:

- ≥800 characters: real tokenizer.
- <800 characters: CJK-aware heuristic (CJK characters ≈ 1 token each, other
  text ≈ 4 characters per token).
- List view: UTF-8 bytes / 3, for speed.

Metadata chips are excluded from every token number. The count answers "how much
content was in this request", not "what did the provider bill" — the two differ
by the tokenizer and by any server-side processing.

## 4. The static demo

The demo exists because a repo that requires a database and a captured corpus
cannot show what it does. It is a **synthetic** corpus with the same shape as a
real request:

- a 66 KB injected instruction document (30 sections, generated sentences),
- a project-memory document with 22 entries,
- 34 tool definitions,
- a 35-message tool-calling conversation with a real diff at the end,
- one 429 response so the error path renders. It is the last row, flagged in
  the list, and the page states that the body is still what to read — a demo
  that opens on a failure reads as "the tool is broken".

Everything the API computes at request time is precomputed into
`demo-data.js`. The frontend detects `window.CTXLENS_DEMO` and answers every
`api()` call from it, so the page runs from `file://` with no server.

Two constraints that cost real debugging time:

- **No `type="module"`.** Module scripts are blocked under `file://` because the
  origin is `null`. The app has no imports, so the static copy loads it as a
  classic script with `defer` (which preserves the original ordering).
- **Store own text, not subtree text.** Storing full content per node
  duplicates the body once per ancestor — quadratic. The browser reconstructs
  content by walking children.

The demo is checked by tests: it must be deterministic, must contain an error
request, must not contain private markers, and the generated corpus must not
repeat sentences (repeated boilerplate reads as fake).

## 5. Where it stops being useful

- Raw log TTL bounds the window; anything older needs `ctxlens export`.
- Bodies over ~5 MB take more than a second to build the first time.
- The cross-request duplicate scan looks at the 20 most recent requests, not all.
- Token counts are estimates and are labelled as such.
- The UI is read-only by design: no editing, no replay, no re-send.
