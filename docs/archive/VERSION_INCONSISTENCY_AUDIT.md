# 版本与规范不一致盘点（历史审计）

> 本文记录 2026-08-05 之前发现的问题，部分路径和契约已在后续整理中修复。
> 当前判断以 [CURRENT_STATE.md](../operations/CURRENT_STATE.md)、[THREE_STAGE_ARCHITECTURE.md](../architecture/THREE_STAGE_ARCHITECTURE.md)
> 和 `schema/` 为准；不要按本文中的旧路径执行命令。

盘点日期：`2026-07-24`。
范围：仅审计仓库内 `config/`、`strategy_cards/`、`schema/`、`src/`、`run_*.py`、`daily_paper_pipeline.sh` 与 `docs/` 之间已落地的版本差异与规范偏差。盘点日 `var/short_alpha_review/paper/` 下还没有正式 forward session（`forward_paper_daily_v6` / `forward_paper_daily_v6r1`），不影响本文结论，因为不一致全部位于代码与配置层。

本文只汇总、不改代码。每条结论附文件/行号引用与计数证据，便于后续逐项修复。

## 一句话状态

代码侧已经把 forward 入口切到 `v6r1` 版本（`daily_paper_pipeline.sh`），但文档、`run_paper.py` 默认、绝大多数 admission config、strategy card enum 与 schema 1.1 规范仍停留在旧版本；schema 1.1 要求的 9 张终审表、card enum、activation policy 状态机，代码并没有强制执行，新老两套口径并存。

## 1. Forward Paper 配对的“正式 vs 修订版”

### 1.1 v6 / v6r1 与 candidates_v1 / candidates_v1r1 同时存在

文件：

- `config/strategy_profiles/forward_paper_daily_v6.yaml`
- `config/strategy_profiles/forward_paper_daily_v6r1.yaml`
- `config/strategy_profiles/forward_paper_candidates_v1.yaml`
- `config/strategy_profiles/forward_paper_candidates_v1r1.yaml`

实际入口：

- `daily_paper_pipeline.sh:32-35` 使用 `v6r1` + `candidates_v1r1`，book id 后缀 `_standalone_v1`。
- `run_paper.py:39` 默认 profile 仍指 `forward_paper_daily_v6.yaml`。
- `docs/operations/CURRENT_STATE.md`、`docs/operations/FORWARD_PAPER_TRADING.md` 全篇只描述 `v6` + `candidates_v1`，没出现 `v6r1` / `candidates_v1r1`（仓库 grep `v6r1|candidates_v1r1` 仅命中 `daily_paper_pipeline.sh` 与两个 v1r1 yaml）。

结果：文档说正式 book 是 `forward_paper_daily_v6`，调度器实际跑 `forward_paper_daily_v6r1`；`ops/forward_paper_check.py` 与 `run_paper.py` 默认指向 v6，单测/手测与生产路径走不同 profile。

### 1.2 v6 / v6r1 在工程层不一致

| 维度 | v6 / candidates_v1 | v6r1 / candidates_v1r1 |
|---|---|---|
| `stop_loss_pct` / `trailing_stop_pct` | v6 未列（默认 0）；candidates_v1 显式 `0.05` | v6r1 显式 `0.0`；candidates_v1r1 显式 `0.0` |
| book id | `forward_paper_daily_v6` | `forward_paper_daily_v6r1_standalone_v1` |
| 注释 | 无修订说明 | 自带“正式修订版”说明 |

证据：`config/strategy_profiles/forward_paper_candidates_v1.yaml` `stop_loss_pct: 0.05` 与 `forward_paper_candidates_v1r1.yaml:stop_loss_pct: 0.0`；`forward_paper_daily_v6.yaml` 没列这俩键，pipeline 切到 v6r1 后这两个字段是 accounting/execution 改动项之一，但旧 candidates 与其不一致。

同一 admission 路径上的其它 config 仍写 `stop_loss_pct: 0.05` / `trailing_stop_pct: 0.05`（见第 2 节），与 v6r1 0.0 在 paper / admission 路径上会同算出不同 PnL。

## 2. Admission config 多版本与 periods 分歧

### 2.1 同名 strategy 在不同 profile 出现 4 套权重

`industry_heat` 在不同配置的 allocation 取值：

- `forward_paper_daily_v6.yaml` `0.05`
- `forward_paper_daily_v6r1.yaml` `0.05`
- `forward_paper_v2.yaml` `0.25`
- `admission.yaml`(paper_roster 默认) `0.15`
- `admission.four_strategy_long_v1.yaml` `0.20`
- `forward_paper_candidates_v1.yaml` / `v1r1.yaml` `0.20`、`0.15`（多 strategy 实验组）

`moneyflow_repair`：`0.20`(v6 ACTIVE)、`0.15`(long_v1 ACTIVE)、`0.10`(`admission.yaml` ACTIVE)、`0.0`(`forward_paper_v2` SHADOW)，并配套不同 `family_id`（`moneyflow_legacy` / `moneyflow_repair` / `repair`）。

权重一致是巧合，根本原因是同一策略在两本"正式"账本（v6/v6r1）和 candidates_v1/v1r1 之外，还有 `admission.four_strategy_long_v1.yaml` 等多个并存配置。

### 2.2 PeriodSpec 默认与各 config 三段时期分四套

`src/short_alpha_admission/config.py:14-16` `PeriodSpec` 默认：

