# 命令执行报告

> 首次执行：2026-08-06；复核更新：2026-08-13
>
> 工作目录：`/Users/yuping/Downloads/git/short-alpha-admission`
>
> 本文按《[命令大全](COMMAND_REFERENCE.md)》的顺序记录实际执行结果。`PASS` 表示命令
> 本身按预期完成；`BLOCKED` 表示代码正确地拒绝了不满足前置条件的输入；`FAIL` 表示
> 发现运行时问题并已修复或需要数据/环境补齐。网络下载、正式调度和真实数据写入不被
> 当作“假成功”。
>
> 这是源码 checkout 中一次历史执行记录，其中出现的
> `extensions/src/.../resources/...` 是当时命令的实录，不是当前 wheel 安装后的推荐参数。
> 当前 CLI 默认通过扩展 entry point 定位随 wheel 安装的资源，日常命令无需传源码资源路径。

## 1. 总结

| 范围 | 结果 | 说明 |
|---|---|---|
| 统一 CLI 帮助、版本 | PASS | 顶层和所有嵌套帮助均能到达正确 parser；版本为 `0.1.30` |
| `run` | BLOCKED | E5c 可执行路径的运行时依赖已纳入 Card；缺失 PIT 名称历史现在于 preflight 阻断，不再事中失败 |
| `paper` | PASS（check/init）/BLOCKED（replay） | 检查和建 book 成功；历史 replay 仍需全市场 PIT 名称历史覆盖 |
| `review` | PASS | packet、静态页面、备注、baseline、longitudinal 均验证 |
| `data-refresh` | PASS/数据阻断 | GDHS skip 成功；`verify`/`refresh` 对缺失 `e5c_factor_cache` 正确返回 `DATA_BLOCKED` |
| `ops/` 检查和索引 | PASS/预期失败 | 只读检查可运行；缺 session 的候选索引和 Forward Paper 检查按契约返回失败 |
| `tools/` 维护脚本 | PASS | LHB 审查、PIT 审计、trial census、导入 dry-run 完成；5528/5528 只 stock_basic 股票均已有有效 namechange 历史 |
| 发现的问题 | 已修复 8 项 | 在原 5 项之外，补齐 E5c preflight 依赖/覆盖、research audit fail-open、namechange 空响应假成功 |

## 2. 环境和产物

```text
Python 3.12.12 (.venv)
项目版本 0.1.30
SAA_PROJECT_ROOT 未设置：运行时显式传入项目根目录
SAA_DATA_ROOT 未设置：./data，实际为 ../qsearch/data 的符号链接
SAA_STATE_ROOT 未设置：./var
TUSHARE_TOKEN 从被 Git 忽略且权限为 600 的 `.env` 加载；报告和日志不记录 token 值
```

主要验证产物均放在被忽略的运行目录，不进入源码提交：

- `var/command_execution/runs/`
- `var/command_execution/paper/`
- `var/command_execution/reviews/moneyflow_lockbox_v3/`
- `var/command_execution/longitudinal/`
- `var/command_execution/formal_index/`
- `var/command_execution/candidate_index/`
- `var/command_execution/lhb_review/`

### 2.1 命令、产物、日志和标准输出怎么对应

下面这张表是本次执行的直接索引。`产物`是命令真正写出的结果，`日志`是本次执行时
保存的 stdout/stderr；如果某命令只返回一行路径，那一行也同时出现在日志中。

