# ══════════════════════════════════════════════════════════════════════
#  GSaralCloud MRA Agentic Platform
#  Single image: FastAPI + LangGraph agents + static UI.
# ══════════════════════════════════════════════════════════════════════
FROM python:3.11-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# libpq is needed by psycopg[binary] at runtime; curl backs the healthcheck.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libpq5 curl \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies first so the layer caches across source edits.
COPY requirements.txt .
RUN pip install -r requirements.txt

# Application source
COPY core/    ./core/
COPY mra/     ./mra/
COPY app/     ./app/
COPY scripts/ ./scripts/
COPY data/    ./data/

# Layer 6 writes here. Created before the USER switch so it is writable.
RUN mkdir -p /app/reports

# Run unprivileged. The container writes nothing outside /tmp.
RUN useradd --create-home --uid 10001 gsaral \
 && chown -R gsaral:gsaral /app
USER gsaral

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://localhost:8000/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
