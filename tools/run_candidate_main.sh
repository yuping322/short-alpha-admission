#!/usr/bin/env bash
# Execute the candidate book from an isolated, pinned worktree.  This script
# is deliberately separate from the formal release pipeline.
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

CONTROL_PROJECT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT="${SAA_CANDIDATE_PROJECT:?SAA_CANDIDATE_PROJECT must point to the isolated frozen worktree}"
STATE_ROOT="${SAA_CANDIDATE_STATE_ROOT:-$HOME/.short-alpha-admission/candidate-state}"
FORMAL_STATE_ROOT="${SAA_FORMAL_STATE_ROOT:-$HOME/.short-alpha-admission/formal-state}"
# Lower-level path helpers use SAA_STATE_ROOT; keep every candidate artifact
# under the isolated candidate state tree selected above.
export SAA_STATE_ROOT="$STATE_ROOT"
PYTHON="${SAA_CANDIDATE_PYTHON:-$PROJECT/.venv/bin/python}"
PROFILE="${SAA_CANDIDATE_PROFILE:-$PROJECT/config/strategy_profiles/forward_paper_candidates_v2.yaml}"
BOOK_ID="${SAA_CANDIDATE_BOOK_ID:-forward_paper_candidates_v2_main}"
PREVIOUS_BOOK_ID="${SAA_CANDIDATE_SUPERSEDES_BOOK_ID:-}"
POLICY="${SAA_CANDIDATE_REGIME_POLICY:-$PROJECT/config/regime/activation_policy.forward_holdout_v1.yaml}"
BASELINE_RUN_ID="${SAA_CANDIDATE_BASELINE_RUN_ID:-unified_four_strategy_long_v1_20260718c}"
OUTPUT_ROOT="${SAA_CANDIDATE_OUTPUT_ROOT:-$STATE_ROOT/paper}"
REGIME_ROOT="${SAA_CANDIDATE_REGIME_OUTPUT_ROOT:-$STATE_ROOT/regime_checks}"
REVIEW_ROOT="${SAA_CANDIDATE_REVIEW_ROOT:-$STATE_ROOT/rolling/$BOOK_ID}"
TRADE_DATE="${1:-$(date +%F)}"
LOG_DIR="$STATE_ROOT/logs"
LOCK_FILE="/tmp/short_alpha_candidate_main.lock"
LOG_FILE="$LOG_DIR/candidate_main_${TRADE_DATE//-/}.log"
HISTORY_DAYS="${SAA_CANDIDATE_HISTORY_DAYS:-800}"
RUN_REVIEWS="${SAA_CANDIDATE_RUN_REVIEWS:-0}"
SOURCE_TIMEOUT_SECONDS="${SAA_CANDIDATE_SOURCE_TIMEOUT_SECONDS:-1800}"
STRATEGY_TIMEOUT_SECONDS="${SAA_CANDIDATE_STRATEGY_TIMEOUT_SECONDS:-1800}"

for required_path in "$PROJECT/.git" "$PYTHON" "$PROFILE" "$POLICY" "$CONTROL_PROJECT/ops/candidate_index.py"; do
    if [ ! -e "$required_path" ]; then
        echo "required candidate input is missing: $required_path" >&2
        exit 2
    fi
done
if [ ! -x "$PYTHON" ]; then
    echo "candidate Python is not executable: $PYTHON" >&2
    exit 2
fi
if [ "$RUN_REVIEWS" != "0" ] && [ "$RUN_REVIEWS" != "1" ]; then
    echo "SAA_CANDIDATE_RUN_REVIEWS must be 0 or 1" >&2
    exit 2
fi
if ! git -C "$PROJECT" diff --quiet || ! git -C "$PROJECT" diff --cached --quiet; then
    echo "candidate worktree must be clean before it can be pinned" >&2
    exit 2
fi

