# 命令大全

本文按当前仓库实际代码整理命令。命令中的日期使用 `YYYY-MM-DD`，例如
`2026-08-06`；策略参数使用策略注册表中的 `strategy_id`。例如 paper profile
中的 `e5c`、`industry_heat`、`lhb_overlay` 和 `moneyflow_repair`，以及当前 admission
roster 中的 `e5c_e6_gate_60_40`、`moneyflow_repair`。策略 ID 必须同时存在于所选
profile/配置中，不能只因为 registry 中存在就直接用于任意命令。

股票代码不是统一 CLI 的直接参数。统一 CLI 通过策略卡、策略配置和数据源确定股票范围；例如
`600519.SH` 这样的股票代码只会出现在输入数据、信号和产物中，不应额外拼成不存在的
`--stock-name` 参数。

## 1. 统一入口

安装后从仓库根目录执行：

```bash
.venv/bin/short-alpha-admission --help
.venv/bin/short-alpha-admission --version
```

已完成 editable install 但未使用 console script 时，可用等价模块入口：

```bash
.venv/bin/python -m short_alpha_admission \
  --project-root "$PWD" --help
```

统一入口的代码位置：

- `pyproject.toml`：注册 `short-alpha-admission = short_alpha_admission.cli:main`；
- `src/short_alpha_admission/cli.py`：解析 `--project-root`、`--version`，并分发四个顶层命令；
- `src/short_alpha_admission/commands/`：核心 `run`、`paper`、`review` 命令；
- `extensions/src/short_alpha_admission_extensions/commands/`：扩展拥有的 `data-refresh` 命令。

当前顶层命令只有：

```text
short-alpha-admission
├── run
├── paper
├── review
└── data-refresh
    ├── refresh
    ├── verify
    ├── publish-existing
    └── gdhs
```

没有 `research`、`live` 或 `admission` 顶层命令。

### 1.1 结果、日志和输出位置

统一 CLI 的 `--run-id`、`--output-root` 决定结果目录；命令不会把所有 stdout 自动写入
日志。需要留存完整输出时使用：

```bash
mkdir -p var/command_execution/logs
set -o pipefail
.venv/bin/short-alpha-admission --help 2>&1 \
  | tee var/command_execution/logs/cli_help.log
command_status=$?
echo "exit_code=${command_status}" \
  | tee -a var/command_execution/logs/cli_help.log
exit "${command_status}"
```

常用结果位置：

```text
run       -> <output-root>/<run-id>/{manifest,preflight_report,run_status}.json
paper     -> <output-root>/<run-id>/book_config.json 或 session 产物
review    -> <output-dir>/{index.html,review_manifest.json,review_notes.jsonl}
baseline  -> <registry>/registry.json
longitudinal -> <output-dir>/{manifest.json,*.html,*.csv,*.parquet}
data-refresh -> 数据根目录和 health/receipt 记录
ops index -> <index-root>/trade_date=YYYY-MM-DD/{index.html,index.json}
```

命令执行后的“是否成功”优先看 JSON 状态文件和退出码，不要只看终端最后一行；例如
`run` 要同时检查 `manifest.json` 的 `overall_status` 和 `run_status.json` 的 `status`。

查看一次运行的结果、日志和终端输出：

```bash
# run 成功时
cat var/command_execution/runs/<run-id>/manifest.json
cat var/command_execution/runs/<run-id>/run_status.json

# run 被阻断或失败时，先看 staging 状态
cat var/command_execution/runs/.staging/<run-id>/run_status.json

# 查看按命令保存的 stdout/stderr
less var/command_execution/logs/<command-name>.log
```

例如本轮复核的 paper 检查日志是
`var/command_execution/logs/paper_check_20260807.log`；修复后的事前阻断状态是
`var/command_execution/runs/command_validation_preflight_fixed/run_status.json`。被预检阻断的
run 也会原子发布状态目录；`.staging/` 主要用于异常终止、尚未完成发布的运行。

## 2. `run`：策略准入运行

入口：`src/short_alpha_admission/commands/admission.py`

作用：执行一次策略准入 run，依次完成事前检查、策略计算、成交模拟和结果复核。

### 2.1 参数表

