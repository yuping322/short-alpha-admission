#!/bin/bash
# One operational entrypoint for the forward paper book.  It never routes live
# orders: a failed refresh exits before a paper session can be created.
set -euo pipefail

if [ -n "${SAA_ENV_FILE:-}" ]; then
    if [ ! -r "$SAA_ENV_FILE" ]; then
        echo "SAA_ENV_FILE is not readable: $SAA_ENV_FILE" >&2
        exit 2
    fi
    set -a
    # The file is operator-owned and restricted to the current user (mode 600).
    # It supplies runtime credentials without embedding them in a release or cron.
    . "$SAA_ENV_FILE"
    set +a
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
ROOT="$PROJECT"
STATE_ROOT="${SAA_STATE_ROOT:-$ROOT/var}"
if [ -n "${SAA_PYTHON:-}" ]; then
    PYTHON="$SAA_PYTHON"
elif [ -x "$PROJECT/../venv/bin/python" ]; then
    # Immutable releases are laid out as <release>/source and <release>/venv.
    PYTHON="$PROJECT/../venv/bin/python"
else
    PYTHON="$ROOT/.venv/bin/python"
fi
RESOURCE_ROOT="$("$PYTHON" -c 'from short_alpha_admission.plugins.resources import extension_resources_root; print(extension_resources_root())')"
RELEASE_MANIFEST="${SAA_RELEASE_MANIFEST:-$PROJECT/../release-manifest.json}"
REQUIRE_RELEASE_MANIFEST="${SAA_REQUIRE_RELEASE_MANIFEST:-0}"
PROFILE="${SAA_PAPER_PROFILE:-$RESOURCE_ROOT/profiles/forward_paper_daily_v9.yaml}"
BOOK_ID="${SAA_PAPER_BOOK_ID:-forward_paper_daily_v9_standalone_v1}"
FORMAL_DECISION="${SAA_FORMAL_DECISION:-$RESOURCE_ROOT/config/formal_promotion_decisions_v1.yaml}"
CANDIDATE_PROFILE="${SAA_CANDIDATE_PROFILE:-$RESOURCE_ROOT/profiles/forward_paper_candidates_v3.yaml}"
CANDIDATE_BOOK_ID="${SAA_CANDIDATE_BOOK_ID:-forward_paper_candidates_v3_standalone_v1}"
BASELINE_RUN_ID="${SAA_BASELINE_RUN_ID:-unified_four_strategy_long_v1_20260718c}"
REGIME_POLICY="${SAA_REGIME_POLICY:-$RESOURCE_ROOT/config/regime/activation_policy.forward_holdout_v1.yaml}"
OUTPUT_ROOT="${SAA_PAPER_OUTPUT_ROOT:-$STATE_ROOT/short_alpha_review/paper}"
CANDIDATE_OUTPUT_ROOT="${SAA_CANDIDATE_OUTPUT_ROOT:-$STATE_ROOT/short_alpha_review/paper}"
REGIME_OUTPUT_ROOT="${SAA_REGIME_OUTPUT_ROOT:-$STATE_ROOT/short_alpha_review/regime_checks}"
ROLLING_REVIEW_ROOT="${SAA_ROLLING_REVIEW_ROOT:-$STATE_ROOT/short_alpha_review/longitudinal/rolling/$BOOK_ID}"
CANDIDATE_ROLLING_REVIEW_ROOT="${SAA_CANDIDATE_ROLLING_REVIEW_ROOT:-$STATE_ROOT/short_alpha_review/longitudinal/rolling/$CANDIDATE_BOOK_ID}"
RUN_CANDIDATES="${SAA_RUN_CANDIDATES:-1}"
TRADE_DATE="${1:-$(date +%F)}"
LOG_DIR="$STATE_ROOT/logs"
LOCK_FILE="/tmp/short_alpha_forward_paper_daily.lock"
LOG_FILE="$LOG_DIR/forward_paper_${TRADE_DATE//-/}.log"
MAX_ATTEMPTS="${SAA_PIPELINE_MAX_ATTEMPTS:-3}"
RETRY_DELAY_SECONDS="${SAA_PIPELINE_RETRY_DELAY_SECONDS:-300}"
REFRESH_TIMEOUT_SECONDS="${SAA_REFRESH_TIMEOUT_SECONDS:-900}"
ALERT_DIR="${SAA_ALERT_DIR:-$STATE_ROOT/short_alpha_review/alerts}"
MAX_ACTIVE_LOT_TOO_SMALL_RATIO="${SAA_MAX_ACTIVE_LOT_TOO_SMALL_RATIO:-0.05}"
HISTORY_DAYS="${SAA_PAPER_HISTORY_DAYS:-800}"
DEFAULT_HISTORY_START="${SAA_PAPER_HISTORY_START:-$("$PYTHON" -c 'from datetime import date,timedelta; import sys; print(date.fromisoformat(sys.argv[1])-timedelta(days=int(sys.argv[2])))' "$TRADE_DATE" "$HISTORY_DAYS")}"
HISTORY_START="$("$PYTHON" -u "$PROJECT/ops/book_history_start.py" \
    --book "$OUTPUT_ROOT/$BOOK_ID" --default "$DEFAULT_HISTORY_START")"
