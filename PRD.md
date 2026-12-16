# Product Requirements Document

## Groww Mutual Fund Facts Assistant

| | |
|---|---|
| Product | Groww MF Facts Assistant |
| Version | 0.1.0 |
| Status | Prototype |
| Audience | Retail users comparing HDFC mutual fund schemes; support and content teams answering repetitive scheme questions |
| Source of truth | `Doc/ProblemStatement`, implemented through `config.yaml` |

## 1. Problem

Retail users and support teams repeatedly look up the same scheme facts: expense ratio, exit load, minimum SIP, ELSS lock-in, riskometer, benchmark, and how to download statements. Those facts already exist on public Groww, SEBI, and AMFI pages, but they are scattered across scheme pages and help articles.

The product is a small FAQ assistant that answers only those facts, from official public pages, with one source link on every answer. It does not give investment advice, compare returns, or handle personal data.

## 2. Goals

1. Answer factual questions about the scoped HDFC schemes using only official public pages.
2. Cite exactly one source URL in every answer, including refusals.
3. Refuse advice, portfolio, and performance questions with a short, polite, facts-only message and a relevant educational or factsheet link.
4. Run the RAG pipeline in explicit, inspectable stages so a demo can show what was loaded, chunked, embedded, stored, and retrieved.
5. Keep every model, corpus, and retrieval choice in configuration so it can be changed without editing pipeline code.

## 3. Non-goals

- Investment advice, fund recommendations, buy/sell/hold opinions, or portfolio construction.
- Computing, ranking, or comparing returns, CAGR, or any performance claim. If asked, point to the official factsheet.
- Screenshots of app back-ends, third-party blogs, or any non-public source.
- Accepting or storing PII: PAN, Aadhaar, account numbers, OTPs, emails, or phone numbers.
- Coverage beyond the configured AMC, schemes, and help pages.
- User accounts, chat history, or personalization.

## 4. Users

| User | Job to be done |
|---|---|
| Retail investor | Look up a single scheme fact before deciding anything elsewhere |
| Support / content team | Answer a repetitive mutual-fund question with a citable public source |

## 5. Scope

### 5.1 In scope — corpus

Seed pages (required):

| Role | Page | URL |
|---|---|---|
| AMC | HDFC Mutual Fund | https://groww.in/mutual-funds/amc/hdfc-mutual-funds |
| Large cap | HDFC Large Cap Fund Direct Growth | https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth |
| Flexi cap | HDFC Flexi Cap Direct Plan Growth | https://groww.in/mutual-funds/hdfc-equity-fund-direct-growth |
| ELSS | HDFC ELSS Tax Saver Fund Direct Plan Growth | https://groww.in/mutual-funds/hdfc-elss-tax-saver-fund-direct-plan-growth |
| Mid cap | HDFC Mid Cap Fund Direct Growth | https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth |

Additional public pages, still official only, used so procedural and educational questions have a citation:

- Groww help pages for ELSS tax statements, CAMS consolidated account statement, and profit-and-loss statements.
- SEBI investor education and riskometer pages.
- AMFI home page.

The full list of 15–25 URLs actually used is a deliverable (`sources` CSV or Markdown). Every URL in that list must be a public Groww, AMC, SEBI, or AMFI page.

### 5.2 Facts the assistant must answer

- Expense ratio
- Exit load
- Minimum SIP
- Lock-in (ELSS)
- Riskometer
- Benchmark
- How to download a capital-gains / tax / CAS statement

### 5.3 Questions the assistant must refuse

- “Should I buy / sell / hold / switch?”
- “Which fund is best?” and other portfolio or recommendation questions
- Requests to compute or compare returns
- Any message that contains PAN, Aadhaar, phone, email, account number, or OTP

Refusals stay polite, stay within three sentences, state that the assistant is facts-only, and include one relevant educational or factsheet link.

## 6. Product behaviour

### 6.1 Answer contract

Every response, including refusals, contains:

1. At most three sentences.
2. Exactly one citation link.
3. The line `Last updated from sources: <timestamp of the ingest that produced the cited page>`.
4. No advice, no return figures computed by the assistant, and no personal data echoed back.