```text
--strategies STRATEGY1,STRATEGY2       指定策略；不填则使用配置中的可运行策略
--weights ID=WEIGHT,...                指定组合权重
--start YYYY-MM-DD                     回测起始日期
--end YYYY-MM-DD                       回测结束日期
--cost FLOAT                           单边成本参数
--capital-base-cny FLOAT               资金基数，人民币
--min-amount-cny FLOAT                 最小成交金额，人民币
--max-open-gap FLOAT                   最大允许开盘跳空
--participation-rate FLOAT             成交参与率
--run-id ID                            产物目录和 manifest 使用的运行编号
--output-root PATH                     run 产物根目录
--config PATH                          admission 配置文件
--all-scenarios                        执行配置中的全部执行场景
```

### 2.2 常用组合

只运行一个策略：

```bash
.venv/bin/short-alpha-admission run \
  --strategies e5c_e6_gate_60_40 \
  --start 2021-01-01 \
  --end 2026-06-30 \
  --run-id e5c_20210101_20260630
```

运行多个策略并指定组合权重：

```bash
.venv/bin/short-alpha-admission run \
  --strategies e5c_e6_gate_60_40,industry_heat,lhb_overlay,moneyflow_repair \
  --weights e5c=0.40,industry_heat=0.25,lhb_overlay=0.20,moneyflow_repair=0.15 \
  --start 2021-01-01 \
  --end 2026-06-30 \
  --capital-base-cny 10000000 \
  --run-id four_strategy_v1
```

执行全部场景并使用指定配置：

```bash
.venv/bin/short-alpha-admission run \
  --all-scenarios \
  --run-id admission_all_scenarios_20260806
```

## 3. `paper`：历史模拟和 Forward Paper

入口：`src/short_alpha_admission/commands/paper.py`

作用：执行纸面模拟、初始化 Paper Book、追加某个交易日的 Paper Session。不会连接券商，
也不会产生真实订单。

### 3.1 参数表

```text
--strategies STRATEGY1,STRATEGY2       指定策略
--weights ID=WEIGHT,...                指定组合权重
--start YYYY-MM-DD                     历史模拟起始日期
--end YYYY-MM-DD                       历史模拟结束日期
--cost FLOAT                           成本参数
--paper-slippage-bps FLOAT             Paper 滑点，基点
--capital-base-cny FLOAT               资金基数，人民币
--min-amount-cny FLOAT                 最小成交金额，人民币
--max-open-gap FLOAT                   最大允许开盘跳空
--participation-rate FLOAT             成交参与率
--run-id ID                            Paper Book 或运行编号
--trade-date YYYY-MM-DD                只追加一个交易日
--check-only                           只检查当日数据，不写入 session
--history-start YYYY-MM-DD             追加交易日所需的历史起点
--output-root PATH                     Paper 产物根目录
--profile PATH                         Paper profile
--book-kind REHEARSAL|FORWARD          预演账本或 Forward 账本
--paper-init                           初始化并冻结一个新 Book
--first-eligible-trade-date DATE       Book 首个允许交易日
--supersedes-book BOOK_ID              初始化时明确关闭的前一个 Book
--regime-check-dir PATH                关联 T 日 regime observation
--activation-policy PATH               activation policy 文件
--refresh-release                      运行内部刷新并发布数据 release
--gen-html / --no-gen-html             是否生成 HTML 报告
--strategies-from-config               使用 profile 中的可运行策略
--inventory-from-config                冻结 profile 中的完整策略库存
```

### 3.2 常用组合

历史 Paper 回放：

```bash
.venv/bin/short-alpha-admission paper \
  --strategies e5c,industry_heat \
  --start 2021-01-01 \
  --end 2026-06-30 \
  --capital-base-cny 10000000 \
  --run-id paper_replay_20210101_20260630
```

从配置文件读取策略：

```bash
.venv/bin/short-alpha-admission paper \
  --strategies-from-config \
  --run-id paper_config_roster_v7
```

初始化 Forward Paper Book：

```bash
.venv/bin/short-alpha-admission paper \
  --paper-init \
  --book-kind FORWARD \
  --run-id forward_paper_daily_v7_standalone_v1 \
  --first-eligible-trade-date 2026-08-07
```

追加一个交易日：

```bash
.venv/bin/short-alpha-admission paper \
  --book-kind FORWARD \
  --run-id forward_paper_daily_v7_standalone_v1 \
  --trade-date 2026-08-06 \
  --regime-check-dir var/short_alpha_review/regime_checks/trade_date=2026-08-06
```

只检查当天数据新鲜度：

```bash
.venv/bin/short-alpha-admission paper \
  --check-only \
  --trade-date 2026-08-06
```

## 4. `review`：人工复核和报告

入口：`src/short_alpha_admission/commands/review.py`

