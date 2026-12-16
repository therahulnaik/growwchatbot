"""CLI orchestrator for the phase-wise RAG pipeline.

Usage:
    python -m app.pipeline build          # stages 1 -> 2 -> 3
    python -m app.pipeline ingest|chunk|embed
    python -m app.pipeline stats
    python -m app.pipeline ask "question"
    python -m app.pipeline serve
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone

from app import config

STAGES = {
    "ingest": ("1_data_loading", "app.stage1_ingest"),
    "chunk": ("2_chunking", "app.stage2_chunk"),
    "embed": ("3_embedding", "app.stage3_embed"),
}


def state_path():
    return config.data_dir() / "pipeline_state.json"


def save_state(name: str, stage: str, result: dict) -> None:
    path = state_path()
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"stages": {}}
    state["stages"][stage] = {
        "status": "ok",
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "result": result,
    }
    state["updated_at"] = datetime.now(timezone.utc).isoformat()
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def run_stage(name: str) -> dict:
    stage, module_name = STAGES[name]
    module = __import__(module_name, fromlist=["run"])
    print(f"\n=== {stage} ===")
    result = module.run()
    save_state(name, stage, result)
    print(json.dumps({k: v for k, v in result.items() if k != "documents"}, indent=2, ensure_ascii=False)[:1500])
    return result


def build() -> None:
    for name in ("ingest", "chunk", "embed"):
        run_stage(name)


def stats() -> None:
    print(json.dumps(json.loads(state_path().read_text(encoding="utf-8")), indent=2, ensure_ascii=False))


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if len(argv) < 2:
        print(__doc__)
        return 1
    command = argv[1].lower()
    if command == "build":
        build()
    elif command in STAGES:
        run_stage(command)
    elif command == "stats":
        stats()
    elif command == "ask":
        from app.stage5_answer import answer_question

        print(json.dumps(answer_question(" ".join(argv[2:])), indent=2, ensure_ascii=False))
    elif command == "serve":
        import uvicorn

        uvicorn.run(
            "app.server:app",
            host=str(config.get("app.host", "127.0.0.1")),
            port=int(config.get("app.port", 8000)),
            reload=False,
        )
    else:
        print(f"Unknown command: {command}")
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
