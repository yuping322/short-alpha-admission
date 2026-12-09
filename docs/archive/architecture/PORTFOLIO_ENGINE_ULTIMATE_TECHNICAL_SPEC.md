> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# 组合决策与策略准入系统：终极技术规格

## 文档状态

| 项目 | 内容 |
|---|---|
| 文档性质 | 独立组合优化项目与 `short-alpha-admission` 集成的最终实施基线 |
| 目标项目名 | `factor-portfolio-engine`，简称 `FPE` |
| 文档版本 | `1.0` |
| 编写日期 | 2026-09-02 |
| 当前状态 | 目标设计；新项目尚未创建，接口尚未实现 |
| 第一使用范围 | A 股日频、Paper-only、文件合同、离线运行 |
| 设计目标 | 可解释、可约束、可回退、可重放；不承诺任何市场环境盈利 |

本文统一以下三条设计线：

- 因子风险模型和股票级组合优化；
- 当前项目的角色化准入、Portfolio Release 和 Paper 改造；
- 在不修改当前项目时输出 `admission_config/1.1` 的近期兼容路径。

本文中的 `MUST`、`MUST NOT`、`SHOULD` 和 `MAY` 分别表示必须、禁止、建议和可选。

---

## 1. 最终架构决策

1. 只创建一个新项目 `factor-portfolio-engine`，不再创建并行的策略权重优化项目。
2. 新项目支持两种互斥决策模式：
   - `STRATEGY_BUDGET`：优化策略版本选择和静态策略预算；
   - `STOCK_TARGET`：在因子、风险、成本和交易约束下直接优化股票目标。
3. 每个 Portfolio Release 必须声明 `decision_level`，接收方不得自行推断。
4. `short-alpha-admission` 继续负责策略准入、冻结、独立复核、Paper 执行、证据和人工审批，不包含数值优化器。
5. `analysis_v2` 只作为研究和证据来源；运行时不得导入其工作树内部模块。
6. 项目间只通过版本化、带哈希、不可变的文件合同连接。API 只能作为传输层，不能改变合同语义。
7. 策略分类使用多轴标签，不把 Alpha、Hedge、Overlay、Timing 强制视为四个互斥类别。
8. 角色必须先声明经济逻辑，再通过冻结 OOS 证据取得资格；不得看完结果后重新挑选角色。
9. 优化目标同时考虑稳健收益、普通风险、尾部风险、成本、容量、换手、稳定性和集中度。
10. 角色不是人为奖励分，而是通过估计方法、依赖关系、风险预算和准入约束进入优化。
11. 第一阶段核心求解保持凸。Family 版本互斥通过外层有限枚举或预注册竞赛解决。
12. 硬约束永不自动放松；软约束只能按预批准顺序和最大边界放松。
13. 成功结果必须通过与求解器不同代码路径的独立解后审计。
14. 无法形成可信结果时输出明确失败状态或安全 anchor，不输出非法权重向量。
15. 配置兼容输出是过渡接口，不等价于股票级最终组合引擎。
16. `STOCK_TARGET` 首版固定采用 `TARGET_DRIVEN`：因子层决定目标暴露，股票层只使用 specific alpha 实现目标；禁止再把同一份 `B·π` 写入股票预期收益。
17. A 股做空能力按“股指期货对冲优先、个股融券后置”建设；个股融券不是首版前提。
18. 风险贡献目标不得直接作为首版非凸硬约束；使用凸风险边界和有界外层修复。

---

## 2. 系统目标与非目标

系统接收冻结的策略、Alpha、因子和风险证据，回答：

1. 哪些策略或收益来源有资格进入候选集；
2. 组合预计赚什么钱，收益来自风险溢价、择时还是残差 Alpha；
3. 组合承担哪些市场、行业、风格、流动性和模型风险；
4. 收益能否覆盖成本、换手、容量折扣和预测不确定性；
5. 策略之间是重复、互补、保护还是依赖关系；
6. 应分配多少策略预算或股票权重；
7. 压力环境和输入扰动下是否仍可承受；
8. 数据、模型、约束或求解器异常时如何确定性退化；
9. 事前预测与 Paper 实现的偏差来自哪里。

系统不以“最漂亮回测”为目标。最终目标是：

> 在可承受的损失、成本和运行复杂度下，把有限风险预算分配给证据最可靠、组合价值最高的来源。

第一阶段不负责原始行情下载、大规模因子挖掘、Broker 实盘路由、在线调参或无审批改变风险预算。

---

## 3. 项目边界与责任

### 3.1 `analysis_v2`

负责因子研究、IC 和分层回测、FDR/PBO、purged walk-forward、研究阶段成本容量分析，以及冻结研究证据。

不负责生产组合状态、Portfolio Release、日常 Paper 或策略审批。

现有代码的复用边界必须以实际仓库清点为准。当前可评估移植的是
`analysis_v2/backtesting/optimization.py`、`risk_decomp.py`、
`risk_stress_test.py` 和 `factor_timing.py` 中的算法与测试思想；当前仓库并不存在
`analysis_v2/backtesting/portfolio/` 这一已模块化生产目录。因此复用方式是“审阅后移植或重写，
并用 golden test 对照”，不得把尚不存在的模块当作现成依赖。

### 3.2 `factor-portfolio-engine`

负责：

- 校验冻结输入和角色证据合同；
- 估计策略层或股票层稳健预期收益；
- 构建或载入 PIT 风险模型；
- 生成长期因子目标和有界战术偏离；
- 求解策略预算或股票目标；
- 独立审计、压力测试和输入敏感性分析；
- 发布不可变 Portfolio Release、optimizer receipt 和归因快照。

不负责策略准入终审、人工审批替代、Broker 下单或根据短期盈亏在线改模型。

### 3.3 `short-alpha-admission`

负责：

- 策略卡、插件和数据快照冻结；
- PIT、known-at、执行、成本和证据门禁；
- Strategy Release 发布；
- Portfolio Release 合同、版本、时间和哈希校验；
- 独立风险复核、fail-closed 和人工审批；
- Paper book、订单、成交、持仓和资金会计；
- 事前、目标、可行、成交和事后偏差 Review。

不负责在内部寻找最优策略权重、估计因子风险模型或求解股票组合。

### 3.4 连接原则

```text
analysis_v2
  └─ ResearchEvidence / AlphaForecast / FactorDefinition
                    │
                    ▼
factor-portfolio-engine
  └─ RoleEvidence / RiskSnapshot / PortfolioRelease
                    │
                    ▼
short-alpha-admission
  └─ Independent Review / Paper / RealizedFeedback
                    │
                    └──────────────► FPE Attribution
```

禁止修改 `sys.path`、引用另一项目工作树内部包、共享无快照的可变表，或从文件名推断版本和语义。

---

## 4. 统一策略分类模型

Alpha 和 Hedge 描述经济作用；Overlay 和 Timing 描述实现形式。它们不是同一维度。因此采用三个正交维度。

### 4.1 经济功能 `economic_functions`

允许多选：

| 枚举 | 通俗含义 | 主要证据 |
|---|---|---|
| `RETURN` | 主要负责赚钱 | 成本后 OOS 收益及其保守下界 |
| `PROTECTION` | 主要负责压力期少亏 | 对冻结参考组合的压力损失改善 |
| `DIVERSIFICATION` | 主要负责减少同涨同跌 | 稳定的边际风险或集中度下降 |
| `EXECUTION` | 主要负责更容易成交、更少损耗 | 换手、冲击、拒单和 fill 改善 |

现金、基准和 anchor 是组合构件，不登记为策略经济功能。

### 4.2 实现形式 `implementation_form`

单选：

| 枚举 | 含义 |
|---|---|
| `STANDALONE` | 独立生成完整持仓或收益序列 |
| `OVERLAY` | 修改冻结 base 的信号、权重、风险或执行 |
| `TIMING` | 根据状态有界改变 base 或因子目标 |

### 4.3 收益来源 `return_sources`

允许多选：

