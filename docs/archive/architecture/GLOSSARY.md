> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# Short-Alpha Admission 术语表

把外部已冻结的短周期策略转换成统一、可审计、可执行的 alpha 输入。它不是因子挖掘器，也不重新证明外部策略是否优秀。当前固定 sleeve 组合只用于运行和诊断；目标统一优化边界见 [策略接入与相似性治理](STRATEGY_ADMISSION_AND_SIMILARITY.md)。

## Language

### 项目边界术语

**短周期进攻 (Short-Alpha Offense)**:
持仓 D1-D10、收益窗口锋利、有清晰缺点但与已有策略低共振的策略。
_Avoid_: 长周期持有、全天候、拿红利当 alpha、低波防御

**Strategy Card**:
策略接入说明书和版本合同；至少记录身份、参数/代码版本、数据/PIT、信号语义、进出场、风险限制、family/lineage 和 owner。hypothesis、regime、trial census 和历史研究是推荐元数据。
_Avoid_: 把 Card 当成回测报告、策略有效性证明或正式仓位批准

**Admission Role**:
历史兼容的策略用途建议：Core / Window / Overlay / None。它不表示技术接入状态，也不应直接决定优化权重。
_Avoid_: 仓位数字、运行状态、优化选择

**Lifecycle**:
本项目不维护一套从研究到 live 的统一生命周期。一次运行只使用 Preflight、Run、Review 三阶段；`ACTIVE/SHADOW` 是 profile 参与方式。

**Integration Ready**:
插件、版本、数据、PIT、信号和执行合同完整，策略技术上可以进入系统。它不说明历史收益好坏。

**Optimizer Eligible**:
策略已经提供可比较的 alpha、风险、容量、成本和相似性输入，可以交给组合优化器。它不保证获得非零权重。

**Selected / Active**:
优化器或冻结 profile 在本次运行中给予该策略/alpha 来源非零贡献。它不是 Card 状态，也不是永久批准。

**Alpha Similarity Layer**:
位于信号/PIT之后、组合优化之前的独立层；比较 score、选股、持仓、PnL、风险、容量和 lineage，并输出相似性关系供优化器约束使用。

**Fixed Sleeve Portfolio**:
各策略独立生成仓位和成交，再按配置权重相加。当前系统主要使用该模式。

**Unified Alpha Optimization**:
多个策略先生成标准化 alpha，经相似性治理后合成股票预期收益，再由股票层优化器产生最终目标持仓。当前尚未实现完整链路。

### 暴露与风险术语

**进攻性暴露 (Offensive Exposures)**:
README §11 列举的 7 类：小市值、高波动、高换手、行业 beta、题材 beta、低价股、流动性风险。

**允许的缺点 (Tolerated Defects)**:
README §5.2 列举的 8 类：容量小、成本敏感、经常选不满、弱期反向、退潮失效、只在少数窗口爆发、样本稀疏、换手高。

**同亏日 (Same Crash Day)**:
多个策略在同一天大幅亏损。比 pnl_corr 更能识别真实分散度。

### 历史复核标签

以下标签仅用于现有 `decision_table` 兼容和历史证据，不再作为技术接入、优化资格或正式选择的同义词。

**Promote**:
历史复核证据允许继续观察或推进；不自动变成 `INTEGRATION_READY`、`OPTIMIZER_ELIGIBLE` 或 `ACTIVE`。

**Watch**:
历史复核证据不足或需要继续观察。

**DataBlocked**:
证据被数据、PIT、执行或会计问题阻塞；不是策略逻辑失败。

**Reject**:
历史复核标签。技术接入错误应使用 `BLOCKED`；优化器给零权重应使用 `ZERO_WEIGHT`，不能都写成 Reject。

### 候选边界

**持仓周期上限**:
hold_days ≤ 10 个交易日。10 天已经够"短周期窗口锋利"，再长就属于底仓/长周期持有，与项目目标冲突。

**宇宙 (Universe)**:
项目章程目标是 **全市场**。当前 runner.py/contracts.py/regime.py 把 universe 和 benchmark 写死为 CSI1000，是 2026-07-14 大重构时为快速跑通 industry_heat 的工程性默认，不是章程约束。要让全市场策略进来，必须新增 universe contract + reader + 把 runner 三处硬编码参数化。

**小盘 (Small Cap)**:
不是按"全市场后 30% 分位"硬筛，而是按策略进攻性需求选股。允许在统一 universe 里选大盘股，只要进攻性足够、风险收益比划算。是否更小分位 / 更小宇宙由策略自己决定。

**进攻性 (Offensiveness)**:
项目范围标签，通常表示短持有期和较高交易敏感性。它不是技术接入硬门槛，也不由单一 Sharpe/回撤阈值定义；最终风险暴露由组合优化和账户约束管理。

_Avoid_: 进攻性=小盘、进攻性=历史 Sharpe 过线、进攻性=自动批准仓位

**风格 timing (Style Timing)**:
在某风格暴露上做时机切换的策略。允许进入，但必须配 Gate，gate 由 `regime.py:activation_plan` 控制 on/off 和 weight_multiplier。自身不需要是纯 alpha。

**纯 alpha (Pure Alpha)**:
风格中性化后仍有剩余预测信息的 alpha 来源。是否获得仓位仍由相似性治理、优化约束和成本共同决定。

### Gate 与失效期降权 / 风格归因定位

**裸策略 + 失效期降权** 与 **强制配 Gate** 是两种不同方法，都有用，适用场合不同。框架不强制要求所有策略都配 Gate；允许"裸策略 + regime-aware 失效期降权"。具体取舍让策略卡自己声明，框架两层都支持。

**暴露与定位**:
"有暴露但中性化后仍有 alpha"和"有暴露但定位改为 style timing"两种情况都有。**暴露是整个权衡结果**，属于风险/组合层语义；**style timing 是策略自个内部的事**，属于策略自决范畴。两者不互斥，框架两层都要报告。
