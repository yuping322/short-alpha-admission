# 跨资产轮动与折价/贴水狙击

行情来自 Tushare `fund_daily`、`fund_adj`、`tushare fund_nav`，股指期货来自 `tushare fut_basic+fut_daily`。复权价是不复权价乘复权因子，溢价沿用 `etf.defense._premium` 的不复权收盘对已公告单位净值。成交额是 `fund_daily.amount` 的千元换算成元。
缺复权因子直接失败，不用全 1 的假因子。停牌目标权重回到现金，不放大到其他 ETF。

## 候选结果

| 策略 | 频率 | 成本 | 总收益 | 年化 | 夏普 | 最大回撤 | 周双边换手 | Gate 1/2/3/4 | 准入 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| etf_rate_duration_rotation_v1 | weekly | 20bp | 1.94% | 0.25% | 0.15 | -9.23% | 0.30x | P/P/F/F | FAIL |
| etf_rate_duration_rotation_v1 | weekly | 10bp | 15.14% | 1.86% | 1.21 | -5.12% | 0.30x | P/P/F/F | FAIL |
| etf_rate_duration_rotation_v1 | biweekly | 20bp | 15.93% | 1.96% | 1.24 | -4.67% | 0.17x | P/P/F/F | FAIL |
| etf_rate_duration_rotation_v1 | biweekly | 10bp | 24.13% | 2.87% | 1.93 | -2.68% | 0.17x | P/P/F/F | FAIL |
| etf_multi_asset_macro_tsmom_v1 | biweekly | 20bp | 42.52% | 4.75% | 1.22 | -5.32% | 0.16x | P/P/F/F | FAIL |
| etf_multi_asset_macro_tsmom_v1 | biweekly | 10bp | 51.85% | 5.62% | 1.44 | -5.14% | 0.16x | P/P/F/F | FAIL |
| etf_multi_asset_macro_tsmom_v1 | monthly | 20bp | 41.19% | 4.62% | 1.22 | -4.85% | 0.09x | P/P/F/F | FAIL |
| etf_multi_asset_macro_tsmom_v1 | monthly | 10bp | 46.53% | 5.13% | 1.35 | -4.66% | 0.09x | P/P/F/F | FAIL |
| sniper_basis_etf_discount_v1 | hold7 | 25bp | 22.88% | 2.74% | 0.32 | -20.54% | 0.18x | P/F/F/F | FAIL |
| sniper_basis_etf_discount_v1 | hold7 | 10bp | 37.10% | 4.22% | 0.46 | -18.73% | 0.18x | P/F/F/F | FAIL |

## 选用规格

- `etf_rate_duration_rotation_v1`：biweekly，压力成本后总收益 15.93%，夏普 1.24，最大回撤 -4.67%，A股权益权重峰值 0.0%，跨境权重峰值 0.0%
- `etf_multi_asset_macro_tsmom_v1`：biweekly，压力成本后总收益 42.52%，夏普 1.22，最大回撤 -5.32%，A股权益权重峰值 0.0%，跨境权重峰值 26.7%
- `sniper_basis_etf_discount_v1`：hold7，压力成本后总收益 22.88%，夏普 0.32，最大回撤 -20.54%，A股权益权重峰值 100.0%，跨境权重峰值 0.0%

## 分年收益（压力成本）

- `etf_rate_duration_rotation_v1` weekly：2019 0.26%，2020 3.12%，2021 0.84%，2022 0.14%，2023 -0.57%，2024 5.78%，2025 -6.84%，2026 -0.34%
- `etf_rate_duration_rotation_v1` biweekly：2019 1.25%，2020 3.53%，2021 1.73%，2022 0.53%，2023 1.47%，2024 7.64%，2025 -3.28%，2026 2.38%
- `etf_multi_asset_macro_tsmom_v1` biweekly：2019 5.30%，2020 5.32%，2021 2.13%，2022 3.28%，2023 3.36%，2024 8.75%，2025 4.47%，2026 3.74%
- `etf_multi_asset_macro_tsmom_v1` monthly：2019 4.18%，2020 3.78%，2021 3.17%，2022 1.53%，2023 4.11%，2024 7.93%，2025 7.07%，2026 3.62%
- `sniper_basis_etf_discount_v1` hold7：2019 20.46%，2020 5.97%，2021 1.08%，2022 5.11%，2023 -5.17%，2024 -3.62%，2025 2.85%，2026 -3.61%

