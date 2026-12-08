#!/usr/bin/env bash
# Slow SAA market-data backfill for Gate 4 factors (stock_daily + daily_basic).
# Requires project-root .env with TUSHARE_TOKEN (never commit).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
if [[ -f .env ]]; then set -a; # shellcheck disable=SC1091
  source .env; set +a; fi
export SAA_PROJECT_ROOT="$ROOT"
export SAA_DATA_ROOT="${SAA_DATA_ROOT:-$ROOT/data}"
export PYTHONPATH=src:extensions/src
mkdir -p "$SAA_DATA_ROOT" var/logs
LOG="${ROOT}/var/logs/data_backfill.log"
DATE="${1:-2026-12-05}"
START="${2:-2019-01-01}"
SLEEP="${3:-0.35}"
exec >>"$LOG" 2>&1
echo "=== backfill start $(date -u +%Y-%m-%dT%H:%M:%SZ) through=$DATE from=$START sleep=$SLEEP ==="
python3 - <<'PY'
from pathlib import Path
import os
import sys
sys.path.insert(0, str(Path(".").resolve() / "scripts"))
from run_daily_paper_ci import ensure_trade_calendar_bootstrapped
data = Path(os.environ["SAA_DATA_ROOT"])
path = ensure_trade_calendar_bootstrapped(data)
print(f"trade_cal ready: {path}", flush=True)
PY
python3 -m short_alpha_admission data-refresh \
  --date "$DATE" \
  --set "refresh.backfill_start=$START" \
  --set "refresh.action=sync" \
  --set "refresh.sleep_seconds=$SLEEP"
echo "=== backfill exit $? $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="