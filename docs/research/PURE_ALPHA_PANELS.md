# Pure Alpha Gate 3 / Gate 4 面板

Gate 3 需要 `live_low_turnover_v1` 有分配权重的股票引擎日收益；Gate 4 需要严格 PIT 的五因子日频。统一产物目录为 `var/pure_alpha_panels/`。

## 生成

```bash
export TUSHARE_TOKEN=...
PYTHONPATH=src:extensions/src python3 scripts/build_pure_alpha_panels.py \
  --admission-pnl path/to/standalone_strategy_daily_pnl.parquet \
  --data-root path/to/mounted/data \
  --output var/pure_alpha_panels \
  --start 2019-01-01 --end 2026-12-08
```

- **benchmarks.csv**：Tushare `index_daily` 的沪深 300 / 中证 500 / 中证 1000 日收益。
- **engines.csv**：准入 run 的 `standalone_strategy_daily_pnl.parquet` 透视宽表（默认过滤 `live_low_turnover_v1` 12 个有权重引擎）。
- **factors.csv**：需要本地 `data/` 挂载（`stocks/` + `daily_basic`）；用截面分组构造 MKT/SMB/HML/MOM/LOWVOL。

跨资产研究脚本会自动读取 `var/pure_alpha_panels/engines.csv` 与 `factors.csv`（若存在）：

```bash
PYTHONPATH=src:extensions/src python3 scripts/research_cross_asset_candidates.py --fetch ...
```

没有 `engines.csv` 时 Gate 3 仍 fail-closed；没有 `factors.csv` 时 Gate 4 仍 fail-closed。