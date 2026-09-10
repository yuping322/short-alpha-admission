# 账户目标与风险投影合同

`portfolio_targets.parquet` 的主键为 `signal_date + stock_code`。主要字段：

- `requested_weight`：策略目标乘 FPE allocation 后的合计；
- `feasible_weight`：账户硬限制投影后的目标；
- `contributing_strategy_count`：贡献该股票的策略数；
- `risk_reason_codes`：单票、行业、总仓位裁剪原因。

必须满足 `0 <= feasible_weight <= requested_weight`。投影差额进入现金，不重新分配。
`risk_projection.parquet` 按日记录 requested、feasible、cash 和 breach 数量。
