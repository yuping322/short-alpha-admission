# strategy_card Schema 1.1

## 1. 作用

Strategy Card 是迁入后正式策略定义的**接入说明书和版本合同**。它回答系统怎样运行、解释、限制和追踪这个策略，不负责重新证明外部策略是否有效。公式、参数、入选规则、股票池、持有期或进出场语义改变时必须产生新版本；仅改变成本压测、运行日期或输出目录不产生新策略版本。

本文件中的 hypothesis、regime、历史 evidence、`status`、`minimum_decision` 和 `requested_role` 是推荐的治理/研究元数据，
不是运行状态。运行状态只写入 Run manifest：事先 `READY/BLOCKED`、事中
`SUCCEEDED/FAILED`、事后 `OK/REJECT/NO_DECISION`。外部研究完成前不进入本项目运行，
也不会产生 `RESEARCH` 或 `LIVE` 阶段。

策略级技术结论与运行状态分离：技术合同完整时可以记为 `INTEGRATION_READY`；具备统一 alpha、风险、容量和成本输入时可以记为 `OPTIMIZER_ELIGIBLE`；是否 `SELECTED/ACTIVE` 由 profile 或未来优化器决定。完整定义见 [策略接入与相似性治理](../docs/architecture/STRATEGY_ADMISSION_AND_SIMILARITY.md)。

主键：`strategy_id + version`。进入 `import_validation` 后该版本不可修改，只能派生新版本。

## 2. 完整示例

```yaml
schema_version: strategy_card/1.1
strategy_id: industry_heat_low_turn
version: v1
display_name: 行业热度扩散后低换手强势股
status: imported

hypothesis:
  economic_logic: 热板块扩散后，板块内低换手且封板质量高的股票存在 D3 延续。
  expected_edge: 事件窗口内 D3 成本后正超额。
  falsification: validation 和 lockbox 的窗口内净超额均不为正，或可成交衰减超过 70%。

signal_definition:
  beta: beta_mom5 + limit_hot
  alpha: limit_low_turn + sealed_strength
  selection: top 3, eligible only
  side: long
  hold_days: 3
  rebalance: daily
  overlay_semantics: none

regime:
  expected: [limit_diffusion, industry_momentum]
  forbidden: [limit_recession, opening_unbuyable]

execution:
  decision_time: T_after_close
  entry_model: next_vwap
  alternatives: [next_open, next_close]
  max_participation: 0.02
  allow_renormalize_after_reject: false

data:
  sources:
    - logical_name: stock_daily
      known_at: T_close
    - logical_name: limit_list_d
      known_at: T_after_close
  point_in_time_risks: [limit_list_publish_time]

evidence:
  external_project: external_strategy_project
  external_evidence_id: ih_final_001
  external_code_revision: abc123
  experiment_family: industry_heat_low_turn
  final_experiment_id: ih_final_001
  trial_census_status: complete
  research_period: [2021-01-01, 2023-12-31]
  validation_period: [2024-01-01, 2024-12-31]
  lockbox_period: [2025-01-01, 2026-12-31]

expected_defects:
  - capacity_small
  - sparse_selection
  - recession_failure
  - cost_sensitive

risk_budget:
  max_portfolio_weight: 0.30
  max_single_name_weight: 0.10
  max_industry_weight: 1.00

admission:
  minimum_decision: Watch
  requested_role: Window
  hard_blocks: [pit_failed, no_lockbox, vendor_forward_return]

ownership:
  owner: short_alpha_research
  created_at: 2026-07-12T12:00:00+08:00
  code_entrypoint: scripts/industry_heat_research.py
  notes: focused beta_mom5 + limit_hot + low_turn alpha
```

## 3. 接入字段与推荐元数据

下表区分技术接入所需字段和研究/治理推荐字段。当前代码的 `load_card` 只硬校验 `strategy_id + version`，运行前还会核对 hold days、entry model、role 和部分风险上限；因此“Schema 推荐”不应被误读为当前程序已经逐字段强制执行。

