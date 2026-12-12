const $ = (id) => document.getElementById(id);
const BASE = new URL("./", window.location.href);

// Static demo mode: `ctxlens demo` writes demo-data.js, which sets this global.
// Every API call is then served from that object instead of the backend, so the
// page runs from file:// with no server, database or network.
const DEMO = window.CTXLENS_DEMO || null;

const state = {
  requests: [],
  selectedId: "",
  data: null,
  analysis: null,
  raw: null,
  children: new Map(),
  nodes: new Map(),
  expanded: new Set(),
  selectedNode: "",
  detailMode: "rendered",
  tab: "overview",
  marker: "",
  autoRefresh: true,
  treeFilter: "",
  crossLoaded: false,
  treeMatches: null,
  markerMatches: [],
  loadingChildren: new Set(),
  restoringHistory: false,
};

const LAYER_COLORS = {
  system: "var(--purple)",
  user: "var(--accent)",
  assistant: "var(--teal)",
  tool_results: "var(--amber)",
  tool_definitions: "var(--strong)",
  other: "var(--muted)",
};

const KIND_COLORS = {
  text: "var(--accent)",
  markdown_section: "var(--purple)",
  markdown_doc: "var(--purple)",
  code: "var(--teal)",
  reasoning: "var(--amber)",
  persisted_ref: "var(--red)",
  embedded_xml: "var(--purple)",
  embedded_json: "var(--accent)",
};

const KIND_LETTER = {
  request: "R",
  section: "S",
  message: "M",
  tool_result: "T",
  tool_call: "T",
  tool_def: "D",
  text: "·",
  code: "C",
  markdown_doc: "#",
  markdown_section: "#",
  injected_doc: "F",
  injected_block: "F",
  reminder: "!",
  reminder_group: "!",
  persisted_ref: "P",
  embedded_json: "J",
  json: "J",
  embedded_xml: "X",
  content_blocks: "B",
  object: "{}",
  array: "[]",
  scalar: "s",
  binary: "img",
  reasoning: "r",
  tool_calls: "T",
  text_group: "T",
};

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[ch]);
}

function fmtInt(value) {
  return Number(value || 0).toLocaleString("en-US");
}

function fmtPct(value) {
  return `${(Number(value || 0) * 100).toFixed(1)}%`;
}

function shortModel(model) {
  const value = String(model || "");
  const index = value.indexOf(":");
  return index >= 0 ? value.slice(index + 1) : value;
}

function shortProvider(provider) {
  const value = String(provider || "");
  if (value.includes("chat")) return "chat";
  if (value.includes("responses")) return "responses";
  if (value.includes("gemini")) return "gemini";
  if (value.includes("anthropic")) return "anthropic";
  return value.length > 14 ? `${value.slice(0, 13)}…` : value;
}

function fmtCompact(value) {
  const number = Number(value || 0);
  if (number >= 1_000_000) return `${(number / 1_000_000).toFixed(1)}M`;
  if (number >= 10_000) return `${Math.round(number / 1000)}K`;
  if (number >= 1_000) return `${(number / 1000).toFixed(1)}K`;
  return String(number);
}

