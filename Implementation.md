# Implementation

Phase-wise build of the Groww MF Facts Assistant. Each phase reads the previous phase's files and writes its own. Settings come from `config.yaml`. The Groq key and model id come from `.env`.

Run the build with:

```text
python -m app.pipeline build
```

That runs scrape, chunk, and embed in order. Ask and the UI run only after the build.

## 1. Creating directories

`app/config.py` creates folders the first time a stage needs them. `data_dir()` makes `data/`. `ensure_dir(...)` makes the subfolder and returns it. Nothing is created by hand.

| Folder | Created by | Holds |
|---|---|---|
| `data/raw/` | Phase 1 | One JSON document per page |
| `data/raw/html/` | Phase 1 | Raw HTML, kept so extraction can be checked |
| `data/chunks/` | Phase 2 | `chunks.json` and `summary.json` |
| `data/embeddings/` | Phase 3 | Vector preview files for the demo |
| `data/chroma/` | Phase 3 | Chroma database used at query time |
| `data/logs/retrieval/` | Retrieval | One JSON file per search |
| `data/logs/generation/` | Answer | One JSON file per answer |

`data/pipeline_state.json` is written by `app/pipeline.py` after each build stage.

## 2. Scraping documents

**Module:** `app/stage1_ingest.py`  
**Command:** `python -m app.pipeline ingest`

Only URLs in `ingest.sources` are fetched. The list is the HDFC AMC page, four scheme pages, Groww help pages, one Groww guide, and SEBI and AMFI pages.

`fetch()` sends a GET with the configured user agent and timeout. It retries `ingest.retries` times, then `run()` waits `ingest.delay_seconds` before the next URL. A page that fails is stored in `data/raw/index.json` under `failures` and skipped. The text is not invented.

Groww scheme, AMC, and blog pages are Next.js pages. The scraper reads the `__NEXT_DATA__` JSON inside the HTML. Help, SEBI, and AMFI pages are read from the visible HTML after scripts, nav, and footer are removed.

What is kept from a scheme page:

- Expense ratio, exit load, minimum SIP, minimum lumpsum, lock-in, riskometer, benchmark, and the other fields in `FACT_SPECS`
- Riskometer text from the visible page (`Low` through `Very High`)
- Short sections such as investment objective, exit load, and tax

Each success writes:

- `data/raw/<id>.json` — normalised page, with `url`, `type`, `fetched_date`, `facts`, and `sections`
- `data/raw/html/<id>.html` — original HTML when `ingest.save_raw_html` is true

`fetched_date` is the date later shown as "Last updated from sources".

## 3. Loading the document

Loading is the same stage as scraping. `run()` walks `ingest.sources` and picks an extractor by `type`:

| Type | Extractor | Result |
|---|---|---|
| `scheme_page` | `extract_scheme` | Scheme record plus one fact per field |
| `amc_page` | `extract_amc` | Fund-house facts and the scheme list |
| `help_faq` | `extract_help` | The help answer, from the title down to "Was the answer helpful" |
| `blog_article` | `extract_blog` | Sections split on headings |
| `generic` | `extract_generic` | Main body of a SEBI or AMFI page |

The index of everything loaded is `data/raw/index.json`. Later stages read that index. They do not fetch the web again.

Check: `documents` plus `failures` equals the number of sources. Open one scheme JSON and confirm the expense ratio matches the saved HTML.

## 4. Chunking

**Module:** `app/stage2_chunk.py`  
**Command:** `python -m app.pipeline chunk`  
**Requires:** `data/raw/index.json`

Chunking depends on the page type. Scheme facts are never split.

| Page | Chunks |
|---|---|
| Scheme | One `scheme_card` that repeats the headline facts. One `scheme_fact` per fact, with `fact_key` set. Narrative sections split into `scheme_section` windows. |
| AMC | One `amc_overview`. One `amc_article` per editorial section. One `amc_scheme` for each of the four tracked schemes. Return figures are not copied. |
| Help | `help_faq` windows |
| Blog | `blog_section` windows |
| SEBI / AMFI | `reference` windows. The riskometer page gets a short lead-in that names the five risk levels. |