```text
research    = (2021-01-01, 2023-12-31)
validation = (2024-01-01, 2024-12-31)
lockbox    = (2025-01-01, 2026-12-31)
```

`src/short_alpha_admission/runner.py:205` `runner._runtime_config` 也硬编码相同三段。

`config/` 内实际 lockbox 末日至少四套：

| lockbox 末日 | 出现位置 |
|---|---|
| `2026-12-31` | `forward_paper_v1.yaml`、`forward_paper_v2.yaml`、`admission.example.yaml`，`PeriodSpec` 默认，73 张 strategy_card 的 `lockbox_period` |
| `2026-07-10` | `forward_paper_daily_v6.yaml`、`v6r1.yaml`、`candidates_v1.yaml`、`v1r1.yaml`、`admission.yaml`、`paper_roster_v1.yaml`、`admission.four_strategy_long_v1.yaml`、`admission.four_strategy_sensitivity_v1.yaml`、`admission.moneyflow_*`、`research_universe.yaml`、`research_four_strategy_v1.yaml` |
| `2026-07-15` | `admission.small_cap_substrategy.yaml`、2 张 strategy_card |
| `2026-06-30` | `industry_heat_tradable_diffusion.yaml`（card）、`run_admission.py --end` 默认、`run_paper.py --end` 默认 |

 `industry_heat.yaml` 用 `2026-12-31`，`industry_heat_tradable_diffusion.yaml` 用 `2026-06-30`，**同一 strategy_id 的两张 card 末日不一致**。locks 末日不统一的代价：`PeriodSpec.label()` 在 v6r1 path 把 `2025-01-01..2026-12-31` 全标 `lockbox`；在 v6/v6r1 path 把 `2024-07-01..2026-07-10` 标 `lockbox`，下游 review_board 的 Sharpe / drawdown / turnover 因分段不同不可比。

### 2.3 schema_version 1.0 / 1.1 混用

| Schema | 1.0 文件 | 1.1 文件 |
|---|---|---|
| `admission_config` | `admission.example.yaml` | 其余 13 个 admission/profile |
| `strategy_activation` | `activation_policy.example.yaml`、`activation_policy.live.yaml` | `dev`、`forward_holdout_v1`、`research_four_strategy_v1` |

源码：

- `src/short_alpha_admission/config.py:208` `schema_version=str(raw.get("schema_version", "admission_config/1.1"))`，仅写入 dataclass，不校验。
- `src/short_alpha_admission/activation.py:13` fallback `strategy_activation/1.0`，`regime.py:295` 只读 `policy_version`，不读 `schema_version`。

后果：1.0 与 1.1 activation policy 在 `policy_frozen_before`、`evidence_class`、`minimum_admission_status` 语义上不等价；`activation_policy.live.yaml`(1.0 缺 `policy_frozen_before`) 与 `activation_policy.forward_holdout_v1.yaml`(1.1) 在 `longitudinal.py` / `review_gate.py` 走不同分支，evidence_class 缺失时默认 `research_counterfactual`。

## 3. Strategy card enum 与 schema 1.1 全文偏离

`schema/strategy_card.schema.md` v1.1 规定 enum：

- `status`：`imported / import_validation / admission_validated / rejected / paper / shadow / small_live / scale / degrade / retired`
- `evidence.trial_census_status`：`complete / partial / missing`
- `admission.minimum_decision`：`Promote / Watch`
- `data.sources.known_at`：`T_intraday / T_close / T_after_close / T_plus_1_preopen / T_plus_1_auction / T_plus_1_open / event_after_close`

实际值（扫描 `strategy_cards/*.yaml`，80 张）：

| 字段 | 实际取值 | 命中数 | 合规 |
|---|---|---|---|
| `status` | `validation` | 42 | 否 |
| | `import_validation` | 21 | 是 |
| | `research` | 8 | 否 |
| | `research_validated` / `research_reference` / `legacy_baseline` / `registered` / `candidate` | 各 1-2 | 否 |
| | `rejected` / `admission_validated` | 3 / 1 | 是 |
| `evidence.trial_census_status` | `populated` | 60 | 否 |
| | `missing` | 15 | 是 |
| | `complete` / `partial` | 3 / 1 | 是 |
| | `reference_only` / `evaluated` | 各 1 | 否 |
| `admission.minimum_decision` | `Watch` | 76 | 是 |
| | `Promote` | 2 | 是 |
| | `Reject` / `Research` | 2 / 1 | 否 |
| `data.sources.known_at` | `T_close` / `T_after_close` | 137 / 44 | 是 |
| | `T_after_close_policy` / `T_after_close_assumed` | 42 / 16 | 否 |

`src/short_alpha_admission/schema.py:34` 的 `known_tokens` 只识别 `T_close / T_after_close / T_after_close_assumed_lhb`；`T_after_close_policy` / `T_after_close_assumed` 不在白名单中，会被 `pd.to_datetime(..., utc=True)` 解析，失败时 `known_at` 变 NaT，`validate_signals` 直接抛 `known_at is required`。

`src/short_alpha_admission/cards.py:46-51` 只校验 `strategy_id` / `version` 非空，**不校验 status enum、minimum_decision、known_at、required 字段组**。`schema/strategy_card.schema.md §3` 强制的 9 个字段组中，4 张 card 缺 `signal_definition` / `regime` / `execution` / `data` —— 这些 card 当前可被 `load_card` 加载并进入回测。