function fmtTime(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const pad = (n) => String(n).padStart(2, "0");
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

function fmtDuration(chars) {
  if (chars > 1024 * 1024) return `${(chars / 1024 / 1024).toFixed(1)} MB`;
  if (chars > 1024) return `${(chars / 1024).toFixed(1)} KB`;
  return `${chars} B`;
}

function apiUrl(path, params = {}) {
  const url = new URL(path.replace(/^\//, ""), BASE);
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") url.searchParams.set(key, value);
  }
  return url;
}

// In demo mode the same paths are answered from window.CTXLENS_DEMO, so every
// caller keeps working unchanged.
function demoApi(path, params = {}) {
  const route = path.replace(/^\/+/, "");
  const list = route.match(/^api\/requests$/);
  if (list) {
    const q = (params.q || "").trim().toLowerCase();
    const items = q ? DEMO.items.filter((item) => JSON.stringify(item).toLowerCase().includes(q)) : DEMO.items;
    return { items, window_minutes: DEMO.window_minutes, demo: true };
  }
  const one = route.match(/^api\/requests\/([^/]+)$/);
  if (one) {
    const bundle = DEMO.requests[one[1]];
    if (!bundle) throw new Error("request not found");
    return {
      summary: bundle.summary,
      root: bundle.nodes[bundle.root_id],
      analysis: bundle.analysis,
      tokenizer: false,
      demo: true,
    };
  }
  const analysis = route.match(/^api\/requests\/([^/]+)\/analysis$/);
  if (analysis) {
    const bundle = DEMO.requests[analysis[1]];
    if (!bundle) throw new Error("request not found");
    return bundle.analysis;
  }
  const nodes = route.match(/^api\/requests\/([^/]+)\/nodes$/);
  if (nodes) {
    const bundle = DEMO.requests[nodes[1]];
    if (!bundle) throw new Error("request not found");
    const parent = params.parent || bundle.root_id;
    const entry = bundle.nodes[parent];
    return { parent, children: (entry && entry.children) || [] };
  }
  const node = route.match(/^api\/requests\/([^/]+)\/node\/([^/]+)$/);
  if (node) {
    const bundle = DEMO.requests[node[1]];
    const entry = bundle && bundle.nodes[node[2]];
    if (!entry) throw new Error("node not found");
    const detail = { ...entry };
    delete detail.children;
    delete detail.full_text;
    return { node: detail };
  }
  const content = route.match(/^api\/requests\/([^/]+)\/content\/([^/]+)$/);
  if (content) {
    const bundle = DEMO.requests[content[1]];
    if (!bundle) throw new Error("request not found");
    const text = demoContent(bundle, content[2]);
    return { text, offset: 0, limit: text.length, total: text.length, truncated: false };
  }
  const search = route.match(/^api\/requests\/([^/]+)\/search$/);
  if (search) {
    const bundle = DEMO.requests[search[1]];
    const q = (params.q || "").trim().toLowerCase();
    if (!q) return { q: "", matches: [], total: 0 };
    const matches = Object.values(bundle.nodes).filter((entry) =>
      `${entry.label} ${entry.path} ${entry.role || ""} ${entry.text || ""}`.toLowerCase().includes(q),
    );
    return { q, matches: matches.slice(0, 200), total: matches.length };
  }
  const raw = route.match(/^api\/requests\/([^/]+)\/raw$/);
  if (raw) {
    const bundle = DEMO.requests[raw[1]];
    if (!bundle) throw new Error("request not found");
    return bundle.raw;
  }
  throw new Error(`demo: unsupported route ${route}`);
}

// Own text plus every descendant's, matching the server's content join.
function demoContent(bundle, nodeId, seen = new Set()) {
  const entry = bundle.nodes[nodeId];
  if (!entry || seen.has(nodeId)) return "";
  seen.add(nodeId);
  const parts = [];
  if (entry.text) parts.push(entry.text);
  for (const child of entry.children || []) parts.push(demoContent(bundle, child.id, seen));
  return parts.filter(Boolean).join("\n");
}

async function api(path, params = {}) {
  if (DEMO) return demoApi(path, params);
  const response = await fetch(apiUrl(path, params), { headers: { Accept: "application/json" } });
  const text = await response.text();
  let payload = null;
  try {
    payload = text ? JSON.parse(text) : null;
  } catch {
    payload = { error: text.slice(0, 500) };
  }
  if (!response.ok) {
    throw new Error((payload && payload.error) || `HTTP ${response.status}`);
  }
  return payload;
}

function showError(message) {
  const box = $("error");
  if (!message) {
    box.hidden = true;
    box.textContent = "";
    return;
  }
  box.hidden = false;
  box.textContent = message;
}

function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  localStorage.setItem("ctxlens-theme", theme);
}

function initTheme() {
  const saved = localStorage.getItem("ctxlens-theme");
  if (saved === "dark" || saved === "light") {
    setTheme(saved);
    return;
  }
  setTheme(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
}

function hashFor(requestId, nodeId = "", tab = "") {
  if (!requestId) return "#/";
  if (nodeId) return `#/r/${requestId}/n/${nodeId}`;
  if (tab && tab !== "overview") return `#/r/${requestId}/tab/${tab}`;
  return `#/r/${requestId}`;
}

function updateHash({ push = true } = {}) {
  if (!state.selectedId || state.restoringHistory) return;
  const next = hashFor(state.selectedId, state.selectedNode, state.tab);
  if (window.location.hash === next) return;
  // pushState (not replaceState) so the browser's Back/Forward walks through
  // the nodes and requests the user actually visited.
  if (push) history.pushState(null, "", next);
  else history.replaceState(null, "", next);
}

function parseHash() {
  const hash = window.location.hash.replace(/^#\/?/, "");
  const parts = hash.split("/").filter(Boolean);
  if (parts[0] !== "r" || !parts[1]) return { requestId: "", nodeId: "", tab: "" };
  let nodeId = "";
  let tab = "";
  for (let i = 2; i < parts.length; i += 1) {
    if (parts[i] === "n" && parts[i + 1]) nodeId = parts[i + 1];
    if (parts[i] === "tab" && parts[i + 1]) tab = parts[i + 1];
  }
  return { requestId: parts[1], nodeId, tab };
}

function indexNode(node) {
  if (node && node.id) state.nodes.set(node.id, node);
}

function indexChildren(parentId, children) {
  state.children.set(parentId, children);
  for (const child of children) indexNode(child);
}

async function loadRequests({ silent = false } = {}) {
  const q = $("search").value.trim();
  if (!silent) $("list-status").textContent = "Loading…";
  try {
    const payload = await api("api/requests", { limit: 60, since_minutes: 180, q });
    state.requests = payload.items || [];
    renderRequestList();
    $("list-status").textContent = `${state.requests.length} requests · ${payload.window_minutes}m`;
    showError("");
  } catch (error) {
    $("list-status").textContent = "Load failed";
    showError(error.message);
  }
}

function renderRequestList() {
  const list = $("request-list");
  if (!state.requests.length) {
    list.innerHTML = `<p class="empty-state">No requests in the window.</p>`;
    return;
  }
  // One line per request. The model name is printed only when it changes: the
  // list is usually dominated by one model, and repeating it on every card cost
  // a line per row without adding information.
  let lastModel = "";
  list.innerHTML = state.requests
    .map((item) => {
      const selected = item.id === state.selectedId ? " selected" : "";
      const statusClass = item.status_code >= 400 ? "bad" : item.error ? "warn" : "good";
      const model = shortModel(item.model) || "unknown model";
      const modelTag = model !== lastModel ? `<div class="request-model">${esc(model)}</div>` : "";
      lastModel = model;
      const hit = item.first_match
        ? `<div class="request-hit">${esc(item.first_match.path)} · ${esc(item.first_match.snippet).slice(0, 90)}</div>`
        : "";
      // Mark failures in the list itself: a red dot alone is easy to miss and
      // makes a sample error row look like the newest normal request.
      const flag = item.status_code >= 400 ? `<span class="request-flag">error</span>` : "";
      return `
        <button type="button" class="request-card${selected}" data-request-id="${esc(item.id)}">
          ${modelTag}
          <div class="request-line">
            <span class="status-dot ${statusClass}"></span>
            <span class="request-time">${esc(fmtTime(item.created_at))}</span>
            <span class="request-count">${item.messages} msgs</span>
            ${flag}
            <span class="request-tokens">~${fmtCompact(item.tokens)}</span>
          </div>
          ${hit}
        </button>`;
    })
    .join("");
}

async function selectRequest(requestId, { nodeId = "", tab = "" } = {}) {
  if (!requestId) return;
  state.selectedId = requestId;
  state.selectedNode = "";
  state.data = null;
  state.analysis = null;
  state.raw = null;
  state.children.clear();
  state.nodes.clear();
  state.expanded.clear();
  state.crossLoaded = false;
  state.tab = tab || "overview";
  $("welcome").hidden = true;
  $("request-view").hidden = false;
  $("detail").hidden = true;
  $("detail-empty").hidden = false;
  renderRequestList();
  $("toolbar-meta").textContent = "Loading request…";
  try {
    const data = await api(`api/requests/${requestId}`, { marker: state.marker });
    if (state.selectedId !== requestId) return;
    state.data = data;
    state.analysis = data.analysis;
    state.nodes.clear();
    state.children.clear();
    indexNode(data.root);
    indexChildren(data.root.id, data.root.children || []);
    state.expanded.add(data.root.id);
    // Open the message list one level by default; it is the most useful entry.
    for (const child of data.root.children || []) {
      if (child.kind === "section" && (child.meta.section === "messages" || child.meta.section === "input")) {
        state.expanded.add(child.id);
        if (!state.children.has(child.id)) {
          const payload = await api(`api/requests/${requestId}/nodes`, { parent: child.id });
          indexChildren(child.id, payload.children || []);
        }
      }
    }
    renderRequest();
    setTab(state.tab || "overview", { syncHash: false });
    if (nodeId) {
      await openNode(nodeId, { switchTab: true });
    } else {
      updateHash();
    }
    loadCross(requestId);
  } catch (error) {
    showError(error.message);
    $("toolbar-meta").textContent = "";
  }
}

async function loadCross(requestId) {
  try {
    const analysis = await api(`api/requests/${requestId}/analysis`, { cross: 1, marker: state.marker });
    if (state.selectedId !== requestId) return;
    state.analysis = analysis;
    state.crossLoaded = true;
    renderStatus();
    if (state.tab === "overview") renderOverview();
  } catch (error) {
    // Cross-request scan is best-effort; keep the fast analysis.
    console.warn("cross scan failed", error);
  }
}

function renderRequest() {
  const { summary } = state.data;
  $("request-title").textContent = summary.model || "unknown model";
  $("request-provider").textContent = summary.provider || "unknown provider";
  // One meta line: time + gateway request id + the four numbers that are not
  // already shown on a tab. The document id stays available via Copy link
  // (it is in the URL), so it is not repeated here.
  const totals = state.analysis?.totals || {};
  const stats = [
    `~${fmtInt(totals.tokens || 0)} tok`,
    `${fmtInt(totals.chars || 0)} ch`,
    `${fmtInt(summary.tools || 0)} tools`,
    `depth ${fmtInt(totals.max_depth || 0)}`,
  ].join(" · ");
  $("request-subtitle").textContent = `${fmtTime(summary.created_at)} · req ${summary.request_id || summary.id} · ${stats}`;
  const status = $("request-status");
  const ok = summary.status_code > 0 && summary.status_code < 400;
  status.textContent = `HTTP ${summary.status_code || "—"} · ${ok ? "ok" : "error"}`;
  status.className = `live-state ${ok ? "good" : "bad"}`;
  renderNotice(summary);
  $("layers-count").textContent = fmtInt(state.analysis?.totals.nodes || 0);
  $("messages-count").textContent = fmtInt(summary.messages || 0);
  $("stream-count").textContent = fmtInt(state.analysis?.stream?.events || 0);
  renderStatus();
  renderOverview();
  renderTree();
  syncLayersHeight();
  $("toolbar-meta").textContent = "";
}

// A failed request is worth inspecting — that is the case where the context
// most often explains why. Say so on the page: without a line of context a
// red status on first load reads as "this tool is broken".
function renderNotice(summary) {
  const box = $("request-notice");
  if (!box) return;
  const failed = summary.status_code >= 400;
  if (!failed) {
    box.hidden = true;
    box.textContent = "";
    return;
  }
  const reason = summary.error ? ` — ${esc(summary.error)}` : "";
  const demo = DEMO ? " This is a synthetic sample kept so the error path can be inspected." : "";
  box.innerHTML = `<strong>Failed request.</strong> The body below is what the model was sent, which is often where the cause is${reason}.${esc(demo)}`;
  box.hidden = false;
}

// The meta line is rendered together with the subtitle; marker hits are the
// only late addition, so they are appended there when present.
function renderStatus() {
  if (!state.data || !state.analysis) return;
  const { summary } = state.data;
  const totals = state.analysis.totals;
  const markerHits = (state.analysis.marker_hits || []).length;
  const stats = [
    `~${fmtInt(totals.tokens)} tok`,
    `${fmtInt(totals.chars)} ch`,
    `${fmtInt(summary.tools || 0)} tools`,
    `depth ${fmtInt(totals.max_depth)}`,
  ];
  if (markerHits) stats.push(`marker ${fmtInt(markerHits)}`);
  $("request-subtitle").textContent =
    `${fmtTime(summary.created_at)} · req ${summary.request_id || summary.id} · ${stats.join(" · ")}`;
}

function renderOverview() {
  if (!state.analysis) return;
  renderComposition();
  renderCurve();
  renderTreemap();
  renderTopTable();
  renderFindings();
}

function renderComposition() {
  const composition = state.analysis.composition;
  const items = composition.items || [];
  const bar = items
    .filter((item) => item.tokens > 0)
    .map((item) => {
      const color = LAYER_COLORS[item.key] || "var(--muted)";
      return `<span class="composition-seg" style="width:${(item.share * 100).toFixed(2)}%;background:${color}" title="${esc(item.label)} ${fmtPct(item.share)}"></span>`;
    })
    .join("");
  const legend = items
    .map((item) => {
      const color = LAYER_COLORS[item.key] || "var(--muted)";
      return `
        <div class="composition-row">
          <span class="composition-swatch" style="background:${color}"></span>
          <span class="composition-name">${esc(item.label)}</span>
          <span class="composition-value">${fmtInt(item.tokens)}</span>
          <span class="composition-share">${fmtPct(item.share)}</span>
        </div>`;
    })
    .join("");
  // No "largest layer" note: it repeated the first legend row word for word.
  $("composition").innerHTML = `<div class="composition-bar">${bar}</div><div class="composition-legend">${legend}</div>`;
}

function renderCurve() {
  const points = state.analysis.cumulative || [];
  const host = $("curve");
  if (!points.length) {
    host.innerHTML = `<div class="empty-state">No messages.</div>`;
    return;
  }
  const width = 720;
  const height = 220;
  const pad = { left: 46, right: 14, top: 12, bottom: 26 };
  const innerW = width - pad.left - pad.right;
  const innerH = height - pad.top - pad.bottom;
  const max = Math.max(1, points[points.length - 1].cumulative);
  const x = (index) => pad.left + (points.length === 1 ? innerW / 2 : (index / (points.length - 1)) * innerW);
  const y = (value) => pad.top + innerH - (value / max) * innerH;
  const line = points.map((point, index) => `${index === 0 ? "M" : "L"}${x(index).toFixed(1)},${y(point.cumulative).toFixed(1)}`).join(" ");
  const area = `${line} L${x(points.length - 1).toFixed(1)},${(pad.top + innerH).toFixed(1)} L${x(0).toFixed(1)},${(pad.top + innerH).toFixed(1)} Z`;
  const grid = [0, 0.25, 0.5, 0.75, 1]
    .map((ratio) => {
      const gy = pad.top + innerH - ratio * innerH;
      return `<line class="chart-grid" x1="${pad.left}" y1="${gy}" x2="${width - pad.right}" y2="${gy}"></line>
        <text class="chart-label" x="${pad.left - 6}" y="${gy + 3}" text-anchor="end">${fmtCompact(max * ratio)}</text>`;
    })
    .join("");
  const dots = points
    .map((point, index) => {
      const color = LAYER_COLORS[point.role] || "var(--muted)";
      const tip = `#${point.index} ${point.role}\n${fmtInt(point.tokens)} tok · cumulative ${fmtInt(point.cumulative)}\n${point.label || ""}`;
      return `<circle class="chart-dot" cx="${x(index).toFixed(1)}" cy="${y(point.cumulative).toFixed(1)}" r="3.4" fill="${color}" data-node="${esc(point.node_id)}" data-tip="${esc(tip)}"></circle>`;
    })
    .join("");
  const xLabels = [0, Math.floor((points.length - 1) / 2), points.length - 1]
    .filter((value, index, array) => array.indexOf(value) === index)
    .map((index) => `<text class="chart-label" x="${x(index).toFixed(1)}" y="${height - 8}" text-anchor="middle">#${points[index].index}</text>`)
    .join("");
  host.innerHTML = `
    <svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Cumulative tokens by message">
      ${grid}
      <path class="chart-area" d="${area}"></path>
      <path class="chart-line" d="${line}"></path>
      ${dots}
      ${xLabels}
    </svg>`;
}

function layoutTreemap(items, x, y, width, height, vertical = true) {
  if (!items.length) return [];
  if (items.length === 1) return [{ ...items[0], x, y, width, height }];
  const total = items.reduce((sum, item) => sum + item.tokens, 0) || 1;
  let acc = 0;
  let split = 0;
  for (; split < items.length - 1; split += 1) {
    acc += items[split].tokens;
    if (acc >= total / 2) break;
  }
  const first = items.slice(0, split + 1);
  const second = items.slice(split + 1);
  const firstTotal = first.reduce((sum, item) => sum + item.tokens, 0);
  const ratio = Math.max(0.12, Math.min(0.88, firstTotal / total));
  if (vertical) {
    return [
      ...layoutTreemap(first, x, y, width * ratio, height, false),
      ...layoutTreemap(second, x + width * ratio, y, width * (1 - ratio), height, false),
    ];
  }
  return [
    ...layoutTreemap(first, x, y, width, height * ratio, true),
    ...layoutTreemap(second, x, y + height * ratio, width, height * (1 - ratio), true),
  ];
}

function renderTreemap() {
  const host = $("treemap");
  const items = (state.analysis.top_nodes || []).filter((item) => item.tokens > 0).slice(0, 12);
  if (!items.length) {
    host.innerHTML = `<div class="empty-state">No large blocks.</div>`;
    return;
  }
  const rects = layoutTreemap(items, 0, 0, 100, 100, true);
  host.innerHTML = rects
    .map((rect) => {
      const color = KIND_COLORS[rect.kind] || "var(--strong)";
      const tip = `${rect.kind} · ~${fmtInt(rect.tokens)} tok\n${rect.path}\n${rect.preview || ""}`;
      return `<div class="treemap-cell" style="left:${rect.x}%;top:${rect.y}%;width:${rect.width}%;height:${rect.height}%;background:${color}" data-node="${esc(rect.node_id)}" data-tip="${esc(tip)}">
        <div class="treemap-label">${esc(rect.label || rect.kind)}</div>
        <div class="treemap-value">${fmtInt(rect.tokens)} tok</div>
      </div>`;
    })
    .join("");
}

function renderTopTable() {
  const items = state.analysis.top_nodes || [];
  if (!items.length) {
    $("top-table").innerHTML = `<div class="empty-state">No large text blocks.</div>`;
    return;
  }
  $("top-table").innerHTML = items
    .map(
      (item) => `
      <button type="button" class="top-row" data-node="${esc(item.node_id)}">
        <span class="top-label">
          <span class="top-title">${esc(item.label || item.kind)}</span>
          <span class="top-path">${esc(item.path)}</span>
        </span>
        <span class="top-tokens">${fmtInt(item.tokens)}</span>
        <span class="top-share">${fmtPct(item.share)}</span>
      </button>`
    )
    .join("");
}

function renderFindings() {
  const items = state.analysis.anomalies || [];
  $("findings-count").textContent = `${items.length} item${items.length === 1 ? "" : "s"}`;
  if (!items.length) {
    $("findings").innerHTML = `<div class="empty-state">No structural findings.</div>`;
    return;
  }
  $("findings").innerHTML = items
    .map(
      (item) => `
      <div class="finding" ${item.node_id ? `data-node="${esc(item.node_id)}" style="cursor:pointer"` : ""}>
        <span class="finding-level ${esc(item.level)}">${esc(item.level)}</span>
        <div class="finding-body">
          <div class="finding-title">${esc(item.title)}</div>
          <div class="finding-detail">${esc(item.detail)}</div>
          ${item.path ? `<div class="finding-path">${esc(item.path)}</div>` : ""}
        </div>
      </div>`
    )
    .join("");
}

function renderTree() {
  const host = $("tree");
  if (!state.data) return;
  const root = state.data.root;
  if (state.treeFilter) {
    const matches = state.treeMatches || [];
    host.innerHTML = matches.length
      ? matches.map((node) => treeRow(node, Math.min(node.depth, 8), false, true)).join("")
      : `<div class="empty-state">No node matches in this request.</div>`;
    return;
  }
  host.innerHTML = treeRow(root, 0, true);
}

let treeSearchTimer = null;

async function searchNodes(query) {
  if (!state.selectedId) return;
  if (!query) {
    state.treeMatches = null;
    renderTree();
    return;
  }
  try {
    const payload = await api(`api/requests/${state.selectedId}/search`, { q: query, limit: 200 });
    if (state.treeFilter !== query) return;
    state.treeMatches = payload.matches || [];
    renderTree();
  } catch (error) {
    showError(error.message);
  }
}

function treeRow(node, depth, renderChildren = false, flat = false) {
  const expanded = state.expanded.has(node.id);
  const hasChildren = (node.children_count || 0) > 0;
  const caret = hasChildren && !flat
    ? `<span class="tree-caret" data-toggle="${esc(node.id)}">${expanded ? "▾" : "▸"}</span>`
    : `<span class="tree-caret empty">·</span>`;
  const kindClass = esc(node.kind);
  const letter = KIND_LETTER[node.kind] || "·";
  // The role badge only adds information when it differs from the label
  // (message rows are already labelled "user"/"assistant").
  const role = node.role && node.role !== node.label ? `<span class="tree-role">${esc(node.role)}</span>` : "";
  const marker = (node.flags || []).includes("marker") ? `<span class="tree-mark">MARK</span>` : "";
  const width = Math.max(2, Math.min(100, (node.tokens / Math.max(1, state.analysis?.totals.tokens || 1)) * 100));
  const row = `
    <button type="button" class="tree-row${state.selectedNode === node.id ? " selected" : ""}" data-node="${esc(node.id)}" style="padding-left:${8 + depth * 14}px">
      ${caret}
      <span class="tree-kind ${kindClass}">${esc(letter)}</span>
      <span class="tree-label" title="${esc(node.path)}">${esc(node.label)}</span>
      ${role}
      ${marker}
      <span class="tree-size"><span style="width:${width.toFixed(1)}%"></span></span>
      <span class="tree-tokens">${fmtInt(node.tokens)}</span>
    </button>`;
  if (!expanded || !renderChildren) return row;
  const children = state.children.get(node.id);
  if (!children) {
    loadChildren(node.id);
    return `${row}<div class="tree-row" style="padding-left:${22 + depth * 14}px"><span class="muted small">Loading…</span></div>`;
  }
  return row + children.map((child) => treeRow(child, depth + 1, true)).join("");
}

async function loadChildren(nodeId) {
  if (!state.selectedId || state.children.has(nodeId) || state.loadingChildren.has(nodeId)) return;
  state.loadingChildren.add(nodeId);
  try {
    const payload = await api(`api/requests/${state.selectedId}/nodes`, { parent: nodeId });
    indexChildren(nodeId, payload.children || []);
    renderTree();
  } catch (error) {
    showError(error.message);
  } finally {
    state.loadingChildren.delete(nodeId);
  }
}

async function ensureNode(nodeId) {
  if (state.nodes.has(nodeId)) return state.nodes.get(nodeId);
  const payload = await api(`api/requests/${state.selectedId}/node/${nodeId}`);
  indexNode(payload.node);
  return payload.node;
}

async function ensureVisible(nodeId) {
  let node = await ensureNode(nodeId);
  const parents = [];
  let parentId = node.parent;
  while (parentId) {
    const parent = await ensureNode(parentId);
    parents.push(parentId);
    parentId = parent.parent;
  }
  for (const id of parents.reverse()) {
    state.expanded.add(id);
    if (!state.children.has(id)) {
      const payload = await api(`api/requests/${state.selectedId}/nodes`, { parent: id });
      indexChildren(id, payload.children || []);
    }
  }
}

function scrollTreeRowIntoView(row) {
  // Scroll the tree container only. scrollIntoView() also scrolls the page,
  // which pushed the run header out of view on short viewports.
  const host = $("tree");
  if (!host) return;
  const rowTop = row.offsetTop;
  const rowBottom = rowTop + row.offsetHeight;
  if (rowTop < host.scrollTop) {
    host.scrollTop = Math.max(0, rowTop - 4);
  } else if (rowBottom > host.scrollTop + host.clientHeight) {
    host.scrollTop = rowBottom - host.clientHeight + 4;
  }
}

async function openNode(nodeId, { switchTab = true } = {}) {
  if (!state.selectedId || !nodeId) return;
  if (switchTab) setTab("layers", { syncHash: false });
  try {
    await ensureVisible(nodeId);
    state.selectedNode = nodeId;
    renderTree();
    await renderDetail(nodeId);
    updateHash();
    const selected = document.querySelector(`.tree-row[data-node="${CSS.escape(nodeId)}"]`);
    if (selected) scrollTreeRowIntoView(selected);
  } catch (error) {
    showError(error.message);
  }
}

function detailChip(label, value, role = "") {
  const roleClass = label === "role" && role ? `role-${esc(role)}` : "";
  // Long attribute values (absolute paths, permission notes) are clipped so the
  // chip row stays on one line; the full value is in the title tooltip.
  const text = String(value ?? "");
  const shown = text.length > 72 ? `${text.slice(0, 71)}…` : text;
  const title = text.length > 72 ? ` title="${esc(text)}"` : "";
  return `<span class="meta-chip ${roleClass}"${title}>${esc(label)}: ${esc(shown)}</span>`;
}

function metaChips(node) {
  const attrs = node.meta?.attrs || {};
  const meta = node.meta || {};
  const chips = [
    ["kind", node.kind],
    ...(meta.child_kind ? [["carried", meta.child_kind]] : []),
    ...(meta.wrapper ? [["wrapper", meta.wrapper]] : []),
    ...(meta.child_wrapper ? [["wrapper", meta.child_wrapper]] : []),
    ...(node.role ? [["role", node.role]] : []),
    ...Object.entries(attrs)
      .filter(([label]) => !(label === "role" && node.role))
      .map(([label, value]) => [label, value]),
    ["chars", fmtInt(node.chars)],
    ["tokens", `~${fmtInt(node.tokens)}`],
    ...(node.flags || []).map((flag) => ["flag", flag]),
  ];
  return chips.map(([label, value]) => detailChip(label, value, node.role)).join("");
}

async function renderDetail(nodeId) {
  const node = state.nodes.get(nodeId) || (await ensureNode(nodeId));
  if (!node) return;
  $("detail-empty").hidden = true;
  $("detail").hidden = false;
  $("detail-breadcrumb").innerHTML = `<b>${esc(node.label)}</b> · ${esc(node.path)}`;
  $("detail-meta").innerHTML = metaChips(node);
  const payload = await api(`api/requests/${state.selectedId}/node/${nodeId}`);
  indexNode(payload.node);
  const detail = payload.node;
  const text = detail.text || "";
  const container = $("detail-content");
  container.innerHTML = "";
  const textHost = document.createElement("div");
  textHost.className = "detail-text";
  if (text) {
    renderDetailText(textHost, detail, text);
  } else if (!(detail.children_count || 0)) {
    textHost.innerHTML = `<div class="muted small">No content on this node.</div>`;
  }
  container.appendChild(textHost);
  // A tool result is hard to read without the call that produced it (which
  // command, which arguments). Show the counterpart next to it, even though
  // the two live in different messages.
  if (detail.related) {
    const related = renderRelatedBlock(detail.related);
    if (detail.related.kind === "tool_call") {
      container.insertBefore(related, textHost);
    } else {
      container.appendChild(related);
    }
  }
  if ((detail.children_count || 0) > 0) {
    if (!state.children.has(nodeId)) {
      try {
        const payloadChildren = await api(`api/requests/${state.selectedId}/nodes`, { parent: nodeId });
        indexChildren(nodeId, payloadChildren.children || []);
      } catch (error) {
        console.warn("children load failed", error);
      }
    }
    const children = state.children.get(nodeId) || [];
    // Small children are shown inline, all of them: a group of two short tool
    // calls is not worth one click each.
    const inlineable = children.length > 0
      && children.length <= 8
      && children.every((child) => child.chars <= 20000);
    if (inlineable) {
      for (const child of children) await renderInlineChild(container, child, detail);
      return;
    }
    container.appendChild(renderChildrenBlock(nodeId, detail.children_count));
  }
}

function renderRelatedBlock(related) {
  const title = related.kind === "tool_call" ? "Tool call" : "Tool result";
  const block = document.createElement("div");
  block.className = "detail-related";
  block.innerHTML = `<div class="detail-related-head">
      <span class="detail-related-title">${title}</span>
      <span class="tree-kind ${esc(related.kind)}">${esc(KIND_LETTER[related.kind] || "·")}</span>
      <span class="detail-inline-label" title="${esc(related.path)}">${esc(related.label)}</span>
      <span class="muted small">${fmtInt(related.chars)} ch · ~${fmtInt(related.tokens)} tok</span>
      <button type="button" class="button compact" data-node="${esc(related.id)}">Open</button>
    </div>`;
  const body = document.createElement("div");
  body.className = "detail-related-body";
  if (related.text) {
    renderDetailText(body, related, related.text);
  }
  for (const child of related.children || []) {
    const row = document.createElement("div");
    row.className = "detail-inline-leaf";
    row.innerHTML = `<div class="detail-inline-leaf-head">
        <span class="detail-inline-label" title="${esc(child.path)}">${esc(child.label)}</span>
        <span class="muted small">${fmtInt(child.chars)} ch · ~${fmtInt(child.tokens)} tok</span>
        <button type="button" class="button compact" data-node="${esc(child.id)}">Open</button>
      </div>`;
    // The argument values (command, file_path, ...) are the whole point of
    // showing the call: print them, not just their sizes.
    if (child.text) {
      const childBody = document.createElement("div");
      childBody.className = "detail-inline-leaf-body";
      renderDetailText(childBody, child, child.text);
      row.appendChild(childBody);
    }
    body.appendChild(row);
  }
  block.appendChild(body);
  return block;
}

async function renderInlineChild(container, childSkeleton, parentDetail) {
  const payload = await api(`api/requests/${state.selectedId}/node/${childSkeleton.id}`);
  indexNode(payload.node);
  const child = payload.node;
  const block = document.createElement("div");
  block.className = "detail-inline-child";
  block.innerHTML = `<div class="detail-inline-head">
      <span class="tree-kind ${esc(child.kind)}">${esc(KIND_LETTER[child.kind] || "·")}</span>
      <span class="detail-inline-label" title="${esc(child.path)}">${esc(child.label)}</span>
      <span class="muted small">${fmtInt(child.chars)} ch · ~${fmtInt(child.tokens)} tok</span>
      <button type="button" class="button compact" data-node="${esc(child.id)}">Open node</button>
    </div>`;
  const body = document.createElement("div");
  body.className = "detail-inline-body";
  if (child.text) {
    renderDetailText(body, child, child.text);
  } else if (!(child.children_count || 0)) {
    body.innerHTML = `<div class="muted small">No content on this node.</div>`;
  }
  if ((child.children_count || 0) > 0) {
    try {
      const payload = await api(`api/requests/${state.selectedId}/nodes`, { parent: child.id });
      indexChildren(child.id, payload.children || []);
    } catch (error) {
      console.warn("inline children load failed", error);
    }
    const grandchildren = state.children.get(child.id) || [];
    const leaves = grandchildren.filter((item) => !(item.children_count || 0) && item.chars <= 20000);
    if (leaves.length && leaves.length === grandchildren.length) {
      // Small leaf children: show their text right here, no third click.
      for (const leaf of leaves) {
        const leafPayload = await api(`api/requests/${state.selectedId}/node/${leaf.id}`);
        indexNode(leafPayload.node);
        const leafNode = leafPayload.node;
        const section = document.createElement("div");
        section.className = "detail-inline-leaf";
        section.innerHTML = `<div class="detail-inline-leaf-head">
            <span class="detail-inline-label" title="${esc(leafNode.path)}">${esc(leafNode.label)}</span>
            <span class="muted small">${fmtInt(leafNode.chars)} ch · ~${fmtInt(leafNode.tokens)} tok</span>
            <button type="button" class="button compact" data-node="${esc(leafNode.id)}">Open</button>
          </div>`;
        const leafBody = document.createElement("div");
        leafBody.className = "detail-inline-leaf-body";
        if (leafNode.text) renderDetailText(leafBody, leafNode, leafNode.text);
        section.appendChild(leafBody);
        body.appendChild(section);
      }
    } else {
      body.appendChild(renderChildrenBlock(child.id, child.children_count));
    }
  }
  block.appendChild(body);
  if (parentDetail && parentDetail.text_truncated) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "button compact raw-toggle";
    button.textContent = `Load full parent text (${fmtInt(parentDetail.text_length)} chars)`;
    button.addEventListener("click", () => loadFullContent(parentDetail.id, container));
    block.appendChild(button);
  }
  container.appendChild(block);
}

function renderChildrenBlock(nodeId, total) {
  const children = state.children.get(nodeId) || [];
  const block = document.createElement("div");
  block.className = "detail-children";
  const heading = `<div class="detail-children-head">${fmtInt(total)} child${total === 1 ? "" : "ren"} · click to open</div>`;
  if (!children.length) {
    block.innerHTML = `${heading}<div class="muted small" style="margin-top:8px">Expand this node in the tree to load its children.</div>`;
    return block;
  }
  block.innerHTML = `${heading}<div class="detail-meta detail-children-list">${children
    .map((child) => {
      const letter = KIND_LETTER[child.kind] || "·";
      return `<button type="button" class="meta-chip child-chip" data-node="${esc(child.id)}">
        <span class="tree-kind ${esc(child.kind)}">${esc(letter)}</span>
        <span class="child-chip-label" title="${esc(child.path)}">${esc(child.label)}</span>
        <span class="child-chip-meta">${fmtInt(child.chars)} ch · ~${fmtInt(child.tokens)} tok</span>
      </button>`;
    })
    .join("")}</div>`;
  return block;
}

function renderDetailText(container, detail, text) {
  if (state.detailMode === "raw") {
    container.innerHTML = `<pre>${esc(text)}</pre>`;
    return;
  }
  const kind = detail.kind;
  if (kind === "binary") {
    container.innerHTML = `<div class="muted">Binary content · ${esc(detail.meta?.mime || detail.label)} · ${fmtInt(detail.meta?.bytes || 0)} bytes</div>`;
    return;
  }
  if (looksJson(text)) {
    container.innerHTML = `<pre>${highlightJson(text)}</pre>`;
    return;
  }
  if (["markdown_section", "markdown_doc", "reminder", "text", "reasoning", "message", "tool_result", "tool_def"].includes(kind) && /(^|\n)#{1,6}\s|```/.test(text)) {
    container.innerHTML = renderMarkdown(text);
    return;
  }
  container.innerHTML = `<pre>${esc(text)}</pre>`;
  if (detail.text_truncated) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "button compact raw-toggle";
    button.textContent = `Load full text (${fmtInt(detail.text_length)} chars)`;
    button.addEventListener("click", () => loadFullContent(detail.id, container));
    container.appendChild(button);
  }
}

async function loadFullContent(nodeId, host = null) {
  try {
    const payload = await api(`api/requests/${state.selectedId}/content/${nodeId}`);
    const target = host || $("detail-content");
    target.innerHTML = `<pre>${esc(payload.text)}</pre>`;
  } catch (error) {
    showError(error.message);
  }
}

function looksJson(text) {
  const trimmed = (text || "").trim();
  if (!trimmed || !["{", "["].includes(trimmed[0])) return false;
  try {
    JSON.parse(trimmed);
    return true;
  } catch {
    return false;
  }
}

function highlightJson(text) {
  const escaped = esc(text);
  return escaped.replace(
    /("(?:\\u[\da-fA-F]{4}|\\[^u]|[^\\"])*"(?:\s*:)?|\b(?:true|false|null)\b|-?\d+(?:\.\d*)?(?:[eE][+\-]?\d+)?)/g,
    (match) => {
      if (match.startsWith('"')) {
        if (match.endsWith(":")) return `<span class="json-key">${match}</span>`;
        return `<span class="json-string">${match}</span>`;
      }
      if (/^(true|false|null)$/.test(match)) return `<span class="json-bool">${match}</span>`;
      return `<span class="json-number">${match}</span>`;
    }
  );
}

