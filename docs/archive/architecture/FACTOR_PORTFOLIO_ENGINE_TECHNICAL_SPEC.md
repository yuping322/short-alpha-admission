> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# 因子风险预算与组合优化引擎：独立项目技术设计

> **已废弃（Superseded）**：本文是 `0.1-draft` 历史草案，不再作为实施依据。唯一权威基线为
> [组合决策与策略准入系统：终极技术规格](./PORTFOLIO_ENGINE_ULTIMATE_TECHNICAL_SPEC.md)。
> 若两者冲突，以终极技术规格为准。

## 文档状态

| 项目 | 内容 |
|---|---|
| 文档性质 | 未来独立项目的目标架构与实施基线 |
| 暂定项目名 | `factor-portfolio-engine` |
| 文档版本 | `0.1-draft` |
| 编写日期 | 2026-09-02 |
| 当前实现状态 | 尚未创建新项目，本文所有目标接口和目录均未实现 |
| 与本仓库关系 | 本文暂存于 `short-alpha-admission` 作为后续独立开发的设计依据 |
| 与 `analysis_v2` 关系 | 复用经验证的研究组件，但不在原仓库内直接重构 |

本文不改变以下当前事实：

1. `short-alpha-admission` 仍是策略准入、运行治理、证据和 paper 观察系统，不是组合优化器；
2. `analysis_v2` 仍是研究分析平台，不是本设计所定义的生产组合引擎；
3. 本阶段不修改、搬迁或重构两个已有项目的代码；
4. 后续应创建独立仓库实现本文设计，并通过版本化产物或 API 与两个已有项目连接。

---

## 1. 执行摘要

本项目要解决的问题不是“怎样找到更多因子”，而是：

> 当已有多个 Alpha、风格风险溢价和择时观点时，如何在收益、风险、交易成本、容量和稳定性之间，生成可解释、可约束、可回退的目标组合。

前期讨论形成的核心判断如下：

1. 绝对收益策略和指数增强没有天然的绝对风险高低。风险取决于承担了什么、承担多少、能否识别、能否承受和能否退出。
2. 全部买入某一种风格，例如小市值、动量或低波，不代表“因子模型失败”，而是组合的收益来源退化成单一风险溢价或单一择时观点。
3. 单一风格集中可能在一段时期产生很高收益，但会带来更大的状态依赖、回撤持续时间、拥挤交易、流动性冲击和模型失效风险。
4. 约束并非越多越好。约束应分为不可违反的安全边界、可付出代价放松的软约束，以及明确批准的主动风险预算。
5. pure alpha 稀缺且不稳定，长期风险溢价可以成为核心收益来源，但必须显式建模，不能把无意暴露误认为选股能力。
6. 因子择时可以存在，但不能采用“这一期哪个因子最近最强就全部切过去”的无边界机制。合理结构是长期核心配置加有界战术偏离。
7. 多空 top-bottom 可以减少市场方向风险，但不会自动消除行业、风格、Beta、非线性风险、借券和拥挤风险。
8. 稳定系统不能保证所有市场环境都盈利，但应保证在数据异常、求解不可行、风险模型失真和市场极端时，不输出失控持仓。

目标系统因此采用两层决策：

```text
第一层：因子配置
长期核心风险溢价 + 有界因子择时 = 目标因子暴露

第二层：股票组合构建
在因子目标、总风险、成本、容量和交易约束下，求解具体持仓
```

系统最终应回答五个问题：

1. 预计赚什么钱；
2. 实际承担什么风险；
3. 为什么形成这些持仓；
4. 如果观点错误，最多损失到什么程度；
5. 如果数据、模型或求解器异常，系统会如何安全退化。

---

## 2. 问题定义与讨论结论

### 2.1 绝对收益与指数增强谁的风险更小

指数增强通常以基准为锚，控制行业、风格、Beta 和跟踪误差，因此相对收益路径更稳定，但仍承担市场绝对下跌风险。绝对收益策略可以对冲市场 Beta，但如果集中于某个风格，其尾部风险和长期失效风险可能更高。

不能只比较波动率，应至少分别评价：

| 风险 | 绝对收益关注点 | 指数增强关注点 |
|---|---|---|
| 市场风险 | 净 Beta、方向敞口 | 基准本身的绝对风险 |
| 相对风险 | 不一定以基准定义 | 跟踪误差、主动风险 |
| 风格风险 | 风格暴露和风格回撤 | 相对基准的风格偏离 |
| 集中风险 | gross、单因子、单策略集中 | 主动权重集中 |
| 流动性风险 | 多空两侧平仓、借券、冲击 | 偏离基准带来的交易拥挤 |
| 模型风险 | 对冲失效、残差相关上升 | Alpha 衰减、风险模型误差 |

因此风险比较必须在相同投资期限、资本规模、杠杆和损失容忍度下进行。

### 2.2 “全是小盘”或“全是动量”意味着什么

小盘只是示例，问题适用于任何主导风格。若优化结果几乎全部由一个因子决定，则组合可近似写为：

\[
r_p \approx \beta_f r_f + \epsilon
\]

其中 \(r_f\) 是该风格收益，\(\beta_f\) 是组合对该因子的暴露，\(\epsilon\) 才是剩余选股收益。

这种组合不一定是错的。如果投资决策就是主动持有该风险溢价，它可以是合格产品；问题在于必须满足：

- 暴露是有意识且可度量的；
- 收益归因明确归入风格，而不是声称为 pure alpha；
- 暴露幅度不超过预设风险预算；
- 历史最差状态、容量、交易拥挤和退出路径经过压力测试；
- 投资者能够承受该风格可能持续数月或数年的回撤。