`schema/strategy_card.schema.md §6` 列出的 23 个标准 `defect_tags`（`capacity_tiny / sparse_selection / cost_sensitive / ...`）也未在代码中校验。

## 4. Schema 1.1 要求的 9 张终审表未全部生成

`schema/review_outputs.schema.md` v1.1 列出 9 张必备表：

```text
single_strategy_board.csv
period_board.csv
execution_cost_board.csv
tradability_board.csv
overlap_risk_board.csv
gate_review_board.csv
style_attribution_board.csv
combo_marginal_board.csv
decision_table.csv
```

`src/short_alpha_admission/reporting/builder.py` + `reporting/renderer.py` 实际只生成 / 读 7 张：

| 表 | 代码生成 | 备注 |
|---|---|---|
| `single_strategy_board` | 是 | 缺 `best_year_contribution`、`ex_best_year_return/sharpe`、`top_5_day_contribution`、`top_10_name_contribution`、`weak_period_regime_tags` 之外的字段；这些 metrics 在 `review.py` 中已实现但未全部接入 board |
| `period_board` | 是 | 走 `review_periods.py:14` |
| `tradability_board` | 是 | `review_tradability_board.csv` 单文件 |
| `overlap_risk_board` | 是 | 见 §5 |
| `gate_review_board` | 是 | `review_gate.py:add_gate_review_board` |
| `style_attribution_board` | 是 | `style_attribution_board.csv` |
| `health_check_board` | 是 | `review_health_check_board.csv`，schema 1.1 没列；额外存在不算违规 |
| `execution_cost_board` | **否** | runner 输出 `scenario_execution` 系列 parquet 但未产出 schema 1.1 要求的 board |
| `combo_marginal_board` | **否** | 决策层(`decision.py` )读 `combo_marginal.csv`，但 builder 没生成该表 |
| `decision_table` | 部分 | `decision.py:135` 输出 8 列；schema 1.1 §3 要求 17 列 |

`reporting/renderer.py:191` `artifacts` 列表把 `decision_table.csv / review_combo_marginal.csv` 标 `PRESENT/MISSING`，但 builder 不写它们 —— 渲染期只能给 `MISSING`，schema 1.1 要求必备。

## 5. `overlap_risk_board` 字段名与 schema 1.1 不一致

`schema/review_outputs.schema.md §1.1` 要求 `overlap_risk_board` 同时包含：

```text
pnl_corr, drawdown_corr, same_crash_day_ratio, stress_corr,
position_jaccard, weight_overlap, active_day_overlap,
same_experiment_family, family_variant_corr
```

`src/short_alpha_admission/review_overlap.py` 实际写出的列：

- `mean_position_jaccard`（schema 要求 `position_jaccard`）
- `mean_weight_overlap`（schema 要求 `weight_overlap`）
- `same_experiment_family` ✓
- `family_variant_corr` ✓
- `pnl_corr` / `drawdown_corr` 见同一文件其它行（确认在 csv 中输出）

未生成：

- `same_crash_day_ratio`（grep 全仓 0 命中）
- `stress_corr`（grep 全仓 0 命中）
- `active_day_overlap`（grep 全仓 0 命中）

`src/short_alpha_admission/decision.py:100-104` 读 `same_experiment_family` + `family_variant_corr`，配合 `right vs left strategy_id` 做"同 family 高相关降级"判断；但因为缺 `same_crash_day_ratio`、`stress_corr`、`active_day_overlap`，决策表只能在 overlap 部分基于 family 相关性下结论，无法做"同亏日" hard block。

## 6. `decision_table` 字段与 schema 1.1 §3 不一致

`src/short_alpha_admission/decision.py:135-138` 输出列：

```text
strategy_id, strategy_version, engineering_status, data_status,
trial_census_status, admission_decision, decision_reason
```

schema 1.1 §3 要求 17 列：

```text
decision, admission_role, confidence, hard_block_codes,
positive_evidence_codes, defect_tags, tradable_decay,
lockbox_result, combo_delta_sharpe, combo_delta_max_drawdown,
same_crash_overlap, experiment_family, overfitting_evidence_status,
trial_count_total, dependency_version, rule_version, review_note
```

字段命名差异：代码 `admission_decision`，schema `decision`。schema 1.1 同时要求 `decision` 取值集合为 `Promote / Watch / DataBlocked / Reject`，代码完全匹配该集合，但未输出 `confidence / hard_block_codes / positive_evidence_codes` 等 12 列。

`admission.example.yaml:62-65` 写入 `decision.rule_version / max_tradable_decay_core / min_lockbox_sharpe_core / min_combo_delta_sharpe / max_same_crash_overlap`，源码 grep 全仓 0 命中 —— example 文件这些字段是死配置，决策层不读。

## 7. `regime.py` 与 `definitions.yaml` / activation policy 状态机不同步

`config/regime/definitions.yaml` 列出 `states: RISK_ON_DIFFUSION / RISK_ON_CONCENTRATED / NEUTRAL_ROTATION / REPAIR_WINDOW / RECESSION / STRESS / UNKNOWN`。

`src/short_alpha_admission/regime.py:28-43` 计算路径：

```text
limit_down_rate >= 0.02 and ret5 <= -0.02 -> STRESS
ret5 <= -0.05                                   -> STRESS
(ret5 > 0 and limit_up_rate > threshold)        -> RISK_ON_DIFFUSION / RISK_ON_CONCENTRATED
(ret5 <= -0.01)                                 -> REPAIR_WINDOW
otherwise                                       -> NEUTRAL_ROTATION
no data                                         -> UNKNOWN
```