PIPELINE_DEGRADED=0

for required_path in "$PYTHON" "$PROFILE" "$FORMAL_DECISION" "$CANDIDATE_PROFILE" "$REGIME_POLICY"; do
    if [ ! -e "$required_path" ]; then
        echo "required pipeline input is missing: $required_path" >&2
        exit 2
    fi
done
if [ ! -x "$PYTHON" ]; then
    echo "SAA_PYTHON is not executable: $PYTHON" >&2
    exit 2
fi
if [ "$RUN_CANDIDATES" != "0" ] && [ "$RUN_CANDIDATES" != "1" ]; then
    echo "SAA_RUN_CANDIDATES must be 0 or 1" >&2
    exit 2
fi

if [ -f "$RELEASE_MANIFEST" ]; then
    "$PYTHON" - "$RELEASE_MANIFEST" "$PROJECT/ops/bin/daily_paper_pipeline.sh" <<'PY'
import hashlib
import importlib.metadata as metadata
import json
import sys

manifest_path, pipeline_path = sys.argv[1:]
with open(manifest_path, encoding="utf-8") as handle:
    manifest = json.load(handle)
expected = manifest["release_version"]
if metadata.version("short-alpha-admission") != expected:
    raise SystemExit("installed package version does not match release manifest")
with open(pipeline_path, "rb") as handle:
    actual_hash = hashlib.sha256(handle.read()).hexdigest()
if actual_hash != manifest["pipeline_sha256"]:
    raise SystemExit("pipeline file does not match release manifest")
PY
elif [ "$REQUIRE_RELEASE_MANIFEST" = "1" ]; then
    echo "formal runtime requires a release manifest: $RELEASE_MANIFEST" >&2
    exit 2
fi

mkdir -p "$LOG_DIR"
mkdir -p "$ALERT_DIR"

if [ -e "$LOCK_FILE" ]; then
    LOCK_PID="$(cat "$LOCK_FILE" 2>/dev/null || true)"
    if [ -n "$LOCK_PID" ] && kill -0 "$LOCK_PID" 2>/dev/null; then
        printf '[%s] pipeline already running (pid=%s); skip\n' "$(date '+%F %T')" "$LOCK_PID" >> "$LOG_FILE"
        exit 0
    fi
    rm -f "$LOCK_FILE"
fi
trap 'rm -f "$LOCK_FILE"' EXIT
printf '%s\n' "$$" > "$LOCK_FILE"

notify_failure() {
    local stage="$1"
    local message="short-alpha forward paper ${stage} failed for ${TRADE_DATE}; see ${LOG_FILE}"
    printf '[%s] ALERT %s\n' "$(date '+%F %T')" "$message" >> "$LOG_FILE"
    printf '{"status":"OPEN","trade_date":"%s","stage":"%s","message":"%s","log":"%s"}\n' \
        "$TRADE_DATE" "$stage" "$message" "$LOG_FILE" > "$ALERT_DIR/forward_paper_${TRADE_DATE//-/}.json"
    command -v logger >/dev/null 2>&1 && logger -t short-alpha-admission -- "$message" || true
    if command -v osascript >/dev/null 2>&1; then
        osascript -e "display notification \"$message\" with title \"short-alpha cron ALERT\"" >/dev/null 2>&1 || true
    fi
}

