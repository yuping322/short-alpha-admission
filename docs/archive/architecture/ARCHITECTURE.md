> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# 系统架构图

> 文档状态：稳定架构与当前边界。它定义模块边界和数据流；具体运行结果以 [CURRENT_STATE.md](../operations/CURRENT_STATE.md) 为准。
>
> 2026-09-01 边界修正：Strategy Card 是接入说明书，不是策略有效性证明；技术接入、优化资格和正式选择必须分开。当前代码的固定 sleeve、overlap 和 combo marginal 属于诊断能力，统一 alpha 优化与共用账户执行仍是目标能力。详见 [策略接入与相似性治理](STRATEGY_ADMISSION_AND_SIMILARITY.md)。

## 1. 总体架构

```mermaid
flowchart TD
  X["External Final Import Package"] --> Y["Preflight"]
  Y --> A["Extension Strategy Plugin"]
  A --> B["Strategy Card Registry"]
  B --> C["Integration Contract"]
  C --> D["Unified signal_board"]

  D --> E["Point-in-time / Known-time Check"]
  E --> F["Standardized Alpha Sources (target)"]
  F --> G["Similarity / Family Governance (target)"]
  G --> H["Stock-level Constrained Optimizer (target)"]
  H --> Q["Target Holdings + Net Orders (target)"]
  Q --> R["Shared-account Execution + Accounting (target)"]

  E --> P["Current Independent Execution + Tranche Accounting"]
  P --> I["Current daily_strategy_pnl"]
  I --> J["Execution / Capacity Review"]
  I --> K["Overlap / Similarity Diagnostics"]
  I --> L["Fixed-sleeve Combo Marginal"]

  J --> N
  K --> N
  L --> N
  N["Run Evidence Review"] --> O["Review: OK / REJECT / NO_DECISION"]
  O --> PO["Paper observation"]

  MD["Daily Market Data"] --> T["Regime Snapshot"]
  T --> U["Activation Policy"]
  V["Approved Parameter Profiles"] --> U
  U --> W["Daily Activation Plan / fixed sleeves today"]
```

## 2. 数据流

```mermaid
flowchart LR
  subgraph Inputs["Inputs"]
    I1["Versioned Market-data Release"]
    I2["Installed Strategy/Data Plugins"]
    I3["Frozen Cards and Profiles"]
    I4["Optional External Import Evidence"]
    I5["Optional pinned analysis_v2"]
  end

  subgraph Admission["Short Alpha Admission"]
    A1["Plugin/Card Resolution"]
    A2["Signal + PIT Contract"]
    A3["Current Independent Execution"]
    A4["Current Tranche/Daily PnL"]
    A5["Review and Similarity Diagnostics"]
    A6["Immutable Run/Review Receipts"]
    A7["Regime Observation"]
    A8["Fixed-profile Activation"]
  end

  subgraph Outputs["Outputs"]
    O1["signal_board"]
    O2["daily_strategy_pnl"]
    O3["review csv boards"]
    O4["decision_table"]
    O5["manifest + hashes"]
    O6["paper/forward evidence"]
    O7["regime_snapshot"]
    O8["activation_plan"]
  end

  Inputs --> A1
  A1 --> A2
  A2 --> O1
  O1 --> A3
  A3 --> A4
  A4 --> O2
  O2 --> A5
  A5 --> O3
  A5 --> O4
  A5 --> A6
  A6 --> O5
  A6 --> O6
  Inputs --> A7
  A7 --> O7
  O7 --> A8
  A8 --> O8
```

## 3. 模块边界

### 3.1 Formal Strategy Layer

职责：

- 读取已有策略输出；
- 转成统一 `signal_board`；
- 不做终审判断；
- 不在正式策略模块内调参。
- 不声明自己应获得多少正式组合仓位。

第一批正式策略模块：

| module | 迁移来源 |
|---|---|
| `strategies/e5c.py` | `MarketDataProvider` 行情/基本面契约 + 扩展内嵌 E5c 因子 |
| `strategies/industry_heat_regime.py` | 正式原始行情、PIT 行业、limit 和 PCR 数据 |
| `strategies/moneyflow.py` | `data/stocks` + `data/tushare/moneyflow` |
| `strategies/lhb.py` | `data/tushare/lhb_detail` / `data/lhb_full.parquet` |

