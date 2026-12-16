# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HF_HOME=/root/.cache/huggingface \
    HF_HUB_DISABLE_TELEMETRY=1 \
    OMP_NUM_THREADS=1 \
    TOKENIZERS_PARALLELISM=false \
    PORT=8080

WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# Install CPU-only PyTorch first so sentence-transformers cannot pull CUDA wheels.
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Prebake the MiniLM model. No ingestion, chunking or embedding runs at start.
COPY config.yaml ./
RUN python - <<'PY'
import yaml
from sentence_transformers import SentenceTransformer

with open("config.yaml", encoding="utf-8") as handle:
    model_name = yaml.safe_load(handle)["embedding"]["model"]
SentenceTransformer(model_name, device="cpu")
PY

COPY app/ ./app/
COPY static/ ./static/
COPY docs/SOURCES.csv ./docs/SOURCES.csv
COPY data/ ./data/
COPY README.md ./README.md

# Route runtime logs to temporary storage instead of the image filesystem.
RUN mkdir -p /tmp/groww-logs && ln -sfn /tmp/groww-logs /app/data/logs

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=3s --start-period=30s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:' + os.getenv('PORT', '8080') + '/health', timeout=2)" || exit 1

CMD exec uvicorn app.server:app --host 0.0.0.0 --port "${PORT:-8080}"
