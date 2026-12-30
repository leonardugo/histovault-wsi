# Multi-stage hardened container for HistoVault WSI Platform
FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libtiff6 libjpeg62-turbo zlib1g && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip wheel --wheel-dir=/wheels -r requirements.txt

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    WSI_DATA_DIR=/data

RUN apt-get update && apt-get install -y --no-install-recommends \
    libtiff6 libjpeg62-turbo zlib1g libopenslide0 curl && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 1001 histovault \
    && useradd --uid 1001 --gid histovault --shell /usr/sbin/nologin --create-home histovault

COPY --from=builder /wheels /wheels
RUN pip install --no-cache-dir /wheels/* && rm -rf /wheels

WORKDIR /app
COPY --chown=histovault:histovault backend /app/backend
COPY --chown=histovault:histovault frontend /app/frontend
COPY --chown=histovault:histovault hpc /app/hpc
COPY --chown=histovault:histovault benchmarks /app/benchmarks

RUN mkdir -p /data && chown -R histovault:histovault /data
USER histovault

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
