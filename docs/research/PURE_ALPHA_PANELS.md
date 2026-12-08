# Pure Alpha Gate 3 / Gate 4 面板

Gate 3 需要 `live_low_turnover_v1` 有分配权重的股票引擎日收益；Gate 4 需要严格 PIT 的五因子日频。统一产物目录为 `var/pure_alpha_panels/`。

## 凭证（Tushare）

所有 Tushare 拉数都读 **`TUSHARE_TOKEN`**（也识别 `ANALYSIS_TUSHARE_TOKEN`）。任选一种配置方式，**不要把真实 token 提交进 Git**：

1. **本机 / Cloud Agent**：在项目根写 `.env`（已在 `.gitignore`），内容参考 `.env.example`：
   ```bash
   TUSHARE_TOKEN=你的_pro_token
   ```
   `data-refresh` 会自动读 `.env`。
2. **当前 shell**：
   ```bash
   export TUSHARE_TOKEN=你的_pro_token
   ```
3. **GitHub Actions**：仓库 Secrets 里添加 `TUSHARE_TOKEN`（见 `run_daily_paper_ci.py` 提示）。

Cloud Agent 若未配置 token，需要在 [环境设置](https://cursor.com/dashboard/cloud-agents) 里为对应 Environment 增加密钥，或在本次会话的工作区创建 `.env`。

## 数据分三块

| 用途 | 来源 | 能否只用 Tushare 脚本 |
|------|------|------------------------|
| Gate 1/2 跨资产 ETF 回测 | `research_cross_asset_candidates.py --fetch` | 是（基金/指数/期货） |
| Gate 4 五因子 | `data/` 下 A 股 `stock_daily_full` + `daily_basic` | 需 SAA 日刷或挂载现成 `data/` |
| Gate 3 引擎日收益 | 准入 run 的 `standalone_strategy_daily_pnl.parquet` | 否（跑 `admission` 产出） |

### A. 跨资产快照（ETF + 指数 + 期货）

一次拉齐 Gate 1/2 用的行情，写入 `var/cross_asset/snapshot/`：

```bash
export SAA_PROJECT_ROOT="$PWD"
export TUSHARE_TOKEN=...   # 或依赖 .env

PYTHONPATH=src:extensions/src python3 scripts/research_cross_asset_candidates.py \
  --fetch \
  --fetch-start 2017-01-01 \
  --start 2019-01-01 \
  --end 2026-12-08 \
  --snapshot var/cross_asset/snapshot_tushare \
  --output var/cross_asset/run_tushare \
  --docs var/cross_asset/RESULT.md
```

- 首次无 `manifest.json` 时会自动 `fetch`；加 `--fetch` 可强制重拉。
- 需要 **`fund_daily` / `fund_adj` / `fund_nav` / `index_daily` / `trade_cal`** 权限；`fund_nav` 若返回 40204，脚本会对跨境 ETF 走 Eastmoney NAV 兜底。
- 股指期货优先 Tushare `fut_*`，失败则 Sina 兜底。

### B. Gate 4：A 股面板（最重）

五因子构建读 **`$SAA_DATA_ROOT`**（默认 `./data`）：

- `stocks/stock_daily_full.parquet`（或 `stocks/sh.*_*.parquet`）
- `tushare/daily_basic/all_daily_basic.parquet`
- 交易日历：`tushare/trade_cal/all.parquet`

**推荐**：本机已有 SAA 发布盘时，把只读目录挂到 `data/`（或 `export SAA_DATA_ROOT=/path/to/release`）。

**从零用 Tushare 补库**（耗时长、积分消耗大）：安装扩展后按交易日 backfill：

```bash
export SAA_PROJECT_ROOT="$PWD"
export SAA_DATA_ROOT="$PWD/data"
export TUSHARE_TOKEN=...

# 可选：pip install -e '.[dev]' -e './extensions[dev,ops]'  # 含 tushare

short-alpha-admission data-refresh \
  --date 2026-12-05 \
  --set refresh.backfill_start=2019-01-01 \
  --set refresh.action=sync
```

会从 `backfill_start` 起对缺失开市日逐日拉 `stock_daily`、`daily_basic` 等核心集合并发布 release，最终聚合出 `stock_daily_full` / `all_daily_basic`。首次前若没有 `trade_cal`，需先有日历（同命令链里会拉 `trade_cal`，或见 `run_daily_paper_ci.py` 里的 bootstrap）。

调试可临时 `--set refresh.max_stocks=200` 缩小股票宇宙，**五因子仍要求截面至少约 100 只有效股票**。

### C. Gate 3：引擎 parquet

跑组合准入（或复用历史 run）：

```bash
short-alpha-admission admission --profile live_low_turnover_v1 \
  --start 2019-01-01 --end 2026-12-05
```

在 run 目录找到 `standalone_strategy_daily_pnl.parquet`，下文 `--admission-pnl` 指向该文件。多 `scenario_id` 时记下压力成本对应 id。

## 生成面板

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