HISTORY_START="$("$PYTHON" -c 'from datetime import date,timedelta; import sys; print(date.fromisoformat(sys.argv[1])-timedelta(days=int(sys.argv[2])))' "$TRADE_DATE" "$HISTORY_DAYS")"
STRATEGY_IDS="$(env PYTHONPATH="$PROJECT/src" "$PYTHON" - "$PROFILE" <<'PY'
import sys
from pathlib import Path
from short_alpha_admission.config import load_config
for allocation in load_config(Path(sys.argv[1])).allocations:
    if allocation.enabled:
        print(allocation.strategy_id)
PY
)"
STRATEGY_COUNT="$(printf '%s\n' "$STRATEGY_IDS" | awk 'NF {count += 1} END {print count + 0}')"
if git -C "$PROJECT" symbolic-ref -q HEAD >/dev/null; then
    echo "candidate worktree must use a detached, frozen commit" >&2
    exit 2
fi

mkdir -p "$LOG_DIR"
if [ -e "$LOCK_FILE" ] && kill -0 "$(cat "$LOCK_FILE" 2>/dev/null || true)" 2>/dev/null; then
    echo "candidate pipeline already running" >> "$LOG_FILE"
    exit 0
fi
printf '%s\n' "$$" > "$LOCK_FILE"
trap 'rm -f "$LOCK_FILE"' EXIT

COMMIT="$(git -C "$PROJECT" rev-parse HEAD)"
FAILURE_COUNT=0

run_timed() {
    local timeout_seconds="$1"
    shift
    "$PYTHON" -u "$PROJECT/ops/run_with_timeout.py" --timeout "$timeout_seconds" -- "$@"
}

if run_timed 120 "$PYTHON" -u "$PROJECT/ops/trading_day.py" \
    --calendar "${SAA_DATA_ROOT:?SAA_DATA_ROOT is required}/tushare/trade_cal/all.parquet" \
    --trade-date "$TRADE_DATE" >> "$LOG_FILE" 2>&1; then
    :
else
    TRADING_DAY_STATUS=$?
    if [ "$TRADING_DAY_STATUS" -eq 3 ]; then
        printf '[%s] market closed; no candidate session due for %s\n' "$(date '+%F %T')" "$TRADE_DATE" >> "$LOG_FILE"
        exit 0
    fi
    printf '[%s] candidate trading-day preflight unknown; continue fail-closed\n' "$(date '+%F %T')" >> "$LOG_FILE"
fi

printf '[%s] candidate pinned commit=%s trade_date=%s\n' "$(date '+%F %T')" "$COMMIT" "$TRADE_DATE" >> "$LOG_FILE"
cd "$PROJECT"
while IFS= read -r STRATEGY_ID; do
    STRATEGY_BOOK_ID="${BOOK_ID}_${STRATEGY_ID}"
    if [ ! -f "$OUTPUT_ROOT/$STRATEGY_BOOK_ID/book_config.json" ]; then
        SUPERSEDES_ARGS=()
        if [ -n "$PREVIOUS_BOOK_ID" ] && [ -f "$OUTPUT_ROOT/${PREVIOUS_BOOK_ID}_${STRATEGY_ID}/book_config.json" ]; then
            SUPERSEDES_ARGS=(--supersedes-book "$OUTPUT_ROOT/${PREVIOUS_BOOK_ID}_${STRATEGY_ID}")
        fi
        run_timed "$STRATEGY_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/run_paper.py" \
            --paper-init --book-kind FORWARD --run-id "$STRATEGY_BOOK_ID" \
            --profile "$PROFILE" --output-root "$OUTPUT_ROOT" \
            --strategies "$STRATEGY_ID" --activation-policy "$POLICY" \
            --first-eligible-trade-date "$TRADE_DATE" \
            "${SUPERSEDES_ARGS[@]}" \
            >> "$LOG_FILE" 2>&1
    fi
