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
- **factors.csv**：需要本地 `data/` 挂载。股票收益优先读 `stocks/stock_daily_full.parquet`（`trade_date` / `stock_code` / `pct_change`），否则回退逐股 `stocks/sh.*_*.parquet`；基本面用 `tushare/daily_basic/all_daily_basic.parquet`。HML / MOM / LOWVOL 分组标签用**前一交易日**截面，避免前视。

### 注意

- 准入 parquet 若含多个 `scenario_id`，必须加 `--scenario-id`（例如压力成本场景），否则会报错而不是对不同成本取平均。
- `engines_from_standalone` 会校验 `live_low_turnover_v1` 配置中的全部有权重引擎是否都在 parquet 里。
- 只重建 benchmark 时不要留旧的 `engines.csv` / `factors.csv`：写入逻辑会删除本次未生成的文件；`load_panel_paths` 也以 `manifest.json` 的 `engine_ids` / `factor_columns` 为准，空列表不会加载磁盘上的陈旧 CSV。

## 跨资产 Gate 复评

跨资产研究脚本会自动读取 `var/pure_alpha_panels/`（`--panels` 或默认 `var/pure_alpha_panels`）：

```bash
PYTHONPATH=src:extensions/src python3 scripts/research_cross_asset_candidates.py --fetch ...
```

没有 `engines.csv` 时 Gate 3 仍 fail-closed；没有 `factors.csv` 时 Gate 4 仍 fail-closed。