### 2.3 表面分散、实际不分散

持有很多股票不代表分散。如果 200 只股票都拥有相似的动量、市值、行业或流动性特征，组合本质上仍是一个交易。

不分散的主要问题不是“每日波动一定很高”，而是：

- 多个持仓在压力时期同时失效；
- 历史相关性在危机中向 1 收敛；
- 风格反转时无法通过个股数量分散；
- 同类资金拥挤退出，引发冲击成本非线性上升；
- 回测样本只经历了该风格有利的局部周期；
- 风险模型遗漏主导因子时，估计风险被严重低估。

需要同时观察持仓数量、有效持仓数、因子风险贡献和压力期相关性。

有效持仓数可定义为：

\[
N_{eff}=\frac{1}{\sum_i w_i^2}
\]

但它只能衡量权重集中，不能取代因子风险集中指标。

### 2.4 约束会不会把收益全部约掉

会。如果把所有已知风格暴露都严格压到零，同时限制行业、个股、换手、流动性和跟踪误差，最后只剩下非常稀薄的残差 Alpha，预期收益可能不足以覆盖成本。

这不是约束机制本身的问题，而是收益目标和产品定义不一致。合理做法不是取消所有约束，而是区分：

1. **硬安全约束**：任何情况下不能突破；
2. **风险预算**：允许承担，但限制最大规模；
3. **软约束**：允许为预期收益付出一定代价；
4. **目标暴露**：主动希望持有的风格或策略风险；
5. **监控项**：暂不约束，只报警和归因。

最终解不是“中庸”，而是：在明确的损失容忍度下，将风险配置给收益风险比最好的来源。

### 2.5 pure alpha 与风险溢价

收益应拆成：

\[
\mu_t
=B_t\pi^{core}
+B_t\Delta\pi_t^{timing}
+\alpha_t^{specific}
\]

其中：

- \(B_t\pi^{core}\)：长期风险溢价，例如价值、质量、低波、规模或其他已批准因子；
- \(B_t\Delta\pi_t^{timing}\)：根据状态和置信度进行的战术偏离；
- \(\alpha_t^{specific}\)：不能被风险因子解释的个股残差收益预测。

长期风险溢价可以是核心，但不能假设它在所有时期为正。系统必须允许长期先验、周期性回撤和模型不确定性共存。

### 2.6 因子择时的合理定义

因子择时不是预测下一期哪个因子收益最高，而是在长期先验附近，根据状态信息进行有限调整。

目标因子暴露定义为：

\[
g_t^{target}=g^{core}+c_t\odot\Delta g_t
\]

并满足：

\[
|\Delta g_{t,k}|\le b_k^{timing}
\]

其中 \(c_t\) 是置信度，\(b_k^{timing}\) 是每个因子的战术偏离预算。

择时信号可来自：

- 因子长期估值和历史分位；
- 因子收益趋势和变化速度；
- 因子拥挤度、成交和资金流；
- 波动状态和相关性状态；
- 宏观或市场广度状态；
- 因子 IC、收益稳定性和失效概率；
- 与其他因子的条件相关关系。

某些因子表现为均值回复，某些表现为长周期趋势。系统不应强迫所有因子使用同一种择时模型，而应为每个因子保存一份“因子护照”，声明其经济逻辑、周期假设和允许的择时模型。

### 2.7 top-bottom 多空是否足够

对某个因子做多 top、做空 bottom，可以构造因子模仿组合，但仅按两端分组并不等于完成风险对冲。至少还需明确：

- dollar neutral：\(\sum_i w_i=0\)；
- gross exposure：\(\sum_i |w_i|\le G_{max}\)；
- market beta neutral：\(\beta^\top w\approx0\)；
- 行业中性或行业风险预算；
- 其他风格暴露边界；
- 多空两侧流动性和容量对称性；
- 借券可得性、借券成本和召回风险；
- top-bottom 之间的非线性暴露差异。

top-bottom 是信号构造方式，不是完整风险管理方案。

### 2.8 其他指标边际价值很小是否正常

在局部市场状态下，少数指标解释大部分截面收益是正常现象。但“当前决定因子”可能是：

- 真正的经济驱动；
- 另一个遗漏风险因子的代理变量；
- 市场状态的偶然产物；
- 数据泄漏或样本选择结果；
- 拥挤交易形成的短期自强化。

因此不能因为边际解释力低就永久删除其他指标。系统应区分：

- 预测贡献；
- 风险控制贡献；
- 状态识别贡献；
- 极端时期保护贡献。

一个指标平时不提高平均收益，但能识别因子失效或减少尾部损失，仍可能有很高价值。

---

## 3. 两个现有项目的能力边界

### 3.1 `analysis_v2`

适合复用的能力：

- 因子计算和描述子；
- IC、分层回测和稳定性评价；
- 中性化、FDR、PBO 和过拟合检验；
- walk-forward 和 purged validation；
- 成本、市场冲击和容量分析；
- 协方差估计、风险分解和压力测试的部分组件；
- 基础回归归因和 Brinson 归因。

与目标系统的主要差距：

- 现有优化器是基础资产 MVO，不是因子风险预算优化器；
- 部分约束只在特定求解分支生效；
- 缺少硬约束、软约束和松弛顺序；
- 通用因子择时接口没有强制 forward return 成熟日；
- 风险模型尚未形成完整、每日、PIT、可版本化的 \(B/F/D\) 快照；
- Alpha、长期风险溢价和择时收益没有统一拆分；
- 风险模型、预测模型、优化器和归因模块尚未闭环。

### 3.2 `short-alpha-admission`

适合复用的能力：