`review` 必须继续指定一个子命令。

### 4.1 构建 Review Packet

```bash
.venv/bin/short-alpha-admission review build \
  --run-dir var/short_alpha_review/runs/four_strategy_v1 \
  --paper-dir var/short_alpha_review/paper/forward_paper_daily_v7_standalone_v1 \
  --output-dir var/short_alpha_review/reviews/four_strategy_v1 \
  --overwrite
```

参数：

```text
--run-dir PATH       必填，admission run 目录
--paper-dir PATH     可选，关联 Paper Book 目录
--output-dir PATH    可选，Review Packet 输出目录
--overwrite          允许覆盖已有输出
--skip-hashes        跳过文件 hash 校验
```

### 4.2 启动 Review 服务

```bash
.venv/bin/short-alpha-admission review serve \
  --packet var/short_alpha_review/reviews/four_strategy_v1 \
  --host 127.0.0.1 \
  --port 8765
```

参数：

```text
--packet PATH        必填，Review Packet 目录
--host HOST          默认 127.0.0.1
--port PORT          默认 8765
```

### 4.3 Baseline 注册和对比

注册当前基线：

```bash
.venv/bin/short-alpha-admission review baseline register \
  --run-dir var/short_alpha_review/runs/four_strategy_v1 \
  --registry var/short_alpha_review/baselines/registry.json \
  --name current
```

对比新 run 和基线：

```bash
.venv/bin/short-alpha-admission review baseline compare \
  --run-dir var/short_alpha_review/runs/four_strategy_v2 \
  --registry var/short_alpha_review/baselines/registry.json \
  --name current
```

两个子命令都需要：

```text
--run-dir PATH       必填
--registry PATH      必填
--name NAME          默认 current
```

### 4.4 纵向复核

把多个已经完成的 run 合并成一份纵向结果：

```bash
.venv/bin/short-alpha-admission review longitudinal \
  --run-dir var/short_alpha_review/runs/four_strategy_2024 \
  --run-dir var/short_alpha_review/runs/four_strategy_2025 \
  --run-dir var/short_alpha_review/runs/four_strategy_2026 \
  --output-dir var/short_alpha_review/longitudinal/four_strategy_v1 \
  --overwrite
```

参数：

```text
--run-dir PATH       必填，可重复传入多个 run
--output-dir PATH    必填，纵向结果目录
--paper-dir PATH     可选，关联 Paper 目录
--activation-policy PATH  可选，启停策略文件
--overwrite          允许覆盖已有输出
```

## 5. `data-refresh`：数据刷新和验证

入口：`extensions/src/short_alpha_admission_extensions/commands/data_refresh.py`

完整格式：

```bash
.venv/bin/short-alpha-admission data-refresh refresh \
  --trade-date 2026-08-06 \
  --with-extended

.venv/bin/short-alpha-admission data-refresh verify \
  --trade-date 2026-08-06

.venv/bin/short-alpha-admission data-refresh publish-existing \
  --trade-date 2026-08-06

.venv/bin/short-alpha-admission data-refresh gdhs \
  --data-root "$SAA_DATA_ROOT" \
  --refresh \
  --through-date 2026-08-06 \
  --skip-if-current
```

日常刷新参数：

```text
refresh|verify|publish-existing 必填子命令
--trade-date YYYY-MM-DD         必填，数据观察/刷新日期
--only DATASET1,DATASET2       只处理指定数据集
--with-extended                 加载 option_pcr、benchmark_zz500、industry_pit
--resume                        部分失败后安全重跑
```

GDHS（股东户数）PIT 面板参数：

```text
--data-root PATH                 数据根目录，默认使用 SAA_DATA_ROOT 或 ./data
--refresh                        从 Tushare 刷新全部股票的原始数据
--skip-download                  只使用已有原始 PIT 缓存重建面板
--without-top10                  不下载或附加前十大股东数据
--max-stocks N                   调试时限制股票数量，例如 100
--sleep FLOAT                    请求间隔，默认 0.13 秒
--through-date YYYY-MM-DD        面板截止交易日
--skip-if-current                已覆盖截止日期时复用已有面板
--min-free-gib FLOAT             重建前要求的最小可用磁盘空间
```

刷新 GDHS 并生成截至指定日期的 PIT 面板：

```bash
.venv/bin/short-alpha-admission data-refresh gdhs \
  --data-root "$SAA_DATA_ROOT" \
  --refresh \
  --through-date 2026-08-06 \
  --skip-if-current \
  --min-free-gib 5
```

