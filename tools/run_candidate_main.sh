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
RESOURCE_ROOT="$("$PYTHON" -c 'from short_alpha_admission.plugins.resources import extension_resources_root; print(extension_resources_root())')"
PROFILE="${SAA_CANDIDATE_PROFILE:-$RESOURCE_ROOT/profiles/forward_paper_candidates_v3.yaml}"
BOOK_ID="${SAA_CANDIDATE_BOOK_ID:-forward_paper_candidates_v3_main}"
PREVIOUS_BOOK_ID="${SAA_CANDIDATE_SUPERSEDES_BOOK_ID:-}"
POLICY="${SAA_CANDIDATE_REGIME_POLICY:-$RESOURCE_ROOT/config/regime/activation_policy.forward_holdout_v1.yaml}"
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
MAX_ACTIVE_LOT_TOO_SMALL_RATIO="${SAA_CANDIDATE_MAX_ACTIVE_LOT_TOO_SMALL_RATIO:-0.15}"
MIN_ACTIVE_FILL_RATIO="${SAA_CANDIDATE_MIN_ACTIVE_FILL_RATIO:-0.50}"
MAX_DAILY_ZERO_SIGNAL_STREAK="${SAA_CANDIDATE_MAX_DAILY_ZERO_SIGNAL_STREAK:-0}"
BLOCKED_STRATEGIES="${SAA_CANDIDATE_BLOCKED_STRATEGIES:-first_board_low_open_v1}"
CANDIDATE_PARALLELISM="${SAA_CANDIDATE_PARALLELISM:-4}"
SOURCE_TIMEOUT_SECONDS="${SAA_CANDIDATE_SOURCE_TIMEOUT_SECONDS:-1800}"
STRATEGY_TIMEOUT_SECONDS="${SAA_CANDIDATE_STRATEGY_TIMEOUT_SECONDS:-1800}"

for required_path in "$PROJECT/.git" "$PYTHON" "$PROFILE" "$POLICY" "$CONTROL_PROJECT/ops/candidate_index.py" "$CONTROL_PROJECT/ops/pending_namechange.py" "$PROJECT/tools/run_candidate_shard.sh"; do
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
if ! [[ "$CANDIDATE_PARALLELISM" =~ ^[1-9][0-9]*$ ]]; then
    echo "SAA_CANDIDATE_PARALLELISM must be a positive integer" >&2
    exit 2
fi
if ! git -C "$PROJECT" diff --quiet || ! git -C "$PROJECT" diff --cached --quiet; then
    echo "candidate worktree must be clean before it can be pinned" >&2
    exit 2
fi

# Keep the frozen computation profile unchanged for paper execution, while
# allowing the controller to explicitly classify a known non-runnable shard in
# the inventory/index.  The first-board low-open strategy can produce only
# execution-rejected orders on a T+1 settlement day; the frozen runtime then
# crashes while reducing an empty PnL frame.  Do not hide that condition as a
# successful paper session: expose it as ERROR_BLOCKED in the daily index.
INDEX_PROFILE="$PROFILE"
if [ -n "$BLOCKED_STRATEGIES" ]; then
    INDEX_PROFILE="$STATE_ROOT/operational_profiles/forward_paper_candidates_v3_${TRADE_DATE}.yaml"
    mkdir -p "$(dirname "$INDEX_PROFILE")"
    "$PYTHON" - "$PROFILE" "$INDEX_PROFILE" "$BLOCKED_STRATEGIES" <<'PY'
import sys
from pathlib import Path

import yaml

source, target, blocked_text = sys.argv[1:]
blocked = {item.strip() for item in blocked_text.split(",") if item.strip()}
payload = yaml.safe_load(Path(source).read_text(encoding="utf-8"))
for allocation in payload.get("strategies", []):
    if allocation.get("strategy_id") in blocked:
        allocation["run_state"] = "ERROR_BLOCKED"
Path(target).write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
PY
fi

HISTORY_START="${SAA_CANDIDATE_HISTORY_START:-$("$PYTHON" -c 'from datetime import date,timedelta; import sys; print(date.fromisoformat(sys.argv[1])-timedelta(days=int(sys.argv[2])))' "$TRADE_DATE" "$HISTORY_DAYS")}"
STRATEGY_IDS="$("$PYTHON" - "$PROFILE" "$BLOCKED_STRATEGIES" "$PROJECT" <<'PY'
import sys
from pathlib import Path
from short_alpha_admission.config import load_config
blocked = {item.strip() for item in sys.argv[2].split(",") if item.strip()}
for allocation in load_config(Path(sys.argv[1]), project_root=Path(sys.argv[3])).allocations:
    # Rejected/blocked inventory is visible in the candidate index, but must
    # not create a daily paper session.  A NOT_RUN artifact otherwise looks
    # like a failed live strategy and wastes compute every trading day.
    if allocation.is_runnable and allocation.strategy_id not in blocked:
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

NEEDS_SOURCE_REFRESH=0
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
    NEEDS_SOURCE_REFRESH=1
fi

