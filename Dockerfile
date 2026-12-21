FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy \
    DB_PATH=/data/ndr_rescue.db PORT=8000
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv

WORKDIR /srv
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY index.py ./
COPY app ./app
COPY config ./config

RUN mkdir -p /data && useradd -r -u 10001 app && chown app /data
USER app
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,os;urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz')"
# One worker on purpose: rate limiter, locks and scheduler are in-process.
CMD ["sh", "-c", "exec /srv/.venv/bin/uvicorn index:app --host 0.0.0.0 --port ${PORT} --workers 1 --proxy-headers"]
