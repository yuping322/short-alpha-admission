# Short-Alpha Admission 术语表

把"短周期进攻策略"统一放进同一套先验登记、可成交过滤、Holdout 锁箱、组合边际贡献、上线降级纪律里。它不是因子挖掘器，也不是大回测框架。

## Language

### 项目边界术语

**短周期进攻 (Short-Alpha Offense)**:
持仓 D1-D10、收益窗口锋利、有清晰缺点但与已有策略低共振的策略。
_Avoid_: 长周期持有、全天候、拿红利当 alpha、低波防御

**Strategy Card**:
策略进入终审前的先验登记文档；包含 hypothesis、requested_role、expected_regime、expected_defects、forbidden_use、data_sources、known_time。
_Avoid_: 回测报告、研究脚本

**Admission Role**:
通过评审后在组合里的用途：Core / Window / Overlay / None。
_Avoid_: 仓位数字、生命周期阶段

**Lifecycle**:
同一策略从 imported 到 retired 的运行阶段：imported / admission_validated / paper / shadow / small_live / scale / degrade / retired。

### 暴露与风险术语

**进攻性暴露 (Offensive Exposures)**:
README §11 列举的 7 类：小市值、高波动、高换手、行业 beta、题材 beta、低价股、流动性风险。

**允许的缺点 (Tolerated Defects)**:
README §5.2 列举的 8 类：容量小、成本敏感、经常选不满、弱期反向、退潮失效、只在少数窗口爆发、样本稀疏、换手高。

**同亏日 (Same Crash Day)**:
多个策略在同一天大幅亏损。比 pnl_corr 更能识别真实分散度。

### 准入决策术语

**Promote**:
证据允许推进到下一生命周期阶段。

**Watch**:
证据不足或边际贡献不明显，保留观察但不推进。

**DataBlocked**:
证据被数据、PIT、执行或会计问题阻塞；不是策略逻辑失败。

**Reject**:
成本后收益消失、lockbox 反向、gate 事后调参、高度重叠但更差。

### 候选边界

**持仓周期上限**:
hold_days ≤ 10 个交易日。10 天已经够"短周期窗口锋利"，再长就属于底仓/长周期持有，与项目目标冲突。

**宇宙 (Universe)**:
项目章程目标是 **全市场**。当前 runner.py/contracts.py/regime.py 把 universe 和 benchmark 写死为 CSI1000，是 2026-07-14 大重构时为快速跑通 industry_heat 的工程性默认，不是章程约束。要让全市场策略进来，必须新增 universe contract + reader + 把 runner 三处硬编码参数化。

**小盘 (Small Cap)**:
不是按"全市场后 30% 分位"硬筛，而是按策略进攻性需求选股。允许在统一 universe 里选大盘股，只要进攻性足够、风险收益比划算。是否更小分位 / 更小宇宙由策略自己决定。

**进攻性 (Offensiveness) — 中等版硬标准**:
策略过 fail-closed 门的硬阈值，三选三全过：
1. **持仓周期上限**：hold_days ≤ 10 个交易日。超过即归"长周期持有"，与项目目标冲突。
2. **lockbox 风险阈值**：lockbox 期 Sharpe ≥ 0.6 且 max_drawdown ≥ -20%（沿用 `decision.py:57` 现有阈值）。
3. **经济逻辑可解释性**：风格中性化后 alpha 不要求为正，但 strategy_card 必须写得出 economic_logic 解释"为什么赚这风格暴露的钱"。review 阶段对此做人工对账；写不出就退回。

任何策略声明"进攻"必须三全过。`decision.py` 检查第 1、2 条，第 3 条由 admission review 人工审核。

_Avoid_: 进攻性由策略自个声明、进攻性=小盘、进攻性=能过fail-closed门就行

**风格 timing (Style Timing)**:
在某风格暴露上做时机切换的策略。允许进入，但必须配 Gate，gate 由 `regime.py:activation_plan` 控制 on/off 和 weight_multiplier。自身不需要是纯 alpha。

**纯 alpha (Pure Alpha)**:
风格中性化后仍有正 alpha 的策略。最理想，可不配 Gate 直接做 Core。

### Gate 与失效期降权 / 风格归因定位

**裸策略 + 失效期降权** 与 **强制配 Gate** 是两种不同方法，都有用，适用场合不同。框架不强制要求所有策略都配 Gate；允许"裸策略 + regime-aware 失效期降权"。具体取舍让策略卡自己声明，框架两层都支持。

**暴露与定位**:
"有暴露但中性化后仍有 alpha"和"有暴露但定位改为 style timing"两种情况都有。**暴露是整个权衡结果**，属于风险/组合层语义；**style timing 是策略自个内部的事**，属于策略自决范畴。两者不互斥，框架两层都要报告。
