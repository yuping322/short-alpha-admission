# 第一批代表策略迁入方案（历史记录）

日期：`2026-07-20`。适用仓库：`yuping322/short-alpha-admission`（自 qsearch 拆分后的独立准入仓库）。

本方案落地此前弹药盘点的结论：8 个独立 alpha 源中，每源只迁一个代表，控制在一波准入吞吐内。本批共 5 个 sleeve，其中 1 个已在库（moneyflow_repair），4 个新迁入。所有新迁入走 `STRATEGY_IMPORT_GUIDE.md` 标准流程；本方案只定义范围、顺序和验收，不修改任何既有策略公式。

## 0. 批次总览

| 顺序 | strategy_id | alpha 源 | 来源 | 摩擦 | 目标状态 |
|---|---|---|---|---|---|
| 1 | `cgo_disposition_v1` | 行为/处置效应反转 | analysis_v2 真实 CGO 实现 | 低（日线+换手率，数据已有） | candidates book ACTIVE 小权重 |
| 2 | `pv_short_cycle_v1` | 短周期量价截面 | QuantGPT OOS 因子组 + jk2bt TeamCoin | 低（纯日线 OHLCV） | candidates book ACTIVE 小权重 |
| 3 | `micro_cap_core_v1` | 市值（微盘） | JQ 微盘族收敛为一个大容量代表 + 本库 `pure_small_mv` 既有卡 | 中（完整筛选等财务管道，先做日线可行版） | candidates book ACTIVE 小权重 |
| 4 | `cascade_regime_v1` | regime 转移预测 | analysis_v2 PRC/Cascade | 高（特征管道+模型冻结+溢价率数据） | 先作 activation 研究输入，非策略 |
| 5 | `moneyflow_repair`（已在库） | 资金流承接修复 | 现有 | 无 | 维持现状 10% |

明确不进本批：打板/涨停族（等竞价与分钟数据）、质量/成长族（等财务管道）、防御类（与底仓重复，维持归档）。

## 1. 仓库级前置（P0，先于任何策略）

1. **数据 release 落位**：仓库内 `data/` 当前为空。从 qsearch 本地 Tushare 快照按 `LOCAL_TUSHARE_PROVIDER.md` 契约生成首个不可变 release（含 producer、来源 commit、覆盖日期、sha256），`ops/daily_refresh.py verify` 全绿后方可进行任何 admission run。禁止用相邻目录路径直读旧仓库。
2. **profile 隔离**：新建 `config/strategy_profiles/forward_paper_batch2_v1.yaml` 承载本批候选。既有 `forward_paper_daily_v6`（正式四策略账本）与 `forward_paper_candidates_v1` 不动，两本账不混。
3. **trial census 模板**：本批四个候选的搜索历史规模差异巨大（QuantGPT 挖矿是海量搜索，CGO 是 7 选 1），每个迁入包必须如实填报，缺失即降级过拟合证据——不许对挖矿产物假装精确 DSR/PBO/FDR。

## 2. 逐策略方案

### 2.1 `cgo_disposition_v1`（第 1 周启动）

- **冻结公式**：取 analysis_v2 `factors/capital_gain_overhang.py` 的真实版（100 日 turnover 加权持仓成本），方向 `weight=-1`（低 CGO 优先）。禁用其简化 SMA 代理版。
- **参数**：CSI1000 域，Top 30，D5 与 D10 两个版本各建一张卡，跑同一 admission run 比较；不再搜索其他参数。
- **迁入物**：`strategy_cards/cgo_disposition_v1.yaml`、`src/.../strategies/cgo_disposition.py`、`tests/strategies/test_cgo_disposition.py`、import_package（含 analysis_v2 侧 reference_daily_pnl 作对照）。
- **验收**：统一 T+1 VWAP + 15bp 重算后分年/分 regime 健康表齐全；重点核对其自报的"2026H1 逆势 +39.7%"在统一口径下是否仍为正——这是它入选的核心理由，若消失则降级 SHADOW。

### 2.2 `pv_short_cycle_v1`（第 1-2 周）