notify_recovered() {
    local message="short-alpha forward paper recovered for ${TRADE_DATE}"
    printf '[%s] RECOVERED %s\n' "$(date '+%F %T')" "$message" >> "$LOG_FILE"
    if [ -f "$ALERT_DIR/forward_paper_${TRADE_DATE//-/}.json" ]; then
        printf '{"status":"RECOVERED","trade_date":"%s","message":"%s","log":"%s"}\n' \
            "$TRADE_DATE" "$message" "$LOG_FILE" > "$ALERT_DIR/forward_paper_${TRADE_DATE//-/}.json"
    fi
}

close_stale_open_alerts() {
    # A newer successful formal run supersedes an older failed run.  Do not
    # call that recovery: the old trade date was not rerun, but its alert is no
    # longer an active incident for the current scheduler state.
    "$PYTHON" -u "$PROJECT/ops/alert_state.py" \
        --alert-dir "$ALERT_DIR" --trade-date "$TRADE_DATE" --log-file "$LOG_FILE" \
        >> "$LOG_FILE" 2>&1
}

run_with_retry() {
    local stage="$1"
    shift
    local attempt=1
    while [ "$attempt" -le "$MAX_ATTEMPTS" ]; do
        if "$@" >> "$LOG_FILE" 2>&1; then
            return 0
        fi
        printf '[%s] %s attempt %s/%s failed\n' "$(date '+%F %T')" "$stage" "$attempt" "$MAX_ATTEMPTS" >> "$LOG_FILE"
        if [ "$attempt" -lt "$MAX_ATTEMPTS" ]; then
            sleep "$RETRY_DELAY_SECONDS"
        fi
        attempt=$((attempt + 1))
    done
    notify_failure "$stage"
    return 1
}

run_once() {
    local stage="$1"
    shift
    if "$@" >> "$LOG_FILE" 2>&1; then
        return 0
    fi
    notify_failure "$stage"
    return 1
}

cd "$ROOT"
run_once formal_profile_check "$PYTHON" -u "$PROJECT/ops/formal_profile_check.py" \
    --project-root "$PROJECT" --profile "$PROFILE" --decision "$FORMAL_DECISION"
if "$PYTHON" -u "$PROJECT/ops/run_with_timeout.py" --timeout 120 -- \
    "$PYTHON" -u "$PROJECT/ops/trading_day.py" \
    --calendar "${SAA_DATA_ROOT:?SAA_DATA_ROOT is required}/tushare/trade_cal/all.parquet" \
    --trade-date "$TRADE_DATE" >> "$LOG_FILE" 2>&1; then
    :
else
    TRADING_DAY_STATUS=$?
    if [ "$TRADING_DAY_STATUS" -eq 3 ]; then
        printf '[%s] market closed; no paper session due for %s\n' "$(date '+%F %T')" "$TRADE_DATE" >> "$LOG_FILE"
        exit 0
    fi
    printf '[%s] trading-day preflight unknown; continue with fail-closed refresh for %s\n' \
        "$(date '+%F %T')" "$TRADE_DATE" >> "$LOG_FILE"
fi
printf '[%s] refresh %s\n' "$(date '+%F %T')" "$TRADE_DATE" >> "$LOG_FILE"
run_with_retry refresh "$PYTHON" -u "$PROJECT/ops/run_with_timeout.py" \
    --timeout "$REFRESH_TIMEOUT_SECONDS" -- "$PYTHON" -u -m short_alpha_admission \
    --project-root "$PROJECT" data-refresh refresh \
    --trade-date "$TRADE_DATE" --profile "$PROFILE"

# LHB is an event feed: a confirmed quiet day is healthy, but a missing
# date-scoped receipt means only that sleeve must be fail-closed.  Surface the
# dedicated incident while allowing unrelated paper sleeves to continue.
LHB_ALERT_FILE="$ALERT_DIR/lhb_data_${TRADE_DATE//-/}.json"
if [ -f "$LHB_ALERT_FILE" ] && grep -q '"status": "OPEN"' "$LHB_ALERT_FILE"; then
    PIPELINE_DEGRADED=1
    notify_failure lhb_source
fi

printf '[%s] regime check %s\n' "$(date '+%F %T')" "$TRADE_DATE" >> "$LOG_FILE"
run_once regime_check "$PYTHON" -u "$PROJECT/ops/regime_check.py" \
    --trade-date "$TRADE_DATE" --profile "$PROFILE" --policy "$REGIME_POLICY" \
    --output-dir "$REGIME_OUTPUT_ROOT/trade_date=$TRADE_DATE"

