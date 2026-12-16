# Architecture

## Groww Mutual Fund Facts Assistant

This document describes how the system in [PRD.md](PRD.md) is built. It is a local, single-process prototype: a phase-wise RAG pipeline with an inspectable artifact at every stage, a small web UI, and a citation-safe answer path.

| | |
|---|---|
| Style | Modular monolith. One Python process, files on disk, no separate services. |
| Entry points | `python -m app.pipeline` for build and one-shot questions. FastAPI for the UI. |
| Configuration | `config.yaml` for behaviour. `.env` for `GROQ_API_KEY` and `GROQ_MODEL`. |
| Corpus | Public Groww, SEBI, and AMFI pages listed in `config.yaml`. |

## 1. System context

The assistant sits between a person asking a scheme question and a fixed set of public pages. It never logs into Groww, never calls a brokerage API, and never computes returns.

```mermaid
flowchart LR
  user[Retail user or support teammate]
  ui[Browser UI]
  api[FastAPI app]
  pages[Public Groww, SEBI, and AMFI pages]
  groq[Groq chat API]
  disk[Local data directory and Chroma]

  user --> ui --> api
  api --> disk
  api --> groq
  pages -.->|fetched only during build| disk
```

Two runtimes share the same modules:

| Runtime | Command | What it does |
|---|---|---|
| Build | `python -m app.pipeline build` | Load, chunk, embed. Writes stage artifacts and replaces the Chroma collection. |
| Ask | UI `POST /api/ask`, or `python -m app.pipeline ask "..."` | Classify, retrieve, generate. Reads the collection built earlier. |
| Inspect | Pipeline tab in the UI | Reads the stage files. Does not recompute them. |

`python -m app.pipeline serve` starts uvicorn on `app.host` and `app.port` (default `127.0.0.1:8000`).

## 2. Component map

```text
config.yaml / .env
        │
        ▼
   app/config.py          load once, dotted get(), env()
        │
        ├── app/stage1_ingest.py     public pages → data/raw/
        ├── app/stage2_chunk.py      raw JSON → data/chunks/
        ├── app/stage3_embed.py      chunks → data/embeddings/ + Chroma
        ├── app/stage4_retrieve.py   question → ranked chunks
        ├── app/stage5_answer.py     guardrails + Groq or extractive answer
        │
        ├── app/pipeline.py          CLI: build | ingest | chunk | embed | ask | serve | stats
        └── app/server.py            HTTP API + static/index.html
```

| Module | Responsibility | Reads | Writes |
|---|---|---|---|
| `app/config.py` | Single config and path helper | `config.yaml`, `.env` | Nothing |
| `app/stage1_ingest.py` | Fetch allow-listed URLs and normalise by page type | `ingest.*` | `data/raw/` |
| `app/stage2_chunk.py` | Type-aware chunks | `data/raw/index.json`, `chunking.*` | `data/chunks/` |
| `app/stage3_embed.py` | Embed with MiniLM and replace the collection | `data/chunks/chunks.json`, `embedding.*`, `vector_db.*` | `data/embeddings/`, Chroma |
| `app/stage4_retrieve.py` | Embed the query with the same model, search, re-rank | Chroma, `retrieval.*` | `data/logs/retrieval/` |
| `app/stage5_answer.py` | Refuse or answer, attach one primary citation | Retrieval result, `llm.*`, `guardrails.*` | `data/logs/generation/` |
| `app/server.py` | UI, ask API, stage inspector | Stage artifacts | Nothing of its own |
| `static/` | Welcome line, example questions, disclaimer, pipeline trace | `/api/*` | Nothing |

Each stage exposes `run()` and can be executed on its own. `app/pipeline.py` calls them in order and records status in `data/pipeline_state.json`.

## 3. Build path

Build is offline relative to the chat. A question never triggers a page fetch.

```mermaid
flowchart TD
  cfg[config.yaml ingest.sources]
  s1[Stage 1 Load]
  raw[data/raw/id.json and raw/html]
  s2[Stage 2 Chunk]
  chunks[data/chunks/chunks.json]
  s3[Stage 3 Embed]
  emb[data/embeddings]
  chroma[(Chroma collection)]

  cfg --> s1 --> raw --> s2 --> chunks --> s3
  s3 --> emb
  s3 --> chroma
```

### 3.1 Load

