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

PROJECT="${SAA_CANDIDATE_PROJECT:?SAA_CANDIDATE_PROJECT must point to the isolated main worktree}"
STATE_ROOT="${SAA_CANDIDATE_STATE_ROOT:-$HOME/.short-alpha-admission/candidate-state}"
FORMAL_STATE_ROOT="${SAA_FORMAL_STATE_ROOT:-$HOME/.short-alpha-admission/formal-state}"
# Lower-level path helpers use SAA_STATE_ROOT; keep every candidate artifact
# under the isolated candidate state tree selected above.
export SAA_STATE_ROOT="$STATE_ROOT"
PYTHON="${SAA_CANDIDATE_PYTHON:-$PROJECT/.venv/bin/python}"
PROFILE="${SAA_CANDIDATE_PROFILE:-$PROJECT/config/strategy_profiles/forward_paper_candidates_v2.yaml}"
BOOK_ID="${SAA_CANDIDATE_BOOK_ID:-forward_paper_candidates_v2_main}"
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

for required_path in "$PROJECT/.git" "$PYTHON" "$PROFILE" "$POLICY"; do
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

printf '[%s] candidate pinned commit=%s trade_date=%s\n' "$(date '+%F %T')" "$COMMIT" "$TRADE_DATE" >> "$LOG_FILE"
cd "$PROJECT"
while IFS= read -r STRATEGY_ID; do
    STRATEGY_BOOK_ID="${BOOK_ID}_${STRATEGY_ID}"
    if [ ! -f "$OUTPUT_ROOT/$STRATEGY_BOOK_ID/book_config.json" ]; then
        env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/run_paper.py" \
            --paper-init --book-kind FORWARD --run-id "$STRATEGY_BOOK_ID" \
            --profile "$PROFILE" --output-root "$OUTPUT_ROOT" \
            --strategies "$STRATEGY_ID" --activation-policy "$POLICY" \
            --first-eligible-trade-date "$TRADE_DATE" \
            >> "$LOG_FILE" 2>&1
    fi
done <<< "$STRATEGY_IDS"
# The formal job publishes the same shared daily inputs 90 minutes earlier.
# Reuse them when ready; independently refresh only as a recovery path.
printf '[%s] rebuild GDHS PIT panel through %s\n' "$(date '+%F %T')" "$TRADE_DATE" >> "$LOG_FILE"
if ! env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/pull_gdhs_data.py" \
    --skip-download --data-root "${SAA_DATA_ROOT:?SAA_DATA_ROOT is required}" \
    --through-date "$TRADE_DATE" >> "$LOG_FILE" 2>&1; then
    # If the formal job did not publish today's calendar, recover the shared
    # daily datasets first and then rebuild the PIT panel deterministically.
    env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/run_daily_refresh.py" \
        refresh --trade-date "$TRADE_DATE" --with-extended >> "$LOG_FILE" 2>&1
    env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/pull_gdhs_data.py" \
        --skip-download --data-root "$SAA_DATA_ROOT" --through-date "$TRADE_DATE" \
        >> "$LOG_FILE" 2>&1
fi
env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/record_existing_pit_receipts.py" \
    --data-root "$SAA_DATA_ROOT" --trade-date "$TRADE_DATE" >> "$LOG_FILE" 2>&1
if ! env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/daily_refresh.py" \
    publish-existing --trade-date "$TRADE_DATE" --profile "$PROFILE" >> "$LOG_FILE" 2>&1; then
    env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/daily_refresh.py" \
        refresh --trade-date "$TRADE_DATE" --profile "$PROFILE" >> "$LOG_FILE" 2>&1
fi
env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/regime_check.py" \
    --trade-date "$TRADE_DATE" --profile "$PROFILE" --policy "$POLICY" \
    --output-dir "$REGIME_ROOT/trade_date=$TRADE_DATE" >> "$LOG_FILE" 2>&1
while IFS= read -r STRATEGY_ID; do
    STRATEGY_BOOK_ID="${BOOK_ID}_${STRATEGY_ID}"
    printf '[%s] candidate strategy=%s book=%s\n' "$(date '+%F %T')" "$STRATEGY_ID" "$STRATEGY_BOOK_ID" >> "$LOG_FILE"
    env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/run_paper.py" \
        --book-kind FORWARD --trade-date "$TRADE_DATE" --history-start "$HISTORY_START" \
        --run-id "$STRATEGY_BOOK_ID" --profile "$PROFILE" --output-root "$OUTPUT_ROOT" \
        --strategies "$STRATEGY_ID" --activation-policy "$POLICY" \
        --regime-check-dir "$REGIME_ROOT/trade_date=$TRADE_DATE" --no-gen-html \
        >> "$LOG_FILE" 2>&1
    env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/forward_paper_check.py" \
        --book "$OUTPUT_ROOT/$STRATEGY_BOOK_ID" --trade-date "$TRADE_DATE" >> "$LOG_FILE" 2>&1
    if [ "$RUN_REVIEWS" = "1" ]; then
        env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/run_review.py" \
            longitudinal --run-dir "$FORMAL_STATE_ROOT/short_alpha_review/runs/$BASELINE_RUN_ID" \
            --paper-dir "$OUTPUT_ROOT/$STRATEGY_BOOK_ID" \
            --output-dir "$REVIEW_ROOT/strategy=$STRATEGY_ID/trade_date=$TRADE_DATE" \
            --activation-policy "$POLICY" --overwrite >> "$LOG_FILE" 2>&1
    fi
done <<< "$STRATEGY_IDS"
env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/candidate_inventory_check.py" \
    --output-root "$OUTPUT_ROOT" --book-prefix "$BOOK_ID" --profile "$PROFILE" \
    --trade-date "$TRADE_DATE" >> "$LOG_FILE" 2>&1

"$PYTHON" - "$STATE_ROOT/candidate-manifest-${TRADE_DATE}.json" "$COMMIT" "$TRADE_DATE" "$BOOK_ID" "$HISTORY_DAYS" "$PROFILE" "$RUN_REVIEWS" <<'PY'
import json
import sys
from pathlib import Path

path, commit, trade_date, book_prefix, history_days, profile, run_reviews = sys.argv[1:]
payload = {
    "source": "pinned-worktree", "git_commit": commit, "trade_date": trade_date,
    "book_prefix": book_prefix, "strategy_count": 104,
    "isolation": "one-process-per-strategy", "history_days": int(history_days),
    "profile": profile, "reviews_run": run_reviews == "1",
}
Path(path).write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
PY
printf '[%s] candidate completed commit=%s\n' "$(date '+%F %T')" "$COMMIT" >> "$LOG_FILE"
