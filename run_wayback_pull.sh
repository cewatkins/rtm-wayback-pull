#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${PYTHON_BIN:-$SCRIPT_DIR/.venv/bin/python}"
CRAWL_DEPTH="${CRAWL_DEPTH:-3}"
CRAWL_MAX_PAGES="${CRAWL_MAX_PAGES:-2000}"
HTTP_RETRIES="${HTTP_RETRIES:-10}"
HTTP_TIMEOUT="${HTTP_TIMEOUT:-60}"
CDX_RETRIES="${CDX_RETRIES:-14}"
CDX_TIMEOUT="${CDX_TIMEOUT:-60}"
REQUEST_DELAY="${REQUEST_DELAY:-0.35}"

if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "Python executable not found at: $PYTHON_BIN" >&2
  echo "Set PYTHON_BIN=/path/to/python and retry." >&2
  exit 1
fi

exec "$PYTHON_BIN" "$SCRIPT_DIR/wayback_pull.py" \
  --domain rockthemountain.com \
  --from-year 2000 \
  --to-year 2009 \
  --workers 6 \
  --crawl-depth "$CRAWL_DEPTH" \
  --crawl-max-pages "$CRAWL_MAX_PAGES" \
  --http-retries "$HTTP_RETRIES" \
  --http-timeout "$HTTP_TIMEOUT" \
  --cdx-retries "$CDX_RETRIES" \
  --cdx-timeout "$CDX_TIMEOUT" \
  --request-delay "$REQUEST_DELAY" \
  "$@"