`regime.py:236` `known_statuses = {"RISK_ON_DIFFUSION", "NEUTRAL_ROTATION", "STRESS", "UNKNOWN", "RISK_ON_CONCENTRATED", "REPAIR_WINDOW"}` —— 不含 `RECESSION`。

`config/regime/activation_policy.dev.yaml`、`activation_policy.forward_holdout_v1.yaml`、`activation_policy.research_four_strategy_v1.yaml` 都为 `RECESSION` 状态写了 enabled/weight_multiplier 规则；该状态在代码路径里永远不可达，policy 中 `RECESSION` 分支永远不触发。

`config/regime/definitions.yaml` 本身是孤儿：grep 全仓 `definitions.yaml` 0 命中（除自身），代码不读它。

## 8. `RUN_STATE` 和 `current_production_eligible` 全 false

`config/` 内 `run_state:` 取值已统一为 `ACTIVE / SHADOW / ARCHIVED`（42/6/32）。

`current_production_eligible:` 在 5 份 activation policy 中均设 `false`，包括 1.1 schema 的 `forward_holdout_v1`，这是预期的 fail-closed。

`regime.py:276` `if not bool(rule.get("current_production_eligible", False)): hard_blocks.append("production_not_eligible")`，因此所有策略在所有 policy 下都进入 `production_not_eligible` hard block。这是设计意图，但文档（CURRENT_STATE.md §"正式运行边界"）只说"live policy 中仍全部为 false"，没把它和"forward_paper_daily_v6r1 不会产生任何 production 候选"明确连起来。这种全 false 与 schema 1.1 `forward_holdout_v1` 的 `evidence_class: forward_holdout_candidate` 一起出现，导致 `review_gate.py:304` 把所有 forward plan 都判 `policy_frozen_before is missing` —— 因为没有任何 plan 能通过 production_eligible+admission 双门。

## 9. `outputs.root` 与 `run_id` 命名分歧

| `outputs.root` | 期望语义 | 出现位置 |
|---|---|---|
| `var/short_alpha_review/runs` | admission/research 实验场 | `admission.yaml`、`paper_roster_v1.yaml`、`admission.four_strategy_long_v1.yaml`、`admission.four_strategy_sensitivity_v1.yaml`、`admission.moneyflow_*`、`forward_paper_v1.yaml`、`forward_paper_v2.yaml`、`research_universe.yaml` |
| `var/short_alpha_review/paper` | 正式 forward book | `forward_paper_daily_v6.yaml`、`v6r1.yaml`、`candidates_v1.yaml`、`v1r1.yaml`、`research_four_strategy_v1.yaml` |

`forward_paper_v1.yaml` / `forward_paper_v2.yaml` 名字像 forward book 但 `outputs.root=runs`；`mode: paper_daily` 与 v6 相同，但产物目录语义不同。仓库 `var/short_alpha_review/` 实际只有 `paper/paper_latest/` 与 `audits/`、`regime_checks/`、`daily_refresh_runs/`、`data_refresh/`，没有 `runs/`，说明 v1/v2 早已废弃但 file 仍在仓库。

`run_id` 命名：

- v6: `forward_paper_daily_v6`
- v6r1: `forward_paper_daily_v6r1`，book id `forward_paper_daily_v6r1_standalone_v1`（pipeline）
- long_v1: `unified_four_strategy_long_v1`
- candidates_v1r1: `forward_paper_candidates_v1r1`

`run_review.py` `register --name current` 默认把 baseline 命名为 `current`，与上述命名不冲突，但 `LONGITUDINAL_REVIEW` 与 `baseline_registry` 内部以 `run_id` 主键索引 —— v6 vs v6r1 的 run_id 不同会被 longitudinal 视作两个独立 stream，不能跨过 v6→v6r1 切换做连续 forward 证据合并。

## 10. CLI 默认与 pipeline 默认不统一

| 入口 | 默认 profile | 默认 --end | 默认 --run-id |
|---|---|---|---|
| `run_paper.py:39` | `forward_paper_daily_v6.yaml` | `2026-06-30` | (没有) |
| `run_admission.py:360-369` | (无 --profile，走 `_runtime_config.tmp.yaml`) | `2026-06-30` | `multi_admission_latest` |
| `run_multi_admission.py:31` | `config/admission.yaml` | (无) | `multi_admission_latest` |
| `daily_paper_pipeline.sh:32-35` | `forward_paper_daily_v6r1.yaml` + `candidates_v1r1.yaml` | (无) | `forward_paper_daily_v6r1_standalone_v1` |

`run_paper.py` 默认 v6 与 pipeline 默认 v6r1 不一致；`run_admission.py` 走 `runner._runtime_config` 时，`runner.py:205` 硬编码 `lockbox=2025-2026-12-31`，与 v6r1 的 `lockbox=2024-07-01..2026-07-10` 不一致。CLI 路径上跑回测与 pipeline 上跑 forward paper，period 标签和 末日不同。

## 11. 文档侧漏掉的 "r1" 修订

`docs/operations/CURRENT_STATE.md` 与 `docs/operations/FORWARD_PAPER_TRADING.md` 全篇描述 v6 + candidates_v1：

