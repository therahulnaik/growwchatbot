# Groww MF Facts Assistant

A facts-only FAQ prototype for HDFC Mutual Fund schemes, built with a
phase-wise RAG pipeline. Every answer is grounded in public Groww / SEBI /
AMFI pages and carries exactly one primary source link.

**Scope:** HDFC Mutual Fund (AMC page) + HDFC Large Cap, Flexi Cap, ELSS Tax
Saver and Mid Cap direct-growth schemes, plus public help pages for statement
downloads.

> Facts-only. No investment advice.

## What is in the box

| Phase | Module | What it produces |
| --- | --- | --- |
| 1. Data loading | `app/stage1_ingest.py` | `data/raw/*.json` (normalised page snapshots) + `data/raw/html/*.html` |
| 2. Data chunking | `app/stage2_chunk.py` | `data/chunks/chunks.json` + `summary.json` |
| 3. Data embedding | `app/stage3_embed.py` | ChromaDB collection in `data/chroma/` + `data/embeddings/*` |
| 4. Retrieval | `app/stage4_retrieve.py` | Scored chunks + per-query logs in `data/logs/retrieval/` |
| 5. Generation | `app/stage5_answer.py` | Guardrailed, cited answers + logs in `data/logs/generation/` |
| Demo UI | `app/server.py`, `static/` | Chat UI with a live pipeline inspector |
| Orchestration | `app/pipeline.py` | CLI for build / serve / stats / ask |

Every stage writes its output to disk, so the demo can show the actual data
being passed from one phase to the next instead of a black box.

## Chunking strategy

The corpus has two different shapes, so chunking is type-aware:

- **Scheme pages** → one self-contained scheme card, one atomic chunk per
  headline fact (expense ratio, exit load, minimum SIP, lock-in, riskometer,
  benchmark, AUM, fund manager, registrar, NAV, …) and heading-aware chunks for
  narrative sections.
- **AMC page** → one overview chunk, editorial sections and a compact list of
  the tracked schemes (return figures are deliberately excluded).
- **Help / blog articles** → FAQ chunks for statement-download steps.
- **Regulator pages** → heading-aware sliding windows.

Narrative windows are sentence-aware (`chunking.section_max_chars`,
`chunking.section_overlap_chars`), so no chunk starts mid-word.

## Configuration

All knobs live in `config.yaml`:

- `ingest.sources` – page list and extractor type
- `chunking.*` – sizes, overlap, minimum length
- `embedding.model` – default `sentence-transformers/all-MiniLM-L6-v2`
- `vector_db.*` – ChromaDB path, collection and distance
- `retrieval.*` – top-k, score threshold, scheme boost
- `llm.*` – Groq provider, model env var, temperature, max tokens
- `guardrails.*` – sentence limit, refusal keywords, PII regexes, educational links

Secrets stay in `.env` (not committed). Copy `.env.example` and add your key:

```env
GROQ_API_KEY=...
GROQ_MODEL=qwen/qwen3.8-27b
```

## Setup

Requires Python 3.10+ (tested on 3.14). Embeddings run on CPU through
ChromaDB's ONNX MiniLM function; no PyTorch, CUDA or GPU packages are needed
(peak memory is ~250 MB during a query).

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Build the pipeline (fetch → chunk → embed). The first run downloads the
MiniLM model (~90 MB):

```powershell
.\.venv\Scripts\python.exe -m app.pipeline build
```

Run the web demo:

```powershell
.\.venv\Scripts\python.exe -m app.pipeline serve
```

Open <http://127.0.0.1:8000>.

Other CLI commands:

```powershell
python -m app.pipeline stats
python -m app.pipeline ask "What is the exit load of HDFC Mid Cap Fund?"
```

Re-running `build` refreshes the source snapshots, chunks and vectors.

## Demo UI

- **Ask** – welcome line, three example questions, answer card with one source
  link, `Last updated from sources:` date, and a live trace of all five stages.
- **Pipeline** – counts per stage, raw document snapshots, chunk explorer,
  embedding samples, retrieval and LLM configuration, recent logs.
- **Sources** – the 20 URLs used, marked as ingested or reference-only.

## Guardrails

Deterministic checks run **before** the LLM:

- **PII** – PAN, Aadhaar, phone, email and OTP patterns trigger a refusal. The
  request is not stored or sent to the model.
