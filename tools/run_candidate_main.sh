#!/usr/bin/env bash
# Execute the candidate book from an isolated main worktree.  This script is
# deliberately separate from the formal release pipeline.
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
PROFILE="${SAA_CANDIDATE_PROFILE:-$PROJECT/config/strategy_profiles/forward_paper_candidates_v1.yaml}"
BOOK_ID="${SAA_CANDIDATE_BOOK_ID:-forward_paper_candidates_v1_main}"
POLICY="${SAA_CANDIDATE_REGIME_POLICY:-$PROJECT/config/regime/activation_policy.forward_holdout_v1.yaml}"
BASELINE_RUN_ID="${SAA_CANDIDATE_BASELINE_RUN_ID:-unified_four_strategy_long_v1_20260718c}"
OUTPUT_ROOT="${SAA_CANDIDATE_OUTPUT_ROOT:-$STATE_ROOT/paper}"
REGIME_ROOT="${SAA_CANDIDATE_REGIME_OUTPUT_ROOT:-$STATE_ROOT/regime_checks}"
REVIEW_ROOT="${SAA_CANDIDATE_REVIEW_ROOT:-$STATE_ROOT/rolling/$BOOK_ID}"
TRADE_DATE="${1:-$(date +%F)}"
LOG_DIR="$STATE_ROOT/logs"
LOCK_FILE="/tmp/short_alpha_candidate_main.lock"
LOG_FILE="$LOG_DIR/candidate_main_${TRADE_DATE//-/}.log"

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
if ! git -C "$PROJECT" diff --quiet || ! git -C "$PROJECT" diff --cached --quiet; then
    echo "candidate worktree must be clean before it can be pinned" >&2
    exit 2
fi

mkdir -p "$LOG_DIR"
if [ -e "$LOCK_FILE" ] && kill -0 "$(cat "$LOCK_FILE" 2>/dev/null || true)" 2>/dev/null; then
    echo "candidate pipeline already running" >> "$LOG_FILE"
    exit 0
fi
printf '%s\n' "$$" > "$LOCK_FILE"
trap 'rm -f "$LOCK_FILE"' EXIT

git -C "$PROJECT" fetch --quiet origin main
git -C "$PROJECT" checkout --detach --quiet origin/main
COMMIT="$(git -C "$PROJECT" rev-parse HEAD)"
if [ "$(git -C "$PROJECT" rev-parse HEAD)" != "$(git -C "$PROJECT" rev-parse origin/main)" ]; then
    echo "candidate worktree did not pin to origin/main" >&2
    exit 2
fi

printf '[%s] candidate main commit=%s trade_date=%s\n' "$(date '+%F %T')" "$COMMIT" "$TRADE_DATE" >> "$LOG_FILE"
cd "$PROJECT"
if [ ! -f "$OUTPUT_ROOT/$BOOK_ID/book_config.json" ]; then
    env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/run_paper.py" \
        --paper-init --book-kind FORWARD --run-id "$BOOK_ID" \
        --profile "$PROFILE" --output-root "$OUTPUT_ROOT" \
        --activation-policy "$POLICY" >> "$LOG_FILE" 2>&1
fi
env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/daily_refresh.py" \
    refresh --trade-date "$TRADE_DATE" --profile "$PROFILE" >> "$LOG_FILE" 2>&1
env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/regime_check.py" \
    --trade-date "$TRADE_DATE" --profile "$PROFILE" --policy "$POLICY" \
    --output-dir "$REGIME_ROOT/trade_date=$TRADE_DATE" >> "$LOG_FILE" 2>&1
env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/run_paper.py" \
    --book-kind FORWARD --trade-date "$TRADE_DATE" --run-id "$BOOK_ID" \
    --profile "$PROFILE" --output-root "$OUTPUT_ROOT" \
    --regime-check-dir "$REGIME_ROOT/trade_date=$TRADE_DATE" --no-gen-html >> "$LOG_FILE" 2>&1
env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/ops/forward_paper_check.py" \
    --book "$OUTPUT_ROOT/$BOOK_ID" --trade-date "$TRADE_DATE" >> "$LOG_FILE" 2>&1
env PYTHONPATH="$PROJECT/src" "$PYTHON" -u "$PROJECT/run_review.py" \
    longitudinal --run-dir "$FORMAL_STATE_ROOT/short_alpha_review/runs/$BASELINE_RUN_ID" \
    --paper-dir "$OUTPUT_ROOT/$BOOK_ID" --output-dir "$REVIEW_ROOT/trade_date=$TRADE_DATE" \
    --activation-policy "$POLICY" --overwrite >> "$LOG_FILE" 2>&1

cat > "$STATE_ROOT/candidate-manifest-${TRADE_DATE}.json" <<EOF
{"source":"origin/main","git_commit":"$COMMIT","trade_date":"$TRADE_DATE","book_id":"$BOOK_ID","profile":"$PROFILE"}
EOF
printf '[%s] candidate completed commit=%s\n' "$(date '+%F %T')" "$COMMIT" >> "$LOG_FILE"
