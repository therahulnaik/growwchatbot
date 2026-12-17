const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

const EXAMPLES = [
  "What is the expense ratio of HDFC Flexi Cap Fund?",
  "What is the lock-in period for HDFC ELSS Tax Saver Fund?",
  "How do I download my capital-gains statement?",
];

const state = { overview: null, lastQuestion: null };

/* --------------------------- proxy-aware URLs ---------------------------
 * In production a Cloudflare Worker serves this app at
 * /apps/groww-assistant/ and strips that prefix before forwarding to
 * FastAPI. Derive the prefix from the script URL so the same files work when
 * FastAPI serves them directly at / during local development.
 */
const KNOWN_PROXY_PREFIX = "/apps/groww-assistant";

function detectAppBase() {
  const script = document.currentScript;
  if (script && script.src) {
    const marker = "/static/app.js";
    const scriptPath = new URL(script.src, window.location.href).pathname;
    if (scriptPath.endsWith(marker)) {
      return scriptPath.slice(0, -marker.length) || "";
    }
  }
  const path = window.location.pathname.replace(/\/+$/, "") || "/";
  if (path === KNOWN_PROXY_PREFIX || path.startsWith(`${KNOWN_PROXY_PREFIX}/`)) {
    return KNOWN_PROXY_PREFIX;
  }
  return "";
}

const APP_BASE = detectAppBase();

function appUrl(path) {
  const raw = String(path ?? "");
  // Never rewrite external links or protocol-relative URLs.
  if (/^[a-z][a-z\d+.-]*:/i.test(raw) || raw.startsWith("//")) return raw;
  if (!raw.startsWith("/")) return `${APP_BASE}${APP_BASE ? "/" : ""}${raw}`;
  return `${APP_BASE}${raw}`;
}

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

async function api(path, options = {}) {
  const response = await fetch(appUrl(path), {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
  return data;
}

function badge(text, tone = "green") {
  return `<span class="badge ${tone}">${esc(text)}</span>`;
}

/* --------------------------- theme & tabs --------------------------- */
const VIEW_COPY = {
  chat: ["Ask the facts desk", "Grounded answers from the loaded HDFC scheme pages."],
  pipeline: ["Pipeline inspector", "See how sources become chunks, vectors and answers."],
  sources: ["Source registry", "Configured public pages and their role in this demo."],
};

function applyThemeLabel(theme) {
  const button = $("#theme-toggle");
  if (!button) return;
  const next = theme === "dark" ? "light" : "dark";
  button.setAttribute("aria-label", `Switch to ${next} theme`);
  button.setAttribute("aria-pressed", String(theme === "dark"));
  button.title = `Switch to ${next} theme`;
}

function initTheme() {
  applyThemeLabel(document.documentElement.getAttribute("data-theme") || "light");
  $("#theme-toggle").addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    try { localStorage.setItem("groww-theme", next); } catch (error) { /* storage optional */ }
    applyThemeLabel(next);
  });
}

function initTabs() {
  $$("nav.tabs button").forEach((button) => {
    button.addEventListener("click", () => {
      $$("nav.tabs button").forEach((item) => item.classList.toggle("active", item === button));
      $$(".view").forEach((view) => view.classList.add("hidden"));
      $(`#view-${button.dataset.view}`).classList.remove("hidden");
      const copy = VIEW_COPY[button.dataset.view] || VIEW_COPY.chat;
      $("#view-title").textContent = copy[0];
      $("#view-subtitle").textContent = copy[1];
    });
  });
}

/* ------------------------------- chat ------------------------------- */
function initExamples() {
  const wrap = $("#examples");
  wrap.innerHTML = EXAMPLES.map(
    (question) => `<button type="button" data-question="${esc(question)}">${esc(question)}</button>`
  ).join("");
  wrap.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-question]");
    if (!button) return;
    $("#question").value = button.dataset.question;
    $("#ask-form").requestSubmit();
  });
}

function scrollChat() {
  const conversation = $("#conversation");
  conversation.scrollTop = conversation.scrollHeight;
}

