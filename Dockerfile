# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    OMP_NUM_THREADS=1 \
    TOKENIZERS_PARALLELISM=false \
    PORT=8080

WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Prebake ChromaDB's ONNX MiniLM model cache. This gives the same 384-dim
# vectors as Sentence-Transformers without PyTorch or CUDA, keeping runtime
# memory well under a 512 MB container plan. No ingestion/chunking/embedding
# runs at start.
COPY config.yaml ./
RUN python -c "from chromadb.utils.embedding_functions import DefaultEmbeddingFunction; DefaultEmbeddingFunction()"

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
