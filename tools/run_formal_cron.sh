#!/usr/bin/env bash
set -euo pipefail

if [ -n "${SAA_ENV_FILE:-}" ]; then
    if [ ! -r "$SAA_ENV_FILE" ]; then
        echo "SAA_ENV_FILE is not readable: $SAA_ENV_FILE" >&2
        exit 2
    fi
    set -a
    . "$SAA_ENV_FILE"
    set +a
fi

PROJECT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_ROOT="${SAA_STATE_ROOT:?SAA_STATE_ROOT is required}"
DATA_ROOT="${SAA_DATA_ROOT:?SAA_DATA_ROOT is required}"
BOOK_ID="${SAA_PAPER_BOOK_ID:?SAA_PAPER_BOOK_ID is required}"
PYTHON="${SAA_PYTHON:-$PROJECT/../venv/bin/python}"
TRADE_DATE="${1:-$(date +%F)}"
LOG_FILE="$STATE_ROOT/logs/forward_paper_${TRADE_DATE//-/}.log"
mkdir -p "$STATE_ROOT/logs" "$STATE_ROOT/short_alpha_review/alerts" "$STATE_ROOT/scheduler"

exec "$PYTHON" -u "$PROJECT/ops/job_guard.py" \
    --job formal --trade-date "$TRADE_DATE" \
    --state-file "$STATE_ROOT/scheduler/formal.json" \
    --alert-dir "$STATE_ROOT/short_alpha_review/alerts" \
    --log-file "$LOG_FILE" --timeout "${SAA_FORMAL_JOB_TIMEOUT_SECONDS:-5400}" -- \
    "$PYTHON" -u "$PROJECT/ops/formal_schedule.py" \
    --book "$STATE_ROOT/short_alpha_review/paper/$BOOK_ID" \
    --calendar "$DATA_ROOT/tushare/trade_cal/all.parquet" \
    --pipeline "$PROJECT/daily_paper_pipeline.sh" --trade-date "$TRADE_DATE"
