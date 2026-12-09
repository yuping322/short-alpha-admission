# 行业中性质量现金流低波 20 日候选

策略在 `live_low_turnover_v1` 候选模拟盘以 0% 预算观察。正式组合需要独立的 FPE 决策和审批。

## 修复前证据

候选分支的 `ind_neutral_qcf_evidence_tushare` 使用 2024-03-01 至 2026-10-19 的行情。报告记录 20bp 净收益 −5.92%、25bp 净收益 −8.35%，CSI1000 残差相关均值 0.393、最大值 0.805。该次运行使用修复前的 ST 合并逻辑，结果须用修复版重跑。 [分支原始报告](https://github.com/yuping322/short-alpha-admission/blob/c91f6476d7dff00b1c18314020552de57c27d1a4/extensions/src/short_alpha_admission_extensions/resources/strategy_cards/ind_neutral_quality_cashflow_20d_v1_import_package/GATE3_OVERLAP_REPORT.md)

## 重跑

在已补齐价格、估值、财务指标、行业、ST 更名和基准历史的环境执行：

```sh
python scripts/run_ind_neutral_quality_cashflow_evidence.py \
  --start 2024-03-01 --end 2026-12-07
```

用 `--skip-admission --run-id <id>` 分析已完成的回放。脚本总是生成 20bp 和 25bp 两档，报告写入状态目录下的 `short_alpha_review/evidence/ind_neutral_quality_cashflow_20d_v1`，也可用 `--output` 指定。

- 25bp 下候选净收益须为正，周双边换手须低于 2 倍。策略卡另列年化单边换手 3 倍的检验线。
- 12 个 ACTIVE 都须具备同日 PnL。剥离 CSI1000 后，残差相关均值须小于 0.25、最大值须小于 0.45。
- 对比 ACTIVE 和两只接近的 SHADOW 的信号、持仓和同跌日重叠。历史回放分段列出实际日期覆盖，独立样本外证据须按预先冻结的规则取得。
- 五因子门需要 `--factors` 提供 PIT 日频面板，列为 `trade_date,MKT,SMB,HML,MOM,LOWVOL`。