function renderMarkdown(text) {
  // Line-based renderer: every source line must survive into the DOM. An
  // earlier block-split version dropped non-bullet lines inside list blocks
  // (a 26KB AGENTS.md section rendered as 7.7KB), which made "Rendered" look
  // truncated even though the data was intact.
  const lines = String(text).split("\n");
  const out = [];
  let fence = null;
  let list = [];
  let para = [];
  const flushList = () => {
    if (!list.length) return;
    out.push(`<div class="md-list">${list.map((item) => `<div>• ${inlineMarkdown(item)}</div>`).join("")}</div>`);
    list = [];
  };
  const flushPara = () => {
    if (!para.length) return;
    out.push(`<div class="md-p">${inlineMarkdown(para.join("\n"))}</div>`);
    para = [];
  };
  const flushAll = () => {
    flushList();
    flushPara();
  };
  for (const line of lines) {
    if (fence) {
      if (/^```/.test(line)) {
        out.push(`<pre class="md-code" data-language="${esc(fence.language)}">${esc(fence.lines.join("\n"))}</pre>`);
        fence = null;
      } else {
        fence.lines.push(line);
      }
      continue;
    }
    const fenceStart = line.match(/^```(.*)$/);
    if (fenceStart) {
      flushAll();
      fence = { language: fenceStart[1].trim(), lines: [] };
      continue;
    }
    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    if (heading) {
      flushAll();
      const level = Math.min(4, heading[1].length + 1);
      out.push(`<h${level}>${inlineMarkdown(heading[2])}</h${level}>`);
      continue;
    }
    const bullet = line.match(/^\s*[-*]\s+(.*)$/);
    if (bullet) {
      flushPara();
      list.push(bullet[1]);
      continue;
    }
    if (!line.trim()) {
      flushAll();
      continue;
    }
    flushList();
    para.push(line);
  }
  if (fence) {
    out.push(`<pre class="md-code" data-language="${esc(fence.language)}">${esc(fence.lines.join("\n"))}</pre>`);
  }
  flushAll();
  return out.join("");
}

function inlineMarkdown(text) {
  return esc(text)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>');
}

function renderMessages() {
  const points = state.analysis?.cumulative || [];
  const host = $("messages");
  if (!points.length) {
    host.innerHTML = `<div class="empty-state">No messages.</div>`;
    return;
  }
  host.innerHTML = points
    .map((point) => {
      const role = point.role || "other";
      const tools = (point.tool_names || []).slice(0, 6).map((name) => `<span class="tool-chip">${esc(name)}</span>`).join("");
      return `
        <article class="message-card" data-node="${esc(point.node_id)}" title="Open in Layers">
          <div class="message-head" data-node="${esc(point.node_id)}">
            <span class="role-badge ${esc(role)}">${esc(role)}</span>
            <span class="message-index">#${point.index}</span>
            <span class="message-tools">${tools}</span>
            <span class="message-stats"><span>~${fmtInt(point.tokens)} tok</span><span>${fmtInt(point.chars)} chars</span></span>
          </div>
          <div class="message-preview">${esc(point.label || "(empty)")}</div>
        </article>`;
    })
    .join("");
}

async function ensureRaw() {
  if (state.raw || !state.selectedId) return state.raw;
  state.raw = await api(`api/requests/${state.selectedId}/raw`);
  return state.raw;
}

// One cell of the status strip: a small caps label, a value and a note.
function statusCell(label, value, note, tone = "") {
  const valueClass = tone ? `status-value ${tone}` : "status-value";
  return `
    <div class="status-cell">
      <span class="status-label">${esc(label)}</span>
      <span class="${valueClass}">${esc(String(value))}</span>
      <span class="status-sub">${esc(note || "")}</span>    </div>`;
}

function renderStream() {
  const stream = state.analysis?.stream || {};
  $("stream-summary").innerHTML = [
    statusCell("EVENTS", fmtInt(stream.events), "raw chunks"),
    statusCell("TEXT", fmtInt(stream.text_deltas), "content deltas"),
    statusCell("REASONING", fmtInt(stream.reasoning_deltas), "reasoning deltas"),
    statusCell("TOOL", fmtInt(stream.tool_call_deltas), "tool deltas"),
    statusCell("ERRORS", fmtInt(stream.errors), stream.errors ? "check raw" : "none", stream.errors ? "bad" : ""),
    statusCell("FINISH", stream.finish_reason || "—", stream.usage ? "usage present" : "no usage"),
  ].join("");
  const events = state.raw?.raw_events || [];
  $("stream-note").textContent = events.length ? `${events.length} events · first 200 shown` : "Open this tab to load raw events";
  const host = $("stream-events");
  if (!events.length) {
    host.innerHTML = `<div class="empty-state">No raw events stored for this request.</div>`;
    return;
  }
  host.innerHTML = events
    .slice(0, 200)
    .map((event, index) => {
      const text = JSON.stringify(event);
      const type = eventType(event);
      return `
        <details class="event-row">
          <summary>
            <span class="event-index">${index}</span>
            <span class="event-type">${esc(type)}</span>
            <span class="event-size">${fmtDuration(text.length)}</span>
          </summary>
          <pre class="raw-json" style="max-height:260px;padding:8px 0 10px">${esc(text.slice(0, 20000))}</pre>
        </details>`;
    })
    .join("");
}

function eventType(event) {
  if (typeof event === "string") return "string";
  if (!event || typeof event !== "object") return typeof event;
  if (event.usage) return "usage";
  if (event.error) return "error";
  const choice = (event.choices || [])[0] || {};
  const delta = choice.delta || {};
  const keys = Object.keys(delta);
  if (keys.length) return `delta: ${keys.join(",")}`;
  if (choice.finish_reason) return `finish: ${choice.finish_reason}`;
  if (event.type) return event.type;
  return Object.keys(event).slice(0, 3).join(",") || "event";
}

async function renderRaw() {
  const host = $("raw-json");
  host.textContent = "Loading…";
  try {
    const raw = await ensureRaw();
    const text = JSON.stringify(raw, null, 2);
    host.textContent = text;
    $("raw-size").textContent = fmtDuration(text.length);
  } catch (error) {
    host.textContent = error.message;
  }
}

function syncLayersHeight() {
  // The tree/detail panes need a definite height for their inner scrollbars.
  // Measure the real chrome above them so the page itself never needs to
  // scroll (the CSS calc() is only a fallback for first paint).
  const layout = document.querySelector(".layers-layout");
  if (!layout || !layout.offsetParent) return;
  const main = document.querySelector(".main");
  const padBottom = main ? parseFloat(getComputedStyle(main).paddingBottom) || 0 : 0;
  const top = layout.getBoundingClientRect().top + window.scrollY;
  const height = Math.max(380, window.innerHeight - top - padBottom - 6);
  document.documentElement.style.setProperty("--layers-height", `${Math.round(height)}px`);
}

function setTab(tab, { syncHash = true } = {}) {
  state.tab = tab;
  for (const button of document.querySelectorAll(".tabs button")) {
    button.setAttribute("aria-selected", button.dataset.view === tab ? "true" : "false");
  }
  for (const panel of ["overview", "layers", "messages", "stream", "raw"]) {
    $(`${panel}-panel`).hidden = panel !== tab;
  }
  if (tab === "overview") renderOverview();
  if (tab === "layers") {
    renderTree();
    syncLayersHeight();
  }
  if (tab === "messages") renderMessages();
  if (tab === "stream") {
    ensureRaw().then(renderStream).catch((error) => showError(error.message));
  }
  if (tab === "raw") renderRaw();
  if (syncHash) updateHash();
}

async function exportRequest() {
  if (!state.selectedId) return;
  try {
    const raw = await ensureRaw();
    const payload = {
      exported_at: new Date().toISOString(),
      ...raw,
      analysis: state.analysis,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `ctxlens-${state.selectedId}.json`;
    link.click();
    URL.revokeObjectURL(url);
  } catch (error) {
    showError(error.message);
  }
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    return false;
  }
}

function setupTooltip() {
  const tip = $("tooltip");
  document.addEventListener("mouseover", (event) => {
    const target = event.target.closest("[data-tip]");
    if (!target) return;
    tip.textContent = target.dataset.tip;
    tip.hidden = false;
    const rect = target.getBoundingClientRect();
    const left = Math.min(window.innerWidth - 400, Math.max(8, rect.left));
    const top = Math.min(window.innerHeight - 120, rect.bottom + 8);
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
  });
  document.addEventListener("mouseout", (event) => {
    if (event.target.closest("[data-tip]")) tip.hidden = true;
  });
}

function bindEvents() {
  $("theme").addEventListener("click", () => {
    setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
  });

  $("toggle-sidebar").addEventListener("click", () => {
    document.querySelector(".workspace").classList.toggle("sidebar-collapsed");
  });

  $("refresh").addEventListener("click", () => loadRequests());
  let searchTimer = null;
  $("search").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => loadRequests(), 300);
  });

  $("auto-refresh").addEventListener("change", (event) => {
    state.autoRefresh = event.target.checked;
  });

  $("request-list").addEventListener("click", (event) => {
    const card = event.target.closest("[data-request-id]");
    if (card) selectRequest(card.dataset.requestId);
  });

  for (const button of document.querySelectorAll(".tabs button")) {
    button.addEventListener("click", () => setTab(button.dataset.view));
  }

  $("tree").addEventListener("click", async (event) => {
    const toggle = event.target.closest("[data-toggle]");
    if (toggle) {
      event.stopPropagation();
      const id = toggle.dataset.toggle;
      if (state.expanded.has(id)) state.expanded.delete(id);
      else {
        state.expanded.add(id);
        if (!state.children.has(id)) await loadChildren(id);
      }
      renderTree();
      return;
    }
    const row = event.target.closest(".tree-row[data-node]");
    if (row) await openNode(row.dataset.node);
  });

  $("tree-search").addEventListener("input", (event) => {
    state.treeFilter = event.target.value.trim();
    state.treeMatches = null;
    clearTimeout(treeSearchTimer);
    treeSearchTimer = setTimeout(() => searchNodes(state.treeFilter), 250);
    renderTree();
  });

  $("tree-collapse").addEventListener("click", () => {
    state.expanded.clear();
    if (state.data) state.expanded.add(state.data.root.id);
    renderTree();
  });

  $("tree-hide").addEventListener("click", () => {
    const layout = document.querySelector(".layers-layout");
    const hidden = layout.classList.toggle("tree-hidden");
    $("tree-hide").textContent = hidden ? "Show tree" : "Hide tree";
    try {
      localStorage.setItem("ctxlens.treeHidden", hidden ? "1" : "0");
    } catch {
      /* storage unavailable */
    }
    syncLayersHeight();
  });

  $("detail-copy-path").addEventListener("click", async () => {
    const node = state.nodes.get(state.selectedNode);
    if (node) await copyText(node.path);
  });

  $("mode-rendered").addEventListener("click", () => {
    state.detailMode = "rendered";
    $("mode-rendered").classList.add("active");
    $("mode-raw").classList.remove("active");
    if (state.selectedNode) renderDetail(state.selectedNode);
  });

  $("mode-raw").addEventListener("click", () => {
    state.detailMode = "raw";
    $("mode-raw").classList.add("active");
    $("mode-rendered").classList.remove("active");
    if (state.selectedNode) renderDetail(state.selectedNode);
  });

  $("detail-content").addEventListener("click", (event) => {
    const target = event.target.closest("[data-node]");
    if (target) openNode(target.dataset.node);
  });

  $("overview-panel").addEventListener("click", (event) => {
    const target = event.target.closest("[data-node]");
    if (target) openNode(target.dataset.node);
  });

  $("messages-panel").addEventListener("click", (event) => {
    const target = event.target.closest("[data-node]");
    if (target) openNode(target.dataset.node);
  });

  $("copy-link").addEventListener("click", async () => {
    if (!state.selectedId) return;
    const url = `${window.location.origin}${window.location.pathname}${hashFor(state.selectedId, state.selectedNode, state.tab)}`;
    if (!(await copyText(url))) showError("Clipboard unavailable");
  });

  $("export").addEventListener("click", exportRequest);

  $("copy-report").addEventListener("click", async () => {
    if (!state.selectedId) return;
    try {
      let text;
      if (DEMO) {
        const bundle = DEMO.requests[state.selectedId];
        if (!bundle) throw new Error("request not found");
        text = bundle.report;
      } else {
        const response = await fetch(apiUrl(`api/requests/${state.selectedId}/report.md`, { marker: state.marker, cross: 1 }));
        text = await response.text();
      }
      if (!(await copyText(text))) throw new Error("Clipboard unavailable");
      $("toolbar-meta").textContent = "Report copied to clipboard";
      setTimeout(() => {
        if (state.analysis) {
          $("toolbar-meta").textContent = "";
        }
      }, 2200);
    } catch (error) {
      showError(error.message);
    }
  });

  $("marker-new").addEventListener("click", generateMarker);
  $("welcome-mark").addEventListener("click", generateMarker);
  $("marker-find").addEventListener("click", findMarker);
  $("marker-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter") findMarker();
  });

  $("marker-status").addEventListener("click", (event) => {
    const button = event.target.closest("[data-target]");
    if (!button) return;
    const target = button.dataset.target === "first" ? state.markerMatches[0] : state.markerMatches[state.markerMatches.length - 1];
    if (target) selectRequest(target.id);
  });

  $("welcome-latest").addEventListener("click", () => {
    if (state.requests[0]) selectRequest(state.requests[0].id);
  });

  $("raw-copy").addEventListener("click", async () => {
    const raw = await ensureRaw();
    if (!(await copyText(JSON.stringify(raw, null, 2)))) showError("Clipboard unavailable");
  });

  $("raw-download").addEventListener("click", exportRequest);

  // Back/Forward restore what the user actually visited. pushState does not
  // fire hashchange, so popstate is the event to listen to.
  window.addEventListener("popstate", async () => {
    const parsed = parseHash();
    state.restoringHistory = true;
    try {
      if (parsed.requestId && parsed.requestId !== state.selectedId) {
        await selectRequest(parsed.requestId, { nodeId: parsed.nodeId, tab: parsed.tab });
      } else if (parsed.requestId && parsed.nodeId && parsed.nodeId !== state.selectedNode) {
        await openNode(parsed.nodeId, { switchTab: false });
      } else if (parsed.requestId && !parsed.nodeId && state.selectedNode) {
        // Back to the request root: clear the selection instead of leaving the
        // previous node on screen while the URL says otherwise.
        state.selectedNode = "";
        renderTree();
        $("detail").hidden = true;
        $("detail-empty").hidden = false;
      } else if (parsed.requestId && parsed.tab && parsed.tab !== state.tab) {
        setTab(parsed.tab, { syncHash: false });
      }
    } finally {
      state.restoringHistory = false;
    }
  });
}