`stage1_ingest.run()` walks `ingest.sources` and ignores every other URL. For each source it fetches with the configured user agent, timeout, and retries, waits `delay_seconds`, and dispatches on `type`:

| `type` | Extractor | What is kept |
|---|---|---|
| `scheme_page` | `extract_scheme` | Named facts (expense ratio, exit load, minimum SIP, lock-in, riskometer, benchmark) plus page sections |
| `amc_page` | `extract_amc` | AMC overview and one record per fund category |
| `help_faq` | `extract_help` | Help article used for statement questions |
| `blog` | `extract_blog` | Long-form official article, sectioned |
| `generic` | `extract_generic` | SEBI and AMFI pages |

A successful page becomes `data/raw/<id>.json` (URL, type, title, fetch time, facts, sections, content hash) and, when `save_raw_html` is true, `data/raw/html/<id>.html`. `data/raw/index.json` lists documents and failures. A failed fetch is recorded and skipped. The pipeline does not invent a page.

### 3.2 Chunk

`stage2_chunk.run()` reads the raw index and branches on document type. One window size is not applied to every page.

| Input | Chunks produced |
|---|---|
| Scheme facts | One atomic chunk per fact field. The fact text is never split. |
| Scheme card | One self-contained chunk repeating the headline facts, so a broad scheme question still hits the scheme. |
| AMC page | One overview chunk plus one chunk per category. |
| Help, blog, and generic sections | Heading-aware windows bounded by `section_max_chars`, `section_overlap_chars`, and `section_min_chars`. |

Every chunk carries `chunk_id`, `doc_id`, `source_url`, `source_type`, `chunk_type`, `fact_key` when the chunk is a fact, `scheme_slug` when known, text, and `fetched_date`. Those fields are what retrieval boosts on later. Outputs are `data/chunks/chunks.json` and `data/chunks/summary.json`.

### 3.3 Embed and index

`stage3_embed.run()` loads `chunks.json` and encodes with the configured MiniLM model (`sentence-transformers/all-MiniLM-L6-v2` unless `embedding.model` changes) through ChromaDB's ONNX embedding function. It produces the same 384-dimensional vectors as Sentence-Transformers without importing PyTorch. L2 normalisation comes from `embedding.normalize`.

Vectors are stored twice:

1. Inspectable files: `data/embeddings/vectors.npy`, `chunk_ids.json`, `embeddings.jsonl` (id, type, text preview, first eight dimensions), and `manifest.json`.
2. Chroma persistent collection at `vector_db.persist_dir`, default `data/chroma`, collection `groww_mf_facts`, space `cosine`.

Re-running embed deletes that collection and creates it again, so a new corpus cannot mix with stale chunks. Chunk metadata copied into Chroma is scalar only: ids, URL, scheme, fact key, chunk type, fetch date. The embedding text is the chunk text.

## 4. Ask path

```mermaid
flowchart TD
  q[Question]
  cls{classify}
  pii[Refuse PII. Do not keep the identifier.]
  search[Stage 4 search]
  policy{advisory, performance, or low score?}
  refuse[Templated refusal plus one official link]
  prompt[Prompt from retrieved chunks only]
  llm{Groq available?}
  groq[Groq completion]
  extract[Extractive answer from the top fact chunk]
  cite[One primary citation and last-updated line]
  log[data/logs/generation]

  q --> cls
  cls -->|PII| pii --> log
  cls -->|otherwise| search --> policy
  policy -->|yes| refuse --> log
  policy -->|factual and above threshold| prompt --> llm
  llm -->|yes| groq --> cite --> log
  llm -->|missing key, error, or NOT_IN_CONTEXT| extract --> cite --> log
```

`stage5_answer.answer_question()` is the only function the UI and the CLI call.

### 4.1 Guardrails before generation

`classify()` runs on the raw question using `guardrails.pii_patterns`, `advisory_keywords`, and `performance_keywords`.

| Class | Retrieval | Answer | Link |
|---|---|---|---|
| PII | Skipped. The stored question is replaced with a redaction marker. | Polite refusal. The identifier is not echoed. | `guardrails.educational_link` |
| Advisory or portfolio | Still run, so the demo trace can show what would have been retrieved. The model is not called. | Facts-only refusal. | Educational link |
| Performance or returns | Same as advisory. No returns are computed. | Refusal of the calculation. | `guardrails.factsheet_link` |
| Best score below `retrieval.score_threshold` | Run | Out-of-scope refusal naming the four HDFC schemes. | Educational link |
| Factual and in range | Run | Generated or extractive answer | URL of the chunk chosen as the primary source |

