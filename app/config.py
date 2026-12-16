"""Central config loader.

Reads ``config.yaml`` once and exposes a small typed accessor.  Environment
variables declared in ``.env`` are loaded here as well so every module sees
the same values.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.yaml"

load_dotenv(ROOT / ".env")


@lru_cache(maxsize=1)
def raw_config() -> dict[str, Any]:
    with CONFIG_PATH.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def get(path: str, default: Any = None) -> Any:
    """Fetch a dotted config path, e.g. ``get("retrieval.top_k")``."""
    node: Any = raw_config()
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def env(name: str, default: str | None = None) -> str | None:
    return os.getenv(name, default)


def is_placeholder(value: str | None) -> bool:
    """True for empty values and the placeholder copied from .env.example."""
    text = (value or "").strip().lower()
    return not text or text.startswith("your_") or text in {"changeme", "placeholder", "todo"}


def has_env(name: str) -> bool:
    """True only when a real (non-placeholder) value is configured."""
    return not is_placeholder(os.getenv(name))


def data_dir() -> Path:
    path = ROOT / str(get("app.data_dir", "data"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def ensure_dir(*parts: str) -> Path:
    path = data_dir().joinpath(*parts)
    path.mkdir(parents=True, exist_ok=True)
    return path


def resolve(path: str) -> Path:
    candidate = Path(path)
    return candidate if candidate.is_absolute() else ROOT / candidate
