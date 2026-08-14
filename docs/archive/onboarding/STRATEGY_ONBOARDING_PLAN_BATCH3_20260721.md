# Batch3 弹药迁入方案：填补 T/R/E/D-leader/F 机制空白（历史记录）

日期：`2026-07-21`。适用仓库：`yuping322/short-alpha-admission`。配套 batch2 文档：
`STRATEGY_ONBOARDING_PLAN_20260720.md`（wave1-3）与 `DEVELOPMENT_PLAN_BATCH2_20260720.md`。

## 0. 为什么要做这一批

Batch2 wave1-3 迁入 11 个策略后，把 registry 里全部 alpha 源按收益机制去重，
覆盖仍严重偏科：反转/价量族有 5-6 个变体，市值族有 3 个，而**趋势/突破
（T簇）几乎空白（仅 e5c，历史 -8.4%）、事件日历（E簇）完全空白、打板生态
只覆盖了"1-2板延续"和"多日破板"两种，缺"龙头跟随"和"当日炸板"**。这些
恰恰是终审表里与现有反转族最可能低相关/负相关的机制。本批直接补这几个
机制空白，而不是继续在同一批反转/市值公式上加变体。

## 1. 与终审表的偏差（源码核实后调整，先说清楚）

本批全部候选已在 `mycomgroup/stock-website-crawler` 的 `jk2bt-main/strategies/`
找到真实实现并逐条核对公式、阈值、持仓规则，核实过程中发现 3 处与此前终审
表描述不符：

1. **E-01（净利润跳空）实际不需要真正的公告 PIT 时间戳，可以现在迁入**，
   不是此前认为的"数据阻断"。源码用 `fina_indicator` 年度净利润同比 + 2 根
   K线跳空，和 `micro_cap_core_v2` 已经在用的 `fina_indicator` 同源。按 LHB
   现有的 `assumption_pending_source_timestamp` 口径打标即可。
2. **X-09（节前躲一躲）源码和标题对不上**：实际代码没有任何日历/节假日
   门控，是一个月频质量因子轮动到沪深300蓝筹的策略，机制和大小盘轮动的
   "BIG"篮子高度重叠。**不迁入**，只记录这个发现。
3. **F-06（MAX彩票因子）源文件里公式本身缺失**（只留了列名引用，实际数值
   来自外部预计算 CSV，仓库里没有生成逻辑），且该文件里真正启用的是低
   波动因子而非 MAX。MAX 因子本身是标准学术定义，独立实现，不冒充是源
   文件复现。

另有两项因数据/域限制**只做部分**：
- **A-01（基金溢价）真的没有数据路径**：`LOCAL_TUSHARE_PROVIDER.md` 的数据
  集清单里完全没有基金净值类数据。只登记数据缺口，不写代码（见
  `BATCH3_PARKED_ITEMS.md`）。
- **I-04（大小外择时）部分受阻**：需要黄金/海外 ETF 价格和多个指数成分，
  当前 `LocalTushareProvider.universe()` 只有 csi1000。本批不做（连 I-03 的
  核心信号也不在本批范围内——见 §5）。

## 2. 本批范围：9 个新策略 + 1 个过滤器模块

全部遵循 `STRATEGY_IMPORT_GUIDE.md` 的迁入结构。新建独立账本
`config/strategy_profiles/forward_paper_batch3_v1.yaml`，全部
`run_state: SHADOW, allocation: 0.0`，不与 v6/candidates/batch2 账本混合。

| ID | 源文件 | 终审表编号 | family_id |
|---|---|---|---|
| `panic_rebound_v1` | `30 错杀反弹` | R-01 | panic_rebound |
| `oversold_rebound_v1` | `93 超跌反弹v1.0` | R-02 | oversold_rebound |
| `ma_consolidation_breakout_v1` | `41 均线黏合+突破30日新高` | T-01 | trend_breakout |
| `linear_trend_momentum_v1` | `15 苦咖啡上涨趋势` | T-02 | trend_breakout |
| `first_board_low_open_v1` | `78 首板低开策略-终极版` | D-01 | first_board_gap |
| `limit_up_leader_v1` | `02 连板龙头策略` | D-05（无门控） | limit_up_ecology |
| `limit_up_leader_gated_v1` | `20 冲天炮最高板策略` | D-06（同一 builder，加门控） | limit_up_ecology |
| `board_reject_rebound_v1` | `50 昨日炸板股策略` | D-13 | limit_up_ecology |
| `pead_profit_gap_v1` | `73 实现净利润跳空策略` | E-01 | pead_event |
| `max_lottery_demand_v1` | 独立计算（见偏差第3条） | F-06 | lottery_demand |

`limit_up_leader_v1` 和 `limit_up_leader_gated_v1` 共享一个 builder（同
`cgo_disposition_v1`/`_v1_d10` 的模式），通过 `require_market_gate` 参数
区分。

