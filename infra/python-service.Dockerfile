FROM ghcr.io/astral-sh/uv:0.13 AS uv

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app

ARG PACKAGE
# Dependencies first, from manifests only, so this layer is reused until a dependency changes.
COPY pyproject.toml uv.lock ./
COPY libs/common/pyproject.toml libs/common/
COPY services/gateway/pyproject.toml services/gateway/
COPY services/control-plane/pyproject.toml services/control-plane/
COPY services/trace-worker/pyproject.toml services/trace-worker/
COPY services/eval-runner/pyproject.toml services/eval-runner/
COPY services/mcp-server/pyproject.toml services/mcp-server/
COPY apps/refund-agent/pyproject.toml apps/refund-agent/
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    uv sync --frozen --no-dev --no-install-workspace --package ${PACKAGE}

COPY libs libs
COPY services services
COPY apps apps
COPY config config
RUN --mount=from=uv,source=/uv,target=/bin/uv \
    uv sync --frozen --no-dev --package ${PACKAGE}

# The gateway's embedding model is baked in, so containers start offline and fast.
ARG EMBEDDING_MODEL=""
RUN if [ -n "$EMBEDDING_MODEL" ]; then \
      /app/.venv/bin/python -c "import sys; from fastembed import TextEmbedding; TextEmbedding(sys.argv[1], cache_dir='/app/models')" "$EMBEDDING_MODEL" \
      && chmod -R a+rX /app/models; \
    fi

RUN useradd --system --no-create-home app
USER app
ENV PATH=/app/.venv/bin:$PATH
ARG APP
ENV APP=${APP}
EXPOSE 8000
# Only Caddy can reach this port, so its forwarded client IP is trusted.
CMD ["sh", "-c", "exec uvicorn \"$APP\" --host 0.0.0.0 --port 8000 --no-server-header --forwarded-allow-ips '*' --timeout-graceful-shutdown 20"]
