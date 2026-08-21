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

# Never let an inherited developer path override the frozen computation package.
unset PYTHONPATH

CONTROL_PROJECT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="${SAA_FORMAL_PROJECT:?SAA_FORMAL_PROJECT must point to the frozen computation release}"
STATE_ROOT="${SAA_STATE_ROOT:?SAA_STATE_ROOT is required}"
DATA_ROOT="${SAA_DATA_ROOT:?SAA_DATA_ROOT is required}"
BOOK_ID="${SAA_PAPER_BOOK_ID:?SAA_PAPER_BOOK_ID is required}"
PYTHON="${SAA_FORMAL_PYTHON:?SAA_FORMAL_PYTHON must point to the frozen computation Python}"
export SAA_PYTHON="$PYTHON"
TRADE_DATE="${1:-$(date +%F)}"
# The scheduler may catch up an earlier trade date than the invocation date.
# Point guard state and alerts at the controller log, which always exists;
# the scheduler output identifies the date-specific pipeline log.
LOG_FILE="$STATE_ROOT/logs/cron.log"

for required_path in "$PROJECT/ops/bin/daily_paper_pipeline.sh" "$PYTHON" "$CONTROL_PROJECT/ops/job_guard.py" "$CONTROL_PROJECT/ops/formal_schedule.py" "$CONTROL_PROJECT/ops/pending_namechange.py" "$CONTROL_PROJECT/tools/run_formal_session.sh"; do
    if [ ! -e "$required_path" ]; then
        echo "required formal input is missing: $required_path" >&2
        exit 2
    fi
done
if [ ! -x "$PYTHON" ]; then
    echo "formal Python is not executable: $PYTHON" >&2
    exit 2
fi
mkdir -p "$STATE_ROOT/logs" "$STATE_ROOT/short_alpha_review/alerts" "$STATE_ROOT/scheduler"

cd "$CONTROL_PROJECT"
exec "$PYTHON" -u -m ops.job_guard \
    --job formal --trade-date "$TRADE_DATE" \
    --state-file "$STATE_ROOT/scheduler/formal.json" \
    --alert-dir "$STATE_ROOT/short_alpha_review/alerts" \
    --log-file "$LOG_FILE" --timeout "${SAA_FORMAL_JOB_TIMEOUT_SECONDS:-5400}" -- \
    "$PYTHON" -u -m ops.formal_schedule \
    --book "$STATE_ROOT/short_alpha_review/paper/$BOOK_ID" \
    --calendar "$DATA_ROOT/tushare/trade_cal/all.parquet" \
    --pipeline "$CONTROL_PROJECT/tools/run_formal_session.sh" --trade-date "$TRADE_DATE"