Refusal copy is fixed in code, capped by `guardrails.max_answer_sentences` (3). The model is not asked to invent a refusal.

### 4.2 Retrieval

`stage4_retrieve.search()` uses the same embedding model and the same Chroma collection as stage 3. A process-level cache holds the model and the client so the UI does not reload MiniLM on every question.

Steps:

1. Detect a scheme alias, a fact hint (expense ratio, exit load, SIP, lock-in, riskometer, benchmark, statement), and whether the question is about the AMC rather than one scheme.
2. Embed the question with the same normalisation setting as ingest.
3. Query Chroma for `max(top_k * 4, 10)` neighbours by cosine distance.
4. Convert distance to a similarity (`1 - distance`) and add boosts: scheme match (`retrieval.scheme_boost`), exact `fact_key`, statement chunks when the question is about a statement, AMC overview when the question is about the fund house, plus a small lexical overlap term.
5. Keep the top `retrieval.top_k` after the boost. Record raw score, boost, chunk id, URL, fact key, and an eight-dimension preview of the query vector.

The trace is written to `data/logs/retrieval/<timestamp>_<id>.json`. Stage 5 treats `best_score < score_threshold` as out of scope.

### 4.3 Generation and citation

The system prompt tells the model to answer only from the supplied context, stay within three sentences, quote figures as written, and return `NOT_IN_CONTEXT` when the chunks do not contain the fact. The application adds the link. The model is not given a tool.

`call_llm()` uses the Groq client. The key is `GROQ_API_KEY`. The model id is `GROQ_MODEL`, falling back to `llm.model` in config. Temperature and `max_tokens` come from `llm.*`.

If the key is missing, the call fails, the body is empty, or the model returns `NOT_IN_CONTEXT`, stage 5 builds an extractive sentence from the best matching fact chunk and sets `answer.mode` to `extractive`. A successful model answer uses mode `llm`.

The primary citation is the retrieved chunk whose text overlaps the answer the most, so the link follows the sentence that was shown. The answer payload's `primary_source` is that URL. The response also keeps up to two extra retrieved URLs for the pipeline trace. The user-facing answer contract in the PRD is one source link, and that link is `primary_source`.

`Last updated from sources` uses the cited chunk's `fetched_date`, which is the ingest time of that page.

`finalize()` writes the full payload (guardrail decision, retrieval, prompt, raw model output, mode) to `data/logs/generation/`. PII questions are stored only in redacted form.

## 5. HTTP and UI

`app/server.py` is a FastAPI app. Static files live under `static/` and are mounted at `/static`. `/` returns `static/index.html`.

| Method | Path | Role |
|---|---|---|
| `GET /` | Chat page | Welcome line, three example questions, disclaimer, answer area |
| `GET /api/health` | Liveness | Chunks present, Chroma directory present, whether a Groq key is set, active model id |
| `POST /api/ask` | Question | Body `{question, top_k?}`. `top_k` is optional and clamped to 1–10. Delegates to `answer_question`. |
| `GET /api/overview` | Pipeline tab | Counts, document index, chunk summary, embedding manifest, pipeline state, public config. The API key is not included. |
| `GET /api/raw/{doc_id}` | Stage 1 drill-down | One normalised document |
| `GET /api/chunks` | Stage 2 drill-down | Filter by `doc_id` or `chunk_type` |
| `GET /api/embeddings` | Stage 3 preview | First N lines of `embeddings.jsonl` |
| `GET /api/sources` | Source list | `docs/SOURCES.csv` |
| `GET /api/logs` | Recent answers | Generation log summaries |

The page has three views: Ask, Pipeline, and Sources. Ask shows the answer, the primary link, the last-updated line, and a trace (guardrail, retrieval scores, prompt, model output). Pipeline reads the stage files so a demo can open each artifact without a debugger.

There is no account, session store, or chat database. The only persisted questions are the local generation logs, with PII redacted.

## 6. Data layout