## 净值与基差口径诊断

- `159980.SZ`：premium missing
- `159981.SZ`：premium missing
- `159985.SZ`：premium missing
- `510300.SH`：median_abs_premium=0.0011
- `510500.SH`：median_abs_premium=0.0014
- `511010.SH`：premium missing
- `511020.SH`：premium missing
- `511090.SH`：premium missing
- `511130.SH`：premium missing
- `511260.SH`：premium missing
- `511360.SH`：premium missing
- `511880.SH`：premium missing
- `512100.SH`：median_abs_premium=0.0019
- `513030.SH`：median_abs_premium=0.0142
- `513100.SH`：median_abs_premium=0.1307
- `513500.SH`：median_abs_premium=0.0943
- `513520.SH`：median_abs_premium=0.0464
- `513690.SH`：median_abs_premium=0.0080
- `518880.SH`：premium missing
- `basis`：front-month basis covers 2017-2026 (10 years)

## 四条硬线

Gate 2 的常驻策略除了周双边换手低于 2 倍，压力成本后的样本收益也必须为正。Gate 4 在 R² 低于 35% 时仍要求样本净收益和年化 alpha 都为正。
Gate 3 需要 `live_low_turnover_v1` 十个股票引擎的日收益，Gate 4 还需要五因子日频。用 `scripts/build_pure_alpha_panels.py` 生成 `var/pure_alpha_panels/` 后，`research_cross_asset_candidates.py` 会自动加载（见 `docs/research/PURE_ALPHA_PANELS.md`）。**下表 Gate 3/4 为修复准入口径与面板接通之前的快照**；接通完整面板后应复跑双周 `etf_multi_asset_macro_tsmom_v1` 与 `etf_rate_duration_rotation_v1`，再与 12 引擎 + 现金组合做同区间、同成本口径的配对回放（含再平衡成本）。
贴水腿只有在逐月合约覆盖 2020、2021、2022 时才计分。缺这些年份就整段不评。
快照 SHA-256：`{"fund_daily.parquet": "55661820c9325325acfac4e758656b70680009857c7ca77f0c446f54bed724bd", "fund_adj.parquet": "dd7c90ec4f8cb6f2c3d8f4c1e2680c5ef78696b376426c59d7e1c21397ed42a9", "fund_nav.parquet": "fb0e0cd357d3fb7cc38168017fcd9a55eeb94ff7e7a247fc1a9529e0be1a2c76", "index_daily.parquet": "5112c9f8e8566e5cad8b21c58080d60a999ce420c7a24be4eca564a1ed7688e1", "trade_cal.parquet": "3c8a166ddbb6105a2f08addb595aeb450348ae9d3d672b7b806fa9d81c627391", "futures_listed.parquet": "9eddc5abfb550ee945df7dfeeefc09b8474754309ada61b64a6560d89f256d0e"}`。

## 没有 PIT 回测的候选

- `sniper_margin_liquidation_rebound_v1`：没有带公告时点的两融余额日频 PIT，公式在 margin_liquidation_rebound，没有回测。
- `sniper_slow_bleed_first_yang_v1`：没有接到 replay_event_snipers 的整手成交，公式在 slow_bleed_first_yang，没有回测。
- `event_cancellation_buyback_v1`：没有回购目的和公告日的历史 PIT，公式在 cancellation_buybacks，没有回测。
- `event_distress_first_profit_v1`：没有带公告日的连续报告期净利润，公式在 distress_first_profit，没有回测。
- `slow_holder_count_v1`：没有股东户数公告日和当时总市值，公式在 holder_count_decline，没有回测。
- `cb_double_low_rotation_v1`：没有历史时点的转股价和转股价值，double_low 不能回填当前溢价。
- `slow_analyst_rev_uncrowded_v1`：没有带公告日的一致预期 EPS 序列，analyst_revision_acceleration 没有回测。
- `event_insider_cluster_value_v1`：公开增持没有独立公告时间，也没有进入 replay_event_snipers，Gate 1 不通过。