function renderAnswer(payload) {
  const answer = payload.answer;
  const refused = payload.guardrail?.decision === "refuse";
  const tone = refused ? "amber" : "green";
  const label = refused ? `Refused · ${payload.guardrail.category}` : `Answer · ${answer.mode}`;
  const source = answer.primary_source;
  $("#answer").innerHTML = `
    <div class="answer ${refused ? "refused" : ""}">
      <span class="label">${esc(label)}</span>
      <p class="text">${esc(answer.text)}</p>
      <div class="source-line">
        ${badge(source.url.includes("hdfcfund.com") ? "Official AMC" : "Public source", "blue")}
        <strong>Source:</strong>
        <a href="${esc(source.url)}" target="_blank" rel="noopener noreferrer">${esc(source.title || source.url)} →</a>
      </div>
      <div class="updated">Last updated from sources: ${esc(answer.last_updated)} · ${answer.sentences} sentence(s) · mode: ${esc(answer.mode)}</div>
    </div>`;
  $("#mode-badge").textContent = refused ? "Guardrail" : answer.mode.toUpperCase();
  $("#mode-badge").className = `badge ${tone}`;
  scrollChat();
}

function renderTrace(payload) {
  const answer = payload.answer;
  const guard = payload.guardrail || {};
  const retrieval = payload.retrieval;
  const generation = payload.generation || {};
  $("#trace-empty").classList.add("hidden");
  const body = $("#trace-body");
  body.classList.remove("hidden");

  const guardHtml = `
    <dl class="kv">
      <dt>Decision</dt><dd>${badge(guard.decision || "-", guard.decision === "refuse" ? "amber" : "green")}</dd>
      <dt>Category</dt><dd>${esc(guard.category || "-")}</dd>
      <dt>Matched</dt><dd>${esc(guard.matched ?? "-")}</dd>
    </dl>`;

  const usedSources = retrieval?.results
    ? Array.from(new Map(retrieval.results.map((item) => [item.source_url, item])).values())
    : [];
  const sourcesHtml = usedSources.length
    ? `<table><thead><tr><th>Source</th><th>Type</th><th>Fetched</th></tr></thead><tbody>${usedSources
        .map(
          (item) => `<tr><td><a href="${esc(item.source_url)}" target="_blank" rel="noopener noreferrer">${esc(
            item.source_title
          )}</a></td><td>${esc(item.chunk_type)}</td><td>${esc(item.fetched_date)}</td></tr>`
        )
        .join("")}</tbody></table>`
    : `<p class="muted">No retrieval performed (guardrail refusal).</p>`;

  const chunksHtml = retrieval?.results?.length
    ? `<table><thead><tr><th>Rank</th><th>Chunk</th><th>Scheme / heading</th><th>Chars</th></tr></thead><tbody>${retrieval.results
        .map(
          (item, index) => `<tr>
            <td>${index + 1}</td>
            <td><span class="badge blue">${esc(item.chunk_type)}</span><span class="chunk-text">${esc(item.text)}</span></td>
            <td>${esc(item.scheme_name || "-")}<br><span class="muted">${esc(item.heading || "-")}</span></td>
            <td>${esc(item.char_count)}</td>
          </tr>`
        )
        .join("")}</tbody></table>`
    : `<p class="muted">No chunks retrieved.</p>`;

  const embeddingHtml = retrieval
    ? `<dl class="kv">
        <dt>Model</dt><dd>${esc(retrieval.embedding_model)}</dd>
        <dt>Collection size</dt><dd>${esc(retrieval.collection_count)} vectors</dd>
        <dt>Query vector (first 8 dims)</dt><dd>[${retrieval.query_embedding_preview.map((value) => esc(value)).join(", ")}]</dd>
        <dt>Elapsed</dt><dd>${esc(retrieval.elapsed_ms)} ms</dd>
      </dl>`
    : `<p class="muted">No query embedding for this request.</p>`;

  const retrievalHtml = retrieval
    ? `<dl class="kv">
        <dt>Best score / threshold</dt><dd><span class="score">${esc(retrieval.best_score)}</span> / ${esc(retrieval.threshold)}</dd>
        <dt>Top-k</dt><dd>${esc(retrieval.top_k)}</dd>
        <dt>Hints</dt><dd>scheme=${esc(retrieval.hints?.scheme || "-")}, fact=${esc(retrieval.hints?.fact || "-")}, amc_scope=${esc(retrieval.hints?.amc_scope ?? false)}</dd>
        <dt>Log</dt><dd>${esc(retrieval.log_id || "not persisted")}</dd>
      </dl>${chunksHtml}`
    : `<p class="muted">No retrieval.</p>`;

  const generationHtml = `
    <dl class="kv">
      <dt>Mode</dt><dd>${esc(answer.mode)}</dd>
      <dt>Model</dt><dd>${esc(generation.model || "-")}</dd>
      <dt>Fallback</dt><dd>${esc(generation.fallback ?? false)}</dd>
      <dt>Latency</dt><dd>${esc(generation.usage?.latency_ms ?? "-")} ms</dd>
      <dt>Error</dt><dd>${esc(generation.error || "-")}</dd>
      <dt>Log</dt><dd>${esc(payload.log_id || "-")}</dd>
    </dl>
    ${generation.prompt ? `<p class="muted" style="margin:10px 0 4px">Prompt sent to the model</p><pre>${esc(generation.prompt)}</pre>` : ""}
    ${generation.raw_response ? `<p class="muted" style="margin:10px 0 4px">Raw model output</p><pre>${esc(generation.raw_response)}</pre>` : ""}`;

  body.innerHTML = `
    <details class="trace" open><summary>Guardrails (before retrieval)</summary><div class="trace-body">${guardHtml}</div></details>
    <details class="trace"><summary>1 · Data loading — sources used</summary><div class="trace-body">${sourcesHtml}</div></details>
    <details class="trace"><summary>2 · Chunking — retrieved chunks</summary><div class="trace-body">${chunksHtml}</div></details>
    <details class="trace"><summary>3 · Embedding — query vector</summary><div class="trace-body">${embeddingHtml}</div></details>
    <details class="trace"><summary>4 · Retrieval — similarity scores</summary><div class="trace-body">${retrievalHtml}</div></details>
    <details class="trace"><summary>5 · Generation — prompt &amp; output</summary><div class="trace-body">${generationHtml}</div></details>`;
}