只用已有缓存重建，适合不想重新请求 Tushare 的场景：

```bash
.venv/bin/short-alpha-admission data-refresh gdhs \
  --data-root "$SAA_DATA_ROOT" \
  --skip-download \
  --through-date 2026-08-06
```

GDHS 面板会覆盖股票池中的股票代码，例如 `600519.SH`；该股票代码来自
`stock_basic` 数据，不通过 `--stock-name` 传入。

当前支持的数据集：

```text
核心：trade_calendar, stock_daily, stk_limit, daily_basic,
      moneyflow, benchmark_csi1000, lhb_detail_summary

扩展：option_pcr, benchmark_zz500, industry_pit
```

只刷新核心行情和资金流：

```bash
.venv/bin/short-alpha-admission data-refresh refresh \
  --trade-date 2026-08-06 \
  --only trade_calendar,stock_daily,stk_limit,daily_basic,moneyflow
```

只刷新某个事件数据集：

```bash
.venv/bin/short-alpha-admission data-refresh refresh \
  --trade-date 2026-08-06 \
  --only lhb_detail_summary \
  --resume
```

验证全部默认数据：

```bash
.venv/bin/short-alpha-admission data-refresh verify \
  --trade-date 2026-08-06
```

候选分片已为同一交易日完成原始刷新时，只从现有权威数据发布不可变 release：

```bash
.venv/bin/short-alpha-admission data-refresh publish-existing \
  --trade-date 2026-08-06
```

## 6. 日常调度命令

这些脚本不是统一 CLI 的顶层命令，而是正式调度入口。

### 6.1 正式 Paper 调度

```bash
tools/run_formal_cron.sh 2026-08-06
```

实际流程：

```text
run_formal_cron.sh
  -> ops/formal_schedule.py
  -> tools/run_formal_session.sh
  -> ops/bin/daily_paper_pipeline.sh
```

### 6.2 候选 Paper 调度

```bash
tools/run_candidate_cron.sh 2026-08-06
```

实际流程：

```text
run_candidate_cron.sh
  -> ops/candidate_schedule.py
  -> tools/run_candidate_main.sh
  -> tools/run_candidate_shard.sh
```

### 6.3 单日正式流水线

```bash
ops/bin/daily_paper_pipeline.sh 2026-08-06
```

它通常依次执行数据刷新、release、regime 检查、Paper Session、账本检查和报告生成。

## 7. 检查、索引和维护脚本

所有脚本都可以先查看参数：

```bash
.venv/bin/python -m ops.regime_check --help
```

`data-refresh` 的统一帮助会列出 `refresh`、`backfill`、`verify`、
`publish-existing` 和 `gdhs` 五种模式；GDHS
模式的专用参数见上一节，实际执行示例为 `data-refresh gdhs --refresh ...`。

### 7.1 运行检查

生成某个交易日的市场状态观察：

```bash
.venv/bin/python -m ops.regime_check \
  --trade-date 2026-08-06 \
  --output-dir var/short_alpha_review/regime_checks/trade_date=2026-08-06
```

检查 Forward Paper Book：

```bash
.venv/bin/python -m ops.forward_paper_check \
  --book var/short_alpha_review/paper/forward_paper_daily_v7_standalone_v1 \
  --trade-date 2026-08-06 \
  --min-active-fill-ratio 0.80 \
  --max-active-lot-too-small-ratio 0.05
```

审计 Paper 证据：

```bash
.venv/bin/python -m ops.paper_evidence_audit \
  --book var/short_alpha_review/paper/forward_paper_daily_v7_standalone_v1
```

常用脚本清单：

```text
ops/regime_check.py
ops/forward_paper_check.py
ops/formal_index.py
ops/candidate_index.py
ops/candidate_review.py
ops/candidate_inventory_check.py
ops/candidate_portfolio.py
ops/paper_evidence_audit.py
ops/paper_book_cutover.py
ops/research_completion_audit.py
ops/daily_index.py
ops/alert_state.py
ops/book_history_start.py
ops/formal_schedule.py
ops/candidate_schedule.py
ops/job_guard.py
ops/pending_namechange.py
ops/run_with_timeout.py
ops/trading_day.py
ops/record_existing_pit_receipts.py
```

## 8. 数据迁移和一次性维护

导入已有数据目录：

```bash
.venv/bin/python tools/import_data_release.py \
  --source /data/old_tushare \
  --destination "$SAA_DATA_ROOT" \
  --only trade_calendar,stock_daily,stk_limit
```