| 枚举 | 含义 |
|---|---|
| `CORE_PREMIUM` | 长期批准的风险溢价 |
| `TACTICAL_FACTOR` | 状态相关的有界因子偏离 |
| `SPECIFIC_ALPHA` | 风险因子无法解释的残差预测 |
| `NONE_EXPECTED` | 允许负 carry 的保护或执行模块 |

### 4.4 示例

```yaml
strategy_id: regime_gate_v3
economic_functions: [RETURN, PROTECTION]
implementation_form: TIMING
return_sources: [TACTICAL_FACTOR]
dependencies:
  base_strategy_release_id: sr_micro_cap_v2_20260902
```

---

## 5. 角色生命周期

每个 Strategy Release 保存：

```text
intended_roles   在评价样本解封前声明的经济假设
qualified_roles  冻结 validation/lockbox 通过后的可用资格
realized_roles   Paper/forward 期间观察到的实际作用
```

规则：

1. `intended_roles` 必须在评价样本解封前写入策略卡并哈希。
2. `qualified_roles` 只能由预注册测试生成，必须保存失败项和不确定性。
3. 优化器只能依赖 `qualified_roles` 分配受角色约束的预算。
4. `realized_roles` 只用于监控、再审和归因，不能回写旧 Release。
5. Hedge 和 Diversifier 必须绑定 `reference_portfolio_id`。
6. Overlay 和 Timing 必须绑定明确的 base 版本；base 改变后重新评价。
7. 连续真实偏离触发降权、暂停或再审，而不是重写历史角色。

禁止看完全部回测后挑最容易通过的角色、把低相关亏损策略自动改称 Hedge，或回看状态后重新定义 Timing。

---

## 6. 状态模型

使用三个正交状态：

```text
eligibility_state = ELIGIBLE | INELIGIBLE | DATA_BLOCKED | MODEL_BLOCKED
selection_state   = SELECTED | UNSELECTED
execution_state   = ACTIVE | SHADOW_OBSERVATION | INVENTORY_ONLY | PAUSED | SUPERSEDED
```

单策略资格与本期未被选择是两回事。`UNSELECTED` 不表示策略失效；`ELIGIBLE` 也不自动获得资金。

---

## 7. 两种决策模式

### 7.1 `STRATEGY_BUDGET`

适用于当前项目兼容和多个冻结策略的定期预算。权重在 Portfolio Release 有效期内固定，策略每日自行生成股票。

决策变量：

\[
q=(q_1,\ldots,q_m)
\]

输出策略版本、静态 allocation、0 权重候选、family 互斥、事前收益风险、容量和当前项目兼容 profile。

### 7.2 `STOCK_TARGET`

适用于已有 PIT 股票 Alpha、完整风险模型并需要统一控制行业、风格、Beta、跟踪误差和成本的场景。

决策变量：

\[
w=(w_1,\ldots,w_n)
\]

输出股票目标、交易差额、因子暴露、收益来源、风险、压力、成本和约束报告。

### 7.3 禁止混用

| `decision_level` | SAA 是否调用策略 builder | SAA 是否重新优化股票 |
|---|---:|---:|
| `STRATEGY_BUDGET` | 是 | 只做确定性的组合约束投影 |
| `STOCK_TARGET` | 否 | 否；只做独立复核和执行可行性处理 |

同一 Portfolio Release 不得同时携带两个具有约束力的决策层。

---

## 8. 核心数据合同

所有合同至少包含：

```yaml
schema_version: <contract>/<major>.<minor>
created_at: <UTC ISO-8601>
known_at_cutoff: <UTC ISO-8601>
producer:
  project: <name>
  version: <version>
  git_commit: <sha>
input_hashes: {}
content_sha256: <sha256>
```

Major 版本不兼容；Minor 版本只允许增加可忽略字段。

### 8.1 `StrategyRelease/1.0`

必须包含：

- 身份：release、strategy/version、family、mutually-exclusive group；
- 冻结：参数、策略卡、插件和数据快照哈希；
- 时间：history cutoff、research/validation/lockbox、first eligible decision；
- 资格：eligibility state、receipt 和 trial census；
- 语义：三轴角色、base dependency、频率、持有期、decision time、entry model；
- 序列：完整交易日 standalone return、active flag、daily holdings、turnover、capacity、fill 和 factor exposure；
- 边界：策略、单票、行业、容量、参与率和已知限制。

### 8.2 `RoleEvidence/1.0`

```yaml
strategy_release_id: sr_xxx
reference_portfolio_id: rp_xxx
intended_roles: [RETURN, DIVERSIFICATION]
qualified_roles: [RETURN]
tests:
  - test_id: alpha_oos_lcb
    metric: annualized_net_return_lcb
    estimate: 0.041
    threshold: 0.0
    status: PASS
    sample_definition_hash: abc
uncertainty:
  method: stationary_bootstrap
  confidence_level: 0.95
multiple_testing:
  trial_count: 38
  adjustment: BH_FDR
decision: QUALIFIED_WITH_LIMITS
limits:
  max_role_budget: 0.08
```

### 8.3 `FactorPassport/1.0`

每个进入预测、风险或 Timing 的因子必须注册因子护照：

```text
factor_id / version / owner
economic_hypothesis / expected_direction
calculation_formula / source_fields
known_at_rule / publication_lag
universe / frequency / horizon
outlier / standardization / neutralization
usage = ALPHA | RISK | CORE_PREMIUM | TIMING | ATTRIBUTION
allowed_timing_models / timing_budget
capacity_and_crowding_assumptions
failure_modes / invalidation_rules
research_evidence_hash / approval_state
```

生命周期为 `RESEARCH -> REGISTERED -> APPROVED -> DEPRECATED`。只有 `APPROVED` 版本可进入正式 Policy；废弃版本仍必须可 replay。

### 8.4 市场与模型合同

```text
UniverseSnapshot/1.0
FactorPremiumSnapshot/1.0
AlphaForecastSnapshot/1.0
FactorExposureSnapshot/1.0
RiskModelSnapshot/1.0
PortfolioState/1.0
FactorTargetSnapshot/1.0
PortfolioPolicy/1.0
```

Universe 必须保存资产、成员资格、基准权重、行业、上市状态、ST/停牌/涨跌停、
买卖能力、流动性、known-at 和排除原因；期货还必须保存合约乘数、标的指数、到期日、
保证金率、涨跌停、主力/次主力状态和最后交易日。

`FactorPremiumSnapshot` 以 `factor_id` 为键，只保存因子级收益观点：

```yaml
factor_id: size
pi_core: 0.024
delta_pi_timing: -0.006
confidence: 0.63
standard_error: 0.011
return_measure: SIMPLE
horizon_sessions: 252
annualization: 252
known_at: 2026-09-02T07:00:00Z
available_for_decision_at: 2026-09-02T07:30:00Z
```

`AlphaForecastSnapshot` 以 `asset_id` 为键，只保存股票特异 Alpha，不得预先展开或夹带
`B·pi_core`、`B·delta_pi_timing`。每行必须包含：

```yaml
asset_id: 600000.SH
specific_alpha: 0.031
standard_error: 0.014
return_measure: SIMPLE       # SIMPLE | LOG
horizon_sessions: 20
annualization: NONE          # NONE | 252
cost_basis: GROSS            # GROSS | NET；本次调仓成本固定为 GROSS
price_basis: TOTAL_RETURN_ADJ
currency: CNY
unit_scale: DECIMAL_RETURN
known_at: 2026-09-02T07:00:00Z
available_for_decision_at: 2026-09-02T07:30:00Z
```

Risk snapshot 必须保存资产和因子顺序以及稀疏/分块的 `B/F/D`，不得把大股票池的稠密
资产协方差作为生产合同。必须同时保存：

```text
decision_at
exposure_known_at
factor_returns_estimated_through
factor_covariance_known_at
specific_risk_estimated_through
available_for_decision_at
```

以上时间均不得晚于 `decision_at`；`F` 和 `D` 的估计窗口也受 known-at 与成熟日约束。
稠密 `Sigma` 只允许存在于小型测试夹具和审计对照中。

