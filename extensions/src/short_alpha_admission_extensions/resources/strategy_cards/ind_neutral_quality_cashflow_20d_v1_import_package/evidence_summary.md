# ind_neutral_quality_cashflow_20d_v1 接入证据摘要

## 机制与对照

- **候选**：行业内质量 + 现金流 + 低波，20 日持有，全市场盈利流动性股票。
- **主要对照（Gate 3 / overlap）**：`live_low_turnover_v1` 的 **12 个 ACTIVE** 引擎（并行 standalone admission）。
- **近似变体（不入组合）**：`quality_cashflow_lowvol_v1`（全市场 z-score、CSI1000 池）已标记为 discarded，避免精确重复注册。

## 如何复现 admission + Gate 3 / overlap 报告

在已刷新 Tushare 本地缓存的机器上：

```sh
export SAA_PROJECT_ROOT=/path/to/short-alpha-admission
export TUSHARE_TOKEN=...
python scripts/run_ind_neutral_quality_cashflow_evidence.py \
  --start 2024-03-01 --end 2026-12-07
```

产出：

| 工件 | 路径 |
|------|------|
| Admission run | `var/short_alpha_review/runs/<run_id>/` |
| 分析 JSON | `var/evidence/ind_neutral_quality_cashflow_20d_v1/admission_analysis.json` |
| **正式 Gate 3 + overlap 报告** | `strategy_cards/ind_neutral_quality_cashflow_20d_v1_import_package/GATE3_OVERLAP_REPORT.md` |
| 指标摘要 | `reference_metrics.json` |

仅重跑分析（不重新 admission）：

```sh
python scripts/run_ind_neutral_quality_cashflow_evidence.py \
  --skip-admission --run-id <existing_run_id>
```

## 判定线（与 `pure_alpha_gate` 一致）

- **Gate 1**：`apply_execution` + 单边 ≥20bp，压力 ≥25bp。
- **Gate 2（resident）**：压力成本下样本为正，周双边换手 <2x。
- **Gate 3**：相对 CSI1000 剥离后，与 12 ACTIVE 残差相关的 **mean < 0.25** 且 **max < 0.45**。
- **Gate 4**：五因子 PIT 面板齐备时，样本增益为正且（R²<0.35 或 alpha t>1.8）。

## 状态

在 Tushare admission 跑完之前，`GATE3_OVERLAP_REPORT.md` 与 `reference_metrics.json` 可能仍为占位或未生成。`import_manifest.json` 中 `import_package_status` 会随证据脚本更新。