- 策略卡、schema 和版本合同；
- PIT/known-at 校验；
- READY/BLOCKED、SUCCEEDED/FAILED、OK/REJECT/NO_DECISION 状态机；
- 可成交性、执行模拟、tranche 和资金会计；
- holdout、复核、组合边际和重叠检查；
- 不可变证据、manifest、paper 和 fail-closed；
- 独立风险复核和人工审批的治理边界。

与目标系统的主要差距：

- 项目设计上明确不负责组合优化；
- 当前风险预算主要是策略、个股和行业权重上限；
- 没有总风险、因子风险、跟踪误差和压力损失预算；
- activation multiplier 是规则化启停，不是因子配置；
- 风格板主要是持仓特征汇总，不是因子风险归因；
- 与 `analysis_v2` 的实际桥接较浅，并固定使用版本化 wheel。

### 3.3 组合后的剩余缺口

两个项目互补，但简单连接仍不会自然产生目标系统。缺失的是一个中心投资组合内核：

```text
预期收益合同
    + PIT 风险模型快照
    + 因子配置与择时预算
    + 统一凸优化器
    + 解后风险审计
    + 收益来源归因
```

因此选择独立新项目是合理的：既避免在研究平台里混入生产状态，也避免把准入治理系统变成复杂数值计算平台。

---

## 4. 新项目定位和边界

### 4.1 项目职责

新项目只负责“组合决策计算”，包括：

1. 接收冻结的 Alpha 预测和因子信息；
2. 构建或接收 PIT 风险模型；
3. 生成长期核心和战术因子目标；
4. 求解股票或策略组合；
5. 对结果进行独立数学复核；
6. 输出版本化、可重放、可解释的决策产物；
7. 提供事后因子和选股收益归因。

### 4.2 非职责

第一阶段不负责：

- 原始行情下载和供应商连接；
- 大规模因子挖掘；
- 策略准入终审；
- broker 下单和实盘路由；
- 自动在线搜索参数；
- 根据短期实盘盈亏直接修改模型；
- 无审批地改变风险预算；
- 替代 `short-alpha-admission` 的证据和 paper 治理。

### 4.3 与现有项目的关系

```text
analysis_v2
  └─ 输出冻结的研究结论、因子定义、预测和评估证据

factor-portfolio-engine
  └─ 生成风险模型、因子目标、优化持仓和风险诊断

short-alpha-admission
  └─ 独立验证、准入、paper、复核、证据和状态治理
```

所有连接应使用版本化文件合同或稳定 API，不允许通过修改 `sys.path`、引用工作树内部模块或共享可变全局状态集成。

---

## 5. 设计原则

### 5.1 收益来源显式化

任何预期收益都必须标注来源：长期风险溢价、战术因子观点或个股残差 Alpha。未知来源不得默认归入 pure alpha。

### 5.2 风险因子和 Alpha 因子可以重叠

同一个因子可以既用于预测，又用于风险控制。例如动量可以有正预期收益，同时必须进入风险模型。预测因子与风险因子不是互斥集合。

### 5.3 硬边界不由优化器自行放松

优化器只能在预先授权的软约束范围内寻找可行解。数据有效性、杠杆、流动性和极端损失等硬边界不能因预期收益高而自动突破。

### 5.4 先因子配置，再股票实现

将“要不要承担某个因子”与“用哪些股票表达这个因子”分开，避免股票级预测无意中把组合推向极端风格。

### 5.5 每个结果可重放

相同输入、配置、模型版本和求解器版本必须产生相同结果或在数值容差内一致。

### 5.6 失败必须有明确状态

不得把求解器返回但不满足约束的向量当成成功结果。结果状态至少区分：

```text
OPTIMAL
OPTIMAL_INACCURATE
SOFT_RELAXED
ANCHOR_FALLBACK
CASH_FALLBACK
DATA_BLOCKED
MODEL_BLOCKED
INFEASIBLE
SOLVER_FAILED
```

### 5.7 研究与运行隔离

研究端可以试验不同模型，运行端只能加载批准、冻结、带哈希和生效日期的版本。

---

## 6. 总体架构

```text
┌─────────────────────────────────────────────────────────┐
│                  Input Contracts                        │
│ Universe / Alpha / Factor / Holdings / Costs / Limits  │
└────────────────────────┬────────────────────────────────┘
                         │
       ┌─────────────────┴─────────────────┐
       │                                   │
┌──────▼────────┐                  ┌───────▼────────┐
│ Risk Model    │                  │ Return Model   │
│ B / F / D     │                  │ core/timing/α  │
└──────┬────────┘                  └───────┬────────┘
       │                                   │
       └─────────────────┬─────────────────┘
                         │
                ┌────────▼─────────┐
                │ Factor Allocator │
                │ core + tactical │
                └────────┬─────────┘
                         │
                ┌────────▼─────────┐
                │ Convex Optimizer │
                │ risk/cost/limits │
                └────────┬─────────┘
                         │
                ┌────────▼─────────┐
                │ Independent Audit│
                │ feasibility/risk │
                └────────┬─────────┘
                         │
                ┌────────▼─────────┐
                │ Immutable Output │
                │ decision bundle  │
                └──────────────────┘
```

建议模块：

```text
factor_portfolio_engine/
  contracts/
  data_validation/
  factor_registry/
  risk_model/
  return_model/
  factor_allocation/
  optimization/
  diagnostics/
  attribution/
  artifacts/
  workflows/
  cli/
```

---

## 7. 核心数据合同

### 7.1 `UniverseSnapshot`

表示决策时点可参与优化的证券集合。

最低字段：

```text
as_of
decision_at
instrument_id
listing_status
tradable_long
tradable_short
borrow_available
industry_code
currency
lot_size
price
adv20
market_cap
known_at
source_release_id
```

