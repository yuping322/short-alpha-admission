#!/usr/bin/env bash
# Wait for minimal market data, run live_low_turnover_v1 admission, build panels, score cross-asset.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
if [[ -f .env ]]; then set -a; # shellcheck disable=SC1091
  source .env; set +a; fi
export SAA_PROJECT_ROOT="$ROOT"
export SAA_DATA_ROOT="${SAA_DATA_ROOT:-$ROOT/data}"
export PYTHONPATH=src:extensions/src
LOG="$ROOT/var/logs/pipeline_full.log"
mkdir -p var/logs
exec >>"$LOG" 2>&1
echo "=== pipeline $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="

STOCK="$SAA_DATA_ROOT/stocks/stock_daily_full.parquet"
until [[ -f "$STOCK" ]] && python3 - <<'PY'
from pathlib import Path
import pandas as pd
import os
p = Path(os.environ["SAA_DATA_ROOT"]) / "stocks/stock_daily_full.parquet"
df = pd.read_parquet(p, columns=["trade_date"])
d = pd.to_datetime(df["trade_date"]).max()
print(d.date())
raise SystemExit(0 if d >= pd.Timestamp("2024-03-01") else 1)
PY
do
  echo "waiting for stock_daily_full through 2024-03-01..."
  sleep 120
done

echo "running admission live_low_turnover_v1..."
python3 -m short_alpha_admission admission \
  --profile live_low_turnover_v1 \
  --start 2024-03-01 \
  --end 2026-12-05 \
  --set admission.all_scenarios=false

PNL="$(find var -name standalone_strategy_daily_pnl.parquet -printf '%T@ %p\n' 2>/dev/null | sort -nr | head -1 | cut -d' ' -f2-)"
if [[ -z "$PNL" ]]; then
  echo "admission did not produce standalone_strategy_daily_pnl.parquet"
  exit 1
fi
echo "admission pnl: $PNL"

echo "building pure-alpha panels..."
python3 scripts/build_pure_alpha_panels.py \
  --admission-pnl "$PNL" \
  --scenario-id next_vwap_15bp_2pct \
  --data-root "$SAA_DATA_ROOT" \
  --output var/pure_alpha_panels \
  --start 2019-01-01 \
  --end 2026-12-05

echo "scoring cross-asset with panels..."
python3 scripts/research_cross_asset_candidates.py \
  --snapshot var/cross_asset/snapshot_tushare_v3 \
  --output var/cross_asset/run_with_panels \
  --docs var/cross_asset/RESULT_WITH_PANELS.md \
  --panels var/pure_alpha_panels \
  --start 2019-01-01 \
  --end 2026-12-05

echo "=== pipeline done $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="