### 3.2 Schema Layer

职责：

- 校验字段；
- 校验日期、代码、权重；
- 校验 `known_time`；
- 检查是否有泄漏风险；
- 输出 schema error table。

### 3.3 Execution Layer

职责：

- 成本；
- T+1 entry；
- open gap；
- limit open；
- suspension / ST；
- 成交额限量；
- fill ratio；
- raw vs tradable。

### 3.4 Accounting Layer

职责：

- 把 signal return 转成 tranche return；
- 把 tranche return 转成 daily portfolio return；
- 处理 D1/D3/D5/D10 混合持有期；
- 计算资金占用。

### 3.5 Review Layer

职责：

- 技术接入和运行完整性；
- 单策略表现（研究/监控证据，不等于技术接入门槛）；
- 分年 / 分阶段表现；
- 成本与执行敏感；
- gate on/off；
- 风格归因；
- 相关与同亏；
- 固定 sleeve 组合边际诊断；
- 未来读取 alpha similarity、optimizer 和共用账户执行产物，不在 Review 内重新求解。

### 3.6 Decision Layer

职责：

- 把 RunBundle 的完整性和证据复核变成 `OK/REJECT/NO_DECISION`；
- 记录证据不足和失败原因；
- 生成 decision table 和 review memo，不负责证明外部策略有效，也不负责求解优化权重或 live 启停。

### 3.7 Regime Layer

职责：

- 使用正式 T 日市场数据生成 `RegimeSnapshot`；
- 输出趋势、波动、流动性、涨停生态、行业扩散、修复和压力维度；
- 不根据某个策略最近赚亏反向修改市场标签；
- 数据不足时输出 `UNKNOWN`，不猜测。

### 3.8 Activation Layer（paper 观察）

职责：

- 检查本次运行的策略和 profile；
- 根据当前 regime 选择有限的 approved parameter profile；
- 输出启停、权重倍率、profile、原因和 hard block；
- 不搜索参数、不修改 profile、不自动扩大仓位。

## 4. 运行模式

### Import Validation Mode

用途：

- 校验外部最终迁入包；
- 对比外部信号和本地正式实现；
- proxy 或缺失执行字段只能阻止迁入，不能留在生产路径；
- 输出差异和阻塞原因。

### Admission Mode

用途：

- 技术接入和统一执行验证；
- 必须有 strategy_card；
- 必须有 tradability；
- 必须有 daily PnL；
- 不要求本项目重新证明策略历史有效；lockbox/trial census 作为可选研究证据。

### Paper Observation Mode

用途：

- 生成历史回放或 forward paper 账本；
- 输出 fill ratio、滑点、容量和数据健康证据；
- 不连接券商，不产生 live 订单。

### Daily Activation Mode

用途：

- 计算当前市场环境；
- 读取已批准策略和参数档案；
- 生成当日启停和权重计划；
- 保存完整理由，供盘后回放和审计。

## 5. 与现有脚本关系

当前通用入口：

```text
short-alpha-admission daily
short-alpha-admission admission
short-alpha-admission paper
```

历史研究/终审混合入口已经删除；当前实现只保留分层后的正式链路：

```text
adapter -> schema -> execution -> accounting -> review -> decision
```

旧入口和旧产物生成兼容不再属于架构边界。

## 6. 一次 Admission Run 的时序

```mermaid
sequenceDiagram
  participant CLI
  participant Runner
  participant Registry
  participant Adapter
  participant Schema
  participant Execution
  participant Accounting
  participant Review
  participant Decision
  participant Reporter

  CLI->>Runner: config + strategy ids + run mode
  Runner->>Registry: load formal cards and approved profiles
  Registry-->>Runner: validated cards
  loop each strategy version
    Runner->>Adapter: build or load signals
    Adapter-->>Schema: candidate signal board
    Schema-->>Runner: valid rows + rejected rows
    Runner->>Execution: enrich T+1 market state and fills
    Execution-->>Accounting: executable orders and prices
    Accounting-->>Review: trades, holdings, daily PnL
  end
  Review->>Decision: evidence boards
  Decision-->>Reporter: decision + reasons + confidence
  Reporter-->>CLI: immutable run directory + manifest
```