要求：

- 每个字段可追溯到 source release；
- `known_at <= decision_at`；
- 不可交易资产可保留在旧持仓清单，但不能被新增；
- universe 变化必须进入决策 manifest。

### 7.2 `AlphaForecastSnapshot`

```text
as_of
instrument_id
forecast_horizon
alpha_id
expected_return
forecast_std
confidence
source_type            # core_premium / timing / specific_alpha
known_at
model_version
```

不同期限预测不能直接相加，必须先转换到统一持有期和收益口径。

### 7.3 `FactorExposureSnapshot`

```text
as_of
instrument_id
factor_id
raw_exposure
normalized_exposure
normalization_method
missing_policy
known_at
model_version
```

因子包括：

- 市场因子；
- 行业因子；
- 风格因子；
- 已批准自定义因子；
- 必要的非线性和交互因子。

### 7.4 `RiskModelSnapshot`

```text
as_of
factor_exposure_matrix B
factor_covariance F
specific_variance D
asset_covariance optional
estimation_window
half_life
psd_adjustment
bias_statistics
coverage_report
model_version
```

### 7.5 `PortfolioState`

```text
as_of
account_id
instrument_id
current_weight
current_quantity
market_value
realized_restriction
days_to_exit
tax_or_fee_state
```

### 7.6 `FactorTarget`

```text
as_of
factor_id
core_target
tactical_adjustment
final_target
lower_bound
upper_bound
confidence
risk_budget
reason_codes
policy_version
```

### 7.7 `OptimizationPolicy`

至少包含：

```text
portfolio_mode
benchmark_id
risk_aversion
cost_aversion
uncertainty_aversion
turnover_aversion
hard_constraints
soft_constraints
relaxation_order
fallback_anchor
solver_policy
effective_from
approval_id
```

### 7.8 `OptimizationResult`

```text
run_id
status
target_weights
expected_return_breakdown
predicted_risk
factor_exposures
factor_risk_contributions
expected_cost
turnover
constraint_slacks
dual_values
relaxation_events
fallback_reason
solver_metadata
input_hashes
```

---

## 8. 因子注册与因子护照

每个进入收益模型或风险模型的因子必须有版本化护照。

建议字段：

```text
factor_id
factor_version
economic_hypothesis
construction_formula
required_sources
known_at_rule
universe
normalization
direction
expected_horizon
core_or_tactical
risk_model_role
allowed_timing_models
neutralization_policy
capacity_assumption
known_failure_modes
validation_evidence
owner
approval_state
```

生命周期：

```text
DRAFT
  -> RESEARCH_VALIDATED
  -> RISK_MODEL_CANDIDATE
  -> PAPER_APPROVED
  -> ACTIVE
  -> DEGRADED
  -> SUSPENDED
  -> RETIRED
```

将自定义因子放入风险模型前，应检查：

- 截面覆盖率和缺失稳定性；
- 与已有风险因子的共线性；
- 因子收益是否可稳定估计；
- 因子协方差是否改善残差解释；
- 特异风险是否下降；
- 对组合风险预测偏差是否有改善；
- 是否只是策略信号的机械副本；
- 加入后风险矩阵是否保持数值稳定。

不是所有 Alpha 因子都必须进入风险模型。只有会形成系统性共同波动、且能稳定估计的因子才应进入。

---

## 9. 风险模型设计

### 9.1 基本形式

\[
r_t=B_{t-1}f_t+\epsilon_t
\]

\[
\Sigma_t=B_tF_tB_t^\top+D_t
\]

关键时点规则：用 \(t-1\) 时已知暴露解释 \(t\) 期收益，禁止使用期末暴露回归同一期收益。

### 9.2 暴露处理

流程建议：

1. PIT 原始描述子；
2. 缺失值处理并记录缺失原因；
3. 极值处理；
4. 市值或行业内标准化；
5. 必要的正交化，但保留原始暴露用于解释；
6. 保存 raw、normalized 和 regression 三种口径；
7. 记录每一步参数和横截面统计。

### 9.3 因子收益估计

使用加权截面回归：

\[
\hat f_t=\arg\min_f
\sum_i q_{i,t}(r_{i,t}-B_{i,t-1}f)^2
\]

并处理：

- 行业哑变量约束；
- 异方差；
- 极端收益；
- 停牌和不可成交收益；
- 新股和退市；
- 回归秩不足；
- 风格因子共线性。

### 9.4 因子协方差

至少支持：

- EWMA；
- shrinkage；
- Newey-West 或其他自相关修正；
- 波动状态缩放；
- PSD 投影和最小特征值保护。

输出必须包含 PSD 修复幅度。如果修复幅度过大，应进入 `MODEL_BLOCKED` 或降级状态，而不是静默继续。

### 9.5 特异风险

特异方差不能只用固定历史样本方差。建议考虑：

- EWMA 残差波动；
- 个股波动状态；
- 缺失和停牌惩罚；
- 贝叶斯或截面 shrinkage；
- 新股、极端事件和流动性调整；
- 特异收益相关性的压力放大。

### 9.6 风险模型验证

每日和滚动窗口检查：

- 预测波动/实现波动比；
- 风险分位组合的单调性；
- 标准化残差分布；
- 因子收益异常值；
- 协方差条件数；
- 特征值分布；
- 暴露覆盖率；
- 风险贡献稳定性；
- 压力期低估比例。

---

## 10. 预期收益模型

### 10.1 收益分层

```text
Expected Return
├─ Core Factor Premia
├─ Tactical Factor Views
└─ Specific Alpha
```

组合层必须分别保存三项贡献，不能只保存合并后的 \(\mu\)。