| 命令 | 结果产物 | 日志/输出 | 主要判断文件 |
|---|---|---|---|
| `short-alpha-admission run ... --run-id <id>` | 成功：`var/command_execution/runs/<id>/`；异常终止：`var/command_execution/runs/.staging/<id>/` | 本次失败堆栈在终端；run 状态落盘 | `manifest.json`、`preflight_report.json`、`run_status.json` |
| `short-alpha-admission paper --paper-init ...` | `var/command_execution/paper/command_paper_init/` | 终端输出；建 book 的配置文件 | `book_config.json` |
| `short-alpha-admission paper --check-only ...` | 主要是终端 CSV 检查结果 | `var/command_execution/logs/paper_check.log` | 日志中的 `status`、`row_count` |
| `short-alpha-admission review build ...` | `var/command_execution/reviews/moneyflow_lockbox_v3/` | `review_build.log`（若自行重定向） | `review_manifest.json`、`index.html` |
| `short-alpha-admission review serve ...` | 不新增业务结果；提供 HTTP 页面和备注 | `var/command_execution/review_serve.log` | `index.html`、`review_notes.jsonl` |
| `review baseline register/compare ...` | `var/command_execution/baselines/registry.json` | 终端 JSON | registry 中的 baseline，compare 的 `status` |
| `review longitudinal ...` | `var/command_execution/longitudinal/` | 终端简短提示 | `manifest.json`、`longitudinal_report.html`、各 board CSV |
| `data-refresh gdhs ...` | 已有 GDHS 数据不变 | `var/command_execution/logs/data_refresh_gdhs.log` | 日志中的 `already covers ...; skip rebuild` |
| `data-refresh verify/refresh ...` | `var/command_execution/...` 下的数据检查记录 | 终端错误和状态 | `DATA_BLOCKED` / dataset health 记录 |
| `ops.regime_check ...` | `var/command_execution/regime_checks/trade_date=.../` | `var/command_execution/logs/regime_check.log` | `manifest.json`、`regime_snapshot.json`、`activation_candidate_plan.csv` |
| `ops.formal_index ...` | `var/command_execution/formal_index/trade_date=.../` | 终端 JSON 摘要 | `index.html`、`index.json` |
| `ops.candidate_index ...` | `var/command_execution/candidate_index/trade_date=.../` | 终端 JSON 摘要 | `index.json` 中的 `session_status_counts` 和错误 |
| `tools/lhb_review.py ...` | `var/command_execution/lhb_review/` | 终端汇总 | `lhb_review.csv`、`lhb_review_summary.txt` |

本次已保存的可直接查看日志：

```text
var/command_execution/logs/cli_help.log
var/command_execution/logs/cli_nested_review_help.log
var/command_execution/logs/data_refresh_gdhs.log
var/command_execution/logs/regime_check.log
var/command_execution/logs/paper_check.log
var/command_execution/logs/paper_check_20260807.log
var/command_execution/review_serve.log
```

### 2.2 2026-08-13 增量补数、Industry 与候选盘复核

- `data-refresh backfill --trade-date 2026-08-13 --with-extended --resume` 自动识别并补齐
  `2026-08-10`、`2026-08-11`、`2026-08-12`；盘中的 `2026-08-13` 未被错误发布。
- 10 个日级数据集在三个交易日均为 `DATA_READY`。刷新链路同步股票主表，并自动补齐
  最近行情集合中缺失的 19 份 `namechange` PIT 历史。
- GDHS 从已缓存公告按公告日重建至 `2026-08-12`：17,904,930 行、5,520 只股票；
  最新源公告日仍为 `2026-07-18`，没有把未来公告向前填充。
- 四策略 REHEARSAL book
  `var/command_execution/paper/recent_missing_days_v1r1_20260729_20260812/`
  的 11 个交易日 manifest 全部 `COMPLETE`。Industry v1r1 在 7 月 31 日、8 月 4 日、
  8 月 7 日分别产生 5、10、6 条信号。
- 全候选 inventory book
  `var/command_execution/paper/candidate_inventory_all_20260812_v1r1/`
  覆盖 104 个定义：51 `READY`、40 `OBSERVATION_ONLY`、11 `NO_SIGNAL`、
  2 `NOT_RUN`、0 `FAILED`，合计 2,302 条当日信号。

候选盘此前为空的具体缺陷已修复：GDHS 无公告前的新股按无 PIT 证据排除而非拖垮整个
策略；同日披露多个财报期时选择最新报告期；滚动策略的稀疏估值历史按有证据股票过滤；
构建异常会把具体错误文本写入 `strategy_status.csv`，不再只有异常类型。

### 2.3 2026-08-13 深度审计后的运行时修复

- 修复 paper NAV 跨 session 不连续；当前日 NAV 由上一不可变 session 的同策略 NAV
  乘以当日净收益得到，新增回归测试覆盖连续两日。
- `paper --refresh-release` 与候选调度均会按 profile 刷新慢速 PIT。GDHS 和
  `fina_indicator` 使用完整观察凭证；中途 API 失败不再留下可被误判为成功的半批发布。
- receipt backfill 改为逐日检查精确状态，能发现 `latest` 之前的孔洞；空 ledger 要求
  显式 bootstrap 起点。
