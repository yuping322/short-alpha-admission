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


# Candidate computation and reporting set their source roots explicitly.
unset PYTHONPATH

CONTROL_PROJECT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="${SAA_CANDIDATE_PROJECT:?SAA_CANDIDATE_PROJECT is required}"
STATE_ROOT="${SAA_CANDIDATE_STATE_ROOT:?SAA_CANDIDATE_STATE_ROOT is required}"
PYTHON="${SAA_CANDIDATE_PYTHON:?SAA_CANDIDATE_PYTHON is required}"
DATA_ROOT="${SAA_DATA_ROOT:?SAA_DATA_ROOT is required}"
BOOK_ID="${SAA_CANDIDATE_BOOK_ID:?SAA_CANDIDATE_BOOK_ID is required}"
TRADE_DATE="${1:-$(date +%F)}"
# Catch-up may execute an earlier trade date, so keep guard evidence on the
# stable controller log instead of a target-date file that may never be made.
LOG_FILE="$STATE_ROOT/logs/cron.log"
mkdir -p "$STATE_ROOT/logs" "$STATE_ROOT/alerts" "$STATE_ROOT/scheduler"

cd "$CONTROL_PROJECT"
exec "$PYTHON" -u -m ops.job_guard \
    --job candidate --trade-date "$TRADE_DATE" \
    --state-file "$STATE_ROOT/scheduler/candidate.json" \
    --alert-dir "$STATE_ROOT/alerts" --log-file "$LOG_FILE" \
    --timeout "${SAA_CANDIDATE_JOB_TIMEOUT_SECONDS:-21600}" -- \
    "$PYTHON" -u -m ops.candidate_schedule \
    --output-root "$STATE_ROOT/paper" --book-prefix "$BOOK_ID" \
    --calendar "$DATA_ROOT/tushare/trade_cal/all.parquet" \
    --runner "$CONTROL_PROJECT/tools/run_candidate_main.sh" --trade-date "$TRADE_DATE"