每个候选具体的冻结公式、改写点、已知缺陷都写在对应的
`src/short_alpha_admission/strategies/{module}.py` 模块 docstring 和
`strategy_cards/{id}.yaml` 里，本文档不重复列出公式细节。

### 2.1 过滤器模块（X簇，不建独立 sleeve）

`src/short_alpha_admission/strategies/st_risk_filter.py`（X-01，源自 `86 预判
ST并过滤避雷`）：慢性亏损（连续3年 roe_waa<0，代理源码的净利润双负判定，
因本地数据只有比率字段没有利润绝对值）风险过滤器，提供
`chronic_loss_risk_mask()` 可复用函数，不注册 `StrategySpec`，不占权重。
X-03（`06 国九小市值·空仓月份`）已被现有
`config/regime/micro_cap_overlay_candidates.yaml` 的
`quarter_end_cash_months` 候选覆盖，不重复登记。

### 2.2 Regime 研究信号（Phase A，不接实盘）

`src/short_alpha_admission/style_rotation_features.py`（I-03，源自 `39 大小
盘反复横跳V2.0`）：大小盘相对强弱信号，用 csi1000 域内市值分位数近似原版
的 399905/399303 指数成分。只做信号计算 + 单测（Phase A），不修改
`ops/regime_check.py`、不新增 `run_state`，比照 cascade Phase A→B 的分阶段
先例。接入 regime_check 研究通道留作文档记录的下一步，本批不做。

## 3. 迁入方式

- 一个策略的代码/卡/测试同一批完成，不与既有四策略、v6 账本、batch2 账本
  混合。
- 每个 builder 遵守既有签名协议：`(root, start, end, *, data_provider,
  **kwargs) -> (signals_df, daily_df)`，复用 `DataRequest.build` /
  `data_provider.read` / `normalise_signals` / `known_at`。
- 所有新 strategy_id 的 `default_weight=0.0`，role 用 `"Window"`，与
  batch2 全部新增条目一致。
- 每个 `evidence_summary.md` 都记录了"该策略与现有哪些 family 需要做相关
  性检查"——这是本批的核心风控要求，不是可选项：
  - `panic_rebound_v1`/`oversold_rebound_v1` 需要和 `cgo_disposition`/
    `broken_board_reversal`/`moneyflow_repair` 做同亏日相关性；
  - `ma_consolidation_breakout_v1`/`linear_trend_momentum_v1` 需要和
    `e5c` 做相关性；
  - `limit_up_leader_v1`/`limit_up_leader_gated_v1`/`board_reject_rebound_v1`
    需要和 `limit_up_continuation_v1`/`broken_board_reversal_v1`/
    `lhb_cross_sectional_v1` 做重叠检查；
  - `board_reject_rebound_v1` 与 `broken_board_reversal_v1` 的重叠**没有
    强制互斥保证**，需要单独核实实际重叠比例。
  - `pead_profit_gap_v1` 是本批最重要的相关性检查：终审表的核心论点是
    E簇应该是与市场情绪最不相关的一段，如果它和 D/R 簇同亏日高度重叠，
    这个论点本身就要被推翻。

## 4. 完成度：代码 + 单测，未跑真实数据

本沙盒环境没有真实本地 Tushare 数据快照。所有断言均来自合成 fixture 单测
（仿照 `test_cgo_disposition.py`/`test_limit_up_continuation.py` 的模式），
覆盖公式手算精度、PIT/look-ahead 检查、边界情况。**不代表已有统一口径回测
结果**。真实 admission run 需要在有本地 Tushare 数据的环境里，先跑
`tools/import_data_release.py`，再走 `ops/daily_refresh.py verify`。

具体新增测试数量、开发中发现的问题，见 `CURRENT_STATE.md` "Batch3" 段。

## 5. 明确不做（登记，不写代码）

- **A-01 基金溢价**：数据集完全缺失，见 `BATCH3_PARKED_ITEMS.md`。
- **I-04 外盘扩展**：ETF 价格数据集 + 多指数成分支持缺失，见
  `BATCH3_PARKED_ITEMS.md`。本批甚至没有把 I-03 的信号接入
  `ops/regime_check.py`（只做了 Phase A 的信号计算），I-04 更靠后。
- **X-09**：源码核实结果与标题不符，见 §1 第2条，不迁入。

## 6. 下一步（需要真实数据的环境）

1. `tools/import_data_release.py` 落地数据 release，`ops/daily_refresh.py
   verify` 全绿。
2. 对本批 10 个 strategy_id 逐一跑真实 admission run（`regime=observe`）。
3. 按 §3 列出的相关性检查逐条产出重叠/相关表，尤其优先 `pead_profit_gap_v1`
   与 D/R 簇的相关性。
4. 按既有汰弱规则（统一口径年化<8% 或最差 regime 段回撤超卡内声明上限即
   降级）决定去留，产出首份 batch3 review packet。
5. `limit_up_leader_v1` vs `limit_up_leader_gated_v1` 并排对比，决定门控
   是否值得其降低的出手频率成本。