### 10.2 长期风险溢价

长期因子溢价不能只使用历史全样本均值。建议结合：

- 经济先验；
- 多市场或多时期证据；
- 历史均值的 shrinkage；
- 估计标准误；
- 交易成本和容量折扣；
- 当前估值或拥挤度的长期修正。

核心溢价应更新缓慢，版本更新需要审批，不随短期行情自动改变。

### 10.3 specific alpha

具体 Alpha 预测需要经过：

- horizon 对齐；
- 截面去极值和标准化；
- 与已知风险因子残差化或明确保留暴露；
- IC 到收益单位的校准；
- 预测误差估计；
- 容量和可成交折扣；
- 多模型相关性调整。

若多个 Alpha 高度相关，不能简单累加。可使用带 shrinkage 的组合、层级模型或先合成为 alpha sleeve。

### 10.4 不确定性惩罚

对预测误差较大的资产或因子降低有效预期收益：

\[
\mu_i^{effective}=\mu_i-\kappa\sigma_{\mu_i}
\]

也可以将不确定性写入稳健优化集合，而不是人为扩大协方差。

---

## 11. 因子择时模块

### 11.1 输入

- 长期核心因子目标；
- 因子历史收益，且严格按成熟日可用；
- 因子估值、趋势、拥挤、波动和相关性；
- 市场状态；
- 当前因子暴露；
- 因子换手和实施成本；
- 每个因子的 timing budget。

### 11.2 模型类型

允许不同因子使用不同模型：

| 类型 | 适用假设 | 示例 |
|---|---|---|
| 均值回复 | 极端估值最终回归 | 因子估值分位 |
| 趋势 | 因子收益有持续性 | 因子收益动量 |
| 状态条件 | 不同市场状态有不同溢价 | 高波/低波、扩散/集中 |
| 拥挤反转 | 拥挤达到极端后风险收益恶化 | 持仓、成交、估值拥挤 |
| 组合模型 | 多个弱信号联合 | 正则化或贝叶斯融合 |

### 11.3 forward return 成熟规则

如果某个 IC 使用未来 \(H\) 日收益，则日期 \(t\) 的 IC 最早只能在 \(t+H\) 收盘后进入模型。应将以下字段写入数据合同：

```text
signal_date
return_start
return_end
mature_at
available_for_decision_at
```

任何 `mature_at > decision_at` 的观测必须被过滤。

### 11.4 战术调整约束

因子择时不直接生成股票权重，只生成目标暴露调整：

\[
\Delta g_t
=\operatorname{clip}
(h(z_t)\cdot confidence_t,-b^{timing},b^{timing})
\]

还应限制：

- 单期变化；
- 滚动换手；
- 与核心暴露的最大偏离；
- 因子风险贡献；
- 多因子同时同向放大的总预算。

### 11.5 防止频繁切换主导因子

采用：

- minimum holding period；
- hysteresis；
- 置信度阈值；
- 权重变化惩罚；
- 状态确认期；
- 多模型一致性要求；
- 极端状态硬降级。

不得在生产运行中在线搜索最优窗口、阈值或因子集合。

---

## 12. 组合优化设计

### 12.1 决策变量

以目标权重 \(w\) 为主，必要时增加：

- 交易量 \(u=w-w_0\)；
- 软约束松弛变量 \(s\)；
- long/short 拆分变量；
- 分段线性冲击成本辅助变量。

### 12.2 目标函数

基础目标：

\[
\max_w
\quad
\mu^\top w
-\frac{\lambda}{2}w^\top\Sigma w
-\gamma C(w-w_0)
-\eta U(w)
-\rho S(w,w_0)
-\sum_j p_j s_j
\]

其中：

- \(\mu^\top w\)：预期收益；
- \(w^\top\Sigma w\)：总风险；
- \(C\)：手续费、点差、冲击和借券成本；
- \(U\)：预测不确定性；
- \(S\)：持仓稳定性和换手惩罚；
- \(s_j\)：可批准放松的软约束；
- \(p_j\)：软约束违反成本。

第一阶段应保持凸问题，优先使用线性、二次和凸分段函数，不在核心路径中引入不连续持仓数量约束。

### 12.3 硬约束

候选硬约束：

```text
数据有效性和可交易性
预算平衡
gross/net/leverage
单票绝对上限
不可买入/不可卖空清单
最小现金或保证金
借券可得性
硬流动性参与率
法规和账户限制
极端压力损失上限
```

硬约束不得进入自动 relaxation。

### 12.4 软约束和风险预算

候选软约束：

- 行业相对基准偏离；
- 风格暴露目标区间；
- Beta 中性容差；
- 跟踪误差目标；
- 换手目标；
- 目标持仓数量的凸替代；
- 因子暴露变化速度；
- 组合与基准或 anchor 的距离。

每条软约束必须定义：

```text
normal_bound
maximum_relaxed_bound
penalty
relaxation_priority
approval_scope
```

### 12.5 控制单一风格极端化

可同时使用四层机制：

1. 因子暴露上下界；
2. 因子风险贡献上限；
3. 战术偏离预算；
4. 压力情景损失上限。

仅约束暴露可能不足，因为因子波动会变化。建议风险贡献约束至少作为事后硬审计：

\[
RC_k
=\frac{g_k(Fg)_k}{g^\top Fg}
\]

其中 \(g=B^\top w\)。

### 12.6 防止“模型坍塌”

如果一个因子的预期收益远高于其他信号，标准均值方差优化自然会把组合推向该因子。这不是数值坍塌，而是输入模型和风险价格共同决定的角点解。

应通过以下方式判断是否接受：