done <<< "$STRATEGY_IDS"
# The formal job publishes the same shared daily inputs 90 minutes earlier.
# Reuse them when ready; independently refresh only as a recovery path.
printf '[%s] rebuild GDHS PIT panel through %s\n' "$(date '+%F %T')" "$TRADE_DATE" >> "$LOG_FILE"
if ! run_timed "$SOURCE_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/pull_gdhs_data.py" \
    --skip-download --data-root "${SAA_DATA_ROOT:?SAA_DATA_ROOT is required}" \
    --through-date "$TRADE_DATE" >> "$LOG_FILE" 2>&1; then
    # If the formal job did not publish today's calendar, recover the shared
    # daily datasets first and then rebuild the PIT panel deterministically.
    run_timed "$SOURCE_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/run_daily_refresh.py" \
        refresh --trade-date "$TRADE_DATE" --with-extended >> "$LOG_FILE" 2>&1
    run_timed "$SOURCE_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/pull_gdhs_data.py" \
        --skip-download --data-root "$SAA_DATA_ROOT" --through-date "$TRADE_DATE" \
        >> "$LOG_FILE" 2>&1
fi
run_timed "$SOURCE_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/record_existing_pit_receipts.py" \
    --data-root "$SAA_DATA_ROOT" --trade-date "$TRADE_DATE" --allow-existing >> "$LOG_FILE" 2>&1
if ! run_timed "$SOURCE_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/daily_refresh.py" \
    publish-existing --trade-date "$TRADE_DATE" --profile "$PROFILE" >> "$LOG_FILE" 2>&1; then
    run_timed "$SOURCE_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/daily_refresh.py" \
        refresh --trade-date "$TRADE_DATE" --profile "$PROFILE" >> "$LOG_FILE" 2>&1
fi
run_timed "$SOURCE_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/regime_check.py" \
    --trade-date "$TRADE_DATE" --profile "$PROFILE" --policy "$POLICY" \
    --output-dir "$REGIME_ROOT/trade_date=$TRADE_DATE" >> "$LOG_FILE" 2>&1
while IFS= read -r STRATEGY_ID; do
    STRATEGY_BOOK_ID="${BOOK_ID}_${STRATEGY_ID}"
    SESSION_MANIFEST="$OUTPUT_ROOT/$STRATEGY_BOOK_ID/sessions/trade_date=$TRADE_DATE/manifest.json"
    if "$PYTHON" - "$SESSION_MANIFEST" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