```text
data/
  pipeline_state.json          stage status written by app/pipeline.py
  raw/
    index.json                 documents and failures
    <source-id>.json           normalised page
    html/<source-id>.html      raw HTML when save_raw_html is true
  chunks/
    chunks.json
    summary.json
  embeddings/
    vectors.npy
    chunk_ids.json
    embeddings.jsonl           preview, not the full vector dump used at query time
    manifest.json
  chroma/                      Chroma persistent client
  logs/
    retrieval/*.json
    generation/*.json
docs/SOURCES.csv               15–25 public URLs used, shown in the Sources tab
```

Chroma is the query index. The JSON and NumPy files exist so each stage can be shown on its own. Query-time code reads Chroma, not `vectors.npy`.

## 7. Configuration boundary

Pipeline modules read settings through `config.get` and `config.env`. Changing corpus, chunk size, embedding model, collection, `top_k`, score threshold, model id, or refusal lists does not require a code edit. A corpus or embedding-model change requires a rebuild (`python -m app.pipeline build`) because those choices are baked into the collection.

| Concern | Key |
|---|---|
| Listen address | `app.host`, `app.port` |
| Disclaimer shown in the UI | `app.disclaimer` |
| Allow-listed pages | `ingest.sources` |
| Chunk windows | `chunking.section_max_chars`, `section_overlap_chars`, `section_min_chars` |
| Embedding model | `embedding.model`, `batch_size`, `device`, `normalize` |
| Index | `vector_db.persist_dir`, `collection`, `distance` |
| Search | `retrieval.top_k`, `score_threshold`, `scheme_boost` |
| Model id | `GROQ_MODEL`, else `llm.model` |
| Secret | `GROQ_API_KEY` only |
| Policy | `guardrails.*` |

`config.raw_config` is cached for the process. Restart the server after editing `config.yaml`.

## 8. Trust boundaries

| Boundary | Rule |
|---|---|
| Internet during build | Outbound HTTP only to URLs in `ingest.sources`. Failures are stored as errors, not filled in. |
| Internet during ask | Outbound only to Groq. Pages are not fetched again. |
| Secrets | API key stays in `.env`. Overview and health report only whether it is set. |
| User text | PII patterns short-circuit storage. Logs keep a redaction marker instead of the question. |
| Model output | Not trusted as a URL source. The citation is copied from ingested chunk metadata. Sentence count is enforced after the model returns. |
| Performance | The model has no calculator and no second tool. Performance questions never reach it. |

The prototype binds to localhost. It is a demo process, not a multi-tenant service.

## 9. Failure behaviour

| Failure | What the user gets |
|---|---|
| A source page fails during build | That source is listed under `failures` in `data/raw/index.json`. Other pages are kept. |
| Chunk or embed has not been run | Ask returns a short "knowledge base is not built" refusal. |
| Empty collection | Stage 4 raises, and stage 5 turns that into the same not-built refusal. |
| Groq key missing or HTTP error | Extractive answer from the top chunk, `mode: extractive`, error recorded on the generation log. |
| Model says the fact is not in the chunks | Same extractive fallback. If the chunk still lacks the fact, the answer says so and still cites the closest official page. |
| Markup change on a scheme page | The fact is absent from chunks. The assistant does not guess a number. |

## 10. What is intentionally absent

- No login, accounts, or per-user memory.
- No live NAV or returns feed, and no function that compares schemes.
- No scraper at request time, and no source outside the config list.
- No second vector database and no second embedding model on the query path.
- No background worker. Build and serve are separate commands in the same codebase.

## 11. Mapping back to the PRD

| PRD requirement | Where it lives |
|---|---|
| Facts-only answers with one source link | `stage5_answer` primary citation from chunk metadata |
| Three-sentence cap and last-updated line | `limit_sentences`, `fetched_date` on the cited chunk |
| Refuse advice, performance, and PII | `classify` plus templated `refusal` |
| Explicit stages a demo can open | `data/raw`, `data/chunks`, `data/embeddings`, Chroma, retrieval and generation logs, Pipeline tab |
| Same embedding model for ingest and query | `embedding.model` read by stage 3 and stage 4 |
| Chroma, config-driven | `vector_db.*`, collection replaced on each embed |
| Groq model id from the environment | `llm.model_env` / `GROQ_MODEL` |
| Tiny UI with disclaimer and example questions | `static/index.html` and `app.disclaimer` |