- Industry v1r1 加入指标预热、不可交易板块过滤、单票上限和无信号门控诊断；趋势门固定为
  “20 日收益较 5 个交易日前改善且 5 日收益转正，或指数收盘站上 10 日均线”。
- 候选零最大权重策略改为 `OBSERVATION_ONLY`，研究信号与可下单信号在索引中分栏。
- 直接 `.venv/bin/pytest -q` 已可正确导入项目；最终验证为 `945 passed, 2 skipped`，
  extensions `3 passed`，Ruff 和 `git diff --check` 通过。
- wheel 在全新 Python 3.12 虚拟环境中由 pip 按元数据安装全部依赖后，包与 CLI 均成功
  从 `site-packages` 导入。系统 `python3` 为 3.9.6，低于项目要求的 `>=3.10`，不能用作
  wheel 隔离验证；此前问题不是 wheel 漏装 pandas。

真实上游冒烟中 `fina_indicator`、`stk_holdernumber`、`top10_holders` 均成功返回，说明
当前令牌和 DNS 可用。财务指标完整刷新观察 5,543/5,543 只有效股票并写 PASS 凭证；
最终 GDHS 与新账本回放结果以本节后续运行日志和新产物为准，旧账本不改写。

精确 receipt 缺口审计另发现 `benchmark_zz500` 和 `industry_pit` 在 `2026-07-28` 至
`2026-08-07` 的 9 个交易日缺少逐日凭证。修复全局 ledger cutover 计算后，9 日均已
重新验证/发布为 `DATA_READY`；核心+扩展数据的逐日缺口复查为 `[]`。日志：
`var/command_execution/logs/extended_receipt_gap_backfill_20260812.log`。

全量 GDHS 刷新最终成功：股东人数原始缓存 464,306 行，top10 原始缓存 1,767,316
行，重建 PIT 日面板 17,913,609 行/5,527 只有披露历史股票，覆盖至 `2026-08-12`；
`source_ann_date > trade_date` 与 `top10_source_ann_date > trade_date` 均为 0。日志：
`var/command_execution/logs/gdhs_full_refresh_20260812.log`。

新 rehearsal 账本 `recent_missing_days_postfix3_20260729_20260812` 的 11 个 session 全部
`COMPLETE`，四策略 NAV 均与收益复算一致。完整候选账本
`candidate_inventory_postfix_20260812` 为 `COMPLETE`，状态计数 47/44/11/2/0（READY /
OBSERVATION_ONLY / NO_SIGNAL / NOT_RUN / FAILED），可下单信号 1,085、研究信号 1,217。
新的 admission run `command_validation_postfix_20260813` 为 `preflight=READY`、
`run_status=SUCCEEDED`、`status=COMPLETE`；CLI 退出 4 仅因短窗口 review 为
`NO_DECISION`。

以后运行任意命令时，建议统一使用下面的写法，命令、stdout、stderr 和退出码会放在同
一个日志文件中：

```bash
mkdir -p var/command_execution/logs
set -o pipefail
<命令> 2>&1 | tee var/command_execution/logs/<命令名>.log
command_status=$?
echo "exit_code=${command_status}" | tee -a var/command_execution/logs/<命令名>.log
exit "${command_status}"
```

快速查看本次所有结果：

```bash
find var/command_execution -maxdepth 4 -type f | sort
find var/command_execution/runs -name manifest.json -o -name run_status.json
```

## 3. 统一 CLI

### 3.1 帮助和版本

以下命令均退出码 0：

```text
short-alpha-admission --help
short-alpha-admission --version
short-alpha-admission run --help
short-alpha-admission paper --help
short-alpha-admission review --help
short-alpha-admission review build --help
short-alpha-admission review serve --help
short-alpha-admission review baseline register --help
short-alpha-admission review baseline compare --help
short-alpha-admission review longitudinal --help
short-alpha-admission data-refresh --help
short-alpha-admission data-refresh gdhs --help
```

`review build --help` 已显示 `--run-dir/--paper-dir/--output-dir`，`review serve --help`
已显示 `--packet/--host/--port`，`data-refresh gdhs --help` 已显示 GDHS 专用参数。

### 3.2 `run`

当前资源布局下，准入配置使用扩展包拥有的默认 roster：

