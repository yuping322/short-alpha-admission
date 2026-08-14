# strategy_card Schema 1.1

## 1. 作用

Strategy card 是迁入后正式策略定义的登记源。公式、入选规则、持有期或 gate 语义改变时必须产生新版本；仅改变成本压测、运行日期或输出目录不产生新策略版本。

本文件中的 `status`、`minimum_decision` 和 `requested_role` 是 card 的治理/证据元数据，
不是运行状态。运行状态只写入 Run manifest：事先 `READY/BLOCKED`、事中
`SUCCEEDED/FAILED`、事后 `OK/REJECT/NO_DECISION`。外部研究完成前不进入本项目运行，
也不会产生 `RESEARCH` 或 `LIVE` 阶段。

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

## 3. 必需字段组

| 字段组 | 必需内容 |
|---|---|
| identity | schema_version, strategy_id, version, display_name, status |
| hypothesis | economic_logic, expected_edge, falsification |
| signal_definition | beta, alpha, selection, side, hold_days, rebalance |
| regime | expected, forbidden |
| execution | decision_time, entry_model, participation, reject renormalization |
| data | 每个数据源及 known_at、PIT 风险 |
| evidence | 外部来源、最终证据 ID、代码版本、experiment family、trial census 状态、三段日期 |
| defects | 至少一个预期缺点；若声称没有，card 拒绝 |
| admission | minimum decision、requested role 和 hard blocks |
| ownership | owner、created_at、code/artifact entrypoint |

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

`Gate` 不属于普通持仓 requested role。纯开关使用独立 `gate_id + gate_version` 登记并进入 `gate_review_board`；策略引用或修改 gate 时，策略版本仍必须更新。`Watch` 是评审结论，不是策略角色。

## 8. 校验

硬错误：ID/版本重复、日期重叠或倒序、known_at 缺失、无 falsification、无 defects、lockbox 与研究期重叠、entry 早于数据可知时间。

警告：requested Core 但容量未知、Overlay 未声明语义、正式数据源使用个人绝对路径、owner/entrypoint 不存在。
