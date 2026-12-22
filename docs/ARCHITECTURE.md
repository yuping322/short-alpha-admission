# 架构

本文只描述当前代码。字段合同以 `schema/` 为准，现在能跑什么以 [当前状态](operations/CURRENT_STATE.md) 为准，优化器归属以 [组合决策边界](decisions/PORTFOLIO_DECISION_BOUNDARY.md) 为准。

## 职责

SAA 把已冻结的策略接成可审计输入：Strategy Card、PIT 数据、信号、可成交模拟、paper 账本和复核证据。它不证明策略有效，不计算组合预算，也没有券商路由。订单和成交都是模拟。

组合数值优化不在本仓库。SAA 只消费外部 FPE 的 `portfolio_release/1.0`。`load_portfolio_release` 要求 `decision_level` 为 `STRATEGY_BUDGET`，其他取值会拒绝加载。

## 包

稳定核心在 `src/short_alpha_admission/`：

```text
artifacts/       hash、manifest、发布
commands/        CLI 适配
config/          AppConfig 与运行配置
contracts/       状态、策略、信号、portfolio release
control/         sleeve allocation
data/            数据健康与 release
etf/             ETF 研究
execution/       成交模拟、会计、账户风险投影
infrastructure/  路径与文件
market_data/     provider 协议
paper/           book、session、账户净额
plugins/         entry point 发现与命令注册
refresh/         刷新编排
reporting/       只读报告
review/          复核、相似性诊断、decision
workflows/       admission、daily、paper、refresh、review
cli.py
runtime.py
```

没有 `entry/`、`similarity/`、`portfolio/`。相似性诊断在 `review/similarity.py`。账户风险投影在 `execution/risk.py` 的 `project_account_intents`。账户净额在 `paper/account.py` 的 `plan_account`。

高频变化在 `extensions/src/short_alpha_admission_extensions/`：

```text
strategies/          策略实现
resources/strategy_cards/
data_sources/        具体数据源与刷新
policies/regime.py
policies/activation.py
integrations/analysis_v2_bridge.py
config.py            Python preset catalog
registry.py
commands/            扩展内部适配，不注册公开 CLI
research/            扩展内部辅助，不是运行阶段
```

核心通过 `plugins/discovery.py` 的 entry point 加载扩展，不直接 import `short_alpha_admission_extensions`。扩展注册的组是 `registry`、`data_sources`、`policies`、`coordination`、`integrations`、`configs`、`resources`。公开命令只在核心 `plugins/commands.py`。

## 依赖

```text
cli.py / commands/
  -> workflows/
    -> plugins、control、review、execution、paper、refresh、reporting、data
      -> contracts、config、infrastructure
```

`contracts/` 放枚举、dataclass 和校验。策略模块构造信号，不写 admission 产物，也不做组合优化。

## 命令

`short-alpha-admission` 的命令是 `daily`、`admission`、`data-refresh`、`paper`、`review`、`etf`。生产调度只调用 `daily`。`etf` 的子命令是 `fetch`、`backtest`、`import-runs`。参数和默认值见 [命令参考](operations/COMMAND_REFERENCE.md)。

## 准入

`admission` 调用 `workflows/admission.py` 的 `run_registered`。

1. `workflows/preflight.py` 判断能否开始。
2. 通过后构造信号并做执行模拟。
3. `workflows/integration.py` 写入复核附加表，其中 `add_alpha_similarity_board` 调用 `review/similarity.py`。分类包括 `EXACT_DUPLICATE`、`FAMILY_VARIANT`、`BEHAVIORALLY_REDUNDANT`、`CONDITIONALLY_DISTINCT`、`DISTINCT`、`INSUFFICIENT_EVIDENCE`。这是诊断，不是优化器输入包。
4. `review/decision.py` 给出复核结论。

一次准入使用三套状态，定义在 `contracts/status.py`：

| 阶段 | 字段 | 取值 |
|---|---|---|
| 事先 | `preflight_status` | `READY`、`BLOCKED` |
| 事中 | `run_status` | `SUCCEEDED`、`FAILED` |
| 事后 | `review_decision` | `OK`、`REJECT`、`NO_DECISION` |

`BLOCKED` 不能带 run 或 review。`FAILED` 不能带 review。进程退出码：`BLOCKED` 为 2，`FAILED` 为 3，`NO_DECISION` 为 4，其余为 0。

策略构造协议是 `contracts/strategy.py` 的 `StrategyBuilder`：`(root, start, end, *, data_provider, **kwargs) -> (signals, observations)`。迁入步骤见 [策略迁入](guides/STRATEGY_IMPORT_GUIDE.md)。

## 日流程

`daily` 调用 `workflows/daily.py` 的 `run_daily`。`catch_up` 为真时，先补上次成功日之后到目标日的开市日。每一天 `run_one_day` 的顺序是：

1. 交易日。日历为休市则 `SKIPPED`。
2. 读取 `portfolio_release.json` 与 `portfolio_approval.json`，校验后把预算套到 `unified_portfolio_v1`。
3. `workflows/data_refresh.py` 发布不可变数据。目录是 `trade_date=<date>/config=<config_sha256>/`。
4. `workflows/regime.py` 用扩展包 `policies/regime.py` 与 `policies/activation.py` 做观察。regime 数据健康为 `BLOCK` 则当日 `BLOCKED`。
5. 确保 paper book 存在，跑当日 session，再做 `portfolio_session_check`。账户投影和净额发生在 `paper/main.py` 里，不另记一个 daily 阶段。
6. `daily.generate_review` 为真时，`workflows/review.py` 写出 `reviews/daily/trade_date=<date>/index.html`。这一步失败把当日标为 `DEGRADED`。
7. `write_alert` 按 `alerts.enabled` 写告警。

`AppConfig.daily.generate_index` 存在且默认为真，当前日流程不读取它。

Daily manifest 状态与退出码：

| 状态 | 退出码 | 含义 |
|---|---:|---|
| `COMPLETE` | 0 | 必需阶段完成 |
| `SKIPPED` | 0 | 休市，或相同配置与合同下已经完成 |
| `BLOCKED` | 2 | 合同、数据、regime 或 paper 检查失败 |
| `DEGRADED` | 3 | 交易阶段完成，复核失败 |
| `FAILED` | 1 | 未列入上表的状态 |

相同日期、相同 AppConfig hash、相同 release 与 approval 文件 hash 的 `COMPLETE` 或 `SKIPPED` 会直接复用 manifest。

Paper 产物 `portfolio_targets.parquet` 与 `risk_projection.parquet` 的字段见 [schema/portfolio_targets.schema.md](../schema/portfolio_targets.schema.md)。`feasible_weight` 不超过 `requested_weight`，差额进现金，不重新分配。

## 没有的东西

- 本仓库没有 `src/fpe/`，也没有 `fpe` 命令。
- 没有 `strategy-bundle-contracts` 包，也没有 bundle 目录校验器。`runtime.py` 是面向应用的薄包装，实际回执门在 `short_alpha_admission.bundle_runtime`（quant-core ≥1.0.1 公共 API 不再包含 `quant_core.runtime` / accounting）。
- 没有 `portfolio/optimizer.py`。`control/allocation.py` 解析冻结 sleeve 权重。
- `STOCK_TARGET` 不是当前可执行合同。加载器会拒绝。
- 核心依赖是 `pyproject.toml` 里锁定的 `quant-core`。`analysis_v2` 只出现在扩展包 bridge，不是核心依赖。