```bash
.venv/bin/short-alpha-admission --project-root "$PWD" run \
  --strategies e5c_e6_gate_60_40,moneyflow_repair \
  --start 2026-06-18 --end 2026-06-25 \
  --run-id command_validation_current_config \
  --output-root "$PWD/var/command_execution/runs" \
  --config "$PWD/extensions/src/short_alpha_admission_extensions/resources/config/paper_roster_v1.yaml"
```

原结果：preflight 为 `READY`，随后策略计算因 `sh.688007` 的 PIT name-change history
缺失而失败。根因是可执行 E5c 运行时还会读取 `stk_limit`、`st_flags_pit` 和
`universe_csi1000_pit`，但 Card 未声明，目录级快照也不能证明逐股票 PIT 文件完整。

修复后用相同策略和日期重新运行 `command_validation_preflight_fixed`：退出码 2，状态为
`BLOCKED`，`run_status=null`，证明策略计算未启动。状态文件已原子发布在：

```text
var/command_execution/runs/command_validation_preflight_fixed/
├── preflight_report.json
├── data_declared_snapshot.json
└── run_status.json        # BLOCKED，run_status=null
```

`st_flags_pit` 覆盖检查按 E5c 的 80 日 warm-up 和 PIT CSI1000 历史计算，最初报告 28 个
缺失文件。配置有效 token 后，先补齐这 28 个和 2026-08-07 CSI1000 额外缺少的 104 个，
再补齐全市场其余 863 个。全市场首轮触发供应商 500 次/分钟限频，下载器新增默认
450 次/分钟节流后幂等重试完成；最终 stock_basic 的 5528/5528 个代码均有有效历史。

最终 admission 运行 `command_validation_after_namechange` 为 `preflight=READY`、
`run_status=SUCCEEDED`、状态 `COMPLETE`；短窗口 review 为 `NO_DECISION`，所以 CLI 按契约
退出 4，不代表运行失败。

### 3.3 `paper`

检查模式：

```bash
.venv/bin/short-alpha-admission --project-root "$PWD" paper --check-only \
  --trade-date 2026-08-05 \
  --profile "$PWD/extensions/src/short_alpha_admission_extensions/resources/profiles/forward_paper_daily_v7.yaml" \
  --run-id command_paper_check
```

结果：PASS。profile 的 roster 和本地 source checks 全部通过。

复核时按当前本地数据最新日 `2026-08-07` 再执行一次，仍为退出码 0；四个默认策略的
14 个数据检查全部 `PASS`，其中 `lhb_detail_summary` 为 68 行。

建 book：

```bash
.venv/bin/short-alpha-admission --project-root "$PWD" paper --paper-init \
  --book-kind REHEARSAL --run-id command_paper_init \
  --first-eligible-trade-date 2026-08-06 \
  --output-root "$PWD/var/command_execution/paper" \
  --profile "$PWD/extensions/src/short_alpha_admission_extensions/resources/profiles/forward_paper_daily_v7.yaml" \
  --strategies e5c
```

结果：PASS，生成 `var/command_execution/paper/command_paper_init/book_config.json`。

历史 replay：

```bash
.venv/bin/short-alpha-admission --project-root "$PWD" paper \
  --strategies moneyflow_repair --start 2026-06-18 --end 2026-08-05 \
  --history-start 2026-06-18 --run-id command_paper_rehearsal_final2 \
  --book-kind REHEARSAL --output-root "$PWD/var/command_execution/paper" \
  --profile "$PWD/extensions/src/short_alpha_admission_extensions/resources/profiles/forward_paper_daily_v7.yaml" \
  --no-gen-html
```

结果：BLOCKED，当前信号涉及 `sh.688035`，全市场 PIT 名称变更历史仍未覆盖。系统在
`build_pit_st_flags` 处 fail-closed；这不是把 ST 判断降级为 today 状态的理由。

### 3.4 `review`

以已有成功 run `var/short_alpha_review/runs/moneyflow_lockbox_v3` 验证：