- 预测是否经过不确定性 shrinkage；
- 因子收益是否被重复计入；
- 风险模型是否包含该因子；
- 因子风险是否在预算内；
- 边际收益是否覆盖边际风险和成本；
- 压力情景是否可承受；
- 解对输入微小扰动是否稳定。

加入输入敏感性测试：若 \(\mu\)、\(F\) 或约束边界变化很小就导致持仓完全翻转，应降低预测强度、提高稳定性惩罚或扩大模型不确定性，而不是直接采用角点解。

### 12.7 绝对收益模式

典型约束：

```text
net exposure near zero or within approved band
gross exposure cap
market beta neutral band
industry exposure band
style exposure targets
long/short single-name bounds
borrow and short cost constraints
```

### 12.8 指数增强模式

令主动权重 \(x=w-w_b\)，优化：

\[
\max_x
\quad
\alpha^\top x
-\frac{\lambda}{2}x^\top\Sigma x
-C(x-x_0)
\]

主要约束：

- \(\sum_i x_i=0\)；
- 跟踪误差；
- 行业和风格相对暴露；
- 主动单票权重；
- 成分外权重；
- 换手、流动性和容量。

### 12.9 long-only 风险溢价模式

允许主动持有因子，但必须将其声明为目标暴露，而非中性化后残留：

```text
core factor target
tactical factor band
factor risk budget
single-name/industry/liquidity limits
cash and turnover policy
```

---

## 13. 可行性、松弛与回退

### 13.1 求解前检查

- 输入矩阵维度和标签一致；
- 所有权重资产均有风险数据；
- 协方差 PSD；
- 上下界基本可行；
- 旧持仓中的冻结资产被正确处理；
- 最低/最高权重之和与预算一致；
- benchmark 和 universe 对齐；
- 单位、频率和 horizon 一致。

### 13.2 分层求解

```text
Level 0  完整目标，正常软约束
Level 1  放松最低优先级软约束
Level 2  放松到预批准最大边界
Level 3  回退到 anchor，执行必要风险压缩
Level 4  无法满足硬约束时转现金或 DATA/MODEL BLOCKED
```

每次放松必须写入 `relaxation_events`，包含约束、原边界、新边界、原因和影响。

### 13.3 anchor 组合

可配置：

- 上一期合法持仓；
- 指数基准；
- 长期核心风险溢价组合；
- 低风险现金组合；
- 账户专用人工批准组合。

回退不是简单返回求解器最后一次迭代值。

### 13.4 解后独立复核

使用与优化器不同的代码路径重新计算：

- 权重和；
- gross/net；
- 约束违反；
- 因子暴露；
- 总风险和跟踪误差；
- 风险贡献；
- 交易成本和参与率；
- 压力损失；
- 与输入 universe 的一致性。

只有独立复核通过，状态才可为 `OPTIMAL` 或 `SOFT_RELAXED`。

---

## 14. 风险衡量体系

### 14.1 暴露指标

- 市场 Beta；
- 行业主动权重；
- 风格标准化暴露；
- 自定义因子暴露；
- gross/net；
- long/short 两侧暴露；
- 基准相对暴露。

### 14.2 风险指标

- 预测年化波动；
- 跟踪误差；
- factor/common/specific risk；
- 各因子边际风险和风险贡献；
- VaR/CVaR，仅作为补充；
- 最大风格压力损失；
- 流动性调整风险；
- 多空 squeeze 和 borrow stress；
- 相关性上升压力。

### 14.3 集中度指标

- 最大单票和前 N 大权重；
- Herfindahl 指数；
- 有效持仓数；
- 行业集中度；
- 因子风险贡献集中度；
- Alpha 来源集中度；
- PnL 来源集中度。

### 14.4 动态指标

- 暴露变化速度；
- 因子风险预算使用率；
- 约束命中频率；
- soft relaxation 频率；
- 预测风险/实现风险比；
- 模型残差相关性；
- 组合对输入扰动的稳定性；
- 回撤持续时间和恢复时间。

---

## 15. 收益与风险归因

事后组合收益拆分：

\[
r_p
=r_{market}
+r_{industry}
+r_{core\ factor}
+r_{timing}
+r_{specific\ alpha}
+r_{unexplained}
-cost
\]

最低归因输出：

```text
total_return
market_contribution
industry_contribution
core_factor_contribution
tactical_factor_contribution
specific_alpha_contribution
specific_residual
transaction_cost
borrow_cost
implementation_shortfall
```

择时收益必须基于实际随时间变化的目标暴露计算，不能通过静态回归后人为指定。

同时做预测—实现对照：

- 预期因子收益 vs 实现因子收益；
- 预期 specific alpha vs 实现残差收益；
- 预测风险 vs 实现风险；
- 预期成本 vs 实现成本；
- 优化目标贡献 vs 实际 PnL 贡献。

这用于回答“赚的是风格的钱会怎么样”：如果主要收益来自风格，应如实归入 `core_factor` 或 `tactical_factor`，并根据对应风险预算评价，而不是认定模型无效。

---

## 16. 运行工作流

```text
1. Load Frozen Inputs
2. Validate PIT and Contracts
3. Build/Load Risk Snapshot
4. Compose Expected Returns
5. Determine Factor Targets
6. Pre-solve Feasibility Check
7. Optimize
8. Independent Post-solve Audit
9. Stress Test
10. Publish Immutable Decision Bundle
11. short-alpha-admission Independent Review
12. Paper Execution and Attribution
```

建议 CLI：

```text
fpe validate-inputs --run-spec ...
fpe build-risk-model --as-of ...
fpe allocate-factors --policy ...
fpe optimize --run-spec ...
fpe audit-solution --run-id ...
fpe attribute --portfolio ... --date-range ...
fpe replay --run-id ...
```

