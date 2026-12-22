# The intake pilot as a web service, for Render (Docker runtime, Standard plan: 2 GB).
# Local runs don't need Docker: python scripts/serve.py
#
# No secrets at build time: nothing here reads an API key or token. Render passes the
# service's environment variables as build arguments too; this file declares none, so
# they are not used. Keys arrive at runtime as environment variables.
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HOME=/app/.cache/huggingface \
    TOKENIZERS_PARALLELISM=false \
    HF_HUB_DISABLE_PROGRESS_BARS=1

WORKDIR /app

# CPU-only PyTorch first (the default wheel bundles GPU libraries, several GB),
# then the rest. sentence-transformers then finds torch already installed.
COPY requirements.txt .
RUN pip install --index-url https://download.pytorch.org/whl/cpu "torch==2.15.0" \
 && pip install -r requirements.txt

# The reranker model (about 90 MB), downloaded once at build time, never at runtime.
RUN python -c "from sentence_transformers import CrossEncoder; CrossEncoder('cross-encoder/ms-marco-MiniLM-L-6-v2')"
ENV HF_HUB_OFFLINE=1

COPY . .

# Run as a non-root user. It may write: index/ (built at startup), runs/service/ (audit log).
RUN useradd --create-home --uid 10001 app && chown -R app:app /app
USER app

ENV AUDIT_LOG_PATH=/app/runs/service/audit.jsonl
EXPOSE 10000
# Render sets PORT (default 10000). The index is built at startup if missing (Render's
# disk is ephemeral): one OpenAI embeddings call, under $0.01 per start.
CMD ["python", "scripts/serve.py", "--host", "0.0.0.0", "--build-index-if-missing"]