| 命令 | 结果 |
|---|---|
| `review build --run-dir ... --output-dir var/command_execution/reviews/moneyflow_lockbox_v3 --skip-hashes` | PASS，生成 packet |
| `review serve --packet ... --host 127.0.0.1 --port 18765` + `GET /moneyflow_lockbox_v3/index.html` | PASS，HTTP GET 可返回静态页面 |
| `review serve` + `POST /moneyflow_lockbox_v3/notes` | PASS，HTTP 200，写入 `review_notes.jsonl` |
| `review baseline register ... --name current` | PASS |
| `review baseline compare ... --name current` | PASS，`UNCHANGED`、`manifest_same=true` |
| `review longitudinal ... --output-dir var/command_execution/longitudinal --overwrite` | PASS，生成 HTML 和 manifest |

### 3.5 `data-refresh`

| 命令 | 结果 |
|---|---|
| `data-refresh gdhs --data-root data --skip-download --through-date 2026-08-03 --skip-if-current` | PASS，已覆盖到 2026-08-03，正确跳过重建 |
| `data-refresh verify --trade-date 2026-08-05 --only e5c_factor_cache` | BLOCKED，`FileNotFoundError`，返回 `DATA_BLOCKED` |
| `data-refresh refresh --trade-date 2026-08-05 --only e5c_factor_cache --resume` | BLOCKED，同一缺失数据，不伪造通过 |

## 4. `ops/` 脚本

### 4.1 帮助回归

以下 20 个模块的 `--help` 均退出码 0：

```text
regime_check, forward_paper_check, formal_index, candidate_index,
candidate_review, candidate_inventory_check, candidate_portfolio,
paper_evidence_audit, paper_book_cutover, research_completion_audit,
daily_index, alert_state, book_history_start, formal_schedule,
candidate_schedule, job_guard, pending_namechange, run_with_timeout,
trading_day, record_existing_pit_receipts
```

### 4.2 实际示例

| 命令 | 结果 |
|---|---|
| `ops.regime_check --trade-date 2026-08-05 --output-dir ...` | PASS，生成 regime 目录 |
| `ops.trading_day --calendar data/tushare/trade_cal/all.parquet --trade-date 2026-08-05` | PASS |
| `ops.paper_evidence_audit --book .../forward_paper_daily_v6r1_localcheck3` | PASS |
| `ops.pending_namechange ... --trade-date 2026-08-05` | PASS，pending=0 |
| `ops.job_guard ... -- /bin/echo ok` | PASS，输出 `ok` |
| `ops.formal_index ...` | PASS，生成正式 book index |
| `ops.candidate_index ...` | FAIL/exit 2，15 个候选 session 缺失，报告已明确列出 |
| `ops.candidate_inventory_check ...` | FAIL/exit 2，候选库存未覆盖 11 个可运行策略 |
| `ops.candidate_portfolio ...` | PARTIAL/exit 2，缺少 strategy manifest，未宣称完整组合 |
| `ops.candidate_review ...` | PASS，生成 review 目录 |
| `ops.daily_index ...` | PASS，生成跨 book landing page |
| `ops.alert_state ...` | PASS |
| `ops.book_history_start .../forward_paper_daily_v7_standalone_v1` | FAIL，book config 没有冻结 `history_start` |
| `ops.forward_paper_check ... --trade-date 2026-08-05` | FAIL，目标 session 不存在 |
| `ops.record_existing_pit_receipts ... --allow-existing` | FAIL，目标日 receipt 不存在；没有用命令伪造历史 receipt |
| `ops.research_completion_audit ...` | exit 2/INCOMPLETE_RESEARCH，缺 OOS board、gate holdout、forward sessions，属于审计结论 |

## 5. `tools/` 脚本

### 5.1 帮助

以下脚本 `--help` 均退出码 0：

```text
tools/data/pull_csi1000_membership.py
tools/data/pull_namechange_data.py
tools/import_data_release.py
tools/rebuild_stock_daily_cache.py
tools/lhb_review.py
tools/pit_lhb_audit.py
tools/seed_lhb_trial_census.py
```

### 5.2 实际执行

| 命令 | 结果 |
|---|---|
| `tools/lhb_review.py --output-dir var/command_execution/lhb_review` | PASS，15/15 variants 有信号，生成 DSR/PBO/FDR 报告 |
| `tools/pit_lhb_audit.py` | PASS，记录第 2/20 个 PIT 证据点；本次抓取时间早于收盘，状态仍 `assumed_unverified` |
| `tools/seed_lhb_trial_census.py` | PASS，15 个策略、95,375 条 signal detail，0 个 card 更新 |
| `tools/import_data_release.py --source data --destination var/command_execution/import_preview --dry-run` | PASS，预览 15/15 个 subtree；只写入 import manifest |
| `tools/data/pull_namechange_data.py --data-root data [--stock-code ...]` | PASS；补齐 E5c warm-up 28 个、当日 CSI1000 额外 104 个，并通过节流重试补齐全市场；最终 5528/5528 有效 |