先做导入预览，不复制文件：

```bash
.venv/bin/python tools/import_data_release.py \
  --source /data/old_tushare \
  --destination "$SAA_DATA_ROOT" \
  --dry-run
```

重建指定日期范围的股票日线缓存：

```bash
.venv/bin/python tools/rebuild_stock_daily_cache.py \
  --data-root "$SAA_DATA_ROOT" \
  --start 2026-07-01 \
  --end 2026-08-06 \
  --retries 4
```

更新 CSI1000 成分数据：

```bash
.venv/bin/python tools/data/pull_csi1000_membership.py \
  --start 2020-01-01 \
  --end 2026-08-06
```

其他维护脚本：

```text
tools/data/pull_namechange_data.py --help
tools/lhb_review.py
tools/pit_lhb_audit.py
tools/seed_lhb_trial_census.py
tools/create_runtime_release.sh
ops/record_existing_pit_receipts.py
```

补齐指定股票的 PIT 名称变更历史（代码格式为 `sh.600519` 或 `sz.000001`）：

```bash
.venv/bin/python tools/data/pull_namechange_data.py \
  --data-root "$SAA_DATA_ROOT" \
  --stock-code sh.600519 \
  --stock-code sz.000001
```

不传 `--stock-code` 时会按 `stock_basic/static.parquet` 中的全量股票下载；这是网络和
数据写入操作，建议先用单只股票验证 token、目录和 API 配额。

数据刷新和现有数据验证只有统一 CLI 入口：

```bash
.venv/bin/short-alpha-admission data-refresh verify --trade-date 2026-08-06

.venv/bin/short-alpha-admission data-refresh refresh --trade-date 2026-08-06

# 自动识别 receipt ledger 之后缺失的已收盘交易日，依次补齐核心和扩展数据；
# 盘中不会把当天的不完整行情发布为日终数据。
.venv/bin/short-alpha-admission data-refresh backfill \
  --trade-date 2026-08-13 --with-extended --resume

# 股东户数/前十大股东：逐股票重新观察公告，成功后原子重建 PIT 日面板。
.venv/bin/short-alpha-admission data-refresh gdhs \
  --refresh --through-date 2026-08-12 --skip-if-current

# 季度财务指标：逐股票增量观察，整批成功后才提升缓存并写新鲜度凭证。
.venv/bin/short-alpha-admission data-refresh fundamentals \
  --through-date 2026-08-12 --skip-if-current
```

`stock_daily` 刷新成功后，命令会同步最新 `stock_basic`，并为当日行情中新增或
缺失的股票自动下载 `namechange` PIT 历史；任一历史为空或 API 失败时非零退出。
`paper --refresh-release` 现在先调用上述 `backfill --with-extended`，再按所选 profile
实际依赖自动刷新 GDHS 和 `fina_indicator`，不再只验证“核心行情是否已经在本地”。
候选调度也会在记录 PIT receipt 前运行这两类慢数据刷新。GDHS 面板覆盖目标交易日只表示
已有公告被向后填充，不再等价于当天已观察过上游；只有完整下载凭证同时新鲜才会通过
source health。任何单只股票的 API/网络失败都会非零退出，且不会提升半批缓存。

首次在空 receipt ledger 上执行 `backfill` 时必须显式提供 `--backfill-start YYYY-MM-DD`
（或 `SAA_BACKFILL_START_DATE`），防止错误地从 2000 年开始补数。已有 ledger 会逐日检查
精确 receipt，不再只比较 `latest`，因此能够发现最新日期之前的中间缺口。

## 9. 按工作阶段选择命令

```text
事前：run
      └─ data-refresh verify
      └─ ops/regime_check.py

事中：paper
      └─ tools/run_formal_cron.sh
      └─ tools/run_candidate_cron.sh
      └─ ops/forward_paper_check.py

事后：review build
      └─ review baseline register/compare
      └─ review longitudinal
      └─ ops/paper_evidence_audit.py
```

## 10. 命令执行前的环境变量

常用环境变量：

```bash
export SAA_PROJECT_ROOT="$PWD"
export SAA_DATA_ROOT="$PWD/data"
export SAA_STATE_ROOT="$PWD/var"
export TUSHARE_TOKEN="..."
```

如果命令报“找不到扩展命令”或找不到策略资源，先确认扩展包已安装：

```bash
.venv/bin/python -m pip install -e './extensions[dev,ops]'
```
