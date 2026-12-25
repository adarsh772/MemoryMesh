# syntax=docker/dockerfile:1.7

# ---- Admin UI ---------------------------------------------------------------
FROM node:22-alpine AS admin
WORKDIR /src/admin
COPY admin/package.json admin/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY admin/ ./
RUN npm run build

# ---- Python dependencies + source ------------------------------------------
FROM python:3.12-slim-bookworm AS builder
ENV PIP_NO_CACHE_DIR=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
RUN pip install "uv==0.11.23"
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY app ./app
COPY memorymesh ./memorymesh
COPY alembic ./alembic
COPY alembic.ini ./
COPY benchmarks ./benchmarks

# ---- Runtime ---------------------------------------------------------------
FROM python:3.12-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:${PATH}"
RUN groupadd --system --gid 10001 memorymesh \
    && useradd --system --uid 10001 --gid memorymesh --home /app --shell /usr/sbin/nologin memorymesh
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/app /app/app
COPY --from=builder /app/memorymesh /app/memorymesh
COPY --from=builder /app/alembic /app/alembic
COPY --from=builder /app/alembic.ini /app/alembic.ini
COPY --from=builder /app/benchmarks /app/benchmarks
COPY --from=admin /src/admin/dist /app/admin/dist
RUN chown -R memorymesh:memorymesh /app
USER memorymesh
EXPOSE 8000 9101
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
