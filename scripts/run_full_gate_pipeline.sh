#!/usr/bin/env bash
# Sequential: finish 2024+ gate4 fetch → 2019–2024 gate4 → factors + cross-asset;
# then resume data-refresh backfill for admission engines.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
if [[ -f .env ]]; then set -a; # shellcheck disable=SC1091
  source .env; set +a; fi
export SAA_PROJECT_ROOT="$ROOT"
export SAA_DATA_ROOT="${SAA_DATA_ROOT:-$ROOT/data}"
export PYTHONPATH=src:extensions/src
LOG="$ROOT/var/logs/full_gate_pipeline.log"
mkdir -p var/logs
exec >>"$LOG" 2>&1
echo "=== full gate pipeline $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="

wait_gate4() {
  local ck="$1"
  while true; do
  if [[ -f "$ck" ]]; then
    local count last
    count="$(python3 -c "import json; print(json.load(open('$ck')).get('count',0))")"
    last="$(python3 -c "import json; print(json.load(open('$ck')).get('last',''))")"
    echo "gate4 checkpoint $ck count=$count last=$last"
    if grep -q '"status": "complete"' "$ROOT/var/logs/gate4_fetch_2024.log" 2>/dev/null; then
      break
    fi
    if [[ "$count" -ge 670 ]]; then
      sleep 30
      break
    fi
  fi
  sleep 60
  done
}

echo "waiting for 2024+ gate4 fetch..."
wait_gate4 var/logs/gate4_fetch_2024_checkpoint.json

echo "starting 2019-2024 gate4 backfill..."
python3 scripts/fetch_gate4_market_tushare.py \
  --start 2019-01-01 --end 2024-02-29 --sleep 0.45 \
  --checkpoint var/logs/gate4_fetch_checkpoint.json

python3 scripts/run_daily_paper_ci.py --help >/dev/null 2>&1 || true
python3 - <<'PY'
from pathlib import Path
import pandas as pd
p = Path("var/cross_asset/snapshot_tushare_v3/index_daily.parquet")
idx = pd.read_parquet(p)
idx["trade_date"] = pd.to_datetime(idx["trade_date"])
for code, name in [("000852.SH", "benchmark_csi1000"), ("000905.SH", "benchmark_zz500")]:
    sub = idx.loc[idx["ts_code"].eq(code)].sort_values("trade_date")
    sub["close"] = pd.to_numeric(sub["close"], errors="coerce")
    sub["daily_return"] = sub["close"].pct_change()
    out = sub[["trade_date", "close", "daily_return"]].dropna(subset=["trade_date", "close"])
    dest = Path("data/benchmark") / f"{name}.parquet"
    dest.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(dest, index=False)
PY

echo "building panels (factors only until admission pnl exists)..."
python3 scripts/build_pure_alpha_panels.py \
  --data-root data --output var/pure_alpha_panels \
  --start 2019-01-01 --end 2026-12-05 || echo "panel build failed: $?"

echo "cross-asset with panels..."
python3 scripts/research_cross_asset_candidates.py \
  --snapshot var/cross_asset/snapshot_tushare_v3 \
  --output var/cross_asset/run_with_panels \
  --docs var/cross_asset/RESULT_WITH_PANELS.md \
  --panels var/pure_alpha_panels \
  --start 2019-01-01 --end 2026-12-05

if [[ ! -f var/pure_alpha_panels/engines.csv ]]; then
  echo "starting data-refresh backfill for admission (slow)..."
  ./scripts/run_slow_data_backfill.sh 2026-12-05 2024-03-01 0.45 || true
fi

echo "=== full gate pipeline done $(date -u +%Y-%m-%dT%H:%M:%SZ) ==="