`PortfolioState` 除权重和现金外，必须按资产保存 `total_quantity`、`sellable_quantity`、
`bought_today_quantity`、冻结原因和 settlement date。A 股现货 T+1 下，当日买入数量不得被同日卖出；
优化器和可行性投影都只能使用可卖数量，不能仅凭总持仓推断可交易空间。

Factor target 必须分别保存长期 core、Timing 偏离、最终目标、容许区间、风险预算、置信度和生成证据。
它是 `FactorPremiumSnapshot + factor policy + risk snapshot` 的派生产物，必须引用三者哈希，不允许被
另一个上游系统独立手填成第二份因子观点。

Policy 必须保存目标函数系数及单位、硬约束、软约束及放松顺序、role/factor/family budgets、成本容量、anchor、fallback、solver 和人工批准范围。

### 8.5 `PortfolioRelease/1.0`

```yaml
schema_version: portfolio_release/1.0
portfolio_release_id: pr_20260902_001
decision_level: STRATEGY_BUDGET
optimizer_version: 0.1.0
created_at: 2026-09-02T08:00:00Z
trained_through: 2026-08-31
valid_from: 2026-09-03
valid_until: 2026-10-02
next_review_date: 2026-09-30
rebalance_cadence: MONTHLY
policy_hash: abc
input_manifest_hash: def
solve_quality: OPTIMAL
feasibility_path: BASE
gate_decision: ACCEPTABLE
block_reason: NONE
post_solve_audit_status: PASS
selection: []
expected_metrics: {}
constraints: {}
optimizer_receipt_hash: ghi
broker_live_eligible: false
```

`selection` 必须包含所有候选，包括 0 权重和未选原因。

### 8.6 `RealizedFeedback/1.0`

由 SAA 回传 target、feasible、orders、fills、actual holdings、PnL、constraint loss、slippage、fill loss、cash due to constraints 和数据质量事件。

---

## 9. 准入与角色资格

### 9.1 共同硬条件

- PIT、known-at 和 forward-return 成熟日正确；
- strategy/version、参数、策略卡、插件和数据可哈希重放；
- research、validation、lockbox 独立，样本量按策略频率定义；
- 成本、成交、参与率、容量和退出模型明确；
- trial census 完整；
- 无硬风险预算违规；
- 输出完整交易日历收益，失败和非活跃日不被选择性删除。

当前组合权重、add-one、leave-one-out 和组合相关性不得作为单策略共同硬门槛。

### 9.2 `RETURN`

- validation 和 lockbox 成本后收益保守下界为正；
- 回撤、尾损和恢复时间在批准范围内；
- 对参数、起止日、成本和样本扰动不过度敏感；
- 收益不由少量异常日或不可成交股票贡献；
- 容量下收益仍覆盖成本。

### 9.3 `PROTECTION`

不要求长期 standalone 正收益，但压力期必须预先定义；对冻结参考组合的 CVaR、回撤或压力损失有稳定改善；平时负 carry 有上限；保护不能来自未来状态识别。

\[
ProtectionBenefit=CVaR_{base}-CVaR_{base+candidate}
\]

### 9.4 `DIVERSIFICATION`

- 对多个预注册参考组合计算边际风险；
- 完整交易日、下跌日和压力相关性均可用；
- 加入后方差、CVaR、因子风险或 PnL 来源集中至少一项稳定改善；
- 改善不能来自大量零持仓或缺失收益处理；
- 负 carry 和容量成本可接受。

相关性只是输入，不是最终资格判据。

### 9.5 `EXECUTION` Overlay

必须对同一冻结 base 比较 `base` 与 `base+overlay`。至少改善换手、冲击、fill、拒单、资金利用率、跟踪误差或尾损之一，同时不产生不可接受收益损失。

Overlay 修改股票或权重后必须发布为新的派生策略版本。

### 9.6 `TIMING`

必须冻结完整 base+gate，与同一 ungated base 配对评价；使用 mature-at；限制最大偏离、最短持有期、hysteresis 和换手；生产中不得搜索新窗口、阈值或因子集合。

---

## 10. 预期收益与因子目标的唯一来源

### 10.1 `STOCK_TARGET`：首版只允许 Target-driven

系统先在因子层使用 `FactorPremiumSnapshot` 决定批准的目标暴露：

\[
g^{core}=\arg\max_{g\in\mathcal G}
\left((\pi^{core})^Tg-\frac{\lambda_f}{2}g^TFg-\eta_f K_f(g)\right)
\]

\[
g_t^{target}=g^{core}+c_t\odot\Delta g_t,
\qquad |\Delta g_{t,k}|\le b_k^{timing}
\]

随后股票层使用 `AlphaForecastSnapshot` 的特异 Alpha，在风险、成本与交易约束下实现该目标。
股票层收益向量定义为：

\[
\mu_t^{stock}=\alpha_t^{specific}
\]

股票优化器通过 `B_t^T w` 与 `g_t^{target}` 的偏离约束或惩罚实现因子观点，**不得**再次加入
`B_t pi_core` 或 `B_t delta_pi_timing`。否则同一长期溢价会既提高资产预期收益，又拉高目标暴露，
形成双重计算。

Policy 必须固定：

```yaml
factor_policy_mode: TARGET_DRIVEN
factor_return_in_stock_mu: false
```

若未来增加 `RETURN_DRIVEN`，它必须与 `TARGET_DRIVEN` 互斥：届时允许把因子观点展开到资产收益，
但必须关闭有方向性的 factor target，只保留中性风险边界。首版不得提供运行时开关。

### 10.2 `STRATEGY_BUDGET`：策略收益驱动

策略层：

\[
\hat\mu_j^{robust}=\hat\mu_j-\kappa_j\hat\sigma_{\mu_j}-capacity\_discount_j-search\_penalty_j
\]

上式只适用于 `COMPONENT_SHRINK`。若 Policy 选择 `ELLIPSOIDAL_SOC`，策略收益只先扣容量和搜索折扣，
相关预测不确定性统一由 §10.3 的 SOC 项进入目标。

核心风险溢价使用经济先验、跨时期证据、shrinkage、估计误差、拥挤和容量修正，更新慢且需审批。

`STRATEGY_BUDGET` 直接使用冻结策略的成本后收益序列与稳健收益预测；它通常不设置有方向性的
`FactorTargetSnapshot`，只通过暴露区间、压力损失和集中度限制控制风险，避免把策略历史收益与
同一因子溢价再次相加。

### 10.3 时间、成本和不确定性

任何用于 Timing 或 IC 更新的 forward return 必须保存 `signal_date`、`return_start`、`return_end`、`mature_at` 和 `available_for_decision_at`；只允许 `mature_at <= decision_at` 的观测进入模型。

Specific Alpha 必须做 horizon 对齐、去极值、标准化、对风险因子正交化、收益单位校准、
误差估计、容量折扣和多模型相关性调整。正交化使用的 `B` 版本和残余相关性必须入 manifest。

同一收益来源不得同时作为 core premium、timing、specific alpha 和角色奖励。Role 只改变资格、估计方式、依赖或约束。

准入评价使用成本后收益；组合求解中的 `mu_robust` 不重复扣除本次交易成本，边际交易成本统一由
目标函数的 `C(x-x0)` 表达。固定管理费、借券 carry 等持续性费用若已进入收益预测，必须在合同中
标明，且不得再次进入 `C`。

预测不确定性每个 Policy 只能选一种：

1. `COMPONENT_SHRINK`：逐分量下调 `mu - kappa*sigma_mu`。这只是保守收缩，不称为完整鲁棒优化，
   且必须另有集中度约束，因为它不会自动惩罚相关预测的集中；
2. `ELLIPSOIDAL_SOC`：目标中加入 `-kappa*||S_mu^(1/2)x||_2`。

二者不得叠加，选择、置信水平、协方差 `S_mu` 和单位必须写入 Policy。

---

## 11. 风险模型

### 11.1 股票层风险模型

\[
\Sigma=BFB^\top+D
\]

