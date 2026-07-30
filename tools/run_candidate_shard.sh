#!/usr/bin/env bash
# One isolated candidate shard. Invoked by run_candidate_main with bounded parallelism.
set -euo pipefail

STRATEGY_ID="${1:?strategy id is required}"
: "${PROJECT:?}" "${PYTHON:?}" "${OUTPUT_ROOT:?}" "${BOOK_ID:?}" "${TRADE_DATE:?}"
: "${HISTORY_START:?}" "${PROFILE:?}" "${POLICY:?}" "${REGIME_ROOT:?}" "${LOG_FILE:?}"

STRATEGY_BOOK_ID="${BOOK_ID}_${STRATEGY_ID}"
SESSION_MANIFEST="$OUTPUT_ROOT/$STRATEGY_BOOK_ID/sessions/trade_date=$TRADE_DATE/manifest.json"
BOOK_HISTORY_START="$(env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/book_history_start.py" \
    --book "$OUTPUT_ROOT/$STRATEGY_BOOK_ID" --default "$HISTORY_START")"

run_timed() {
    local timeout_seconds="$1"
    shift
    "$PYTHON" -u "$PROJECT/ops/run_with_timeout.py" --timeout "$timeout_seconds" -- "$@"
}

check_book() {
    run_timed "$STRATEGY_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/forward_paper_check.py" \
        --book "$OUTPUT_ROOT/$STRATEGY_BOOK_ID" --trade-date "$TRADE_DATE" \
        --max-active-lot-too-small-ratio "$MAX_ACTIVE_LOT_TOO_SMALL_RATIO" \
        --min-active-fill-ratio "$MIN_ACTIVE_FILL_RATIO" \
        --max-daily-zero-signal-streak "$MAX_DAILY_ZERO_SIGNAL_STREAK"
}

if "$PYTHON" - "$SESSION_MANIFEST" <<'PY'
import json
import sys
from pathlib import Path
try:
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    raise SystemExit(1)
raise SystemExit(0 if payload.get("status") == "COMPLETE" else 1)
PY
then
    printf '[%s] candidate strategy already complete: %s\n' "$(date '+%F %T')" "$STRATEGY_ID" >> "$LOG_FILE"
else
    printf '[%s] candidate strategy=%s book=%s\n' "$(date '+%F %T')" "$STRATEGY_ID" "$STRATEGY_BOOK_ID" >> "$LOG_FILE"
    run_timed "$STRATEGY_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/run_paper.py" \
        --book-kind FORWARD --trade-date "$TRADE_DATE" --history-start "$BOOK_HISTORY_START" \
        --run-id "$STRATEGY_BOOK_ID" --profile "$PROFILE" --output-root "$OUTPUT_ROOT" \
        --strategies "$STRATEGY_ID" --activation-policy "$POLICY" \
        --regime-check-dir "$REGIME_ROOT/trade_date=$TRADE_DATE" --gen-html >> "$LOG_FILE" 2>&1
fi
check_book >> "$LOG_FILE" 2>&1

if [ "$RUN_REVIEWS" = "1" ]; then
    run_timed "$STRATEGY_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/run_review.py" \
        longitudinal --run-dir "$FORMAL_STATE_ROOT/short_alpha_review/runs/$BASELINE_RUN_ID" \
        --paper-dir "$OUTPUT_ROOT/$STRATEGY_BOOK_ID" \
        --output-dir "$REVIEW_ROOT/strategy=$STRATEGY_ID/trade_date=$TRADE_DATE" \
        --activation-policy "$POLICY" --overwrite >> "$LOG_FILE" 2>&1
fi
