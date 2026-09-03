# Review Outputs Schema 1.1

> 口径说明：本版本记录现有固定 sleeve admission/review 产物，供兼容代码和历史 Run 审计使用。`combo_marginal_board` 是固定权重 base 上的 leave-one-out/add-one 诊断，不是统一 alpha 优化器；`Promote/Watch/Reject` 是历史复核标签，不应再代表策略能否技术接入。目标分层见 [策略接入、相似性治理与统一 Alpha 工作盘点](../docs/architecture/STRATEGY_ADMISSION_AND_SIMILARITY.md)。

## 1. 必需终审表

| 文件 | 主键/粒度 | 核心用途 |
|---|---|---|
| `single_strategy_board.csv` | strategy version + scenario + period | 收益、风险、活跃度 |
| `period_board.csv` | strategy version + scenario + period label | research/validation/lockbox |
| `execution_cost_board.csv` | strategy version + entry + cost | 执行敏感性 |
| `tradability_board.csv` | strategy version + reason | 买不到、部分成交和衰减 |
| `overlap_risk_board.csv` | strategy pair + regime | PnL/回撤/同亏/持仓重叠 |
| `gate_review_board.csv` | strategy + gate + period | gate on/off 与误判 |
| `style_attribution_board.csv` | strategy + exposure + period | 风格暴露和残差收益 |
| `combo_marginal_board.csv` | fixed sleeve base + candidate + scenario | 固定权重边际诊断，不产生优化权重 |
| `decision_table.csv` | strategy version + run ID | 历史复核标签、置信度、原因 |

## 1.1 Artifact filename mapping

正式命名规则分为两层：

- **规范表名**：schema 中使用的逻辑表名，描述字段契约与审计语义。
- **当前 artifact 文件名**：runner 实际写入、reporting builder 实际读取、manifest 实际记录的稳定文件名。当前实现对 review board 采用 `review_` 前缀；`decision_table.csv` 保持无 `review_` 前缀，以兼容决策引擎和报告入口。

| 规范表名 | 当前 artifact 文件名 | 说明 |
|---|---|---|
| `single_strategy_board` | `review_single_strategy_board.csv` | 单策略终审表 |
| `period_board` | `review_period_board.csv` | 分段终审表 |
| `yearly_board` | `review_yearly_board.csv` | 年度辅助终审表 |
| `execution_cost_board` | `review_execution_board.csv` | 执行与成本敏感性表 |
| `capacity_board` | `review_capacity_board.csv` | 容量辅助表 |
| `tradability_board` | `review_tradability_board.csv` | 可交易性辅助表 |
| `overlap_risk_board` | `review_overlap_risk_board.csv` | 重叠风险表 |
| `holding_overlap_board` | `review_holding_overlap.csv` | 持仓重叠辅助表 |
| `gate_review_board` | `review_gate_board.csv` | gate on/off 终审表 |
| `activation_gate_board` | `review_activation_gate_board.csv` | 激活 gate 辅助表 |
| `style_attribution_board` | `review_style_attribution_board.csv` | 风格归因表 |
| `combo_marginal_board` | `review_combo_marginal_board.csv` | 固定 sleeve 边际诊断表 |
| `portfolio_contribution_board` | `review_portfolio_contribution_board.csv` | 组合贡献辅助表 |
| `health_check_board` | `review_health_check_board.csv` | 健康检查辅助表 |
| `lhb_diagnosis_board` | `review_lhb_diagnosis.csv` | 龙虎榜诊断辅助表 |
| `decision_table` | `decision_table.csv` | 最终决策表 |

新增或重命名 artifact 时，必须同步更新 `short_alpha_admission.review.artifact_names.REVIEW_ARTIFACT_FILENAMES`、runner 写入路径、reporting builder 读取路径、schema fixture 生成脚本和 schema contract tests。

## 1.2 最低指标要求

`single_strategy_board` 除常规 return/Sharpe/drawdown/turnover/active/empty/capacity 指标外，必须包含：

```text
best_year_contribution
ex_best_year_return
ex_best_year_sharpe
top_5_day_contribution
top_10_name_contribution
weak_period_regime_tags
```

`overlap_risk_board` 必须同时包含：

```text
pnl_corr, drawdown_corr, same_crash_day_ratio, stress_corr,
position_jaccard, weight_overlap, active_day_overlap,
same_experiment_family, family_variant_corr
```

相关性指标的统计总体必须是两策略的共同活跃日（优先以持仓数或资金占用判断）。
`pnl_corr`、`family_variant_corr` 和 `drawdown_corr` 不得把共同空仓日补成 `(0, 0)` 后纳入 Pearson 相关；
其中 `drawdown_corr` 应在共同活跃日收益上分别重建回撤路径。`both_active_corr` 作为兼容字段，口径与
`pnl_corr` 相同。共同活跃样本不足 3 日时，相关性输出为空值。

`combo_marginal_board` 必须报告候选加入前后的 Sharpe、return、max drawdown、crash-day loss、capital usage 及其 delta。它只描述预先声明的 sleeve 权重情景，不能被命名或解释为“优化后的最终权重”。未来统一优化应另行输出 alpha source、相似性、优化目标、约束、股票级目标持仓和求解结果。

Gate 记录使用 `gate_id + gate_version + target_strategy_id`；Gate 不是 admission role。

## 2. 所有表共同字段

```text
run_id, schema_version, strategy_id, strategy_version,
source_quality, execution_scenario, period_label, n_observations,
evidence_status, warning_codes
```

数值为空必须有 `evidence_status`：`ok/not_applicable/data_missing/insufficient_sample/blocked`，不能留空让读者猜。

## 3. Decision Table

`decision_table.csv` 是复核引擎的证据明细，历史上使用 `admission_decision` 的
`Promote/Watch/DataBlocked/Reject` 标签。它不是运行总状态。运行总状态写在
`manifest.json` 的 `preflight_status`、`run_status` 和 `review_decision`，其值域
固定为 `READY/BLOCKED`、`SUCCEEDED/FAILED` 和 `OK/REJECT/NO_DECISION`。

新架构中还必须把策略级结论拆开：

```text
integration_decision: INTEGRATION_READY | BLOCKED
optimizer_eligibility: ELIGIBLE | INELIGIBLE | NOT_EVALUATED
portfolio_selection: SELECTED | ZERO_WEIGHT | NOT_RUN
```

这三个字段属于 vNext 目标合同，当前 1.1 runner 尚未生成。历史 `admission_decision` 在迁移完成前保留，不得映射成上述任一字段的隐式同义词。

必需字段：

```text
decision: Promote|Watch|DataBlocked|Reject
admission_role: Core|Window|Overlay|None
confidence: low|medium|high
hard_block_codes
positive_evidence_codes
defect_tags
tradable_decay
lockbox_result
combo_delta_sharpe
combo_delta_max_drawdown
same_crash_overlap
experiment_family
overfitting_evidence_status
trial_count_total
dependency_version
rule_version
review_note
```

decision engine 只能读取已有 review outputs，不能在生成决策时临时读取原始行情或重算另一套收益。

## 4. Manifest

`manifest.json` 必须记录代码、配置、cards、输入 fingerprint、依赖 lock、schema、规则版本、运行警告、完整 artifact 列表及各 artifact hash。存在外部搜索历史时，还必须记录 trial census 和逐试验指标的 artifact hash、完整性等级及 overfitting evidence status。

`latest/` 只能是指向某个 immutable run 的展示副本或软链接；正式复核引用 run ID，不能引用 latest。
