# 跨资产轮动与折价/贴水狙击

样本使用腾讯前复权/不复权日线、东财基金单位净值（公告日按净值日，且信号日不使用当日净值）和新浪中金所逐月合约。年化贴水用最近未到期合约，分母是距离第三个周五交割日的实际天数。
成交额用腾讯手数 × 100 × 不复权收盘价近似。ETF 记账沿用 `defense.backtest` 的下一开盘 `brentq` 扣费。

## 候选结果

| 策略 | 频率 | 成本 | 总收益 | 年化 | 夏普 | 最大回撤 | 周双边换手 | 准入 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| etf_rate_duration_rotation_v1 | weekly | 20bp | 3.22% | 0.42% | 0.24 | -9.24% | 0.30x | FAIL |
| etf_rate_duration_rotation_v1 | weekly | 10bp | 16.57% | 2.03% | 1.28 | -5.15% | 0.30x | FAIL |
| etf_rate_duration_rotation_v1 | biweekly | 20bp | 17.16% | 2.10% | 1.29 | -4.70% | 0.17x | FAIL |
| etf_rate_duration_rotation_v1 | biweekly | 10bp | 25.58% | 3.03% | 1.98 | -2.71% | 0.17x | FAIL |
| etf_multi_asset_macro_tsmom_v1 | biweekly | 20bp | 34.28% | 3.94% | 1.08 | -6.13% | 0.16x | FAIL |
| etf_multi_asset_macro_tsmom_v1 | biweekly | 10bp | 43.53% | 4.85% | 1.33 | -6.00% | 0.16x | FAIL |
| etf_multi_asset_macro_tsmom_v1 | monthly | 20bp | 45.89% | 5.07% | 1.36 | -3.53% | 0.10x | FAIL |
| etf_multi_asset_macro_tsmom_v1 | monthly | 10bp | 51.78% | 5.62% | 1.51 | -3.51% | 0.10x | FAIL |
| sniper_basis_etf_discount_v1 | hold7 | 25bp | 22.76% | 2.72% | 0.67 | -5.86% | 0.02x | FAIL |
| sniper_basis_etf_discount_v1 | hold7 | 10bp | 24.61% | 2.92% | 0.72 | -5.57% | 0.02x | FAIL |

## 选用规格

- `etf_rate_duration_rotation_v1`：biweekly，压力成本后总收益 17.16%，夏普 1.29，最大回撤 -4.70%，A股权益权重峰值 0.0%，跨境权重峰值 0.0%
- `etf_multi_asset_macro_tsmom_v1`：monthly，压力成本后总收益 45.89%，夏普 1.36，最大回撤 -3.53%，A股权益权重峰值 0.0%，跨境权重峰值 29.7%
- `sniper_basis_etf_discount_v1`：hold7，压力成本后总收益 22.76%，夏普 0.67，最大回撤 -5.86%，A股权益权重峰值 100.0%，跨境权重峰值 0.0%

## 分年收益（压力成本）

- `etf_rate_duration_rotation_v1` weekly：2019 0.52%，2020 3.36%，2021 1.05%，2022 0.25%，2023 -0.41%，2024 6.10%，2025 -6.83%，2026 -0.39%
- `etf_rate_duration_rotation_v1` biweekly：2019 1.52%，2020 3.79%，2021 1.94%，2022 0.65%，2023 1.67%，2024 7.95%，2025 -3.28%，2026 2.10%
- `etf_multi_asset_macro_tsmom_v1` biweekly：2019 3.74%，2020 4.33%，2021 1.30%，2022 3.23%，2023 3.64%，2024 8.57%，2025 2.78%，2026 2.60%
- `etf_multi_asset_macro_tsmom_v1` monthly：2019 3.67%，2020 8.75%，2021 3.69%，2022 1.32%，2023 3.44%，2024 8.60%，2025 6.05%，2026 3.39%
- `sniper_basis_etf_discount_v1` hold7：2019 22.76%，2020 0.00%，2021 0.00%，2022 0.00%，2023 0.00%，2024 0.00%，2025 0.00%，2026 0.00%
  损益只落在 2019，不能当成多年稳定结果。

## 净值口径诊断

- `159980.SZ`：premium missing
- `159981.SZ`：premium missing
- `159985.SZ`：premium missing
- `510300.SH`：median_abs_premium=0.0020
- `510500.SH`：median_abs_premium=0.0019
- `511010.SH`：premium missing
- `511020.SH`：premium missing
- `511090.SH`：premium missing
- `511130.SH`：premium missing
- `511260.SH`：premium missing
- `511360.SH`：premium missing
- `511880.SH`：premium missing
- `512100.SH`：median_abs_premium=0.0024
- `513030.SH`：median_abs_premium=0.0101
- `513100.SH`：median_abs_premium=0.1223
- `513500.SH`：median_abs_premium=0.0864
- `513520.SH`：median_abs_premium=0.0439
- `513690.SH`：median_abs_premium=0.0074
- `518880.SH`：premium missing

## 四条硬线

月频 TSMOM 在 20bp 下 2019–2026 每年都是正的，周双边换手 0.10x，Gate 1 和 Gate 2 通过。双周久期轮动同样通过这两条，但 2025 年为负。两条都没有 A 股权益目标权重。
跨境目标上限是 25%，月内价格漂移会使盯市权重短暂高于上限，峰值约 30%。
宽基折价腿没有出手：510300/510500/512100 的折价没有同时落到 -0.5% 和过去 120 日最深 10%。
贴水腿用逐月合约，交割周（剩余不足 7 天）不用来年化。公开合约行情缺少 2020、2021 和几乎整个 2022，并停在 2024-12-10。
Gate 3 需要 `live_low_turnover_v1` 现有股票引擎的日收益面板，Gate 4 需要本地日线与 `daily_basic` 做出的 MKT/SMB/HML/MOM/LOWVOL。这次快照里没有这两块，所以没有策略注册为 SHADOW。
快照 SHA-256：`{"prices.parquet": "b428abb9b713326cb2d16930b872a102d3f7cc0bd5f4e8e52e99b8ad061c9cf7", "nav.parquet": "12e7a55738e4d2f96ebb5a3b8703602df5a4e49e58f8a282987a83490ce27000", "futures.parquet": "8378475cec86152b49e9e0dcf48d168b9a58b5dd904f5c443f8121b597a34727"}`。

## 这次没有回测的两条

- `cb_double_low_rotation_v1`：东财可转债列表只有当前转股价和溢价率，没有可对齐到历史时点的转股溢价。标准双低公式已经放在 `event_formulas.double_low`，没有用当前转股价回填历史。
- `slow_analyst_rev_uncrowded_v1`：没有拿到带 `ann_date` 的一致预期 EPS 历史，不能在不偷看未来的前提下计算上调幅度。
