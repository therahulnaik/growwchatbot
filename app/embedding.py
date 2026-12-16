"""Shared MiniLM embedding backend.

ChromaDB's default ONNX embedding function produces the same 384-dimensional
L2-normalised vectors as ``sentence-transformers/all-MiniLM-L6-v2`` without
importing PyTorch. The model files are baked into the container at build time
so no network download is needed at runtime.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

import numpy as np

# Baked model location created by the Dockerfile. Local development keeps
# ChromaDB's normal ~/.cache/chroma path when this directory is absent.
BAKED_MODEL_DIR = Path("/app/model_cache/all-MiniLM-L6-v2")


def _embedding_function() -> Any:
    from chromadb.utils.embedding_functions.onnx_mini_lm_l6_v2 import ONNXMiniLM_L6_V2

    if BAKED_MODEL_DIR.exists():
        ONNXMiniLM_L6_V2.DOWNLOAD_PATH = BAKED_MODEL_DIR
    return ONNXMiniLM_L6_V2()


@lru_cache(maxsize=1)
def get_embedder() -> Any:
    return _embedding_function()


def encode(texts: Iterable[str], normalize: bool = True) -> np.ndarray:
    """Return one 384-dim vector per text as float32."""
    vectors = np.asarray(get_embedder()(list(texts)), dtype=np.float32)
    if normalize:
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        vectors = vectors / np.where(norms == 0, 1.0, norms)
    return vectors
