FROM node:24-slim AS frontend-builder

WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS agy-builder
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && \
    curl -fsSL --retry 3 https://antigravity.google/cli/install.sh -o /tmp/install-agy.sh && \
    bash /tmp/install-agy.sh --dir /opt/agy && /opt/agy/agy --version

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    APP_HOST=0.0.0.0 \
    APP_PORT=8000 \
    INTEL_DATA_DIR=/data

WORKDIR /app
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --extra modal --no-install-project
ENV PATH="/app/.venv/bin:$PATH"

COPY --from=agy-builder /opt/agy/agy /usr/local/bin/agy
COPY backend ./backend
COPY intel ./intel
COPY --from=frontend-builder /app/frontend/dist ./frontend/dist

RUN useradd --create-home --shell /usr/sbin/nologin appuser && \
    mkdir -p /data && \
    chown -R appuser:appuser /app /data

USER appuser
RUN agy --version && agy login --help 2>&1 | grep -q -- "--no-browser"
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/intel/health', timeout=3)"

CMD ["python", "-m", "backend.main"]