printf '[%s] forward paper %s\n' "$(date '+%F %T')" "$TRADE_DATE" >> "$LOG_FILE"
run_once forward_paper "$PYTHON" -u -m short_alpha_admission --project-root "$PROJECT" paper \
    --book-kind FORWARD --trade-date "$TRADE_DATE" --history-start "$HISTORY_START" --run-id "$BOOK_ID" \
    --profile "$PROFILE" --output-root "$OUTPUT_ROOT" \
    --regime-check-dir "$REGIME_OUTPUT_ROOT/trade_date=$TRADE_DATE" --no-gen-html

check_book() {
    local book_id="$1"
    local output_root="$2"
    run_once "${book_id}_check" "$PYTHON" -u "$PROJECT/ops/forward_paper_check.py" \
        --book "$output_root/$book_id" --trade-date "$TRADE_DATE" \
        --max-active-lot-too-small-ratio "$MAX_ACTIVE_LOT_TOO_SMALL_RATIO" \
        --min-active-fill-ratio 0.30
}

run_rolling_review() {
    local book_id="$1"
    local output_root="$2"
    local review_root="$3"
    run_once "${book_id}_rolling_review" "$PYTHON" -u -m short_alpha_admission --project-root "$PROJECT" review \
        longitudinal --run-dir "$STATE_ROOT/short_alpha_review/runs/$BASELINE_RUN_ID" \
        --paper-dir "$output_root/$book_id" --output-dir "$review_root/trade_date=$TRADE_DATE" \
        --activation-policy "$REGIME_POLICY" --overwrite
}

run_optional() {
    local stage="$1"
    shift
    if ! run_once "$stage" "$@"; then
        printf '[%s] optional stage failed: %s\n' "$(date '+%F %T')" "$stage" >> "$LOG_FILE"
        PIPELINE_DEGRADED=1
        return 1
    fi
    return 0
}

check_book "$BOOK_ID" "$OUTPUT_ROOT"
printf '[%s] rolling review %s\n' "$(date '+%F %T')" "$TRADE_DATE" >> "$LOG_FILE"
run_rolling_review "$BOOK_ID" "$OUTPUT_ROOT" "$ROLLING_REVIEW_ROOT"
close_stale_open_alerts

if [ "$RUN_CANDIDATES" = "1" ]; then
    # The broad candidate book is deliberately isolated from the formal v6 book:
    # a candidate failure is visible and retried, but never invalidates the formal
    # NAV session that is used for the primary daily readout.
    printf '[%s] candidate paper %s\n' "$(date '+%F %T')" "$TRADE_DATE" >> "$LOG_FILE"
    run_optional candidate_paper "$PYTHON" -u -m short_alpha_admission --project-root "$PROJECT" paper \
        --book-kind FORWARD --trade-date "$TRADE_DATE" --run-id "$CANDIDATE_BOOK_ID" \
        --profile "$CANDIDATE_PROFILE" --output-root "$CANDIDATE_OUTPUT_ROOT" --inventory-from-config \
        --regime-check-dir "$REGIME_OUTPUT_ROOT/trade_date=$TRADE_DATE" --no-gen-html || true
    run_optional "${CANDIDATE_BOOK_ID}_check" "$PYTHON" -u "$PROJECT/ops/forward_paper_check.py" \
        --book "$CANDIDATE_OUTPUT_ROOT/$CANDIDATE_BOOK_ID" --trade-date "$TRADE_DATE" || true
    run_optional "${CANDIDATE_BOOK_ID}_rolling_review" "$PYTHON" -u -m short_alpha_admission --project-root "$PROJECT" review \
        longitudinal --run-dir "$STATE_ROOT/short_alpha_review/runs/$BASELINE_RUN_ID" \
        --paper-dir "$CANDIDATE_OUTPUT_ROOT/$CANDIDATE_BOOK_ID" \
        --output-dir "$CANDIDATE_ROLLING_REVIEW_ROOT/trade_date=$TRADE_DATE" \
        --activation-policy "$REGIME_POLICY" --overwrite || true
fi

printf '[%s] completed %s\n' "$(date '+%F %T')" "$TRADE_DATE" >> "$LOG_FILE"
if [ "$PIPELINE_DEGRADED" -eq 0 ]; then
    notify_recovered
else
    printf '[%s] completed with optional candidate failures\n' "$(date '+%F %T')" >> "$LOG_FILE"
fi