- **Advice / portfolio questions** – "should I buy/sell", "best fund",
  "portfolio", etc. get a polite refusal plus an educational Groww link.
- **Performance questions** – return/CAGR questions are refused with a link to
  the official HDFC factsheet; no return figures are computed or compared.
- **Out of scope** – if the best retrieved chunk is below the similarity
  threshold, or the question names a non-HDFC fund house, the assistant refuses
  and lists the covered schemes.

Answers are capped at three sentences. The primary citation is chosen by
overlap between the generated answer and the retrieved chunks, so the link
matches the facts actually stated. If the Groq call fails or returns
`NOT_IN_CONTEXT`, a deterministic extractive answer is used.

## API

| Method | Endpoint | Purpose |
| --- | --- | --- |
| POST | `/api/ask` | `{ "question": "..." }` → answer + full stage trace |
| GET | `/api/overview` | Corpus, chunk, embedding and config summary |
| GET | `/api/raw/{doc_id}` | Normalised stage-1 JSON |
| GET | `/api/chunks?doc_id=...` | Stage-2 chunks |
| GET | `/api/embeddings?limit=5` | Stage-3 vector previews |
| GET | `/api/sources` | `docs/SOURCES.csv` |
| GET | `/api/logs` | Recent generation logs |
| GET | `/api/health` | Build / key status |
| GET | `/health` | Same payload as `/api/health`, for Cloud Run checks |

### Reverse proxy prefix

The UI uses relative asset paths and a URL helper in `static/app.js` that
detects the mounted prefix. The same build works at `http://127.0.0.1:8000/`
and at `https://<domain>/apps/groww-assistant/` when the Worker strips that
prefix before forwarding to FastAPI. Endpoint names and response formats are
unchanged, and no redirects to a public Cloud Run URL are generated.

Optionally set `APP_PROXY_SECRET` in `.env`. When it is non-empty, every route
except `/health` requires the matching `X-Portfolio-Proxy-Secret` header; the
Worker must send it. Leave it empty for local development.

## Container / Cloud Run

The image uses Python 3.12 slim, ONNX MiniLM with a prebaked model cache (no
PyTorch/CUDA), and prebuilt Chroma/chunk/raw artifacts. Peak runtime memory is
about 250 MB, so it fits a 512 MB Render instance. It starts Uvicorn directly
on `0.0.0.0` and reads the port from `PORT` (default 8080).

Build and smoke-test locally:

```powershell
docker build -t groww-mf-facts .
docker run --rm -p 8080:8080 -e PORT=8080 groww-mf-facts
```

Deploy from source (no secret is baked into the image):

```bash
gcloud run deploy groww-mf-facts \
  --source . \
  --region us-central1 \
  --platform managed \
  --allow-unauthenticated \
  --port 8080 \
  --memory 2Gi \
  --set-secrets GROQ_API_KEY=groww-groq-key:latest
```

`groww-groq-key` must already exist in Secret Manager. If `APP_PROXY_SECRET` is
also configured, the Worker must send `X-Portfolio-Proxy-Secret`; `/health`
stays public for Cloud Run checks.

## Deliverables

- Working prototype: this app (`python -m app.pipeline serve`).
- Source list: [`docs/SOURCES.csv`](docs/SOURCES.csv) – 20 URLs (12 ingested).
- Sample Q&A: [`docs/sample_qa.md`](docs/sample_qa.md).
- Disclaimer snippet: [`docs/DISCLAIMER.md`](docs/DISCLAIMER.md).
- README: this file.

## Known limits

- Only four HDFC schemes are covered; the AMC page is used for fund-house facts.
- Values are point-in-time snapshots (see `Last updated from sources:`).
- HDFC AMC pages block automated fetches (HTTP 403), so they are cited as
  official references rather than ingested.
- The demo keeps no user accounts and stores no personal data. Questions that
  contain PII are rejected without logging the input.
- `.env` in this copy contains the placeholder `your_groq_api_key_here`. Add
  your own `GROQ_API_KEY` and restart the server; until then answers use the
  extractive fallback. Never commit `.env`.

## Disclaimer snippet

> Facts-only. No investment advice. Answers are limited to factual details of
> the HDFC schemes covered by this demo and are sourced from public pages.