CLI 名称仅是目标设计，不代表当前存在。

---

## 17. 产物与审计

每次运行生成不可变目录：

```text
runs/{run_id}/
  manifest.json
  input/
    universe.parquet
    alpha_forecast.parquet
    factor_exposure.parquet
    factor_target.parquet
    current_portfolio.parquet
    policy.yaml
  risk/
    factor_covariance.parquet
    specific_risk.parquet
    diagnostics.json
  output/
    target_weights.parquet
    trades.parquet
    expected_return_breakdown.parquet
    risk_report.json
    constraint_report.json
    stress_report.json
  solver/
    solver_metadata.json
    relaxation_events.jsonl
  review/
    decision_summary.md
```

manifest 至少记录：

- 所有输入哈希；
- Git commit 和工作树状态；
- Python、数值库和求解器版本；
- 随机种子；
- 策略、因子、风险模型和 policy 版本；
- 决策时间、known-at 截止时间；
- 运行状态和 fallback 状态。

---

## 18. API 与项目连接

### 18.1 上游研究输入接口

第一阶段优先文件合同，避免运行时强耦合：

```python
validate_alpha_snapshot(path) -> ValidationReport
register_factor_passport(path) -> FactorRegistrationResult
import_research_evidence(bundle) -> EvidenceReference
```

### 18.2 核心公开接口

```python
build_risk_snapshot(inputs, config) -> RiskModelSnapshot
compose_expected_returns(inputs, config) -> ExpectedReturnSnapshot
allocate_factor_targets(inputs, policy) -> FactorTargetSnapshot
optimize_portfolio(inputs, policy) -> OptimizationResult
audit_solution(result, inputs, policy) -> AuditReport
attribute_portfolio(inputs, holdings, returns) -> AttributionReport
```

### 18.3 提供给 `short-alpha-admission`

输出冻结 decision bundle，而不是允许 short 直接调用内部求解器对象。short 只需要：

- 验证合同版本和哈希；
- 读取目标权重和交易建议；
- 独立检查风险上限；
- 记录批准、拒绝或 NO_DECISION；
- 在 paper 中模拟执行；
- 把真实执行和 PnL 回传用于归因。

---

## 19. 测试策略

### 19.1 单元测试

- PIT 成熟日；
- 暴露标准化；
- 因子收益回归；
- PSD 修复；
- 风险贡献；
- 成本函数；
- 每一类约束；
- soft relaxation；
- fallback；
- 归因恒等式。

### 19.2 性质测试

- 权重和、gross/net 恒等式；
- 协方差对称和半正定；
- 提高风险厌恶不应系统性提高预测风险；
- 提高成本惩罚不应系统性提高换手；
- 收紧因子上限不应得到更高因子暴露；
- 相同输入应产生确定性结果；
- 硬约束永不因 relaxation 被突破。

### 19.3 合成场景测试

必须构造：

1. 单个因子预期收益极高；
2. 所有 Alpha 都指向同一风格；
3. 风格协方差突然上升；
4. universe 大量资产停牌；
5. 多空借券侧突然不可用；
6. 旧持仓无法卖出；
7. 所有软约束互相冲突；
8. 协方差奇异；
9. Alpha 全部为零；
10. 预测输入含 NaN、重复资产或单位错误。

### 19.4 回测正确性测试

- 所有 forward return 有成熟日；
- 成分、行业、财务数据均为 PIT；
- 调仓信号与成交时间严格分开；
- 停牌、涨跌停和退市不会使用事后信息；
- benchmark 成分和权重按历史版本读取；
- 成本和容量使用当时可知数据。

### 19.5 集成与回归测试

- 固定小型风险模型 fixture；
- 固定绝对收益、指数增强和 long-only 三类 golden case；
- 求解器跨版本容差测试；
- 与独立风险计算器对照；
- 与 `short-alpha-admission` 文件合同测试；
- 完整 replay 和产物哈希测试。

### 19.6 数值稳定测试

- 条件数恶化；
- 输入缩放；
- 资产顺序置换；
- 预期收益微扰；
- 边界微扰；
- 不同求解器交叉验证；
- 大规模 universe 性能和内存。

---

## 20. 监控和运行指标

### 20.1 数据健康

- universe 覆盖率；
- 暴露缺失率；
- known-at 违规数；
- 数据新鲜度；
- source release 变化；
- 异常值比例。

### 20.2 模型健康

- IC 和校准斜率；
- 风险预测偏差；
- 因子收益异常；
- 协方差条件数；
- PSD 修复幅度；
- 特异残差相关性；
- 模型漂移。

### 20.3 组合健康

- 目标和实际暴露；
- 因子风险预算使用率；
- 约束命中和放松次数；
- 换手、冲击和容量；
- 持仓与 anchor 距离；
- 解对输入的敏感性；
- 单一收益来源集中度。

### 20.4 运行健康

- 求解耗时；
- solver 状态；
- fallback 次数；
- replay 一致性；
- 产物完整性；
- short 侧独立复核拒绝率。

---

## 21. 实施阶段

### Phase 0：独立项目骨架与合同

目标：不做复杂模型，先建立稳定边界。

- 创建独立仓库；
- 冻结核心术语和数据合同；
- 建立 manifest、run bundle 和 replay；
- 实现输入校验和独立解后审计框架；
- 建立 CI、类型检查、格式和测试基线；
- 定义与两个已有项目的文件边界。

完成标准：给定手工风险矩阵和 Alpha，可以运行一个可重放的最小优化案例。

### Phase 1：风险模型 MVP