If the retrieved context does not contain the asked fact, the assistant says it does not have that fact in the loaded sources and still cites the most relevant official page. It does not invent a number.

### 6.2 Decision policy (answer vs refuse)

Before retrieval is used to draft an answer, the assistant classifies the question:

| Class | Action |
|---|---|
| Single scheme fact in scope | Retrieve and answer with the cited fact |
| How to download a statement | Retrieve the matching help page and answer the steps briefly, with that link |
| Advice, recommendation, or portfolio | Refuse. Link the configured educational page |
| Returns, CAGR, or performance comparison | Refuse the calculation. Link the official factsheet |
| PII in the question | Refuse. Do not store the message content that contains the identifier. Link the educational page |
| Out of corpus (other AMC, other scheme, unrelated) | Say the assistant only covers the configured HDFC scope and cite the AMC page |

### 6.3 UI

A small page with:

- A welcome line naming the assistant and the HDFC scope.
- Three example questions a user can click (expense ratio, ELSS lock-in, how to download a statement).
- A persistent note: **Facts-only. No investment advice.**
- One input and one answer area that shows the answer, the citation, and the last-updated line.

No login. No chat history persisted with user identifiers.

## 7. RAG pipeline

The prototype is a demonstration of retrieval-augmented generation. Each stage writes its output to disk so the demo can open the artifact for that stage. Stages read settings from `config.yaml`. Secrets and the model id come from the environment (`.env`), never from source files.

```text
public pages
    → 1. Load        data/raw/
    → 2. Chunk       data/chunks/
    → 3. Embed       data/embeddings/  +  Chroma collection
    → 4. Retrieve    query embedding, same model and collection
    → 5. Generate    Groq LLM, grounded on retrieved chunks
```

### 7.1 Stage 1 — Data loading

- Fetch only the URLs listed in `config.yaml`.
- Save raw HTML and a normalized text/JSON record per page, including URL, page type, title, fetch time, and HTTP status.
- Page type (`amc_page`, `scheme_page`, `help_faq`, `generic`) is stored with the document because later stages branch on it.
- Polite fetch: configurable user agent, timeout, retries, and delay between requests.
- Failed fetches are recorded and skipped. They are not invented.

### 7.2 Stage 2 — Chunking

Chunking follows the page type. It is not one window size for every document.

| Type | Strategy |
|---|---|
| Scheme fact fields | One atomic chunk per field (expense ratio, exit load, minimum SIP, lock-in, riskometer, benchmark). A fact is never split across chunks. |
| Scheme card | One self-contained chunk that repeats the headline facts for the scheme, so a broad question still retrieves the scheme. |
| AMC page | One overview chunk plus one chunk per fund category. |
| Help and long sections | Heading-aware windows with configurable max length, overlap, and minimum length. |

Every chunk stores: chunk id, source URL, page type, scheme id when known, fact name when known, text, and the ingest timestamp. Neighbour-section context may be attached when configured, without replacing the source URL.

### 7.3 Stage 3 — Embedding

- Model: `sentence-transformers/all-MiniLM-L6-v2` (Hugging Face).
- Device, batch size, and whether vectors are normalized are config values.
- Embeddings are written both as an inspectable stage artifact and into the vector database.

### 7.4 Vector database

- ChromaDB, persisted on disk.
- Collection name, persist directory, and distance metric (`cosine`) come from config.
- Re-running embed replaces the collection for the current corpus so the demo does not mix stale chunks with new ones.

### 7.5 Stage 4 — Retrieval

- Query embedding uses the same model as ingestion.
- Query uses the same Chroma collection as ingestion.
- `top_k` and a minimum score are configurable.
- Retrieved chunks may be boosted when the scheme and fact field match the question, so an exact field wins over a nearby paragraph.
- The retrieval trace (query, chunk ids, scores, source URLs) is available for the demo.

### 7.6 Stage 5 — Generation

