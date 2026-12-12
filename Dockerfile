# syntax=docker/dockerfile:1
#
# Two ways to use this image:
#
#   # 1. Demo only — synthetic corpus, no database, no backend.
#   docker build -t ctxlens . && docker run --rm -p 8080:8080 ctxlens demo
#
#   # 2. Live viewer against a gateway's raw log collection.
#   docker run --rm -p 8080:8080 \
#     -e CTXLENS_MONGO_URL=mongodb://host.docker.internal:27017 \
#     --add-host host.docker.internal:host-gateway ctxlens serve
#
# The container always binds 0.0.0.0 (it is a container, not a host process);
# publish it to 127.0.0.1 on the host if the data is sensitive.

FROM python:3.12-slim AS build

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

# uv is a single static binary; copying it from the official image avoids
# pulling in a package manager we would only use once.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# Dependency layer first: it only changes when the lockfile changes.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-install-project --extra tokens

COPY src ./src
COPY web ./web
RUN uv sync --frozen --extra tokens


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

# Run as a non-root user: the viewer only reads, so it needs no privileges.
RUN useradd --create-home --uid 10001 ctxlens
WORKDIR /app

COPY --from=build --chown=ctxlens:ctxlens /app /app

USER ctxlens
EXPOSE 8080

# `demo` is the default so `docker run <image>` shows something useful without
# a database. Pass `serve` to point it at a real collection.
ENTRYPOINT ["ctxlens"]
CMD ["demo", "--out", "/tmp/demo", "--serve", "--host", "0.0.0.0", "--port", "8080"]