- CURRENT_STATE.md:25 "正式四策略 forward roster 固定在 `config/strategy_profiles/forward_paper_daily_v6.yaml`"
- CURRENT_STATE.md:40 "正式 forward book 为 `var/short_alpha_review/paper/forward_paper_daily_v6/`"
- CURRENT_STATE.md:99-108 `run_paper.py` 命令示例用 `forward_paper_daily_v6.yaml`
- FORWARD_PAPER_TRADING.md:6-7 引用 `forward_paper_daily_v6`
- FORWARD_PAPER_TRADING.md:130-134 `forward_paper_check.py --book .../forward_paper_daily_v6`

调度器已切到 v6r1，但文档里的"权威状态"没有同步更新；新成员按文档跑 `run_paper.py` 不带 `--profile` 会落到 v6 book，与 `daily_paper_pipeline.sh` 的 v6r1 book 互不可比。

## 12. `admission.example.yaml` 仍是 schema 1.0 的死模板

`config/admission.example.yaml`：

- `schema_version: admission_config/1.0`
- 多出 `universe`、`dependency.analysis_v2_lock`、`decision.rule_version`、`decision.max_tradable_decay_core`、`portfolio.tranche_allocation: equal_active_tranches`、`lockbox_policy: single_open_per_strategy_version`
- 这 6 个 key 在源码 grep 全仓 0 命中，是 1.0 时代遗留模板，1.1 schema 不识别（被 `extra` dict 收集后丢弃）

该文件作为唯一 1.0 admission 样本，被新成员当模板用的概率最高，但跑不起回测（`rule_version / tranche_allocation` 等被忽略，`periods.lockbox=2025-2026-12-31` 与代码默认一致但与 v6r1 不一致）。

## 13. 其它历史遗产

- `config/regime/definitions.yaml`：孤儿，代码不读，但 schema 1.1 文档把它当作"市场状态主定义源"。
- `forward_paper_v1.yaml` / `forward_paper_v2.yaml`：`outputs.root=runs` 且 `lockbox=2025-2026-12-31`，与 v6 系列 periods 完全不同，仍在 `config/strategy_profiles/` 中。
- `admission.yaml` 与 `paper_roster_v1.yaml`：内容除注释与 YAML 排版外几乎一致，`admission.yaml` 自己注释"daily admission 和 paper runs 使用 paper_roster_v1"，但 `run_multi_admission.py` 默认读 `admission.yaml`，等于维护两份同一个 roster。
- `registry.py` `default_weight`（`e5c=0.35`、`industry_heat=0.25`、`lhb_overlay=0.10`、`moneyflow_repair` 见 §2.1）与 forward book `allocation` 双轨：`allocation.py` 文档注释说"registry default 只作发现元数据"，但 `runner.py:192-194` 在 fallback 路径直接用一组硬编码 8 策略权重，既不是 registry 默认也不是任何 profile，调试时容易混淆。

## 14. `paper_ext.reconcile_pending` 写 1.1 state，但 state migration 死代码

`paper.py:715` 直接 `state_dict = {"schema_version": "paper_state/1.1", ...}` 硬写新 state。
`paper_ext.upgrade_state_with_pending` 用于把旧 1.0 state 迁移为 1.1，但全仓 grep 仅定义不调用：

- `paper_ext.py:139` `upgrade_state_with_pending` 定义
- 仓库内 0 处调用（除自身）

后果：旧 1.0 state 读入 `paper_state/1.1` 路径时 `pending_t_plus_1` 字段不会补齐，下游 `clear_matched_pending` 看到空列表，把它当成"无 pending" → T+1 撮合断链不会被发现。该函数属死代码，但也属 schema 1.0 → 1.1 的迁移路径，未启用。

`paper_ext.paper_deviation_attribution` 中 `rejection_contribution` / `timing_contribution` 两个列始终为 `np.nan`，没有任何分支写入；schema 1.1 deviation 表里这两列被列为必需分项。结果：所有 forward paper deviation 表里这两列永远 null，schema 1.1 校验若启用会全部失败。

## 15. `risk.py` 与 `card.max_industry_weight = 0.0` 反向漏洞

`risk.py:78` `if max_ind is not None and max_ind > 0 and "industry" in group.columns:` —— `max_industry_weight = 0.0` 时跳过校验。
`lhb_s_grade.yaml` / `lhb_enhancement.yaml` / `lhb_research.yaml` 全设 `max_industry_weight: 0.0`，相应也设 `max_portfolio_weight: 0.0`、`max_single_name_weight: 0.0`。

设计意图是"SHADOW 策略不参与仓位"，但当 SHADOW → ACTIVE 切换时，card 仍是 0.0，risk.py 不再校验 industry / single / portfolio 任何限制 → ACTIVE 状态下可持有任何权重的 LHB overlay。
`spec.py:97` `validate_runtime_spec` 只要求 `max_portfolio_weight is not None`，0.0 通过；`allocation.py:40` `cap = card.max_portfolio_weight` 时 `base > cap + 1e-9` 检查在 cap=0.0 时强制要求 base=0.0，运行时尚能挡住 ACTIVE 路径，但因为 risk.py 不再独立校验 industry / single，同一张 card 在 EVOLVE 时 industry / single 静默无限制。

`risk.py:69` `max_single_name_weight` 同样用 `> 0` 跳过 0.0；`industry_heat.yaml`、`industry_heat_tradable_diffusion_v*.yaml` 写 `max_industry_weight: 1.00`（等于无限制），schema 1.1 §4 要求"行业上限 ≤ 0.30"作为 hard cap，1.00 等于禁用 → 5 张 card 静默违反 schema 设计意图。