# A valid exchange calendar does not imply that the profile-aware daily
# release is present.  Verify the actual strategy read-set before creating
# shards; when the shared formal refresh was skipped or incomplete, let the
# recovery refresh below download and publish the missing core inputs.
if ! run_timed "$SOURCE_TIMEOUT_SECONDS" "$PYTHON" -u -m short_alpha_admission \
    --project-root "$PROJECT" data-refresh verify \
    --trade-date "$TRADE_DATE" --profile "$PROFILE" >> "$LOG_FILE" 2>&1; then
    printf '[%s] candidate source verification failed; refresh shared daily inputs\n' "$(date '+%F %T')" >> "$LOG_FILE"
    NEEDS_SOURCE_REFRESH=1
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
        run_timed "$STRATEGY_TIMEOUT_SECONDS" "$PYTHON" -u -m short_alpha_admission --project-root "$PROJECT" paper \
            --paper-init --book-kind FORWARD --run-id "$STRATEGY_BOOK_ID" \
            --profile "$PROFILE" --output-root "$OUTPUT_ROOT" \
            --strategies "$STRATEGY_ID" --activation-policy "$POLICY" \
            --first-eligible-trade-date "$TRADE_DATE" \
            --history-start "$HISTORY_START" \
            "${SUPERSEDES_ARGS[@]}" \
            >> "$LOG_FILE" 2>&1
    fi
done <<< "$STRATEGY_IDS"
# The formal job publishes the same shared daily inputs 90 minutes earlier.
# Reuse them when ready; independently refresh only as a recovery path.
if [ "$NEEDS_SOURCE_REFRESH" = "1" ]; then
    printf '[%s] refresh shared daily inputs before GDHS rebuild\n' "$(date '+%F %T')" >> "$LOG_FILE"
    run_timed "$SOURCE_TIMEOUT_SECONDS" "$PYTHON" -u -m short_alpha_admission --project-root "$PROJECT" data-refresh \
        refresh --trade-date "$TRADE_DATE" --with-extended >> "$LOG_FILE" 2>&1
fi
printf '[%s] rebuild GDHS PIT panel through %s\n' "$(date '+%F %T')" "$TRADE_DATE" >> "$LOG_FILE"
run_timed "$SOURCE_TIMEOUT_SECONDS" "$PYTHON" -u -m short_alpha_admission --project-root "$PROJECT" data-refresh gdhs \
    --refresh --data-root "${SAA_DATA_ROOT:?SAA_DATA_ROOT is required}" \
    --through-date "$TRADE_DATE" --skip-if-current >> "$LOG_FILE" 2>&1
printf '[%s] refresh financial-indicator PIT cache through %s\n' "$(date '+%F %T')" "$TRADE_DATE" >> "$LOG_FILE"
run_timed "$SOURCE_TIMEOUT_SECONDS" "$PYTHON" -u -m short_alpha_admission --project-root "$PROJECT" data-refresh fundamentals \
    --data-root "$SAA_DATA_ROOT" --through-date "$TRADE_DATE" \
    --skip-if-current >> "$LOG_FILE" 2>&1
run_timed "$SOURCE_TIMEOUT_SECONDS" "$PYTHON" -u "$PROJECT/ops/record_existing_pit_receipts.py" \
    --data-root "$SAA_DATA_ROOT" --trade-date "$TRADE_DATE" --allow-existing >> "$LOG_FILE" 2>&1
printf '[%s] ensure pending PIT namechange history through %s\n' "$(date '+%F %T')" "$TRADE_DATE" >> "$LOG_FILE"
run_timed "$SOURCE_TIMEOUT_SECONDS" "$PYTHON" -u "$CONTROL_PROJECT/ops/pending_namechange.py" \
    --books-root "$OUTPUT_ROOT" --book-prefix "$BOOK_ID" \
    --data-root "$SAA_DATA_ROOT" --trade-date "$TRADE_DATE" >> "$LOG_FILE" 2>&1
if ! run_timed "$SOURCE_TIMEOUT_SECONDS" "$PYTHON" -u -m short_alpha_admission \
    --project-root "$PROJECT" data-refresh publish-existing \
    --trade-date "$TRADE_DATE" --profile "$PROFILE" >> "$LOG_FILE" 2>&1; then
    run_timed "$SOURCE_TIMEOUT_SECONDS" "$PYTHON" -u -m short_alpha_admission \
        --project-root "$PROJECT" data-refresh refresh \
        --trade-date "$TRADE_DATE" --profile "$PROFILE" >> "$LOG_FILE" 2>&1
fi
run_timed "$SOURCE_TIMEOUT_SECONDS" "$PYTHON" -u "$PROJECT/ops/regime_check.py" \
    --trade-date "$TRADE_DATE" --profile "$PROFILE" --policy "$POLICY" \
    --output-dir "$REGIME_ROOT/trade_date=$TRADE_DATE" >> "$LOG_FILE" 2>&1