async function generateMarker() {
  try {
    const payload = await api("api/marker");
    state.marker = payload.marker;
    $("marker-input").value = payload.marker;
    $("marker-status").textContent = "已生成，粘贴到 prompt 或让工具输出包含它";
    await copyText(payload.marker);
    if (state.selectedId) selectRequest(state.selectedId, { nodeId: state.selectedNode, tab: state.tab });
  } catch (error) {
    showError(error.message);
  }
}

async function findMarker() {
  const marker = $("marker-input").value.trim();
  if (!marker) {
    $("marker-status").textContent = "先输入或生成一个标记";
    return;
  }
  $("marker-status").textContent = "Searching…";
  try {
    const payload = await api("api/find", { marker, since_minutes: 180 });
    state.marker = marker;
    const matches = payload.matches || [];
    if (!matches.length) {
      $("marker-status").textContent = "最近 3 小时内没有命中";
      return;
    }
    state.markerMatches = matches;
    const label = matches.length >= 50 ? "50+ 条命中" : `${matches.length} 条命中`;
    $("marker-status").innerHTML = `${label} · <button type="button" class="marker-target" data-target="first">first</button> / <button type="button" class="marker-target" data-target="latest">latest</button>`;
    const target = payload.latest || matches[0];
    await selectRequest(target.id);
  } catch (error) {
    $("marker-status").textContent = error.message;
  }
}