| 字段组 | 技术接入级别 | 内容 |
|---|---|---|
| identity | 必需 | schema_version, strategy_id, version, display_name |
| signal_definition | 必需 | selection/score语义、side、hold_days、rebalance、股票池 |
| execution | 必需 | decision_time、entry_model、允许的退出语义、participation、reject renormalization |
| data | 必需 | 每个数据源及 known_at、PIT 风险 |
| risk_budget | 必需 | 适用的单策略/单票/行业/容量硬上限；无上限时显式声明 |
| lineage | 必需 | experiment/family ID、父版本、参数档案或代码版本 |
| ownership | 必需 | owner、created_at、code/artifact entrypoint |
| hypothesis | 推荐 | economic_logic、expected_edge、falsification |
| regime | 推荐 | expected、forbidden |
| evidence | 推荐 | 外部证据 ID、trial census 状态、research/validation/lockbox 日期与指标 |
| expected_defects | 推荐 | 已知缺点和可监控指标；缺失降低治理信息，不阻止技术接入 |
| admission | 兼容元数据 | minimum decision、requested role、历史 hard blocks；不等于技术接入或优化选择 |

## 4. Enum

- admission.requested_role: `Core/Window/Overlay/None`；
- admission.minimum_decision: 历史复核元数据，当前建议使用 `Watch` 或 `Reject`；
- evidence.trial_census_status: `complete/partial/missing`；
- status: card 治理元数据（历史值可能为 `imported/import_validation/admission_validated/rejected/paper/shadow/retired`），不参与三阶段状态机；
- side: 第一版 `long`；
- overlay semantics: `none/additive/replacement/filter`；
- decision time: `T_intraday/T_close/T_after_close/T_plus_1_preopen/T_plus_1_auction/T_plus_1_open/event_after_close`；
- source quality: `external_unverified/proxy/external_research/import_validated/admission_validated/paper_observed`；当前系统没有 `live` 值。

## 5. 版本和锁定规则

- signal formula、排序、阈值、gate、持有期、进入价格、股票池发生实质变化，version 必须增加；
- 修复纯代码 bug 也必须增加 patch version，并重跑受影响时期；
- status 到 `import_validation` 后，card 内容 hash 锁定；
- 打开 lockbox 前记录 `locked_at` 和 config hash；
- lockbox 打开后改变策略，原版本保留结果并标为 rejected/watch，新版本重新走流程；
- 本项目保留已正式迁入版本；外部研发失败版本不进入本项目。

## 6. 缺点词表

第一版标准标签：

```text
capacity_tiny, capacity_small, sparse_selection, no_signal_periods,
cost_sensitive, gap_sensitive, unbuyable_winners, turnover_high,
recession_failure, momentum_crash, reversal_catch_falling,
industry_concentrated, small_cap_exposure, high_vol_exposure,
sample_sparse, data_vendor_risk, publish_time_uncertain,
weak_year_reverse, drawdown_clustered, execution_proxy,
no_true_daily_pnl, no_tradability, no_lockbox, no_trial_census
```

允许扩展，但需要同时给中文解释和可监控指标。

## 7. 运行状态与 card 元数据

Card 本身不推进运行状态，也不提供 live 生命周期。每次运行由 Preflight、Run、Review
三个阶段分别写入状态；`Promote/Watch/Reject/DataBlocked` 只允许出现在兼容的
`decision_table` 证据明细中，不能写入运行总状态。

`Promote/Watch/Reject` 也不应再作为“能否进入系统”的唯一结论。新接入流程使用 `INTEGRATION_READY/BLOCKED`，统一 alpha 输入完整后使用 `OPTIMIZER_ELIGIBLE`，最终 `SELECTED/ACTIVE` 由组合层产生。

`Gate` 不属于普通持仓 requested role。纯开关使用独立 `gate_id + gate_version` 登记并进入 `gate_review_board`；策略引用或修改 gate 时，策略版本仍必须更新。`Watch` 是评审结论，不是策略角色。

## 8. 校验

技术接入硬错误：ID/版本冲突、hold days 或 entry model 与 runtime 不一致、known_at/decision_at 无法满足 PIT、输入或参数无法冻结、信号语义不明确、entry 早于数据可知时间、风险上限非法、精确重复实现使用不同身份注册。

研究/治理警告：无 falsification、无 defects、trial census 缺失、研究日期缺失、requested Core 但容量未知、Overlay 未声明语义。正式数据源使用个人绝对路径或 owner/entrypoint 不存在仍属于技术错误。