- **构成**：四个已独立验证的日线表达式等权 z-score 融合，行业去均值（SW L2），Top 50，D5：
  - `rank(-1 * ts_corr(close, volume, 5))`（QuantGPT，OOS Sharpe 2.45）
  - `rank(-1 * ts_delta(close, 5))`（QuantGPT，OOS 1.32）
  - `rank(-1 * ts_delta(volume,5)/ts_mean(volume,20))`（QuantGPT，OOS 1.70）
  - TeamCoin 条件日内动量（jk2bt，IC_IR +1.34）
- **与既有卡的关系**：`rolling_ic_fusion_v5_clean` 保持独立 SHADOW 不合并；admission run 出来后先看两者 PnL 相关，若 >0.7 则二选一，避免同源双计。
- **trial census**：必须声明 QuantGPT 侧挖矿总试验规模（数千级），据此对 OOS 数字施加重折价。
- **验收**：同 2.1 的统一口径健康表；四因子分别的边际贡献表（防止单因子拖垮组合）。

### 2.3 `micro_cap_core_v1`（第 2-3 周）

- **代表选择**：不迁任何单个 JQ 策略原文。以本库既有 `pure_small_mv` 卡为基底升级：CSI 全域市值升序，**持仓 50-100 只**（大容量变体，对齐 1000 万 paper 资金基数；拒绝 4-10 只持仓的社区版本），周频调仓，D5 会计。
- **v1 筛选（仅用已有日线数据）**：剔除 ST/次新/停牌/涨停锁死/成交额门槛/单价上限。国九条财务与审计筛选**明确标注 pending**，等财务管道就绪后出 v2，不在 v1 里用代理数据冒充。
- **风控壳**：JQ 族的 1/4 月空仓、联合止损等 overlay **不写死进策略**；作为 regime/activation 研究素材单独登记，走 gate 的 research_counterfactual 流程。策略本体保持裸暴露，便于归因。
- **验收**：统一口径分年表必须暴露 2017、2024.1 两个微盘灾难段的真实回撤；该表将成为 activation policy 是否必须先行的判据。

### 2.4 `cascade_regime_v1`（第 3-6 周，分两段）

- **Phase A（本批范围）**：只迁 regime 转移预测器，不迁选股。12 个 CSI300 滚动特征管道产品化；LogisticRegression 以**冻结系数快照**（json artifact，含训练窗口与数据指纹）入库，禁止在线重训直接用于准入；P(TD)>0.75 的 override 信号作为**activation 研究输入**接入 `regime_check` 的 research 通道，与现行 `activation_policy.forward_holdout_v1` 并行观察，不改写任何 PnL。
- **Phase B（不在本批）**：holdout 证据通过后按既有规则升级 approved policy；届时才讨论 Cascade 作为独立择时 sleeve。
- **数据缺口**：P2/P6 需要的涨停溢价率序列从 analysis_v2 data_cache 以带指纹的 release 形式引入 data catalog；766 天历史短，作为增强信号而非主干。
- **验收**：预测器在本库数据上复算的 AUC 与来源自报（0.82）偏差在可解释范围；每日 regime 快照产物齐全。

## 3. 时间表与门槛

```text
第 1 周   data release + batch2 profile + CGO 迁入包
第 2 周   CGO admission run；pv_short_cycle 迁入包与 run
第 3 周   micro_cap v1 迁入包与 run；三者进 batch2 paper book
第 3-6 周 Cascade Phase A 工程与并行观察
持续      每日 forward session 照常记账，60 交易日门槛不变
```

汰弱规则：admission run 后统一口径年化 <8% 或最差 regime 段回撤超过卡内声明上限的候选，直接 SHADOW/REJECT，不进入权重讨论。本批目标不是"都活"，是**用同一把尺子淘汰到 2-3 条可信 sleeve**。

## 4. 目标口径（与弹药盘点结论一致）

准入评价按**超额口径**：微盘/CSI1000 基准之上的年化净超额与超额回撤，目标净超额 10-15%。绝对 20% 是 regime gate 成功规避 beta 灾难年份时的条件性结果，不作为单策略准入线。