async function init() {
  initTheme();
  setupTooltip();
  bindEvents();
  if (DEMO) {
    // No backend to mark, locate or poll against: the demo is a fixed corpus.
    document.body.classList.add("demo-mode");
    const markerBox = $("marker-box");
    if (markerBox) markerBox.hidden = true;
    const welcomeMark = $("welcome-mark");
    if (welcomeMark) welcomeMark.hidden = true;
    const badge = $("mode-badge");
    if (badge) badge.textContent = "DEMO · SYNTHETIC";
    const auto = $("auto-refresh");
    if (auto) auto.closest(".toggle").hidden = true;
    const label = $("source-label");
    if (label) label.textContent = "Synthetic corpus";
    const note = $("source-note");
    if (note) note.textContent = "no captured data";
    const status = $("list-status");
    if (status) status.textContent = "demo corpus · synthetic";
  }
  try {
    if (localStorage.getItem("ctxlens.treeHidden") === "1") {
      document.querySelector(".layers-layout").classList.add("tree-hidden");
      $("tree-hide").textContent = "Show tree";
    }
  } catch {
    /* storage unavailable */
  }
  await loadRequests();
  const parsed = parseHash();
  if (parsed.requestId) {
    state.restoringHistory = true;
    try {
      await selectRequest(parsed.requestId, { nodeId: parsed.nodeId, tab: parsed.tab });
    } finally {
      state.restoringHistory = false;
    }
  } else if (DEMO && state.requests.length) {
    // A demo that opens on an empty canvas shows nothing; open the first
    // request so the first screen is the thing the tool is for.
    await selectRequest(state.requests[0].id, { tab: "overview" });
  }
  window.addEventListener("resize", () => {
    if (state.tab === "layers") syncLayersHeight();
  });
  setInterval(() => {
    if (!DEMO && state.autoRefresh && !document.hidden) loadRequests({ silent: true });
  }, 15000);
}

init();