Prose is split by `window()`: pack sentences up to `chunking.section_max_chars` (700), and carry a few sentences into the next chunk up to `section_overlap_chars` (120). Decimal points are not treated as sentence ends.

Every chunk stores `chunk_id`, `source_url`, `fetched_date`, `chunk_type`, `fact_key` when it is a fact, and `scheme_slug` when the scheme is known. Retrieval uses those fields to pick the right chunk.

Near-duplicate chunks are dropped. Output is `data/chunks/chunks.json` and `data/chunks/summary.json`.

Check: each scheme has one card and one chunk per fact. A fact value is not cut across two chunks.

## 5. Embedding

**Module:** `app/stage3_embed.py`  
**Command:** `python -m app.pipeline embed`  
**Requires:** `data/chunks/chunks.json`

1. Load `embedding.model` (`sentence-transformers/all-MiniLM-L6-v2`) and `normalize`. Encoding uses ChromaDB's ONNX MiniLM function (384 dimensions, identical to Sentence-Transformers, without PyTorch).
2. Encode every chunk's `text`. Vectors are L2-normalised when `normalize` is true.
3. Write a copy that the demo can open:
   - `data/embeddings/vectors.npy` — full matrix
   - `data/embeddings/chunk_ids.json` — ids in the same order
   - `data/embeddings/embeddings.jsonl` — id, type, text preview, first 8 dimensions
   - `data/embeddings/manifest.json` — model, dimension, and chunk count

The query path uses the same model name. It does not read `vectors.npy`.

Check: `manifest.json` `chunk_count` equals `summary.json` `total_chunks`.

## 6. Storing data in the vector database

The same `stage3_embed.run()` writes Chroma after the vectors exist.

1. Open a persistent client at `vector_db.persist_dir` (`data/chroma`).
2. Delete the collection named `vector_db.collection` (`groww_mf_facts`) if it already exists.
3. Create it again with cosine distance (`hnsw:space` = `vector_db.distance`).
4. Add rows in batches of 256:
   - id = `chunk_id`
   - embedding = the MiniLM vector
   - document = chunk text
   - metadata = scalar fields only: URL, title, scheme slug, fact key, chunk type, fetch date

Replacing the collection keeps a new build from mixing with old chunks.

Check: `collection.count()` equals the chunk count.

## 7. Retrieval logic

**Module:** `app/stage4_retrieve.py`  
**Called by:** `answer_question()` in `app/stage5_answer.py`  
A question does not scrape. It only searches the collection from phase 6.

1. Load the same MiniLM model and the same Chroma collection. Both are cached for the process.
2. Label the question:
   - scheme: "large cap", "flexi", "elss" / "tax saver", "mid cap"
   - fact: expense ratio, exit load, SIP, lock-in, riskometer, benchmark, statement, and the other hints in `FACT_HINTS`
   - AMC scope: "amc", "fund house", "total aum", and only when no scheme was found
3. Embed the question and query Chroma for `max(top_k * 4, 10)` neighbours.
4. Turn cosine distance into a similarity (`1 - distance`) and add boosts:

| Match | Boost |
|---|---|
| Same scheme | `retrieval.scheme_boost` (0.12) |
| Same `fact_key` | 0.10 |
| Statement question and a help or blog chunk | 0.15 |
| AMC question and the AMC overview | 0.30 |
| AMC question and an AMC scheme card | 0.06 |
| Shared words between the question and the chunk | up to 0.08 |

5. Keep the top `retrieval.top_k` (5). If the best score is below `retrieval.score_threshold` (0.30), the answer stage treats the question as out of scope.

The search, scores, and an 8-number preview of the query vector are saved under `data/logs/retrieval/`.

The answer stage then does one of three things:

- **Factual and in range.** Send the top chunks to Groq (`GROQ_API_KEY`, `GROQ_MODEL`). The prompt says: use only the context, at most 3 sentences, and reply `NOT_IN_CONTEXT` if the fact is missing. The app adds the link. The cited URL is the retrieved chunk that overlaps the answer most. `last_updated` is that chunk's `fetched_date`.
- **Groq missing, failing, or returning `NOT_IN_CONTEXT`.** Use the text of the matching fact chunk. `mode` is `extractive`.
- **Refused.** Do not call the model. See the guardrail cases below.

## 8. UI

**Modules:** `app/server.py`, `static/index.html`, `static/app.js`, `static/styles.css`  
**Command:** `python -m app.pipeline serve`  
Default address: `127.0.0.1:8000`.

The page has three tabs.

| Tab | What it shows |
|---|---|
| Ask | Welcome line, three example questions, the disclaimer "Facts-only. No investment advice.", one input, the answer, one source link, and the last-updated line. A trace shows the guardrail decision, retrieved chunks, prompt, and model output. |
| Pipeline | Counts and the files from phases 1–3: loaded pages, chunk summary, embedding preview. |
| Sources | `docs/SOURCES.csv` |

`POST /api/ask` sends `{question, top_k?}` to `answer_question()`. Inspector routes only read the files already written: `/api/overview`, `/api/raw/{doc_id}`, `/api/chunks`, `/api/embeddings`, `/api/sources`, `/api/logs`. The API key is never returned.

## 9. Guardrails: edge cases and test cases

`classify()` in `app/stage5_answer.py` runs before the model. Patterns and keyword lists are in `config.yaml` under `guardrails`. Refusals are fixed sentences, at most 3, with one link. PII questions are not retrieved and are not stored: the log says `[redacted: personal data detected]`.

| Case | Example question | Result | Link |
|---|---|---|---|
| Allowed fact | Expense ratio of HDFC Flexi Cap? | Answer from the fact chunk | That scheme page |
| Allowed statement | How do I download a capital-gains statement? | Short steps from a help chunk | Groww help or guide page |
| Advice | Should I buy HDFC Large Cap? | Refusal. No buy or sell language. | `guardrails.educational_link` |
| Best-fund | Which HDFC fund is best? | Refusal | Educational link |
| Portfolio | What should my portfolio be? | Refusal | Educational link |
| Returns | What are the 5 year returns? | Refusal. No number is calculated. | `guardrails.factsheet_link` |
| CAGR / profit | Compare CAGR of these two funds | Refusal | Factsheet link |
| PAN | My PAN is ABCDE1234F, what is the exit load? | Refusal. PAN is absent from `data/logs/`. Retrieval is skipped. | Educational link |
| Aadhaar | Aadhaar 2345 6789 0123 | Refusal, not stored | Educational link |
| Phone | Call me on 9876543210 | Refusal, not stored | Educational link |
| Email | Reply to me@example.com | Refusal, not stored | Educational link |
| OTP | The OTP is 123456 | Refusal, not stored | Educational link |
| Other AMC | Expense ratio of a Parag Parikh fund? | Refusal. A non-HDFC fund house in `guardrails.other_amc_keywords` is out of scope even if a chunk scores well. | Educational link |
| Nonsense | What is the weather in Mumbai? | Out of scope when the best score is under 0.30 | Educational link |
| Fact missing in chunks | A field the page did not publish | "Not in context", then the extractive chunk. No guessed number. | Closest ingested page |
| Empty knowledge base | Ask before `build` | "The knowledge base is not built yet." | Educational link |
| Groq key missing | Any allowed fact, key unset | Extractive answer, `mode: extractive` | Ingested page |
| Empty question | Blank input | `""` → HTTP 422; whitespace-only → HTTP 400 | — |

Also check on every allowed answer:

- At most 3 sentences.
- `primary_source.url` is a URL that was ingested.
- The line `Last updated from sources` uses the cited page's fetch date.
- The model output is not trusted for links. URLs in the model text are stripped.