## 16. `decision.py` evidence_status enum 与代码不一致

`decision.py:97` `overlap_rows["evidence_status"].eq("insufficient_sample").all()` ——
代码内部 `evidence_status` 实际取值：

| 文件 | 取值 |
|---|---|
| `review_gate.py:104,221` | `ok` / `small_sample` / `not_applicable` |
| `review_lhb.py:92` | `ok` / `small_sample` |
| `decision.py:97` | `insufficient_sample`（永远不匹配） |
| `longitudinal.py:262` | `ok` / `incomplete_history` |

5 套取值：`ok / small_sample / not_applicable / insufficient_sample / incomplete_history`，schema/review_outputs.schema.md §1.1 不定义 evidence_status enum。
`decision.py:97` 这条 `insufficient_sample` 检查永远不触发，overlap 永远不会被标"insufficient_sample" gate failed；schema 1.1 §5 描述的 overlap "证据等级" `insufficient_sample` 在代码中无对应分支。

## 17. `_legacy_diff` 与 `legacy_baseline_20260712` 死路径

`runner.py:107-119` `_legacy_diff`：

```python
legacy_path = canonical_output_root(root) / "runs" / "legacy_baseline_20260712" / "signal_board.parquet"
if not legacy_path.exists():
    return
```

仓库 `var/short_alpha_review/runs/legacy_baseline_20260712/signal_board.parquet` 不存在（整个 `var/short_alpha_review/runs/` 目录都不存在），`_legacy_diff` 在 `runner.py:312, 762` 两处调用都立即 return。

后果：每个 backtest run 的 `migration_diff.csv` / `migration_diff_summary.json` 永不生成，下游 review 的"信号迁移审计"在 schema/review_outputs.schema.md 中未列为正式 artifact，但 `runner.py` 已留空调用钩子，维护成本与读者困惑。

## 18. `industry_heat` strategy_id 下 5 张 card + 注册表只绑 4 张

`strategy_cards/industry_heat*.yaml` 5 张：

| 文件 | `strategy_id` | `version` | registry 是否绑定 |
|---|---|---|---|
| `industry_heat.yaml` | `industry_heat` | `focused_d3_v2` | 否（孤儿） |
| `industry_heat_tradable_diffusion.yaml` | `industry_heat` | `tradable_diffusion_v1` | 是 → `industry_heat` |
| `industry_heat_tradable_diffusion_v2.yaml` | `industry_heat` | `tradable_diffusion_v2` | 是 → `industry_heat_v2` |
| `industry_heat_tradable_diffusion_v3.yaml` | `industry_heat` | `tradable_diffusion_v3` | 是 → `industry_heat_v3` |
| `industry_heat_tradable_diffusion_v4.yaml` | `industry_heat` | `tradable_diffusion_v4` | 是 → `industry_heat_v4` |

`industry_heat.yaml (focused_d3_v2)` 是孤儿 card：`registry.py` 不引用它，但 `admission.yaml:38` 等任何 config 用 `industry_heat` 名义都解析到 `tradable_diffusion_v1` builder。
card 文件存在、schema 合法、不被任何路径加载，但作为同名 `strategy_id=industry_heat` 的不同版本 card，混淆 card 主键与 builder 关系。

`_build_industry_heat_v2 / v3`（`registry.py:200-213`）都调用同一个 `build_industry_heat_enhanced`，仅在 signal 行上把 `strategy_version` 改成 `tradable_diffusion_v2` / `tradable_diffusion_v3`：v2 与 v3 产出相同 signals、不同 version 标签，违反 schema/strategy_card.schema.md §3 "_strategy_id+version 唯一识别一组 strategy" 的设计意图。

## 19. `_validate_card` 不校验主键与 schema_version

`registry.py:645-662` `_validate_card` 只校验 `signal_definition.hold_days` / `execution.entry_model` / `admission.requested_role` 三个字段：

- 不校验 `card["strategy_id"]` 是否等于 `spec.strategy_id`
- 不校验 `card["version"]` 是否等于 `spec.version`
- 不校验 `card["schema_version"]` 是否为 `strategy_card/1.1`
- 不校验 1.1 §2 引入的 9 个字段（licing?family/status/known_at/minimum_decision 等）

后果：
- `registry.py:633-639` e5c variant fallback 到 `e5c.yaml` 时，`card.strategy_id="e5c"` 与 `spec.strategy_id="e5c_value_heavy"` 不一致也不会报错。
- 任何 1.0 card 升到 1.1 但缺字段时，`_validate_card` 也不挡，落到运行时崩。
- `cards.py:load_card` 仅校验 `strategy_id` 与 `version` 非空，不校验 `schema_version`、不校验 1.1 §2 9 个字段组、不校验 enum。

`schema/strategy_card.schema.md` 1.1 在代码路径上完全未强制。

## 20. paper_book.py FORWARD book 无 migration 路径

`paper_book.py:106` `if require_forward and payload.get("runtime_source_sha256") != source_tree_hash(project_root / "src")` 任何 src/ 改动让 forward book 立即失效。

frozen book 不可变是设计意图，但 schema 1.1 `paper_book_config/1.1` 与 schema 1.0 `paper_book/1.0` 之间没有 compatibility layer：