function archivePreviousTurn(question) {
  const answer = $("#answer");
  if (state.lastQuestion && answer.innerHTML.trim()) {
    $("#history").insertAdjacentHTML(
      "beforeend",
      `<div class="msg user"><div class="avatar">U</div><div class="bubble">${esc(state.lastQuestion)}</div></div>
       <div class="msg assistant"><div class="avatar">G</div><div class="msg-body">${answer.innerHTML}</div></div>`
    );
    answer.innerHTML = "";
  }
  state.lastQuestion = question;
  $("#chat-empty").classList.add("hidden");
  $("#answer-row").classList.remove("is-empty");
  $("#history").insertAdjacentHTML(
    "beforeend",
    `<div class="msg user"><div class="avatar">U</div><div class="bubble">${esc(question)}</div></div>`
  );
  answer.innerHTML = `<div class="answer"><span class="label">Working…</span><div class="typing"><i></i><i></i><i></i></div></div>`;
  scrollChat();
}

async function ask(question) {
  const button = $("#ask-button");
  const label = button.querySelector("span");
  archivePreviousTurn(question);
  button.disabled = true;
  label.textContent = "Thinking…";
  try {
    const payload = await api("/api/ask", {
      method: "POST",
      body: JSON.stringify({ question }),
    });
    renderAnswer(payload);
    renderTrace(payload);
  } catch (error) {
    $("#answer").innerHTML = `<div class="answer error"><span class="label">Error</span><p class="text">${esc(
      error.message
    )}</p></div>`;
    scrollChat();
  } finally {
    button.disabled = false;
    label.textContent = "Ask";
  }
}

function clearChat() {
  $("#history").innerHTML = "";
  $("#answer").innerHTML = "";
  $("#answer-row").classList.add("is-empty");
  $("#chat-empty").classList.remove("hidden");
  $("#trace-body").innerHTML = "";
  $("#trace-body").classList.add("hidden");
  $("#trace-empty").classList.remove("hidden");
  $("#mode-badge").textContent = "RAG";
  $("#mode-badge").className = "badge blue";
  state.lastQuestion = null;
  $("#question").value = "";
  $("#question").focus();
}

