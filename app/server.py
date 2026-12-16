"""FastAPI app: tiny chat UI + pipeline inspector endpoints."""
from __future__ import annotations

import csv
import hmac
import json
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import config
from app.stage5_answer import answer_question

ROOT = config.ROOT
STATIC = ROOT / "static"
log = logging.getLogger(__name__)

app = FastAPI(title=str(config.get("app.name")), version=str(config.get("app.version")))

PROXY_SECRET_ENV = "APP_PROXY_SECRET"
PROXY_SECRET_HEADER = "X-Portfolio-Proxy-Secret"
PUBLIC_PROXY_PATHS = {"/health"}


@app.middleware("http")
async def require_proxy_secret(request: Request, call_next):
    """Optionally require a shared secret for every route except /health."""
    secret = config.env(PROXY_SECRET_ENV)
    if config.is_placeholder(secret) or request.url.path in PUBLIC_PROXY_PATHS:
        return await call_next(request)
    provided = request.headers.get(PROXY_SECRET_HEADER, "")
    if not hmac.compare_digest(provided.encode("utf-8"), (secret or "").encode("utf-8")):
        return JSONResponse(status_code=401, content={"detail": "Missing or invalid proxy secret"})
    return await call_next(request)


if STATIC.exists():
    app.mount("/static", StaticFiles(directory=STATIC), name="static")


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    top_k: int | None = Field(default=None, ge=1, le=10)


def read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


@app.get("/")
def index() -> FileResponse:
    page = STATIC / "index.html"
    if not page.exists():
        raise HTTPException(status_code=500, detail="UI not found")
    return FileResponse(page)


@app.get("/api/health")
@app.get("/health")
def health() -> dict[str, Any]:
    vector_dir = config.resolve(str(config.get("vector_db.persist_dir")))
    return {
        "status": "ok",
        "chunks": (config.data_dir() / "chunks" / "chunks.json").exists(),
        "vector_store": vector_dir.exists(),
        "groq_key_configured": config.has_env(str(config.get("llm.api_key_env"))),
        "model": config.env(str(config.get("llm.model_env")), str(config.get("llm.model"))),
    }


@app.post("/api/ask")
def ask(request: AskRequest) -> dict[str, Any]:
    try:
        return answer_question(request.question, top_k=request.top_k)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - never expose a bare 500 to the UI
        log.exception("Unexpected /api/ask failure")
        raise HTTPException(status_code=503, detail=f"Assistant temporarily unavailable: {exc}") from exc


@app.get("/api/overview")
def overview() -> dict[str, Any]:
    index = read_json(config.data_dir() / "raw" / "index.json", {"documents": [], "failures": []})
    chunks_summary = read_json(config.data_dir() / "chunks" / "summary.json", {})
    embedding = read_json(config.data_dir() / "embeddings" / "manifest.json", {})
    state = read_json(config.data_dir() / "pipeline_state.json", {"stages": {}})

    sources = sources_list()
    return {
        "app": {
            "name": config.get("app.name"),
            "version": config.get("app.version"),
            "disclaimer": config.get("app.disclaimer"),
        },
        "counts": {
            "sources": len(index.get("documents", [])),
            "chunks": chunks_summary.get("total_chunks", 0),
            "vectors": embedding.get("chunk_count", 0),
            "dimension": embedding.get("dimension"),
        },
        "documents": index.get("documents", []),
        "failures": index.get("failures", []),
        "chunking": chunks_summary,
        "embedding": embedding,
        "pipeline_state": state,
        "sources": sources,
        "config": {
            "ingest": config.get("ingest.sources"),
            "chunking": config.get("chunking"),
            "embedding": config.get("embedding"),
            "vector_db": config.get("vector_db"),
            "retrieval": config.get("retrieval"),
            "llm": {
                "provider": config.get("llm.provider"),
                "model": config.env(str(config.get("llm.model_env")), str(config.get("llm.model"))),
                "temperature": config.get("llm.temperature"),
                "max_tokens": config.get("llm.max_tokens"),
                "api_key_configured": config.has_env(str(config.get("llm.api_key_env"))),
            },
            "guardrails": config.get("guardrails"),
        },
    }


@app.get("/api/chunks")
def chunks(
    doc_id: str | None = None,
    chunk_type: str | None = None,
    limit: int = Query(default=25, ge=1, le=500),
) -> dict[str, Any]:
    data = read_json(config.data_dir() / "chunks" / "chunks.json", [])
    if doc_id:
        data = [chunk for chunk in data if chunk["doc_id"] == doc_id]
    if chunk_type:
        data = [chunk for chunk in data if chunk["chunk_type"] == chunk_type]
    return {"total": len(data), "chunks": data[:limit]}


@app.get("/api/embeddings")
def embeddings(limit: int = Query(default=5, ge=1, le=50)) -> dict[str, Any]:
    path = config.data_dir() / "embeddings" / "embeddings.jsonl"
    if not path.exists():
        return {"total": 0, "samples": []}
    lines = path.read_text(encoding="utf-8").splitlines()
    return {"total": len(lines), "samples": [json.loads(line) for line in lines[:limit]]}


@app.get("/api/raw/{doc_id}")
def raw_document(doc_id: str) -> dict[str, Any]:
    path = config.data_dir() / "raw" / f"{doc_id}.json"
    if not path.exists():
        raise HTTPException(status_code=404, detail="Document not found")
    return read_json(path)


@app.get("/api/sources")
def sources_list() -> list[dict[str, Any]]:
    path = ROOT / "docs" / "SOURCES.csv"
    if not path.exists():
        return []
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


@app.get("/api/logs")
def logs(limit: int = Query(default=10, ge=1, le=100)) -> dict[str, Any]:
    log_dir = config.data_dir() / "logs" / "generation"
    if not log_dir.exists():
        return {"total": 0, "logs": []}
    files = sorted(log_dir.glob("*.json"), reverse=True)
    entries = []
    for file in files[:limit]:
        data = read_json(file, {})
        entries.append(
            {
                "log_id": data.get("log_id", file.stem),
                "question": data.get("question"),
                "mode": data.get("answer", {}).get("mode"),
                "guardrail": data.get("guardrail", {}).get("category"),
                "source": data.get("answer", {}).get("primary_source", {}).get("url"),
                "answer": data.get("answer", {}).get("text"),
            }
        )
    return {"total": len(files), "logs": entries}