- bug fix（非语义改动）也算 src hash 改变 → forward session 计数被强制重置
- review_packet.schema.md §1 "review packet 是 immutable admission run 的只读派生展示物" 不要求 book runtime 不变；forward 60-session 阈值跨 bug fix 不可累积
- `paper_book.py:54` schema_version `paper_book_config/1.1` 但 `paper.py:305` paper_book manifest 仍写 `paper_book/1.0`，两个 paper_book schema 同名不同版本，且都无 schema md 文件

## 21. import package 7 必需 artifact 实际只 4 项

`schema/strategy_import_package.schema.md` §2 列 7 个必需 artifact：

| Artifact | 仓库实际存在 |
|---|---|
| `strategy_card.yaml` | 否 |
| `signal_board.parquet` | 否 |
| `reference_daily_pnl.parquet` | 否 |
| `reference_metrics.json` | 是（3 个 package） |
| `parameter_profiles.yaml` | 否 |
| `trial_census.json` | 是 |
| `evidence_summary.md` | 是（2 个 package） |

`strategy_cards/f7_f15_resonance_import_package/`、`rolling_ic_fusion_v5_clean_import_package/` 实际只有 4 文件（`import_manifest.json`、`reference_metrics.json`、`trial_census.json`、`evidence_summary.md`，rolling_ic 多一个 `README.md`）。schema 7 项必需中 4 项缺，但 import validation 没有 schema 1.1 落地校验，所以"import 包通过"和"schema 7 项齐"是两套独立口径。

## 22. review_note.schema.md 1.0 写 7 action，UI/server 实现只 5

`schema/review_note.schema.md` `action` 列 7 项：

```
COMMENT|APPROVE_FOR_PAPER|KEEP_WATCHING|REDUCE|PAUSE|MARK_DATA_BLOCKED|REQUEST_RESEARCH
```

`reporting/renderer.py:142` 表单 `<select>` 选项只 6 项（缺 `APPROVE_FOR_PAPER`）：
```
COMMENT, KEEP_WATCHING, REDUCE, PAUSE, MARK_DATA_BLOCKED, REQUEST_RESEARCH
```
（6 项中本身缺 1 个，所以 UI 实际能选 6 - COMMENT 默认 = 6 种）

`reporting/server.py:25` 必需字段校验只 6 项：

```
note_id, run_id, reviewer, action, comment, created_at
```

缺 schema 1.0 列出的 `source_manifest_sha256`、`page_scope`、`reason_codes`、`valid_until`、`supersedes_note_id`、`strategy_id`（schema 中可空，但 server 不要求字段存在）。

后果：

- `APPROVE_FOR_PAPER` 不可从 UI 创建，schema 1.0 设计的"批准 forward paper"动作永远走不到
- 服务端不校验 `source_manifest_sha256`，可对不匹配的 manifest 写入 review_notes.jsonl
- 没有 `supersedes_note_id`，所有 note 都是平级追加，schema 1.0 §"不提供原地编辑和删除" 仍可行，但"修改意见追加新记录并指向旧记录"无法实现
- `action` 不校验 enum，可写入任意字符串

## 影响分级（更新）

| 等级 | 条目 | 直接后果 |
|---|---|---|
| Critical | §1, §10, §11 | pipeline 实际跑 v6r1，文档/默认 CLI 跑 v6；同一交易日两条路径产物不可比，forward 60-session 阈值不能跨路径合并 |
| Critical | §3, §4, §5, §6 | strategy_card enum / review_outputs schema 1.1 在代码中没强制执行；schema 失效，新 card 静默违规；终审表少 2 张、字段名不一致，决策层 `decision.py` 不能完整执行 schema 1.1 §3 流程 |
| Critical | §16, §19 | `decision.py` 的 `insufficient_sample` 分支死、`_validate_card` 不校验主键和 schema_version；schema 1.1 在 admission / decision / overlap 三层校验全是空套 |
| High | §2.2 periods 分四套 | `lockbox` 末日不统一，review_period 与 PeriodSpec 默认值不一致，跨 run 不可比 |
| High | §7 regime RECESSION | activation policy 为 RECESSION 写规则，代码永远不输出，policy 不可达分支积累技术债 |
| High | §2.3 schema 1.0/1.1 混用 | `policy_frozen_before` / `evidence_class` 只在 1.1 policy 存在；1.0 policy 在 longitudinal 路径被默认 `research_counterfactual`，evidence class 静默降级 |
| High | §15 risk.py 0.0 跳过 | LHB card 0.0 上限在 SHADOW→ACTIVE 时 industry/single 不再独立校验；`industry_heat_tradable_diffusion_v*` 设 1.00 等于无限制，schema 1.1 设计的 0.30 hard cap 静默失效 |
| High | §18 industry_heat 5 card 4 注册 | `industry_heat.yaml (focused_d3_v2)` 孤儿；v2/v3 共享同一信号不同 version，违反 schema 唯一性原则 |
| High | §20 paper_book runtime hash | bug fix 强制重置 forward 60-session 阈值；paper_book_config/1.1 与 paper_book/1.0 同名不同版本，无 schema md |
| High | §22 review_note schema 1.0 | UI/server 实现 5/6/7 项不一致，`APPROVE_FOR_PAPER` 不可用，`source_manifest_sha256` 不校验 |
| Medium | §8 production_eligible 全 false | 设计意图，但文档未明确点出，新人会误把"forward_holdout_v1 已发布"当成"forward book 可生产" |
| Medium | §9 outputs.root 分歧 | v1/v2 早废弃，paper 与 runs 目录语义不同，但仓库仍保留误导 |
| Medium | §14 paper_ext 死代码 | `upgrade_state_with_pending` 不调用，1.0 → 1.1 state 迁移路径不存在；`rejection_contribution / timing_contribution` 始终 null |
| Medium | §17 _legacy_diff 死路径 | `legacy_baseline_20260712` 不存在，migration_diff 永不生成；调用钩子在 runner.py 留存 |
| Medium | §21 import package 7→4 | schema 7 项必需，实际只 4 项，import validation 不校验 schema 1.1，"通过" 与 "必备" 是两套独立口径 |
| Low | §12 admission.example 1.0 死字段 | 模板作用，不会被生产调用，但被复制时易传染 |
| Low | §13 孤儿文件 / 重复文件 | 维护成本与读者困惑，不影响运行 |