- 市场、行业和首批风格因子；
- PIT 暴露；
- 滞后暴露因子收益回归；
- EWMA/shrinkage 因子协方差；
- 特异风险；
- 风险预测和 bias test；
- 风险快照版本化。

完成标准：风险模型通过合成、历史和独立计算对照，且能解释实际组合主要共同风险。

### Phase 2：凸优化器 MVP

- long-only 与指数增强；
- 风险、换手、成本目标；
- 行业和风格暴露；
- 硬/软约束；
- relaxation 和 anchor fallback；
- 解后独立审计。

完成标准：所有硬约束场景和不可行场景均有确定性结果。

### Phase 3：因子配置与绝对收益

- core factor portfolio；
- bounded tactical timing；
- long-short gross/net/Beta；
- 借券与 short cost；
- 因子风险预算；
- 压力状态和相关性上升场景。

完成标准：能分别运行 long-only 风险溢价、指数增强和市场中性三种政策。

### Phase 4：归因和治理集成

- core/timing/specific Alpha 归因；
- 与 `analysis_v2` 冻结研究产物连接；
- 与 `short-alpha-admission` decision bundle 合同；
- shadow 和 paper；
- 日常监控和审计报告。

完成标准：从冻结研究输入到 paper PnL 归因全链路可重放。

### Phase 5：生产候选

- 长期 shadow；
- 多市场状态验证；
- 故障演练；
- 容量和延迟测试；
- 模型和 policy 变更审批；
- 运维手册和回滚方案。

本阶段完成也只代表生产候选，不自动授权实盘交易。

---

## 22. MVP 范围建议

为避免一开始构建过度复杂的系统，第一版只支持：

- 日频 A 股 long-only；
- 一个基准增强模式和一个绝对权重模式；
- 市场、行业、规模、动量、波动、流动性、价值、质量首批风险因子；
- 二次风险、线性/二次换手成本；
- 单票、行业、风格、换手、跟踪误差和流动性约束；
- core factor target，不启用自动 timing；
- 上一期合法持仓和基准两种 anchor；
- 文件合同和离线运行；
- paper-only。

第一版明确不做：

- 高频或日内；
- 非凸整数持仓数优化；
- 在线学习；
- 自动因子发现；
- 衍生品和跨币种；
- 自动实盘下单；
- 无人工审批的因子择时。

因子择时应在基础风险模型和静态配置稳定后再上线。

---

## 23. 验收标准

### 23.1 正确性

- 无已知未来信息泄漏；
- 硬约束零违规；
- 风险和归因恒等式在容差内闭合；
- 相同输入完全可重放；
- 所有时间、单位和 horizon 有明确合同。

### 23.2 稳定性

- 奇异协方差、缺失输入和不可行约束都有明确状态；
- 不返回未通过解后审计的持仓；
- 输入小扰动不会导致无解释的大规模翻仓，或会触发稳定性告警；
- fallback 经自动化测试；
- 硬风险在所有 relaxation 层保持不变。

### 23.3 可解释性

- 每个目标持仓能追溯到 Alpha、因子目标、风险和成本；
- 能区分风格收益、择时收益和 specific alpha；
- 所有约束松弛有原因；
- 能解释为什么没有选择高预测收益资产。

### 23.4 工程性

- 核心合同版本化；
- 无工作树内部路径依赖；
- 核心模块有单元、性质、合成和 golden tests；
- 输出可由 `short-alpha-admission` 独立验证；
- 研究版本和运行版本严格分离。

---

## 24. 已确定的架构决策

1. 创建独立新项目，不在两个已有项目中直接重构组合内核。
2. `analysis_v2` 作为研究组件和证据来源，不作为运行时内部依赖树。
3. `short-alpha-admission` 继续负责准入、paper、证据和独立治理。
4. 新项目第一阶段保持凸优化，不用不连续持仓数量约束。
5. 收益模型强制区分 core premium、tactical timing 和 specific alpha。
6. 风险模型允许纳入与 Alpha 重叠的系统性因子。
7. 因子择时必须是长期核心附近的有界偏离。
8. 硬约束不可自动放松；软约束使用预批准的最大边界和顺序。
9. 所有求解结果必须经过独立解后审计。
10. 系统保证的是受控失败和可审计退化，不承诺所有市场环境盈利。

---

## 25. 后续需要单独决策的问题

这些问题不阻塞架构设计，但在创建新项目后需要形成 ADR：

1. 首批支持日频 A 股，还是同时支持多空；
2. 风险模型自主实现还是接入商业风险模型作对照；
3. 首选求解器及商业许可要求；
4. 文件合同使用 Parquet/JSON 还是增加 Arrow/数据库接口；
5. 因子暴露标准采用全市场、基准内还是策略 universe；
6. 风险预算以绝对波动、方差贡献还是压力损失为主；
7. core premium 的审批和更新周期；
8. tactical timing 的首批因子和最大偏离；
9. Alpha 预测统一单位和持有期限；
10. 多账户共享风险模型但使用不同 policy 的版本治理方式。

---

## 26. 最终原则

这个系统的目标不是把组合约束成接近指数，也不是追求完全没有风格暴露。真正目标是：

> 明确知道自己在赌什么、赌多少、为什么值得赌，以及赌错以后系统如何生存。

如果长期收益主要来自小盘、动量、低波或其他风险溢价，可以主动持有；如果希望进行阶段性因子择时，也可以适度放宽对应目标。前提是这些风险被显式注册、独立定价、限制幅度、接受压力测试，并在归因中如实呈现。

最终组合可以集中，但不能无意识集中；可以放松约束，但不能无边界放松；可以承担风格风险，但不能把风格收益误称为 pure alpha；可以使用模型，但必须在模型失效时拥有确定的安全出口。