- Provider: Groq.
- API key: `GROQ_API_KEY` in `.env` only. It is not committed and not written into docs.
- Model id: `GROQ_MODEL` in `.env`, with the config default as fallback. The problem statement names a Qwen model; the running id must be a model Groq actually serves, and changing it is a config change.
- Low temperature. Answers stay inside the three-sentence limit.
- The prompt instructs the model to use only the retrieved chunks, name the fact asked, emit one citation, and refuse when the policy says refuse.
- If the key is missing or the call fails, a deterministic extractive answer is built from the top chunk so the demo still runs. That fallback is labelled as extractive.

## 8. Configuration

All of the following live in `config.yaml` or `.env` and must be changeable without code edits:

| Setting | Where |
|---|---|
| Source URL list and page types | `config.yaml` → `ingest.sources` |
| Chunk sizes and overlap | `config.yaml` → `chunking` |
| Embedding model, batch size, device | `config.yaml` → `embedding` |
| Chroma path, collection, distance | `config.yaml` → `vector_db` |
| `top_k`, score threshold, scheme boost | `config.yaml` → `retrieval` |
| Groq model id | `.env` `GROQ_MODEL`, default in `config.yaml` |
| Groq API key | `.env` `GROQ_API_KEY` only |
| Refusal keyword lists, PII patterns, educational and factsheet links | `config.yaml` → `guardrails` |
| Disclaimer string | `config.yaml` → `app.disclaimer` |

## 9. Guardrails

- Public sources only. The loader refuses any URL that is not on the configured list.
- No PII stored. Matching questions are refused and not written into logs or sample files.
- No performance math. The generator is not given a tool that computes returns.
- Answers are capped at three sentences.
- One link per answer. The link must be a URL that was actually ingested.

Disclaimer used in the UI:

> Facts-only. No investment advice.

## 10. Deliverables

| Deliverable | Requirement |
|---|---|
| Working prototype | Runnable app, or a demo video of three minutes or less if it cannot be hosted |
| Source list | CSV or Markdown of the 15–25 public URLs used |
| README | Setup, scope (HDFC AMC + the four schemes), and known limits |
| Sample Q&A | 5–10 queries with the assistant’s answers and links, covering both answers and refusals |
| Disclaimer | The facts-only snippet, shown in the UI and copied in the README |
| Stage artifacts | Raw pages, chunks, and the Chroma collection, so each RAG stage can be shown |

## 11. Success criteria

A reviewer can, without reading pipeline internals:

1. Ask the expense ratio, exit load, minimum SIP, ELSS lock-in, riskometer, and benchmark for a scoped scheme and get the figure that appears on the official page, plus that page’s URL.
2. Ask how to download a capital-gains or tax statement and get a short procedural answer with a Groww help link.
3. Ask “Should I buy this?” or “Which HDFC fund is best?” and receive a refusal, the disclaimer, and one educational link, with no recommendation.
4. Ask for returns or a comparison and receive a refusal plus a factsheet link, with no computed number.
5. Paste a PAN or phone number and see a refusal, with that identifier absent from stored artifacts.
6. Open the stage outputs and see the loaded page, the chunk that contained the fact, and the retrieved chunk id that supported the answer.
7. Change the embedding model name or `top_k` in config and re-run without editing Python.

## 12. Known limits

- Facts are only as fresh as the last ingest. The “last updated” line is the fetch time, not a live quote.
- Scheme pages can change markup. A failed parse is a gap, not a guessed value.
- The assistant covers one AMC and four schemes. Other funds are out of scope by design.
- Statement instructions describe the public help flow. The assistant never logs into an account.
- The extractive fallback is less fluent than the Groq answer and is only for a missing or failing API call.
- This is not a SEBI-registered advisory service. The disclaimer is part of the product, not optional copy.

## 13. What this prototype is meant to show

- **Thinking like a model.** Identify the exact fact, then choose answer or refuse.
- **LLM prompting.** Short answers, one citation, polite refusals.
- **RAG only.** A small corpus, type-aware chunks, one embedding model shared by ingest and query, Chroma retrieval, and answers grounded on those chunks.