其中：

- \(B\)：市场、行业、风格和自定义风险因子暴露；
- \(F\)：因子收益协方差；
- \(D\)：特异风险对角或稀疏结构。

生产目标风险因子可逐步扩展为：

```text
market
industry
size
momentum
volatility
liquidity
value
quality
```

但股票级首个垂直切片只启用四组：`market`、`industry`、`size`、`momentum`。

要求：

- 暴露按决策时点 PIT；
- 因子收益使用滞后暴露估计；
- EWMA、shrinkage 和 Newey-West 配置版本化；
- 协方差对称、PSD，并记录修复幅度；
- 特异风险设置上下限；
- 保存覆盖率、条件数、特征值、bias test 和压力期低估率。

因子收益使用下一期收益对当期滞后暴露的加权截面回归：

\[
r_{t+1}=B_t f_{t+1}+\epsilon_{t+1}
\]

回归权重、截距、行业约束、稳健损失、异常值处理和缺失规则必须版本化。禁止用 `t+1` 才可知的暴露解释 `t+1` 收益。

因子协方差至少提供 EWMA 与 shrinkage；对重叠收益或自相关使用 Newey-West 修正；PSD 修复前后均保存特征值。特异风险使用残差序列估计并设置横截面收缩、上下限和缺失回退。

### 11.2 策略层风险模型

策略协方差使用完整交易日日收益。非活跃日为 0，并另存 `active_day_flag`。

补充诊断包括 active-overlap 相关性、持仓重叠、下跌日/压力相关性、因子暴露相似度和 PnL 来源相似度。补充诊断不得替代完整交易日风险矩阵。

### 11.3 压力模型

至少覆盖：

- 市场大跌；
- 小盘、动量、价值、低波等风格反转；
- 行业集中回撤；
- 相关性向 1 上升；
- 波动和成交冲击同时放大；
- 停牌和跌停导致退出延迟；
- 多空借券失效、召回和 squeeze；
- 风险模型遗漏主要共同因子。

---

## 12. 优化目标

目标函数按决策层分开，避免同一经济效果被多次惩罚。

### 12.1 Strategy Budget

\[
\max_q\quad
\hat\mu_{robust}^Tq
-\frac{\lambda}{2}q^T\Sigma_s q
-\tau CVaR_{stress}(q)
-\mathcal U_\mu(q)
-C(q-q_0)
-\zeta\lVert q-q_{anchor}\rVert_2^2
-\eta K(q)
-\sum_j p_js_j
\]

### 12.2 Stock Target（Target-driven）

\[
\max_w\quad
(\alpha^{specific}_{robust})^Tw
-\frac{\lambda}{2}w^T\Sigma w
-\tau CVaR_{stress}(w)
-\mathcal U_\alpha(w)
-C(w-w_0)
-\zeta\lVert w-w_{anchor}\rVert_2^2
-\eta K(w)
-\sum_j p_js_j
\]

其中 `C` 已包含手续费、点差、冲击、期货展期和可适用的借券成本；不再另设重复的换手惩罚
`T`。换手控制由真实成本函数和显式 `turnover <= cap` 共同完成。`K` 只覆盖未被协方差、
CVaR 或硬上限表达的来源集中。`zeta` 是单一的 anchor 稳定项；真实输入敏感性属于解后审计，
不伪装成单次求解中的 `I(x)`。FactorTarget 只通过 §13.3 的一套带状约束和对应松弛罚项进入，
不再额外放入第二个 target-distance 目标项。

`COMPONENT_SHRINK` 时，保守折扣已在 `mu_robust/alpha_robust` 中，`U(x)=0`；
`ELLIPSOIDAL_SOC` 时，不做逐分量 `kappa*sigma` 折扣，改用
`U(x)=kappa*||S_mu^(1/2)x||_2`。这两个分支由 Policy 枚举校验保证互斥。

原则：

1. 不单独添加“角色分数”。
2. 已由协方差表达的分散价值，不再重复作为收益奖励。
3. 已由 CVaR 表达的保护价值，不重复计算同一压力收益。
4. 若愿意为保护支付 carry，应在 policy 中声明保护预算和最大 carry。
5. 所有目标系数必须有单位、合理范围和敏感性报告。
6. 若 Policy 已给最大波动或 tracking-error 目标，`lambda` 不得再由人任意拍值；必须通过二分搜索或
   冻结有效前沿，把无约束风险校准到目标附近。Policy 保存风险目标、搜索区间、容差和导出的
   `lambda`，硬风险上限仍单独校验。

---

## 13. 约束体系

### 13.1 硬约束

任何情况下不得自动突破：

```text
数据有效性和 known-at
预算平衡
gross/net/leverage
单票和行业绝对上限
不可买入和不可卖空清单
停牌、涨跌停和冻结持仓
T+1 可卖数量和结算状态
最小现金和保证金
借券可得性
硬流动性参与率
法规、账户和产品限制
最大压力损失
Overlay/Timing 依赖完整性
Portfolio Release 时间与哈希一致性
```

### 13.2 风险预算

允许主动承担，但有明确边界：

```text
factor exposure and risk contribution
tracking error
role budget
timing deviation
family budget
stress loss
liquidity risk
```

首版硬风险条件必须保持凸：

\[
g_k^{min}\le (B^Tw)_k\le g_k^{max},\qquad
\lVert F^{1/2}B^Tw\rVert_2\le \sigma_{common}^{max},\qquad
\left\lVert
\begin{bmatrix}F^{1/2}B^Tw\\D^{1/2}w\end{bmatrix}
\right\rVert_2\le \sigma_{total}^{max}
\]

令 `g=B^T w`。以总方差为分母的因子风险占比定义为：

\[
RCShare_k=\frac{g_k(Fg)_k}{w^T(BFB^T+D)w}
\]

该值可为负且关于权重通常形成非凸集合，所以默认只做解后审计。若产品政策明确要求某因子风险贡献
必须是硬预算，采用有界外层修复：先求凸解，审计风险贡献；超限时只收紧相关因子暴露箱，再求解；
最多 `max_rc_repair_iterations` 次。仍失败则进入 anchor 投影，不得无限循环或悄悄接受超限。
同时记录共同风险占总方差 `g^T F g / total_variance`，避免在共同风险很小、specific risk 巨大时，
只报告“因子内部占比”而忽视总风险。所有生产计算继续使用 `B/F/D`，上述总方差表达式不要求构造
稠密 `Sigma`。

### 13.3 软约束

可按批准顺序放松：

- 行业相对基准偏离；
- 风格目标区间；
- Beta 中性容差；
- 换手目标；
- anchor 距离；
- 因子暴露变化速度；
- 有效持仓数的凸替代；
- 目标现金利用率。

每条软约束必须定义：

```text
normal_bound
maximum_relaxed_bound
penalty
relaxation_priority
approval_scope
```

`风格目标区间` 只表示 `B^T w` 对 §10 唯一 `g_target` 的实现容差，不是第二套收益观点或第二个
独立风格目标。其目标值、容差和 `FactorTargetSnapshot` 哈希必须完全一致。

### 13.4 角色约束

```text
RETURN          仅使用 RETURN-qualified 的稳健收益
PROTECTION      最小压力保护、最大平时 carry
DIVERSIFICATION 最大边际风险恶化、来源集中上限
EXECUTION       最大允许收益牺牲、最低执行改善
OVERLAY         base 必须存在，不能作为独立现金 sleeve
TIMING          base/core 必须存在，偏离和换手受限
```

### 13.5 Family 互斥

同一 family 多版本不同时持有。首版：

1. 每个 family 执行预注册版本竞赛，或做有限外层枚举；
2. 每个候选组合使用同一个凸内层求解器；
3. 使用同一冻结目标和证据选择最优合法结果；
4. 保存所有未选版本和原因。

不得先用全样本选最佳版本，再把赢家当作未经搜索的单次假设。

### 13.6 冻结持仓与剩余预算

对完全冻结资产集合 `FZ`：

