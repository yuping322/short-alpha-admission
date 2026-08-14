# Strategy Import Package Schema 1.1

## 1. Manifest 必需字段

```text
schema_version: strategy_import/1.1
strategy_id
strategy_version
external_project
external_evidence_id
external_code_revision
created_at
artifacts
input_fingerprints
source_quality
known_time_statement
parameter_profile_ids
experiment_family
final_experiment_ids
reproduce_reference_command (可选，仅记录，不执行)
```

## 2. 必需 Artifact

| 文件 | 用途 |
|---|---|
| `strategy_card.yaml` | 固定策略语义和缺点 |
| `signal_board.parquet` | 与正式重建信号对照 |
| `reference_daily_pnl.parquet` | 与统一会计结果对照 |
| `reference_metrics.json` | 外部研究摘要 |
| `parameter_profiles.yaml` | 待审批的有限参数档案 |
| `trial_census.json` | 搜索总数、范围、选择过程和完整性声明 |
| `evidence_summary.md` | 已验证范围和明确未验证项 |

如果 `evidence_summary` 或 `reference_metrics` 声称使用 DSR/PBO/FDR，`trial_metrics.parquet` 也变为必需 Artifact。其字段和证据等级见 [trial_census.schema.md](trial_census.schema.md)。`trial_census.json` 缺失时，迁入复核不能形成 `OK`，应记录为 `NO_DECISION`，不把它误写成策略逻辑 `REJECT`；census 存在但不完整时，按完整性设置 `overfitting_evidence_status`，相关统计不得作为正面证据。

## 3. source_quality

- `external_unverified`：只有来源声明，尚未完成可复现研究交付；
- `proxy`：信号或收益使用替代口径，只能生成研究证据；
- `external_research`：外部研究结果，尚未由本项目重算；
- `import_validated`：schema/PIT/信号重建通过；
- `admission_validated`：统一执行、会计、lockbox 通过；
- `paper_observed`：有对应 paper 观察证据；当前没有 live 运行阶段。

只有完成正式复核的版本才能由人工加入 paper profile；`external_unverified/proxy` 不能进入正式 paper 观察。

## 4. 参数档案字段

```text
profile_id
strategy_version
parameters
eligible_regimes
forbidden_regimes
evidence_run_id
capacity_limit
risk_limits
approved_at
status: candidate|approved|retired
```

外部可交付多个 candidate profile，但本项目终审后只保留 approved profile 到正式配置。