## 建议下一步（仅建议，不动代码）

1. 决定 v6r1 / candidates_v1r1 是否替代 v6 / candidates_v1。
   - 若是：更新 `docs/operations/CURRENT_STATE.md`、`docs/operations/FORWARD_PAPER_TRADING.md`、`run_paper.py:39`、`ops/forward_paper_check.py` 示例，全部切到 v6r1；保留 v6 为只读证据。
   - 若否：恢复 `daily_paper_pipeline.sh` 默认到 v6，并补 v6 缺失的 accounting 字段。
2. 统一 lockbox 末日：选 `2026-07-10`（v6r1 路径）或 `2026-12-31`（PeriodSpec 默认）。改 `config.py:14-16` 与 `runner.py:205` 默认值，再扫所有 strategy_card、admission config、CLI 默认 `--end`。
3. 把 schema 1.1 落到代码：
   - `cards.py:load_card` 校验 9 个字段组、status/minimum_decision/known_at enum。
   - `reporting/builder.py` 生成 `execution_cost_board`、`combo_marginal_board`、`decision_table`，列名按 schema 1.1 §3。
   - `review_overlap.py` 输出 `same_crash_day_ratio`、`stress_corr`、`active_day_overlap`，并把 `mean_position_jaccard` / `mean_weight_overlap` 改名 / 别名为 `position_jaccard` / `weight_overlap`。
   - `regime.py:236` `known_statuses` 加上 `RECESSION`，并在 `regime.py:28-43` 加 RECESSION 输出；同时让 `regime.py` 真正读 `config/regime/definitions.yaml`。
4. 处理 schema 1.0 残留：`admission.example.yaml` 升到 1.1，删 `universe / dependency / decision.rule_version / tranche_allocation / lockbox_policy` 死字段；`activation_policy.example.yaml` 与 `activation_policy.live.yaml` 升 1.1，补 `policy_frozen_before` / `evidence_class`。
5. 合并 `admission.yaml` 与 `paper_roster_v1.yaml`；删除 `forward_paper_v1.yaml` / `forward_paper_v2.yaml`（或移到 `archive/`）。
6. 清理 `runner.py:192-194` 硬编码 8 策略默认 weight；保留 registry `default_weight` 作发现元数据，但不要在 fallback 路径使用一组来源不明的权重。
7. 把缺失的 12 个内部 schema_version（`admission_config/1.1`、`admission_manifest/1.1`、`baseline_registry/1.0`、`daily_refresh/1.1`、`daily_refresh_publish_progress/1.0`、`data_release/1.1`、`data_snapshot/1.0`、`longitudinal_review/1.0`、`market_data_snapshot/1.0`、`market_regime/1.0`、`paper_book/1.0`、`paper_book_config/1.1`、`paper_manifest/1.0`、`paper_session/1.1`、`paper_state/1.1`、`publish_time_evidence/1.0`、`risk_budget_violations/1.0`、`run_status/1.0`、`runtime_specs/1.0`、`strategy_activation/1.0`）落到 `schema/` 目录的 `.schema.md`，或在文档侧统一声明"内部 schema，不在 schema/ 目录维护"。
8. `risk.py:65,69,78` 把 `> 0` 跳过 0.0 的写法改为"显式区分 `None`（不校验）与 `0.0`（必须为 0）"；同时让 `industry_heat.yaml (focused_d3_v2)` 等 card 的 `max_industry_weight: 1.00` 改为 ≤ 0.30 的真实 hard cap，或为 diversification 策略单独开一类 card。
9. `_validate_card` 加 `strategy_id` / `version` / `schema_version` 字段校验；`review/server.py` 加 `action` enum 校验、`source_manifest_sha256` 字段要求；UI `<select>` 加 `APPROVE_FOR_PAPER`；同时让 `paper_ext.upgrade_state_with_pending` 真正在 `paper.py` 的 state load 路径上被调用一次。
10. 决定 `_legacy_diff` 与 `legacy_baseline_20260712` 是否保留：若保留，把 baseline parquet 放到 `tests/fixtures/` 下，让 `_legacy_diff` 在测试 fixture 路径下生效；若弃用，删 `runner.py:312,762` 两个调用点。
11. 删除 `industry_heat.yaml (focused_d3_v2)` 孤儿 card，或在 registry 中显式绑定到一个 builder；让 `_build_industry_heat_v2` 与 `_build_industry_heat_v3` 调用不同 builder，至少让 signals/version 一一对应。