\[
w_i=w_{0,i}\quad(i\in FZ),\qquad
\sum_{i\in TRADABLE}w_i=budget-\sum_{i\in FZ}w_{0,i}
\]

冻结资产的行业和因子暴露必须作为固定偏移带入所有约束：

\[
B^Tw=B_{FZ}^Tw_{0,FZ}+B_{TR}^Tw_{TR}
\]

部分冻结必须显式编码方向，例如停牌为等式、跌停卖不出为 `w_i >= w0_i`、涨停买不到为
`w_i <= w0_i`。若固定偏移本身已违反硬约束，状态为 `FROZEN_HOLDING_INFEASIBLE`；系统只能
在可交易资产上降低风险，不得假设冻结资产能卖出，也不得用全局归一化制造假可行。

---

## 14. 组合类型

### 14.1 策略预算组合

```text
0 <= q_j <= max_strategy_weight_j
sum(q_j) <= 1
cash = 1 - sum(q_j)
```

允许留现金，不为凑满仓无条件放大剩余策略。

### 14.2 Long-only 绝对权重

```text
w_i >= 0
sum(w_i) <= 1
single-name / industry / factor / liquidity limits
```

交易差额还必须受 `sellable_quantity` 约束；涨跌停、停牌和 T+1 形成的不可交易部分进入 §13.6 的
冻结/方向限制，而不是优化后再删除订单。

### 14.3 指数增强

令主动权重 \(a=w-w_b\)：

\[
\max_a\quad \alpha^\top a-\frac{\lambda}{2}a^\top\Sigma a-C(a-a_0)
\]

这是主动权重简写；正式实现使用 §12.2 的 specific alpha、FactorTarget 实现项、anchor、压力和软约束。

必须同时满足：

```text
w_i >= 0
a_i = w_i - w_bi
benchmark member: a_i >= -w_bi
benchmark outsider (w_bi = 0): a_i >= 0
```

若不留现金，`sum(a)=0`；若组合现金权重为 `c`、基准现金权重为 `c_b`，则
`sum(a)=c_b-c`，不得机械强制为零。主要控制 tracking error、行业和风格相对暴露、主动单票、
成分外权重和换手。

### 14.4 A 股 Long + 股指期货对冲

股票个股做空前，先支持 `LONG_PLUS_FUTURES_HEDGE`：股票现货保持 long-only，用 IF、IH、IC、IM
中的批准合约管理市场和大小盘 Beta。期货决策变量以合约张数为主，映射为名义敞口：

\[
notional_c=n_c\times multiplier_c\times futures\_price_c
\]

约束和成本必须覆盖：

```text
integer contract count and minimum lot
initial/maintenance margin and cash reserve
daily variation margin stress
expiry, roll window and roll cost
basis and basis stress
contract liquidity and participation
index-to-cash-book hedge mismatch
post-hedge market/size/industry residual exposure
price limit and trading halt
```

这一顺序基于 A 股实际交易基础设施：中金所列示的股指期货包括 IF、IH、IC、IM，并对合约乘数、
保证金、到期和交割作标准化规定；个股融券能力则可能受监管和券源变化影响，不能作为恒定可用能力。
实现前必须重新核验当期规则与账户权限，而不是把本文中的产品代码视为静态事实。

