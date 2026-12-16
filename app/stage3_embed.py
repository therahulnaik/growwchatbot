"""Stage 3 - Data embedding.

Encodes every chunk with the configured Sentence-Transformers model and
persists the vectors in ChromaDB. Besides the vector store we export an
explicit, human-readable artefact (``data/embeddings/``) so the embedding
stage can be inspected in the demo UI.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

import numpy as np

from app import config

log = logging.getLogger(__name__)


def now_stamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_chunks() -> list[dict[str, Any]]:
    path = config.data_dir() / "chunks" / "chunks.json"
    if not path.exists():
        raise FileNotFoundError("Run stage 2 first: no data/chunks/chunks.json")
    return json.loads(path.read_text(encoding="utf-8"))


def clean_metadata(chunk: dict[str, Any]) -> dict[str, Any]:
    keep = [
        "chunk_id",
        "doc_id",
        "source_id",
        "source_url",
        "source_title",
        "source_type",
        "fetched_date",
        "scheme_name",
        "scheme_slug",
        "category",
        "chunk_type",
        "fact_key",
        "heading",
        "char_count",
        "chunk_index",
    ]
    metadata: dict[str, Any] = {}
    for key in keep:
        value = chunk.get(key)
        if value is None:
            continue
        if isinstance(value, (str, int, float, bool)):
            metadata[key] = value
        else:
            metadata[key] = str(value)
    return metadata


def run() -> dict[str, Any]:
    chunks = load_chunks()
    model_name = str(config.get("embedding.model"))
    persist_dir = config.resolve(str(config.get("vector_db.persist_dir")))
    persist_dir.mkdir(parents=True, exist_ok=True)

    log.info("Loading embedding model %s", model_name)
    from sentence_transformers import SentenceTransformer

    model = SentenceTransformer(model_name, device=config.get("embedding.device", "cpu"))
    texts = [chunk["text"] for chunk in chunks]
    log.info("Encoding %d chunks", len(texts))
    vectors = model.encode(
        texts,
        batch_size=int(config.get("embedding.batch_size", 32)),
        normalize_embeddings=bool(config.get("embedding.normalize", True)),
        show_progress_bar=False,
        convert_to_numpy=True,
    )
    dimension = int(vectors.shape[1])

    import chromadb

    client = chromadb.PersistentClient(path=str(persist_dir))
    collection_name = str(config.get("vector_db.collection"))
    try:
        client.delete_collection(collection_name)
    except Exception:  # noqa: BLE001 - collection may not exist yet
        pass
    collection = client.create_collection(
        name=collection_name,
        metadata={"hnsw:space": str(config.get("vector_db.distance", "cosine"))},
    )

    batch_size = 256
    for start in range(0, len(chunks), batch_size):
        batch = chunks[start : start + batch_size]
        collection.add(
            ids=[chunk["chunk_id"] for chunk in batch],
            embeddings=[vectors[i].tolist() for i in range(start, start + len(batch))],
            documents=[chunk["text"] for chunk in batch],
            metadatas=[clean_metadata(chunk) for chunk in batch],
        )

    output_dir = config.ensure_dir("embeddings")
    np.save(output_dir / "vectors.npy", vectors)
    (output_dir / "chunk_ids.json").write_text(
        json.dumps([chunk["chunk_id"] for chunk in chunks], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    preview_lines = []
    for chunk, vector in zip(chunks, vectors):
        preview_lines.append(
            json.dumps(
                {
                    "chunk_id": chunk["chunk_id"],
                    "doc_id": chunk["doc_id"],
                    "chunk_type": chunk["chunk_type"],
                    "text": chunk["text"][:180],
                    "dimension": dimension,
                    "vector_preview": [round(float(value), 4) for value in vector[:8]],
                    "norm": round(float(np.linalg.norm(vector)), 4),
                },
                ensure_ascii=False,
            )
        )
    (output_dir / "embeddings.jsonl").write_text("\n".join(preview_lines), encoding="utf-8")

    summary = {
        "stage": "3_embedding",
        "created_at": now_stamp(),
        "model": model_name,
        "dimension": dimension,
        "chunk_count": len(chunks),
        "normalized": bool(config.get("embedding.normalize", True)),
        "vector_db": {
            "provider": config.get("vector_db.provider"),
            "collection": collection_name,
            "persist_dir": str(persist_dir.relative_to(config.ROOT)),
            "distance": config.get("vector_db.distance", "cosine"),
        },
        "counts": {
            key: sum(1 for chunk in chunks if chunk["chunk_type"] == key)
            for key in sorted({chunk["chunk_type"] for chunk in chunks})
        },
        "files": {
            "vectors": "data/embeddings/vectors.npy",
            "ids": "data/embeddings/chunk_ids.json",
            "preview": "data/embeddings/embeddings.jsonl",
        },
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    log.info("Embedding complete: %s dims", dimension)
    return summary


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    print(json.dumps(run(), indent=2))