运行顺序是强约束：Review 不允许直接读取 adapter 原始文件；Decision 不允许重新计算收益；Reporter 不允许修改决策。

## 7. 数据对象流转

| 阶段 | 输入对象 | 输出对象 | 主键 |
|---|---|---|---|
| Registry | YAML card | `StrategyCard` | `strategy_id + version` |
| Adapter | 正式数据源/迁入对照信号 | `CandidateSignal` | `strategy_id + version + signal_date + stock_code` |
| Schema/PIT | CandidateSignal | `SignalRecord` + rejection | 同上 |
| Execution | SignalRecord + T+1 市场数据 | `ExecutionRecord` | `signal_key + entry_model` |
| Accounting | ExecutionRecord + 持有期价格 | `Trade/Tranche/Holding` | `tranche_id/trade_id` |
| Daily PnL | Holdings + prices + benchmark | `DailyStrategyPnl` | `strategy_id + version + trade_date + run_id` |
| Review | PnL/holdings/cards | Review boards | 每张表独立定义 |
| Decision | Review boards | `AdmissionDecision` | `strategy_id + version + run_id` |

所有对象都携带 `run_id`、`strategy_version` 和 `source_fingerprint`。只保留 `strategy_id` 会导致同名策略不同公式被错误拼接。

## 8. analysis_v2 边界

```mermaid
flowchart LR
  A["short_alpha_admission domain"] --> B["AnalysisV2Bridge interface"]
  B --> C["Pinned analysis_v2 wheel/commit"]
  C --> E["Contract tests"]
  E --> A
```

只有 `integrations/analysis_v2_bridge.py` 可以 import `analysis_v2`。adapter、review 和 runner 只能依赖本项目定义的 bridge contract。外部实现变化后，contract tests 先失败，主流程不会静默改变。

## 9. 失败和降级路径

| 故障 | Preflight | Run | Review |
|---|---|---|---|
| strategy card 缺字段 | `BLOCKED` | 不开始 | 不生成正式结论 |
| 部分信号 schema 错误 | 允许配置的 screening 失败 | `FAILED` | 不生成正式结论 |
| analysis_v2 不可用 | `BLOCKED` | 不开始 | 不生成正式结论 |
| T+1 VWAP 缺失 | `BLOCKED` 或按 profile 拒绝 | `FAILED` | `NO_DECISION` |
| limit 数据缺失 | `BLOCKED` | 不开始 | 不生成正式结论 |
| 证据不足 | `READY` | `SUCCEEDED` | `NO_DECISION` |
| 结果未达门槛 | `READY` | `SUCCEEDED` | `REJECT` |

## 10. 模式权限矩阵

| 能力 | 外部迁入材料 | Preflight/Run | Review/Paper |
|---|---:|---:|---:|
| proxy source | 允许 | 只允许作为辅助证据 | 禁止 |
| vendor forward return | 允许但强制标红 | 禁止作为收益输入 | 禁止 |
| 本地替代 metrics | 禁止 | 禁止 | 禁止 |
| 修改 lockbox 定义 | 新研究版本可改 | 本次运行禁止 | 禁止 |
| 自动形成 `OK` | 禁止 | 禁止 | 禁止绕过人工复核 |
| latest 输入 | 允许探索 | 必须解析为明确 run ID | 禁止 |

## 11. 可观测和可复现性

每次运行必须保存：

- qsearch git SHA 和 dirty 状态；
- analysis_v2 锁定版本、wheel hash 和 bridge contract 版本；
- 每个输入文件的路径、大小、mtime，关键输入保存 sha256；
- strategy card 内容 hash；
- 配置 hash；
- schema 版本和 decision rule 版本；
- rejected rows 数量与原因；
- warning/error 列表和降级路径。

同一 manifest 在输入文件仍存在时，应能重放出同一主键集合和容差内相同指标。