try:
    payload = json.loads(path.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    raise SystemExit(1)
raise SystemExit(0 if payload.get("status") == "COMPLETE" else 1)
PY
    then
        printf '[%s] candidate strategy already complete: %s\n' "$(date '+%F %T')" "$STRATEGY_ID" >> "$LOG_FILE"
        if ! run_timed "$STRATEGY_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/forward_paper_check.py" \
            --book "$OUTPUT_ROOT/$STRATEGY_BOOK_ID" --trade-date "$TRADE_DATE" >> "$LOG_FILE" 2>&1; then
            printf '[%s] candidate completed session failed recheck: %s\n' "$(date '+%F %T')" "$STRATEGY_ID" >> "$LOG_FILE"
            FAILURE_COUNT=$((FAILURE_COUNT + 1))
        fi
        continue
    fi
    printf '[%s] candidate strategy=%s book=%s\n' "$(date '+%F %T')" "$STRATEGY_ID" "$STRATEGY_BOOK_ID" >> "$LOG_FILE"
    if ! run_timed "$STRATEGY_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/run_paper.py" \
        --book-kind FORWARD --trade-date "$TRADE_DATE" --history-start "$HISTORY_START" \
        --run-id "$STRATEGY_BOOK_ID" --profile "$PROFILE" --output-root "$OUTPUT_ROOT" \
        --strategies "$STRATEGY_ID" --activation-policy "$POLICY" \
        --regime-check-dir "$REGIME_ROOT/trade_date=$TRADE_DATE" --gen-html \
        >> "$LOG_FILE" 2>&1; then
        printf '[%s] candidate strategy failed: %s stage=paper\n' "$(date '+%F %T')" "$STRATEGY_ID" >> "$LOG_FILE"
        FAILURE_COUNT=$((FAILURE_COUNT + 1))
        continue
    fi
    if ! run_timed "$STRATEGY_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/forward_paper_check.py" \
        --book "$OUTPUT_ROOT/$STRATEGY_BOOK_ID" --trade-date "$TRADE_DATE" >> "$LOG_FILE" 2>&1; then
        printf '[%s] candidate strategy failed: %s stage=check\n' "$(date '+%F %T')" "$STRATEGY_ID" >> "$LOG_FILE"
        FAILURE_COUNT=$((FAILURE_COUNT + 1))
        continue
    fi
    if [ "$RUN_REVIEWS" = "1" ]; then
        if ! run_timed "$STRATEGY_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/run_review.py" \
            longitudinal --run-dir "$FORMAL_STATE_ROOT/short_alpha_review/runs/$BASELINE_RUN_ID" \
            --paper-dir "$OUTPUT_ROOT/$STRATEGY_BOOK_ID" \
            --output-dir "$REVIEW_ROOT/strategy=$STRATEGY_ID/trade_date=$TRADE_DATE" \
            --activation-policy "$POLICY" --overwrite >> "$LOG_FILE" 2>&1; then
            printf '[%s] candidate strategy failed: %s stage=review\n' "$(date '+%F %T')" "$STRATEGY_ID" >> "$LOG_FILE"
            FAILURE_COUNT=$((FAILURE_COUNT + 1))
        fi
    fi
done <<< "$STRATEGY_IDS"
if ! run_timed "$SOURCE_TIMEOUT_SECONDS" env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/candidate_inventory_check.py" \
    --output-root "$OUTPUT_ROOT" --book-prefix "$BOOK_ID" --profile "$PROFILE" \
    --trade-date "$TRADE_DATE" >> "$LOG_FILE" 2>&1; then
    printf '[%s] candidate inventory check failed\n' "$(date '+%F %T')" >> "$LOG_FILE"
    FAILURE_COUNT=$((FAILURE_COUNT + 1))
fi
if ! run_timed "$SOURCE_TIMEOUT_SECONDS" env PYTHONPATH="$CONTROL_PROJECT/src" "$PYTHON" -u "$CONTROL_PROJECT/ops/candidate_index.py" \
    --output-root "$OUTPUT_ROOT" --book-prefix "$BOOK_ID" --profile "$PROFILE" \
    --trade-date "$TRADE_DATE" --refresh-reports >> "$LOG_FILE" 2>&1; then
    printf '[%s] candidate daily index generation failed\n' "$(date '+%F %T')" >> "$LOG_FILE"
    FAILURE_COUNT=$((FAILURE_COUNT + 1))
fi

"$PYTHON" - "$STATE_ROOT/candidate-manifest-${TRADE_DATE}.json" "$COMMIT" "$TRADE_DATE" "$BOOK_ID" "$STRATEGY_COUNT" "$HISTORY_DAYS" "$PROFILE" "$RUN_REVIEWS" "$FAILURE_COUNT" "$CONTROL_PROJECT/../release-manifest.json" <<'PY'
import json
import sys
from pathlib import Path

path, commit, trade_date, book_prefix, strategy_count, history_days, profile, run_reviews, failure_count, control_manifest = sys.argv[1:]
controller = None
try:
    controller = json.loads(Path(control_manifest).read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    pass
payload = {
    "source": "pinned-worktree", "git_commit": commit, "trade_date": trade_date,
    "book_prefix": book_prefix, "strategy_count": int(strategy_count),
    "isolation": "one-process-per-strategy", "history_days": int(history_days),
    "profile": profile, "reviews_run": run_reviews == "1",
    "failure_count": int(failure_count), "controller_release": controller,
}
Path(path).write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
PY
printf '[%s] candidate completed commit=%s\n' "$(date '+%F %T')" "$COMMIT" >> "$LOG_FILE"
if [ "$FAILURE_COUNT" -ne 0 ]; then
    printf '[%s] candidate completed with failure_count=%s\n' "$(date '+%F %T')" "$FAILURE_COUNT" >> "$LOG_FILE"
    exit 1
fi