function initAsk() {
  $("#ask-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const question = $("#question").value.trim();
    if (question) ask(question);
  });
  $("#clear-chat").addEventListener("click", clearChat);
}

/* ----------------------------- pipeline ----------------------------- */
function renderCounts(overview) {
  const counts = overview.counts;
  $("#counts").innerHTML = [
    [counts.sources, "public pages loaded"],
    [counts.chunks, "chunks created"],
    [counts.vectors, "vectors in ChromaDB"],
    [counts.dimension || "-", "embedding dimensions"],
  ]
    .map(([value, label]) => `<div class="count"><b>${esc(value)}</b><span>${esc(label)}</span></div>`)
    .join("");
}

function renderDocuments(overview) {
  const table = $("#doc-table");
  table.innerHTML = overview.documents
    .map(
      (doc) => `<div class="doc-row">
        <div><strong>${esc(doc.title)}</strong><br><a href="${esc(doc.url)}" target="_blank" rel="noopener">${esc(
        doc.url
      )}</a></div>
        <div style="text-align:right;white-space:nowrap">
          <span class="badge blue">${esc(doc.type)}</span><br>
          <span class="muted">${esc(doc.sections)} sections · ${esc(doc.facts)} facts</span><br>
          <button class="ghost" type="button" data-doc="${esc(doc.doc_id)}">view JSON</button>
        </div>
      </div>`
    )
    .join("");

  table.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-doc]");
    if (!button) return;
    const preview = $("#raw-preview");
    try {
      const doc = await api(`/api/raw/${encodeURIComponent(button.dataset.doc)}`);
      preview.textContent = JSON.stringify(doc, null, 2);
      preview.classList.remove("hidden");
    } catch (error) {
      preview.textContent = error.message;
      preview.classList.remove("hidden");
    }
  });
}

function renderChunkSummary(overview) {
  const chunking = overview.chunking || {};
  const types = Object.entries(chunking.by_type || {})
    .map(([key, value]) => `${key}: ${value}`)
    .join(", ");
  $("#chunk-summary").innerHTML = `
    <dt>Total chunks</dt><dd>${esc(chunking.total_chunks ?? 0)}</dd>
    <dt>Average size</dt><dd>${esc(chunking.avg_chars ?? 0)} chars</dd>
    <dt>By type</dt><dd>${esc(types || "-")}</dd>
    <dt>Artefact</dt><dd>${esc(chunking.file || "data/chunks/chunks.json")}</dd>`;
  $("#chunk-badge").textContent = `${esc(chunking.total_chunks ?? 0)} chunks`;
}

function renderEmbedding(overview) {
  const embedding = overview.embedding || {};
  $("#embed-summary").innerHTML = `
    <dt>Model</dt><dd>${esc(embedding.model || "-")}</dd>
    <dt>Dimension</dt><dd>${esc(embedding.dimension || "-")}</dd>
    <dt>Normalized</dt><dd>${esc(embedding.normalized ?? "-")}</dd>
    <dt>Collection</dt><dd>${esc(embedding.vector_db?.collection || "-")}</dd>
    <dt>Store</dt><dd>${esc(embedding.vector_db?.persist_dir || "-")}</dd>`;
  $("#embed-badge").textContent = `${esc(embedding.dimension || "-")} dims`;

  api("/api/embeddings?limit=2")
    .then((data) => {
      $("#embed-samples").innerHTML = (data.samples || [])
        .map(
          (sample) => `<details class="trace"><summary>${esc(sample.chunk_id)} · ${esc(sample.chunk_type)}</summary>
            <div class="trace-body"><p class="muted">${esc(sample.text)}</p>
            <pre>[${sample.vector_preview.map((value) => esc(value)).join(", ")} …] (norm ${esc(sample.norm)})</pre></div></details>`
        )
        .join("");
    })
    .catch(() => {});
}

function renderRetrievalConfig(overview) {
  const retrieval = overview.config.retrieval || {};
  $("#retrieval-summary").innerHTML = `
    <dt>Top-k</dt><dd>${esc(retrieval.top_k)}</dd>
    <dt>Score threshold</dt><dd>${esc(retrieval.score_threshold)}</dd>
    <dt>Scheme boost</dt><dd>${esc(retrieval.scheme_boost)}</dd>
    <dt>Embedding model</dt><dd>${esc(overview.config.embedding?.model)}</dd>
    <dt>Collection</dt><dd>${esc(overview.config.vector_db?.collection)} (${esc(overview.counts.vectors)} vectors)</dd>`;
}