`rebuild_stock_daily_cache.py`、`pull_csi1000_membership.py`、正式/候选调度 shell
脚本需要网络、token、冻结 book 或外部运行状态；本次只执行帮助和不改变业务状态的示例，
未启动正式调度，避免把开发机当生产调度器。

## 6. 问题、原因和修复

1. `src/short_alpha_admission/cli.py`：`parse_known_args()` 把子命令后的 help 错传给
   顶层 parser。按 help 在原始 argv 中的位置恢复参数；新增嵌套 help 回归测试。
2. `src/short_alpha_admission/reporting/server.py`：review server 只有 POST，没有静态
   GET，浏览器访问返回 HTTP 501。增加 packet 内安全静态文件服务，并阻断路径穿越。
3. `ops/job_guard.py`、`ops/research_completion_audit.py`：直接以脚本路径运行时找不到
   `ops` 包。调度和文档统一使用 `python -m ops.<module>`，避免依赖当前工作目录的偶然
   import 行为。
4. `tools/data/pull_namechange_data.py`：原脚本在解析 `--help` 前就启动全量网络下载，且
   API 异常仍返回 0，调度器会误判为成功。改为先解析参数，支持 repeatable `--stock-code`
   和显式 `--data-root`；API 异常、空响应、无效已有文件和写入错误均 fail-closed，下载
   先写 `.writing` 再原子替换，避免误下载、半文件和假成功；默认 450 次/分钟节流避免
   供应商 500 次/分钟限频。
5. 文档曾遗漏当前代码实际支持的 `data-refresh publish-existing`，并仍引用已删除的
   `ops/daily_refresh.py`。当前参考已补回前者，后者仍明确标为历史/删除入口。
6. E5c Card 未声明可执行路径的 `stk_limit`、`st_flags_pit`、`universe_csi1000_pit`，
   且目录有文件不代表每个 PIT 成分股都有历史。现在 Card 与 provider coverage hook 共同
   校验 80 日 warm-up 的逐股票覆盖，缺一只就事前 `DATA_BLOCKED`。
7. `research_completion_audit` 的 blocker 列表漏掉 run、baseline、health、LHB、处置、
   forward policy/book、regime 等检查，可能 fail-open。现在所有完成条件均显式纳入，
   baseline 发生数据/方法变化时也阻止直接比较。
8. 日志示例依赖 Bash `PIPESTATUS`，而当前默认 shell 是 zsh。已改用 `set -o pipefail`
   和标准 `$?` 保存管道退出码，Bash/zsh 均可用。

代码修复的回归验证：

```text
本轮新增/相关针对性测试：59 passed。
```

## 7. 当前仍未满足的前置条件

- 本节前面的阻断项是当时快照；当前 E5c 已从 canonical provider 现场计算，不再依赖
  相邻 `e5c_factor_cache`。候选与 rehearsal 的后续回放结果见 2.2/2.3 节。
- `research_completion_audit` 的 OOS boards、gate holdout、forward sessions 尚未齐备，
  所以当前研究状态不能写成 OK。
- 最终主测试集为 `913 passed, 2 skipped`；扩展测试为 `3 passed`；wheel 隔离测试
  `1 passed`，确认 wheel 内命令、资源和 runtime dependencies 可在隔离环境运行；
  `ruff check .` 与 `git diff --check` 均通过。

## 8. 最终复核

命令清单与当前入口代码的差异已复核：

- 顶层只有 `run`、`paper`、`review`、`data-refresh`；没有 `research`、`live`、
  `admission` 顶层命令。
- `data-refresh` 当前有 `refresh`、`backfill`、`verify`、`publish-existing`、`gdhs`、
  `fundamentals` 六种模式。
- `ops/daily_refresh.py` 已从当前代码删除；调度脚本只在环境满足时运行，不伪造生产成功。
- 所有可安全执行的帮助、只读检查、审计和报告命令均已执行并在本文标注结果；失败项均
  给出具体前置条件和产物位置。
