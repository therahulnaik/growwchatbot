"""Stage 4 - Retrieval.

Embeds the incoming question with the same model used at ingestion time and
queries the same ChromaDB collection. Results are lightly re-ranked with
deterministic hints (scheme name, asked fact) so exact factual chunks win.
"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

import numpy as np

from app import config

log = logging.getLogger(__name__)

SCHEME_ALIASES = [    ("large cap", "hdfc-large-cap-fund-direct-growth"),
    ("flexi", "hdfc-equity-fund-direct-growth"),
    ("elss", "hdfc-elss-tax-saver-fund-direct-plan-growth"),
    ("tax saver", "hdfc-elss-tax-saver-fund-direct-plan-growth"),
    ("mid cap", "hdfc-mid-cap-fund-direct-growth"),
]

AMC_SCOPE_HINTS = ["amc", "asset management company", "fund house", "total aum", "overall aum", "total assets", "total corpus"]

FACT_HINTS: dict[str, list[str]] = {    "statement": ["statement", "capital gain", "capital gains", "download", "cas ", "consolidated account"],
    "expense_ratio": ["expense ratio", "expense", "ter", "total expense"],
    "exit_load": ["exit load", "redemption charge", "exit-load"],
    "min_sip_investment": ["minimum sip", "min sip", "sip amount", "minimum investment", "minimum lumpsum", "lumpsum"],
    "lock_in": ["lock-in", "lock in", "lockin", "lockin period"],
    "riskometer": ["riskometer", "risk level", "how risky", "risk"],
    "benchmark": ["benchmark", "index tracked", "tracks which index"],
    "aum": ["aum", "fund size", "asset under management", "corpus"],
    "fund_manager": ["fund manager", "who manages", "managed by"],
    "nav": ["nav", "net asset value"],
}


@lru_cache(maxsize=1)
def get_embedder():
    """ONNX MiniLM via ChromaDB.

    Produces the same 384-dimensional, L2-normalised vectors as
    Sentence-Transformers, but never imports PyTorch. This keeps peak RSS
    around 250 MB so the app fits a 512 MB container plan.
    """
    from chromadb.utils.embedding_functions import DefaultEmbeddingFunction

    return DefaultEmbeddingFunction()


# Backwards-compatible name used by older callers and diagnostics.
get_model = get_embedder


@lru_cache(maxsize=1)
def get_collection():
    import chromadb

    path = config.resolve(str(config.get("vector_db.persist_dir")))
    client = chromadb.PersistentClient(path=str(path))
    try:
        return client.get_collection(str(config.get("vector_db.collection")))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("Vector store not built. Run: python -m app.pipeline build") from exc


def embed_query(question: str) -> np.ndarray:
    vector = np.asarray(get_embedder()([question])[0], dtype=np.float32)
    if bool(config.get("embedding.normalize", True)):
        norm = float(np.linalg.norm(vector))
        if norm:
            vector = vector / norm
    return vector


def detect_scheme(question: str) -> str | None:
    text = question.lower()
    for alias, slug in SCHEME_ALIASES:
        if alias in text:
            return slug
    return None


@lru_cache(maxsize=None)
def hint_pattern(hint: str) -> re.Pattern[str]:
    """Whole-word match so short hints like "ter" do not hit "riskometer"."""
    return re.compile(rf"\b{re.escape(hint.strip())}\b")


def detect_fact(question: str) -> str | None:
    text = question.lower()
    for key, hints in FACT_HINTS.items():
        if any(hint_pattern(hint).search(text) for hint in hints):
            return key
    return None


def detect_amc_scope(question: str, scheme: str | None) -> bool:
    """True when the question is about the fund house itself, not a scheme."""
    if scheme:
        return False
    text = question.lower()
    return any(hint in text for hint in AMC_SCOPE_HINTS)


def search(question: str, top_k: int | None = None, persist_log: bool = True) -> dict[str, Any]:
    started = time.perf_counter()
    collection = get_collection()
    count = collection.count()
    if count == 0:
        raise RuntimeError("Vector store is empty. Re-run the pipeline build.")

    k = int(top_k or config.get("retrieval.top_k", 5))
    threshold = float(config.get("retrieval.score_threshold", 0.30))
    scheme = detect_scheme(question)
    fact = detect_fact(question)
    amc_scope = detect_amc_scope(question, scheme)
    query_vector = embed_query(question)

    stopwords = {
        "what", "is", "the", "of", "for", "a", "an", "and", "to", "in", "on", "how",
        "do", "i", "my", "can", "you", "me", "please", "tell", "about", "which",
        "does", "are", "was", "it", "this", "that", "with", "from", "at", "as",
        "be", "will", "should", "give", "any", "there",
    }
    question_terms = {
        term for term in re.findall(r"[a-z0-9]+", question.lower())
        if len(term) > 2 and term not in stopwords
    }

    response = collection.query(
        query_embeddings=[query_vector.tolist()],
        n_results=min(max(k * 4, 10), count),
        include=["documents", "metadatas", "distances"],
    )
    ids = response["ids"][0]
    documents = response["documents"][0]
    metadatas = response["metadatas"][0]
    distances = response["distances"][0]

    scheme_boost = float(config.get("retrieval.scheme_boost", 0.12))
    ranked: list[dict[str, Any]] = []
    for chunk_id, document, metadata, distance in zip(ids, documents, metadatas, distances):
        metadata = metadata or {}
        raw_score = 1.0 - float(distance)
        boost = 0.0
        if scheme and metadata.get("scheme_slug") == scheme:
            boost += scheme_boost
        if fact and metadata.get("fact_key") == fact:
            boost += 0.10
        if fact == "statement" and metadata.get("chunk_type") in {"help_faq", "blog_section"}:
            boost += 0.15
        if amc_scope and metadata.get("chunk_type") == "amc_overview":
            boost += 0.30
        if amc_scope and metadata.get("chunk_type") == "amc_scheme":
            boost += 0.06
        document_terms = {
            term for term in re.findall(r"[a-z0-9]+", str(document).lower())
            if len(term) > 2 and term not in stopwords
        }
        if question_terms:
            lexical = len(question_terms & document_terms) / len(question_terms)
            boost += 0.08 * lexical
        score = max(0.0, min(raw_score + boost, 1.0))
        ranked.append(
            {
                "chunk_id": chunk_id,
                "score": round(score, 4),
                "raw_score": round(raw_score, 4),
                "boost": round(boost, 4),
                "text": document,
                "source_url": metadata.get("source_url"),
                "source_title": metadata.get("source_title"),
                "source_type": metadata.get("source_type"),
                "chunk_type": metadata.get("chunk_type"),
                "scheme_name": metadata.get("scheme_name"),
                "scheme_slug": metadata.get("scheme_slug"),
                "heading": metadata.get("heading"),
                "fact_key": metadata.get("fact_key"),
                "fetched_date": metadata.get("fetched_date"),
                "char_count": metadata.get("char_count"),
            }
        )

    ranked.sort(key=lambda item: (item["score"], item["raw_score"]), reverse=True)
    results = ranked[:k]
    best_score = results[0]["score"] if results else 0.0
    elapsed_ms = round((time.perf_counter() - started) * 1000, 1)

    payload = {
        "question": question,
        "results": results,
        "best_score": best_score,
        "threshold": threshold,
        "top_k": k,
        "hints": {"scheme": scheme, "fact": fact, "amc_scope": amc_scope},
        "query_embedding_preview": [round(float(value), 4) for value in query_vector[:8]],
        "elapsed_ms": elapsed_ms,
        "collection_count": count,
        "embedding_model": config.get("embedding.model"),
    }

    if persist_log:
        # Retrieval logs are diagnostic only; never fail a question because the
        # container filesystem cannot be written.
        try:
            log_dir = config.ensure_dir("logs", "retrieval")
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
            log_id = f"{stamp}_{uuid.uuid4().hex[:6]}"
            (log_dir / f"{log_id}.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            payload["log_id"] = log_id
        except Exception:  # noqa: BLE001
            log.exception("Could not persist the retrieval log")

    return payload


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    query = "What is the expense ratio of HDFC Flexi Cap Fund?"
    print(json.dumps(search(query), indent=2))