function renderLlmConfig(overview) {
  const llm = overview.config.llm || {};
  $("#llm-summary").innerHTML = `
    <dt>Provider</dt><dd>${esc(llm.provider)}</dd>
    <dt>Model</dt><dd>${esc(llm.model)}</dd>
    <dt>Temperature</dt><dd>${esc(llm.temperature)}</dd>
    <dt>Max tokens</dt><dd>${esc(llm.max_tokens)}</dd>
    <dt>API key</dt><dd>${llm.api_key_configured ? badge("configured", "green") : badge("missing", "red")}</dd>`;
  $("#llm-badge").textContent = esc(llm.model || "Groq");
}

function renderLogs() {
  api("/api/logs?limit=5")
    .then((data) => {
      if (!data.logs.length) return;
      $("#log-table").innerHTML = `<table><thead><tr><th>Question</th><th>Mode</th><th>Source</th></tr></thead><tbody>${data.logs
        .map(
          (log) => `<tr><td>${esc(log.question)}</td><td>${badge(log.mode || "-", log.mode === "guardrail" ? "amber" : "green")}</td>
            <td><a href="${esc(log.source || "#")}" target="_blank" rel="noopener">link</a></td></tr>`
        )
        .join("")}</tbody></table>`;
    })
    .catch(() => {});
}

function initChunkExplorer(overview) {
  const select = $("#chunk-doc");
  select.innerHTML = overview.documents
    .map((doc) => `<option value="${esc(doc.doc_id)}">${esc(doc.title)}</option>`)
    .join("");
  const load = async () => {
    const docId = select.value;
    try {
      const data = await api(`/api/chunks?doc_id=${encodeURIComponent(docId)}&limit=60`);
      $("#chunk-count").textContent = `${data.total} chunks in this document`;
      $("#chunk-table").innerHTML = `<table><thead><tr><th>#</th><th>Type</th><th>Heading</th><th>Chunk</th></tr></thead><tbody>${data.chunks
        .map(
          (chunk) => `<tr><td>${esc(chunk.order)}</td><td>${badge(chunk.chunk_type, "blue")}</td>
            <td>${esc(chunk.heading || "-")}</td><td>${esc(chunk.text)}</td></tr>`
        )
        .join("")}</tbody></table>`;
    } catch (error) {
      $("#chunk-table").innerHTML = `<p class="muted">${esc(error.message)}</p>`;
    }
  };
  select.addEventListener("change", load);
  load();
}

/* ------------------------------ sources ----------------------------- */
function renderSources(overview) {
  const rows = (overview.sources || [])
    .map(
      (source) => `<tr>
        <td>${esc(source["#"] || source.id || "")}</td>
        <td>${esc(source.publisher)}</td>
        <td>${esc(source.source_type)}</td>
        <td><a href="${esc(source.url)}" target="_blank" rel="noopener">${esc(source.title)}</a><br><span class="muted">${esc(
        source.url
      )}</span></td>
        <td>${esc(source.used_for)}</td>
        <td>${source.ingested === "yes" ? badge("ingested", "green") : badge("reference", "blue")}</td>
      </tr>`
    )
    .join("");
  $("#source-table").innerHTML = `<table><thead><tr><th>#</th><th>Publisher</th><th>Type</th><th>Source</th><th>Used for</th><th>Status</th></tr></thead><tbody>${rows}</tbody></table>`;
}

/* ------------------------------- boot ------------------------------- */
async function boot() {
  initTheme();
  initTabs();
  initExamples();
  initAsk();
  try {
    const overview = await api("/api/overview");
    state.overview = overview;
    renderCounts(overview);
    renderDocuments(overview);
    renderChunkSummary(overview);
    renderEmbedding(overview);
    renderRetrievalConfig(overview);
    renderLlmConfig(overview);
    renderLogs();
    initChunkExplorer(overview);
    renderSources(overview);
  } catch (error) {
    console.error(error);
  }
}

boot();