export PROJECT PYTHON OUTPUT_ROOT BOOK_ID TRADE_DATE HISTORY_START PROFILE POLICY REGIME_ROOT LOG_FILE
export STRATEGY_TIMEOUT_SECONDS MAX_ACTIVE_LOT_TOO_SMALL_RATIO MIN_ACTIVE_FILL_RATIO MAX_DAILY_ZERO_SIGNAL_STREAK
export RUN_REVIEWS FORMAL_STATE_ROOT BASELINE_RUN_ID REVIEW_ROOT
declare -a SHARD_PIDS=()
wait_one_shard() {
    # Do not wait in launch order: a slow first shard previously left already
    # finished slots idle.  Bash on macOS lacks portable `wait -n -p`, so poll
    # for any completed child and reap that one.
    local index pid
    while true; do
        for index in "${!SHARD_PIDS[@]}"; do
            pid="${SHARD_PIDS[$index]}"
            if ! kill -0 "$pid" 2>/dev/null; then
                if ! wait "$pid"; then
                    FAILURE_COUNT=$((FAILURE_COUNT + 1))
                fi
                unset "SHARD_PIDS[$index]"
                # Keep sparse indexes. On macOS Bash 3.2, expanding an empty
                # array under `set -u` aborts the script after the last shard.
                # `${!SHARD_PIDS[@]}` and `${#SHARD_PIDS[@]}` both handle
                # sparse/empty arrays safely, so compaction is unnecessary.
                return
            fi
        done
        sleep 0.1
    done
}
while IFS= read -r STRATEGY_ID; do
    [ -n "$STRATEGY_ID" ] || continue
    "$PROJECT/tools/run_candidate_shard.sh" "$STRATEGY_ID" &
    SHARD_PIDS+=("$!")
    if [ "${#SHARD_PIDS[@]}" -ge "$CANDIDATE_PARALLELISM" ]; then
        wait_one_shard
    fi
done <<< "$STRATEGY_IDS"
while [ "${#SHARD_PIDS[@]}" -gt 0 ]; do
    wait_one_shard
done
if ! run_timed "$SOURCE_TIMEOUT_SECONDS" "$PYTHON" -u "$PROJECT/ops/candidate_inventory_check.py" \
    --output-root "$OUTPUT_ROOT" --book-prefix "$BOOK_ID" --profile "$INDEX_PROFILE" \
    --trade-date "$TRADE_DATE" >> "$LOG_FILE" 2>&1; then
    printf '[%s] candidate inventory check failed\n' "$(date '+%F %T')" >> "$LOG_FILE"
    FAILURE_COUNT=$((FAILURE_COUNT + 1))
fi
if ! run_timed "$SOURCE_TIMEOUT_SECONDS" "$PYTHON" -u "$PROJECT/ops/candidate_portfolio.py" \
    --output-root "$OUTPUT_ROOT" --book-prefix "$BOOK_ID" --profile "$PROFILE" \
    --trade-date "$TRADE_DATE" --project-root "$PROJECT" >> "$LOG_FILE" 2>&1; then
    printf '[%s] candidate active portfolio aggregation failed\n' "$(date '+%F %T')" >> "$LOG_FILE"
    FAILURE_COUNT=$((FAILURE_COUNT + 1))
fi
if ! run_timed "$SOURCE_TIMEOUT_SECONDS" "$PYTHON" -u "$CONTROL_PROJECT/ops/candidate_index.py" \
    --output-root "$OUTPUT_ROOT" --book-prefix "$BOOK_ID" --profile "$INDEX_PROFILE" \
    --trade-date "$TRADE_DATE" --refresh-reports >> "$LOG_FILE" 2>&1; then
    printf '[%s] candidate daily index generation failed\n' "$(date '+%F %T')" >> "$LOG_FILE"
    FAILURE_COUNT=$((FAILURE_COUNT + 1))
fi
if ! run_timed "$SOURCE_TIMEOUT_SECONDS" "$PYTHON" -u "$PROJECT/ops/candidate_review.py" \
    --output-root "$OUTPUT_ROOT" --book-prefix "$BOOK_ID" --profile "$PROFILE" \
    --trade-date "$TRADE_DATE" --project-root "$PROJECT" >> "$LOG_FILE" 2>&1; then
    printf '[%s] candidate nightly review failed\n' "$(date '+%F %T')" >> "$LOG_FILE"
    FAILURE_COUNT=$((FAILURE_COUNT + 1))
fi
if ! run_timed "$SOURCE_TIMEOUT_SECONDS" "$PYTHON" -u "$CONTROL_PROJECT/ops/daily_index.py" \
    --output-root "${SAA_DAILY_INDEX_ROOT:-$FORMAL_STATE_ROOT/short_alpha_review/daily-index}" \
    --trade-date "$TRADE_DATE" \
    --formal-index "${SAA_FORMAL_INDEX_ROOT:-$FORMAL_STATE_ROOT/short_alpha_review/formal-index}" \
    --candidate-index "$STATE_ROOT/candidate-index" >> "$LOG_FILE" 2>&1; then
    printf '[%s] unified daily index generation failed\n' "$(date '+%F %T')" >> "$LOG_FILE"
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
