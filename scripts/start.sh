#!/usr/bin/env bash
# Local entry point for ctxlens (PM2 or manual).
set -euo pipefail
cd "$(dirname "$0")/.."
exec .venv/bin/ctxlens serve \
  --host "${CTXLENS_HOST:-127.0.0.1}" \
  --port "${CTXLENS_PORT:-8058}" \
  --log-level "${CTXLENS_LOG_LEVEL:-info}"
