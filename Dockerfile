FROM python:3.12-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    FIT_DATA_DIR=/data \
    HOST=0.0.0.0 \
    PORT=8788

COPY pyproject.toml README.md ./
COPY fit_cli ./fit_cli

RUN pip install --no-cache-dir ".[mcp]" && mkdir -p /data

VOLUME ["/data"]
EXPOSE 8788

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8788\")}/healthz', timeout=3)" || exit 1

CMD ["fit", "serve"]