参考：[中国证监会 2024 年融券与转融券安排](https://www.csrc.gov.cn/csrc/c100028/c7493852/content.shtml)、
[中金所股指期货品种说明](https://www.cffex.com.cn/cn/cjwtdy/20240614/38947.html)、
[中金所上证 50 股指期货合约页](https://www.cffex.com.cn/cn/sz50gzqh.html)。

合约主数据、保证金率和交易日规则均按 decision time 冻结。现货因冻结或跌停无法卖出时，期货只可
降低已存在的组合风险，不得被用来掩盖超预算杠杆。

### 14.5 个股多空（后续可选）

后续支持：

```text
net exposure band
gross exposure cap
market beta neutral band
industry/style budgets
long/short name bounds
borrow availability and cost
squeeze and recall stress
```

个股融券必须在每个标的、每个时点具备可借数量、费率、期限、召回和强平规则；缺失即不可卖空。
首个 Strategy Budget MVP 和首个股票指数增强切片均不含衍生品；期货对冲是股票层后续独立里程碑，
跨币种和自动实盘下单不在当前路线内。

---

## 15. 成本、容量与执行模型

成本模型至少包括：

\[
C(u)=commission(u)+spread(u)+impact(u)+borrow(u)+financing(u)+futures\_roll(u)
\]

冲击使用凸分段函数或平方根模型的凸近似。输入至少包括当时可知 ADV、成交额、波动、方向、参与率、持有期、停复牌、涨跌停、借券和预期退出天数。

必须分别保存：

```text
target_gross
feasible_gross
cash_due_to_constraints
capacity_used
expected_cost
expected_impact
tracking_error_to_target
```

禁止在约束后无条件全局归一化。无法实施的目标默认转为现金。

---

## 16. 求解、松弛与安全回退

### 16.1 求解前检查

- 资产、策略、因子标签和矩阵维度一致；
- 单位、频率、horizon 和时区一致；
- 所有决策对象具有风险和可交易数据；
- 协方差对称且 PSD；
- 上下界基本可行；
- benchmark、universe 和现有持仓对齐；
- 冻结和不可卖出资产处理正确；
- 所有依赖 Release 存在且哈希匹配。

### 16.2 结果状态

```text
solve_quality    = OPTIMAL | INACCURATE | FAILED
feasibility_path = BASE | SOFT_RELAXED | RC_REPAIRED | ANCHOR_PROJECTED | CASH
gate_decision    = ACCEPTABLE | MANUAL_REVIEW | REJECT | NO_DECISION
block_reason     = NONE | DATA | MODEL | INFEASIBLE | FROZEN_HOLDING_INFEASIBLE |
                   SOLVER | AUDIT | CONTRACT
```

三字段必须分别记录，禁止用一个 `solver_status` 混合“数值质量、采用了什么回退、能否进入 Paper”。

### 16.3 回退阶梯

```text
Level 0  完整目标和正常软约束
Level 1  放松最低优先级软约束
Level 2  放松到预批准最大边界
Level 3  独立可行性投影到上一期合法持仓或长期核心 anchor
Level 4  在冻结持仓不变的前提下，把可交易资产压缩到低风险/现金 anchor
Level 5  硬约束仍不可满足，输出 BLOCKED 或 NO_DECISION
```

每次松弛记录约束、原边界、新边界、原因、审批范围和结果影响。

Level 3 必须调用独立于主目标的可行性 QP，即使主求解器失败也能运行：

\[
\min_w\;(w-w_{anchor})^TW(w-w_{anchor})
\quad s.t.\quad 当前全部硬约束、冻结持仓等式和方向限制
\]

该投影不含 Alpha、因子观点和软约束。若冻结资产导致全现金不可实现，保留冻结资产，仅清理可交易
风险；不得声称“已转现金”。投影仍不可行时不发布新目标，继续执行上一个已批准 book 的安全指令。

### 16.4 状态转换与消费者动作

| 条件 | 输出 | SAA 动作 |
|---|---|---|
| `OPTIMAL + BASE + audit PASS` | `ACCEPTABLE` | 仅生成待人工批准的 Paper candidate |
| `INACCURATE`、`SOFT_RELAXED` 或 `RC_REPAIRED` | `MANUAL_REVIEW` | 不自动切 book，展示差异和松弛 |
| `ANCHOR_PROJECTED` 或 `CASH` | `MANUAL_REVIEW` | 只允许安全续行/减风险，不新增风险 |
| 数据、模型、不可行、求解器或审计失败 | `NO_DECISION` 或 `REJECT` | 保留最近合法 book，仅执行安全性限制 |

允许的转换必须写入 state machine 测试；例如 `FAILED -> ACCEPTABLE` 不得绕过新的求解和审计。

### 16.5 两级独立解后审计

Level A 是实现一致性审计：使用同一份 `B/F/D` 和情景，但通过与优化器不同的代码路径重新计算：

- 权重和、现金、gross 和 net；
- 所有硬约束；
- 风格和行业暴露；
- 总风险、跟踪误差、CVaR；
- 因子风险贡献；
- 成本、换手、容量和参与率；
- 压力损失；
- 依赖、版本、时间和 universe 一致性。

Level B 是模型挑战：使用独立的历史情景、简化市场/行业/规模暴露和 realized volatility，必要时再用
已获许可的商业风险模型对照。Level B 不追求逐数相等，而检查主模型是否系统性低估风险。

审计等级、人员/代码所有者、共享输入和允许差异必须由 ADR 冻结。Level A 未通过不得发布
`ACCEPTABLE`；Level B 严重异议进入 `MANUAL_REVIEW` 或 `REJECT`。

---

## 17. 运行工作流

### 17.1 Strategy Budget

```text
1. SAA 发布冻结 Strategy Releases
2. FPE 校验合同、哈希和时间
3. FPE 读取 RoleEvidence 和资格状态
4. 构建策略稳健收益、协方差、压力和成本输入
5. 执行 family 外层选择
6. 求解策略预算
7. 独立审计和输入敏感性测试
8. 发布 Portfolio Release 与 optimizer receipt
9. 输出 admission_config/1.1 兼容 profile
10. SAA 独立校验并由人工批准新 Paper book
11. SAA 每日生成策略股票、合并并做组合级约束投影
12. 回传 RealizedFeedback
```

### 17.2 Stock Target

```text
1. 载入冻结 Universe、FactorPremium、SpecificAlpha、FactorExposure、Risk、Holdings 和 Policy
2. 校验 PIT、known-at 和 forward mature_at
3. 因子层根据 core premium 和 timing 生成唯一 FactorTarget
4. 股票层只读取 specific alpha，并校验未夹带 B*pi
5. 求解前可行性检查
6. 股票级凸优化
7. 凸风险约束、必要的有界 RC 修复、两级审计、压力和敏感性测试
8. 发布股票目标、交易和 Portfolio Release
9. SAA 不再调用策略 builder
10. SAA 独立复核并生成执行可行目标
11. Paper 成交、会计和偏差归因
12. 回传 RealizedFeedback
```

---

## 18. 与当前 `short-alpha-admission` 的集成

### 18.1 零改造兼容层

FPE 输出完整的 `admission_config/1.1`。以下只展示关键片段：

```yaml
schema_version: admission_config/1.1
run:
  mode: paper_daily
  run_id: pr_20260902_001
  start: 2026-09-03
strategies:
  - strategy_id: micro_cap_core_v2
    version: v2
    allocation: 0.08
    enabled: true
    run_state: ACTIVE
    family_id: micro_cap
  - strategy_id: alternate_micro_cap_v1
    version: v1
    allocation: 0.0
    enabled: true
    run_state: SHADOW
    family_id: micro_cap
optimizer_provenance:
  portfolio_release_id: pr_20260902_001
  optimizer_receipt_sha256: abc
  decision_level: STRATEGY_BUDGET
```

当前 loader 可读取静态权重，并把未知顶层字段保存在 `extra`。但当前运行时不会验证 `optimizer_provenance`，所以此接口只用于回测、shadow 和迁移验证，不属于最终 fail-closed 集成。

兼容 writer 必须接收一个已批准的 `--base-profile`，原样保留 `periods`、`execution`、`portfolio`、`evaluation`、`data` 和 `outputs`，只更新 `run`、`strategies` 和 `optimizer_provenance`。不得依赖当前 loader 的默认值拼出正式 Paper 配置。

### 18.2 最小正式改造

SAA 增加：

```text
Strategy Release exporter
Portfolio Release reader/validator
portfolio_release_id -> paper_book_id cutover
新三轴角色与旧 Core/Window/Overlay 的版本化迁移
ACTIVE 股票合并后的组合级风险投影
target/feasible/filled/actual 四层持仓
optimizer expectation vs realized review
```

正式流水线继续校验人工审批。FPE 可以输出 `formal_promotion_decision_candidate.yaml`，但不得生成或伪装成人工批准结果。

### 18.3 两种模式的 Paper 行为

`STRATEGY_BUDGET`：读取固定策略权重，每日调用冻结 builder，合并相同股票，附加 PIT 风险数据，求最近可行持仓，超限缩减并保留现金。

`STOCK_TARGET`：读取 FPE 股票目标，独立重算风险；若出现新增不可交易状态，只允许减少交易、冻结持仓或保留现金，不允许添加新股票或增加风险来补仓。

---

## 19. 产物与审计目录

```text
runs/{run_id}/
  manifest.json
  input/
    strategy_releases/
    role_evidence/
    universe.parquet
    factor_premium.parquet
    alpha_forecast.parquet
    factor_exposure.parquet
    current_portfolio.parquet
    policy.yaml
  risk/
    strategy_covariance.parquet
    factor_covariance.parquet
    specific_risk.parquet
    diagnostics.json
  output/
    portfolio_release.json
    strategy_allocations.parquet
    factor_targets.parquet
    target_weights.parquet
    trades.parquet
    expected_return_breakdown.parquet
    risk_report.json
    stress_report.json
    constraint_report.json
    sensitivity_report.json
    short_alpha_profile.yaml
    formal_promotion_decision_candidate.yaml
  solver/
    solver_metadata.json
    family_enumeration.json
    relaxation_events.jsonl
    post_solve_audit.json
  review/
    decision_summary.md
    unselected_reasons.parquet
```

不存在的模式专属文件在 manifest 中标为 `NOT_APPLICABLE`，不得用空文件伪装成功。

Manifest 至少记录输入输出哈希、Git 和 dirty 状态、运行环境、随机种子、策略/角色/因子/模型/policy 版本、
decision time、known-at cutoff、solve quality、feasibility path、gate decision、audit、审批状态和 replay 命令。

---

## 20. 归因与 Review

组合收益拆分：

\[
r_p=r_{market}+r_{industry}+r_{core\ target}+r_{timing\ target}
+r_{exposure\ implementation\ gap}+r_{specific\ alpha}+r_{unexplained}-cost
\]

其中目标实现偏差单列：

\[
r_{exposure\ implementation\ gap,t}
=\left(g_{actual,t-1}-g_{target,t-1}\right)^Tf_t
\]

因此“目标因子赚了多少”和“股票/交易没有准确实现目标造成多少”不会混为一项。归因使用期初已知暴露
解释下一期因子收益；可行、成交和实际三层分别计算 implementation gap。

必须生成：

1. `portfolio_expectation_board`：优化时预期收益、风险、CVaR、成本、容量和暴露；
2. `portfolio_realized_board`：Release 有效期内真实 Paper 收益、风险、成交和现金；
3. `portfolio_deviation_board`：expected/realized、target/feasible/filled/actual，以及 constraint、slippage、fill 和 model loss；
4. `strategy_attribution_board`：策略 PnL、有效权重、风险贡献和角色实际表现。

Add-one、leave-one-out 和组合边际只标记为 `POST_HOC_NON_BINDING`，不得自动改变资格或历史权重。

---

## 21. 项目目录建议

```text
factor-portfolio-engine/
  pyproject.toml
  README.md
  src/fpe/
    cli.py
    contracts/
      common.py
      strategy_release.py
      role_evidence.py
      factor_premium.py
      alpha_forecast.py
      factor_exposure.py
      risk_snapshot.py
      portfolio_state.py
      portfolio_policy.py
      portfolio_release.py
      realized_feedback.py
    validation/
      contracts.py
      point_in_time.py
      maturity.py
      units.py
    roles/
      common.py
      return_role.py
      protection_role.py
      diversification_role.py
      execution_role.py
      paired_tests.py
    expected_return/
      core_premium.py
      timing.py
      specific_alpha.py
      uncertainty.py
    risk/
      exposures.py
      factor_returns.py
      covariance.py
      specific_risk.py
      strategy_risk.py
      stress.py
    optimization/
      strategy_budget.py
      family_selection.py
      factor_allocation.py
      stock_target.py
      costs.py
      constraints.py
      relaxation.py
      anchors.py
      futures_hedge.py
    audit/
      independent_risk.py
      post_solve.py
      sensitivity.py
      replay.py
    attribution/
      expected.py
      realized.py
      deviation.py
    adapters/
      short_alpha_v1/
        import_run_bundle.py
        import_strategy_release.py
        export_profile.py
        export_decision_candidate.py
        import_realized_feedback.py
      analysis_v2_v1/
        import_research_evidence.py
    artifacts/
      manifest.py
      run_store.py
      hashing.py
  schemas/
  policies/
  tests/
    unit/
    property/
    synthetic/
    golden/
    performance/
    integration/
```

核心包不得依赖 adapter。依赖方向只能是 adapter 指向合同和领域模块。

推荐运行依赖：

```text
Python >= 3.12
pydantic >= 2
numpy / pandas / pyarrow
scipy
cvxpy
osqp and clarabel
```

求解器版本、线性代数库和线程数必须写入 manifest。可选商业求解器只能通过独立 extra 安装，不能成为 replay 的隐式要求。

---

## 22. CLI 设计

```text
fpe validate-inputs --run-spec ...
fpe import-short-alpha --run-bundle ... --out ...
fpe qualify-roles --strategy-releases ... --policy ...
fpe build-strategy-risk --as-of ...
fpe build-factor-risk --as-of ...
fpe optimize --mode strategy-budget --run-spec ...
fpe optimize --mode stock-target --run-spec ...
fpe audit-solution --run-id ...
fpe export-short-alpha-profile --portfolio-release ... --out ...
fpe attribute --portfolio-release ... --feedback ...
fpe replay --run-id ...
```

退出码：

```text
0  成功并通过审计
2  输入或合同 BLOCKED
3  无可行解
4  求解器失败
5  解后审计失败
6  replay 不一致
```

禁止通过 CLI 参数临时关闭硬约束。任何允许变更的 policy 字段必须生成新的 policy hash。

---

## 23. 测试策略

### 23.1 单元测试

- 合同版本和哈希；
- mature-at；
- 暴露标准化；
- 因子收益与协方差；
- PSD 修复；
- 成本和容量；
- 角色配对测试；
- 每条硬/软约束；
- family 互斥；
- relaxation、anchor 和 fallback；
- 归因恒等式。

### 23.2 性质测试

- 权重和、现金、gross/net 恒等式；
- 提高风险厌恶不应系统性提高预测风险；
- 提高成本惩罚不应系统性提高换手；
- 收紧上限不应得到更高对应暴露；
- 硬约束永不因 relaxation 被突破；
- 相同输入得到确定性结果；
- 资产或策略顺序置换不改变经济结果；
- Overlay/Timing 缺少 base 时必定失败。

### 23.3 合成场景

至少包括：

1. 单个策略或因子预期收益极高；
2. 所有 Alpha 指向同一风格；
3. 协方差奇异或条件数恶化；
4. 相关性突然上升；
5. 多个 family 版本冲突；
6. Hedge 有保护但负 carry 很高；
7. 低相关策略只因大量零收益日显得分散；
8. Overlay 改善换手但损失大量收益；
9. Timing 存在 forward leakage；
10. 大量股票停牌或跌停；
11. 旧持仓无法卖出；
12. 所有软约束冲突；
13. Alpha 全部为零；
14. 输入含 NaN、重复标签、错单位或错时区；
15. 求解器返回数值解但违反硬约束。

### 23.4 Walk-forward 与回测正确性

- 研究、validation、lockbox 和 forward 边界冻结；
- forward return 在成熟前不可使用；
- 成分、行业、财务和借券数据均为 PIT；
- 信号、决策、下单和成交时间分开；
- 参数和角色不能利用后续窗口重选；
- 每次重优化生成新的 Portfolio Release；
- 不回写旧 book 或旧 session。

### 23.5 Golden 与集成测试

- 固定小型 Strategy Budget 案例；
- 固定 long-only、指数增强和 Long+期货对冲案例；
- 与独立风险计算器对照；
- 与 SAA `admission_config/1.1` 兼容测试；
- Strategy/Portfolio Release 契约测试；
- formal decision candidate 不得被视为批准；
- replay 等价性和受控环境下的产物哈希测试。

### 23.6 重放等级

```text
ARTIFACT_EXACT
  仅在固定 OS/架构、求解器、BLAS、线程数和序列化版本的 CI/golden 环境要求逐字节哈希一致。

DECISION_EQUIVALENT
  生产验收默认；要求 max(abs(w-w_replay)) <= epsilon_weight，硬约束结论一致，
  激活约束集合在 tolerance 内一致，候选选择、fallback path 和 gate decision 一致。
```

浮点求解不得在跨平台环境宣称天然逐字节确定。容差必须按权重、风险、成本和约束分别版本化；
任何超差均输出 diff artifact，不能只给布尔值。

### 23.7 性能与资源验收

首个股票级基准场景固定为 5,000 只资产、至多 20 个风险因子、稀疏行业矩阵和凸分段成本。
在 ADR 记录的单机参考硬件上：

```text
主股票求解 P95 <= 60s
anchor feasibility projection P95 <= 10s
单次求解峰值 RSS <= 4 GiB
因子风险快照构建 P95 <= 5min（与优化时延分开统计）
```

CI 至少运行 300 资产/4 因子的小基准并防止明显回退；发布候选运行完整基准。生产路径必须直接用
`B/F/D` 计算风险与梯度，不得构造 `N x N` 稠密 `Sigma`。

---

## 24. 监控

### 24.1 数据健康

```text
coverage
missing_rate
known_at_violations
freshness
source_release_change
outlier_rate
```

### 24.2 模型健康

```text
IC and calibration
forecast error
risk forecast bias
covariance condition number
PSD repair magnitude
residual correlation
role qualification drift
```

### 24.3 组合健康

```text
expected vs realized return/risk/cost
factor and role budget usage
constraint hit and relaxation frequency
cash_due_to_constraints
turnover and impact
effective number of holdings/sources
input sensitivity
```

有效持仓数必须明确口径：long-only 且满投资时
`N_eff = 1 / sum(w_i^2)`；long-short 时
`N_eff = gross^2 / sum(w_i^2)`，其中 `gross = sum(abs(w_i))`。现金、期货和策略来源分别报告，
不得把不同分母的数字混在一条时间序列。

### 24.4 运行健康

```text
solver status and latency
fallback count
audit rejection rate
replay consistency
artifact completeness
SAA independent rejection rate
```

监控只产生告警和再审请求，不直接在线修改模型或风险预算。

---

## 25. 安全与治理

1. 默认 `paper_only: true` 和 `broker_live_eligible: false`。
2. 输入、policy、模型和结果全部内容寻址并带 SHA256。
3. Release 不可变；修正只能发布新版本并声明 supersedes。
4. 研究人员不能单独批准自己的策略、角色资格和风险预算。
5. 优化器不能生成最终人工批准凭证。
6. 凭证、供应商密钥、Broker 会话和个人绝对数据路径不得进入产物。
7. 旧模型、旧策略和旧 policy 必须可 replay。
8. 生产候选必须完成故障演练、数据中断、求解失败、错误 policy 和回滚测试。

---

## 26. 实施路线

### Phase -1：两条端到端垂直切片

先验证接口和运行闭环，再扩充抽象。

**Slice A — 当前项目可立即消费**

```text
5 个冻结 Strategy Releases
  -> 手工/样本协方差与简单成本
  -> long-only Strategy Budget
  -> Portfolio Release
  -> 以已批准 base profile 生成 admission_config/1.1
  -> 当前 SAA loader 完成 shadow/backtest
```

只允许 `OPTIMAL` 或 `BLOCKED`，不做 family 枚举、角色奖励、分层 fallback 和在线参数搜索。

**Slice B — 股票层架构可行性**

```text
300 只股票 + 1 个基准
  -> market/industry/size/momentum 四组风险因子
  -> 手工给定 F 与 specific risk
  -> specific alpha + 1 个 factor target + 1 个硬暴露边界
  -> long-only index enhancement
  -> Portfolio Release + 独立风险对照
```

Slice B 不含 Timing、期货、个股融券、风险贡献硬约束和分层松弛。完成标准是闭合收益来源、冻结持仓、
指数增强边界、独立审计与 decision-equivalent replay。

### Phase 0：阻塞性 ADR 与合同骨架

在扩展实现前必须完成求解器许可、风险模型来源、两级审计独立性、Target-driven 单一路径、时间/单位
口径和 replay 容差 ADR。随后交付独立仓库、核心合同、JSON Schema、manifest、run store、
hash/replay、状态机、anchor feasibility projection 和 CI。

完成标准：两条 Slice 均可由固定输入重放，合同错误 fail-closed，输出能被独立消费者解释。

### Phase 1：Strategy Budget 兼容 MVP

在 Slice A 上递增加入：RoleEvidence、RETURN/PROTECTION/DIVERSIFICATION/EXECUTION 配对资格、
完整交易日策略风险、成本、容量、压力、family 外层选择、walk-forward 和 optimizer receipt。

完成标准：当前项目无需代码修改即可读取生成 profile 并完成 shadow/backtest；所有 0 权重候选有原因。

### Phase 2：SAA 正式 Release 集成

```text
P1  单策略准入去组合化
P2  Strategy Release 导出
P3  Portfolio Release 校验与新 book cutover
P4  ACTIVE 股票合并后的组合级约束投影
P5  expectation/realized/deviation/attribution Review
P6  Overlay 派生版本和旧越界逻辑清理
P7  证据重跑与第一批真实 forward sessions
```

完成标准：Release 哈希不匹配时 fail-closed；target、feasible、filled 和 actual 可追溯。

### Phase 3：四因子 PIT 风险模型

以 Slice B 为基线交付 market、industry、size、momentum 的每日 PIT `B/F/D`、因子收益、协方差、
特异风险、bias test 和风险快照；通过后才增加 volatility、liquidity、value、quality。

完成标准：解释真实组合主要共同风险，并通过独立计算对照。

### Phase 4：股票级 Target-driven 指数增强

交付 long-only 指数增强、specific alpha、唯一 FactorTarget、风险/成本/换手/流动性/容量、冻结持仓、
硬软约束、bounded RC repair、anchor projection、两级审计和 `STOCK_TARGET` Release。

完成标准：正常、不可行和异常场景均有确定性结果。

### Phase 5：Core Premium、Timing 与期货对冲

先交付 core factor target 和 bounded timing，再交付 `LONG_PLUS_FUTURES_HEDGE`：IF/IH/IC/IM 合约、
保证金、逐日盯市、基差、展期和错配压力。个股融券作为独立后续 ADR，不作为本阶段成功前提。

完成标准：long-only 风险溢价、指数增强和现货+期货风险压缩三种政策可独立运行，归因含实现偏差。

### Phase 6：长期 Paper 与生产候选

交付多状态 shadow、真实 forward 角色稳定性、事前事后校准、容量延迟测试、故障演练、运维和回滚手册。
本阶段完成也只表示生产候选，不自动授权实盘。

---

## 27. MVP 明确范围

可交付的第一个 MVP 仅指 Phase -1 Slice A：

- A 股日频；
- `STRATEGY_BUDGET`；
- 5 个冻结策略的 long-only 静态预算；
- 静态 Portfolio Release；
- 手工或固定样本的收益、协方差和简单线性成本；
- 预算平衡、单策略上限和现金；
- `OPTIMAL | BLOCKED` 两种外部结果；
- 文件合同；
- 当前配置兼容输出；
- Paper-only。

角色全套资格、CVaR、容量、family 互斥、股票风险模型、Timing、期货和多级 fallback 均按 Phase 递增，
不塞进首个 MVP。所有阶段均不做自动股票交易、高频/日内、在线学习、自动因子发现、跨币种、
Broker 实盘或无人工审批的预算变化。

---

## 28. 最终验收标准

### 28.1 正确性

- 无已知未来信息泄漏；
- 角色不存在事后挑选；
- 硬约束零违规；
- 风险、成本和归因恒等式闭合；
- 时间、单位、horizon 和 known-at 明确；
- 相同输入达到 `DECISION_EQUIVALENT` replay；固定 CI 环境达到 `ARTIFACT_EXACT`。

### 28.2 组合质量

- 目标同时反映收益、普通风险、尾部风险、成本、换手、容量和稳定性；
- 单一风格、family、Alpha 来源和 PnL 来源集中可见并受控；
- Hedge、Diversifier、Overlay 和 Timing 的价值基于配对或边际组合证据；
- 0 权重和未选原因可解释；
- 允许现金，不用非法归一化掩盖不可行。

### 28.3 稳定性

- 奇异协方差、缺失输入、不可行约束和 solver failure 有明确状态；
- 输入小扰动不会产生无解释的大规模翻仓，否则告警或 fallback；
- 所有 relaxation 和 fallback 自动化测试；
- 不返回未通过独立审计的权重。

### 28.4 工程性

- 合同版本化；
- 无工作树内部路径依赖；
- 核心模块有单元、性质、合成、golden 和集成测试；
- 输出可由 SAA 独立验证；
- 研究、运行和审批权限分离；
- 新项目故障不损坏当前项目历史证据。
- 满足 §23.7 的时延、内存和稠密矩阵禁用要求。

### 28.5 Paper 证据

- 每个 Portfolio Release 对应新的冻结 paper book；
- target、feasible、filled 和 actual 四层闭环；
- expectation 与 realized 可并列；
- 真实 forward 足以评价角色漂移和预测校准；
- Paper 通过不等于自动 Live。

---

## 29. 必须形成 ADR 的问题

以下为 **Phase 0 阻塞项**，未批准不得进入股票层正式实现：

1. Strategy Budget 与股票级首选求解器、开源/商业许可、部署环境和数值容差；
2. 风险模型自建/供应商来源、数据许可、版本保留和模型中断回退；
3. Level A/Level B 审计的代码、数据、人员独立边界和否决权；
4. `TARGET_DRIVEN` 单一路径、FactorPremium/SpecificAlpha/FactorTarget 的字段和重复来源检测；
5. 时间、收益类型、horizon、年化、币种、价格和成本口径；
6. `DECISION_EQUIVALENT` 与 `ARTIFACT_EXACT` 的逐指标容差。

以下可在对应阶段决策：

7. family 外层枚举的最大规模和剪枝；
8. 稳健收益使用 bootstrap LCB、贝叶斯 posterior 或其中一种；
9. 风险预算主尺度和 RC repair 最大次数；
10. Hedge/Diversifier 标准参考组合；
11. core premium 审批周期以及 Timing 因子、偏离和最短持有期；
12. IF/IH/IC/IM 可用集合、保证金和展期政策；
13. 商业风险模型是否作为 Level B 对照；
14. SAA 接收 `STOCK_TARGET` 的最小 schema 和回滚边界。

ADR 未决定前使用最保守默认：离线文件、Paper-only、凸优化、静态预算、人工批准；失败时运行冻结持仓
感知的 anchor 投影，投影仍不可行则保留最近合法 book，而不是笼统声称“留现金”。

---

## 30. 最终原则

1. 策略可以承担风格，但必须知道承担了什么。
2. 组合可以集中，但不能无意识集中。
3. 约束可以放松，但不能无边界放松。
4. Hedge 可以有负 carry，但必须证明压力保护。
5. Diversifier 可以不提高平均收益，但必须证明组合边际价值。
6. Overlay 和 Timing 必须绑定同一冻结 base 做配对评价。
7. 历史结果有运气，角色声明、数据边界和风险控制不能交给运气。
8. 配置兼容可以让系统先运行，但不能冒充股票级最终优化。
9. 模型可以失败，系统必须受控失败。
10. 最终目标不是找到永远盈利的公式，而是知道在赌什么、为什么值得赌、赌多少，以及赌错后如何生存。
