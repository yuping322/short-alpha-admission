# 弹药来源终检与收口（历史记录，2026-07-20）

本文记录对四个来源仓库的最后一轮系统检查结论：**没有剩余的、同时满足
"有可信 OOS 证据" 且 "契合高进攻定位、不与既有迁入策略同源" 的候选**。
即弹药迁移对本模块目标而言已经收口。

检查范围包括 QuantGPT 的**全部三个分支**（`main` /
`codex/phase2-dev` / `claude/strategy-patterns-review-tjo0im`），
analysis_v2、jk2bt-main（395 个可执行 JQ 策略）和 qsearch 内部。

## 1. analysis_v2

| 候选 | 证据 | 结论 |
|---|---|---|
| C7/RAMA、CGO、Cascade、TeamCoin | — | 已迁入 batch2 |
| **P6 低波稳定（第二工资V1）** | standalone 2018-2025 全A：+41.7%/Sharpe 1.186/MDD -42.8%；4 因子纯日线量价（低收盘方差/低成交量方差/低换手/收盘排名波动），数据齐备可迁 | **不迁**：见下 |
| P11 分红低波 | 2018-2025 Sharpe 仅 0.267 | 太弱，且防御属性 |

P6 是唯一还有 standalone 证据的未迁候选，但有三个否定理由叠加：
1. 它是**防御/低波策略**，与用户的债券+红利低波底仓属同类暴露，是本
   高进攻模块中契合度最低的一类；
2. 它的 `prod_close_rank_std` 因子与 QuantGPT A+ 组合里的
   `v1_vol_rank_close`（`-rank(ts_std(rank(close),15))`）**完全相同**，
   与本项目已迁的 `rolling_ic_fusion`（F1 amount / F3 lowvol）也同源；
3. 跨来源衰减警告（见第 2 节）：QuantGPT 自己判定这一整个低波量价族
   在 2026 年失效。

## 2. QuantGPT（三个分支全查）

三个分支交叉印证的结论是：**没有新的、有可信 walk-forward 证据的可迁
候选**，反而提供了强化"克制"的负面证据。

| 分支 | 内容 | 对迁移的意义 |
|---|---|---|
| `main` | `oos_validation_v3`：仅 3 个因子 direction_consistency=1.0（corr_close_vol / short_term_rev / vol_rel_mean） | **已迁入** `pv_short_cycle_v1` |
| `main` | v8 组合 meta 明言：`L1全量价族2026失效(SR=-0.12)` | 低波量价族已衰减，佐证不迁 P6 |
| `codex/phase2-dev` | 严格 PIT OOS（5 窗口 walk-forward）：基本面 L2 **0/14 PASS**；pilot L3 **0/11 PASS**（仅"低波防御"WEAK，3/5 窗口、最差 Sharpe -0.167） | 深层因子集在严格 OOS 下几乎全灭——负面证据 |
| `codex/phase2-dev` | `alt_factor_decay_status`：核心因子 `pb_pure` 已标记 DECAY | 进一步佐证衰减 |
| `claude/strategy-patterns-review` | `aplus_*` A+ 挖矿组合（v2–v12 + uncorrelated），in-sample rank_ic 0.05–0.07、Sharpe 2.2–4.5 | 全是低波方差量价族（`v1_vol_rank_close` 等与 P6 同源），Sharpe 系 in-sample 虚高；正是 v8 判定 2026 失效的那一族 |

其余 QuantGPT OOS 因子中 `boll_rebound`/`ma20_ma60`/`rsi14` 虽 dc=1.0，
但均为反转/均值回复信号，与 `pv_short_cycle_v1` 的 short_term_rev、
`rolling_ic` 的 mom20 反转**同族**，按去重原则不单独立项。`value_pb`/
`value_combo` 的 direction_consistency 仅 0.29（方向不稳），淘汰。

## 3. jk2bt-main（395 策略）

仓库自带 `strategies_registry_enriched.json` 的 salvage 评级：`A_首选`
仅 12 个，全部落在两类：

- **E 高股息/价值/红利/低波（7 个）**：红利搬砖、漂亮50、欧奈尔 CANSLIM
  等——与用户债券+红利底仓同类暴露，**off-mandate**；
- **A 小市值/微盘/国九条（5 个）**：国九小市值、大容量小市值95只等——
  已由 `micro_cap_core_v1/v2` 代表迁入。

其余大类：`B_ETF_轮动_RSRS`(61) 是跨资产轮动，与短周期个股 alpha 定位
不符、且资产类别与底仓重叠；`C_多因子_机器学习`(38) 是方法而非策略；
`D_打板_龙头`(35) 已由 `limit_up_continuation`/`broken_board_reversal`
代表。

## 4. qsearch 内部

S5（→`s5_top2pct_v1`）、rolling_ic（已在库）、f7_f15_v8（已在库 SHADOW）、
moneyflow（已在库）、M6（已在反面清单，宣称 17.6% 实测 4.17%）——均已处理。

## 5. 收口结论

按 8 个独立 alpha 源盘点，可信进攻候选已全部有代表迁入 batch2：

| alpha 源 | 代表 | 状态 |
|---|---|---|
| 市值/微盘 | micro_cap_core_v1 + v2 | 已迁 |
| 短周期量价截面 | pv_short_cycle_v1（+ rolling_ic 对照） | 已迁 |
| 行为/处置效应反转 | cgo_disposition_v1/_d10 | 已迁 |
| 资金流承接 | moneyflow_repair | 已在库 |
| regime 转移择时 | cascade_regime_v1（待真实系数） | 已迁（fail-closed）|
| 涨停生态 | limit_up_continuation + broken_board_reversal | 已迁 |
| 龙虎榜截面 | lhb_cross_sectional_v1 | 已迁 |
| regime 自适应多因子 | c7_regime_adaptive_v1 | 已迁 |
| S5 复合（量价+动量+低波） | s5_top2pct_v1 | 已迁 |

**唯一剩余的有 standalone 证据的候选是 analysis_v2 P6，但它防御属性、
与底仓同类、且被 QuantGPT 自身判定 2026 失效——不适合本高进攻模块。**
其余来源要么同源重复、要么严格 OOS 下失败、要么 off-mandate。

因此本轮不新增迁移。后续真正的增量应来自 QuantGPT 挖矿产线的**新** OOS
存活因子，或数据管道解锁后的新族（集合竞价/分钟线打板、公告事件漂移），
而非对现有来源的进一步翻找。
