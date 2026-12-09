> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# 策略接入、相似性治理与统一 Alpha 工作盘点

> 文档状态：目标边界与详细实施方案，2026-09-02。
>
> 本文修正早期文档把“策略有效性复核”“技术接入”“组合选择”混为一体的问题。当前代码仍以固定 sleeve 权重、独立执行和组合边际报告为主；本文中标为“目标”的能力不代表已经实现。

> **部分内容已被取代**：本文中要求在 SAA 新建 `portfolio/optimizer.py` 的 P0-08/P0-09/P0-10
> 组合数值优化方案不得实施。组合优化唯一归属 FPE；SAA 只做准入、复核、确定性可行性投影、
> 净额化和执行。以 [Portfolio Decision Boundary](../decisions/PORTFOLIO_DECISION_BOUNDARY.md)
> 为准。本文其余 Strategy Card、接入、相似性证据和账户执行内容仍可参考。

> **实施状态说明：本轮正在修改文档和实施方案，没有实现下文的统一 alpha、相似性、优化器或共用账户代码。** 当前仓库里的相关代码仍保持“固定 sleeve + 策略独立执行”的现状。只有某一工作项的代码、测试和产物合同同时通过验收后，才会把该项状态改成“已完成”。

## 1. 技术结论

本项目接收的是外部已经完成研究、逻辑和参数已经冻结的策略。项目不重新证明策略是否优秀；它首先回答策略能否安全、稳定、可复现地成为统一组合系统的一个 alpha 输入。

Strategy Card 因而是**接入说明书和版本合同**，不是策略有效性证明书。历史收益、证伪条件、trial census、research/validation/lockbox 可以作为可选证据保留，但不应阻止一个技术上合格的策略进入候选池。

需要分开三个结论：

| 结论 | 回答的问题 | 是否依赖策略历史收益 |
|---|---|---:|
| `INTEGRATION_READY` | 插件、数据、PIT、信号、执行语义和版本是否可用 | 否 |
| `OPTIMIZER_ELIGIBLE` | alpha、风险、容量、成本和相似性输入是否完整 | 不必作为硬门槛 |
| `SELECTED/ACTIVE` | 本次优化后是否获得仓位并进入正式 profile | 是优化结果，不是 Card 结论 |

当前 `READY/BLOCKED`、`SUCCEEDED/FAILED`、`OK/REJECT/NO_DECISION` 仍是一次运行的三阶段状态，不应被上述策略级结论替代。

## 2. Strategy Card 的正确职责

### 2.1 接入必须字段

Card 和冻结的 runtime/profile 至少要共同确定：

- `strategy_id + version`、代码入口和源码哈希；
- 固定参数或参数档案版本；
- 数据源、`known_at`、`decision_at` 和 PIT 风险；
- 股票池、方向、信号时间、持有/退出语义；
- `score`、`rank_pct`、`target_weight` 的具体含义；
- 支持的 entry/exit model、容量和交易限制；
- 单票、行业等硬风险上限；
- `family_id`、父版本和 alpha 来源标签；
- owner 和变更记录。

这些字段用于保证系统知道“怎样运行它、怎样解释它的输出、怎样限制它”。

### 2.2 推荐但不作为技术接入硬门槛

- economic logic、expected edge、falsification；
- research/validation/lockbox 表现；
- 完整 trial census、DSR/PBO/FDR；
- expected/forbidden regime；
- 外部回测逐笔完全一致；
- 策略角色 Core/Window/Overlay 的最终判断。

缺少这些证据时可以降低研究置信度，但只要技术合同完整，策略仍可以进入候选池或 SHADOW 观察。

### 2.3 仍需保留的最小复现要求

不要求外部回测收益完全一致，但必须防止“同名策略在本项目里已经变成另一套逻辑”：

- 固定一小段输入 fixture 或数据 release；
- 固定参数和代码版本；
- 在明确容差内重现相同信号集合、方向、排序和权重；
- 差异必须能归因于代码适配、PIT 修复或明确的执行口径变化。

这是 adapter 正确性检查，不是重新验证策略收益。

## 3. 相似策略不应只在一个地方解决

相似性不是简单的“重复/不重复”二元标签。相同因子在不同股票池、约束、持有期和退出规则下可能形成不同的风险与收益；反过来，不同名字的策略也可能生成几乎相同的股票和风险暴露。

因此采用四层治理，而不是只在入库前或只在优化器里处理。

### 3.1 入库前：只阻止精确重复和身份冲突

接入阶段检查：

- 相同 `strategy_id + version` 是否被重复注册；
- 代码、参数、信号指纹完全相同却使用不同名字；
- 同一实现只修改显示名称或治理字段就冒充新策略；
- family、parent version 和来源标签是否缺失。

这一层只阻止确定性的重复，不根据历史 Sharpe 或 PnL 相关删除候选。

### 3.2 优化前：建立独立的 Alpha 相似性层

这是解决相似策略的主要位置。它位于 signal/PIT 之后、portfolio optimizer 之前，输入所有技术合格策略在共同日期和共同股票池上的标准化 alpha。

至少计算：

- 截面 `score/rank` 相关；
- Top-N 选股 Jaccard 和权重重叠；
- 方向冲突率；
- 换手和持有期相似度；
- daily PnL、回撤和共同大亏日；
- 行业、风格、容量和流动性暴露；
- family/lineage 和代码/参数指纹。

输出不是直接删策略，而是一张 `alpha_similarity_board` 和一个稳定分类：

| 分类 | 含义 | 默认动作 |
|---|---|---|
| `EXACT_DUPLICATE` | 信号与实现基本相同 | 阻止重复注册，只保留一个版本 |
| `FAMILY_VARIANT` | 同一来源的参数、持有期或约束变体 | 进入同一 family，限制家族总贡献 |
| `BEHAVIORALLY_REDUNDANT` | 来源不同但长期输出和风险高度相似 | 增加冗余惩罚或组内稀疏选择 |
| `CONDITIONALLY_DISTINCT` | 平时相似但在环境、容量或退出上有稳定差异 | 保留，并把条件差异交给优化器 |
| `INSUFFICIENT_EVIDENCE` | 共同样本不足 | 保留候选但设置保守来源上限 |

### 3.3 组合优化时：使用相似性结果，而不是重新猜相似性

普通优化器不会保证两个相似策略只留一个。股票层直接相加甚至可能把重复 alpha 当作双重确认并放大。因此优化器需要显式使用：

- family 总贡献上限；
- alpha source 权重上限；
- 相似性/冗余惩罚；
- 组稀疏或代表策略选择；
- alpha 正交化或组内先合成；
- 股票、行业、风格、容量、换手和成本约束。

优化器输出的是**股票级最终目标仓位**，不是把各策略独立目标仓位乘固定权重后相加。

### 3.4 运行后：监控相似性漂移

相似性会随市场环境变化。Forward/Paper 阶段继续监控 alpha 相关、持仓重叠和共同大亏日；只有持续漂移才触发 family 重分组或约束调整。不得用单个短窗口自动删除策略。

## 4. 目标数据流

```mermaid
flowchart LR
  A[外部冻结策略] --> B[Card/Plugin 技术接入]
  B --> C[Signal + PIT 校验]
  C --> D[标准化 Alpha Source]
  D --> E[Alpha 相似性与家族治理]
  E --> F[股票层约束优化器]
  F --> G[最终目标持仓]
  G --> H[与当前持仓求差并合并订单]
  H --> I[统一账户进场/出场执行模拟]
  I --> J[账户级风险、PnL 与 Review]
  J --> K[Forward 监控与相似性漂移]
```

## 5. 当前实现与目标的差距

当前已经具备：

- Strategy Card、插件和 profile 注册；
- PIT、信号字段、权重和时间校验；
- 每个策略独立的 T+1 进场模拟；
- tranche、延迟退出、止损、成本和 daily PnL；
- 收益/回撤/共同大亏/持仓重叠分析；
- 固定权重 base、leave-one-out 和 cash-funded add-one 报告；
- immutable run、paper session 和 Forward 证据框架。

当前尚不具备：

- 跨策略可比较的统一 alpha 数值语义；
- `alpha_similarity_board` 和稳定的相似性分类；
- family cap、冗余惩罚或稀疏 source selection；
- 股票层组合优化器；
- 合并后账户级单票/行业/风格/容量约束；
- 当前持仓到目标持仓的净订单生成；
- 订单净额后重新计算容量、成本和成交；
- 退出侧容量、部分成交和独立冲击成本。

现有 `combo_marginal_board` 是固定 sleeve 的诊断表，不是统一 alpha 优化器。现有 `candidate_portfolio` 是各策略先独立执行、再拼接成交和持仓，也不是共享账户执行模拟。

## 6. 工作总盘点

截至 2026-09-02，共识别 **26 项工作**：P0 11项、P1 9项、P2 6项。P0 决定架构是否成立；P1 决定结果是否接近共用账户；P2 是研究证据、规范和长期运维完善。

### 6.1 P0：接入与统一优化主链，共11项

| ID | 工作 | 当前状态 | 完成标准 |
|---|---|---|---|
| P0-01 | 拆分策略级三种结论 | 未开始 | `INTEGRATION_READY`、`OPTIMIZER_ELIGIBLE`、`SELECTED/ACTIVE` 不再混用 |
| P0-02 | 收敛 Card 最小接入合同 | 部分具备 | 只强制身份、PIT、信号、执行、风险、family、版本和 owner |
| P0-03 | 定义 alpha source schema | 未开始 | 明确数值方向、尺度、标准化、有效期、置信度和缺失语义 |
| P0-04 | 适配现有 target-weight 策略 | 未开始 | 每个现有策略能转换为统一 alpha source，无法转换时明确降级 |
| P0-05 | 构建共同日期/股票池相似性样本 | 未开始 | 避免把共同空仓、不同股票池或不同活跃期错误当相关 |
| P0-06 | 输出 alpha similarity board | 未开始 | 同时覆盖 score、选股、持仓、PnL、风险、容量和 lineage |
| P0-07 | 相似性分类与 family 治理 | 未开始 | 五类关系稳定可重放，family 元数据冻结 |
| P0-08 | 定义优化目标函数 | 未开始 | alpha、风险、成本、换手和现金的单位与权重明确 |
| P0-09 | 实现约束型股票优化器 | 未开始 | 输出股票级目标仓位并支持单票、行业、风格、容量、换手约束 |
| P0-10 | 加入 source/family 冗余约束 | 未开始 | 相似来源不会被无约束重复放大 |
| P0-11 | 组合账户级风险校验 | 未开始 | 合并持仓后的单票、行业、风格和流动性约束全部生效 |

### 6.2 P1：共用账户执行与退出，共9项

| ID | 工作 | 当前状态 | 完成标准 |
|---|---|---|---|
| P1-01 | 当前持仓到目标持仓求差 | 未开始 | 生成真实买卖变化，而不是每个策略重新开独立 tranche |
| P1-02 | 同股票订单净额与合并 | 未开始 | 策略间买卖先抵消，同向订单合并 |
| P1-03 | 合并订单后容量重算 | 未开始 | 共享 ADV/成交量预算不会被多策略重复使用 |
| P1-04 | 共用账户资金与未退出占用 | 部分具备 | 延迟退出、现金和新订单在一个资本账本内结算 |
| P1-05 | 可配置退出价格模型 | 未开始 | 支持 next open/VWAP/close 等明确退出合同 |
| P1-06 | 退出容量与部分成交 | 未开始 | 卖出同样受参与率、手数、停牌和涨跌停约束 |
| P1-07 | 买卖非对称费用与冲击 | 部分具备 | 佣金、印花税、滑点和冲击按方向独立建模 |
| P1-08 | 组合执行 Review | 未开始 | 报告净额收益、退出延迟、未平仓风险和回测/账户差异 |
| P1-09 | 优化与共用账户回归测试 | 未开始 | 固定 fixture 覆盖重复 alpha、冲突订单、容量和退出失败 |

### 6.3 P2：证据、规范与长期运行，共6项

| ID | 工作 | 当前状态 | 完成标准 |
|---|---|---|---|
| P2-01 | 可选 trial census 与研究置信度 | 已有基础 | 缺失不阻止技术接入，但不得声称精确过拟合校正 |
| P2-02 | 外部/本地信号容差对账 | 部分具备 | 使用固定 fixture 和可解释容差，不要求收益逐笔完全一致 |
| P2-03 | Schema 与实际输出收敛 | 部分具备 | 运行契约一致；展示性字段允许后置 |
| P2-04 | 60日 same-day Forward 积累 | 运行中 | 只作为真实运行证据，不阻止候选注册 |
| P2-05 | 分钟/竞价/tick 执行扩展 | 未开始 | 仅对确实依赖盘中路径的策略启用 |
| P2-06 | 历史文档和旧标签持续清理 | 本次开始 | 现行、目标和历史证据不再混读 |

### 6.4 每项工作的详细实施方案

以下内容是**开发规格**，不是完成声明。每项均说明当前问题、具体改动、输入输出、规则、测试和验收边界。文件名是建议落点；真正实现时如果发现职责冲突，可以通过 ADR 调整路径，但不能改变数据合同和验收结果。

#### P0-01 拆分策略级三种结论

**要解决的问题**

当前系统有 `READY/BLOCKED`、`SUCCEEDED/FAILED`、`OK/REJECT/NO_DECISION`，旧文档和部分 Review 又使用 Promote、Watch、Core、Window 等词。这些词同时表达“本次任务有没有跑完”“策略能不能接入”“优化器有没有采用”，导致一个技术上能用但当前没有仓位的策略容易被误写成“被拒绝”。

**具体要做的事**

1. 在 `contracts/status.py` 旁新增策略生命周期合同，建议定义三个相互独立的字段：
   - `integration_status`: `INTEGRATION_READY | INTEGRATION_BLOCKED`；
   - `optimizer_eligibility`: `OPTIMIZER_ELIGIBLE | OPTIMIZER_INELIGIBLE | OPTIMIZER_DEGRADED`；
   - `selection_status`: `SELECTED | NOT_SELECTED | NOT_EVALUATED`。
2. `ACTIVE/SHADOW` 保留为 profile 的运行方式：ACTIVE 表示允许下单，SHADOW 表示只生成观察产物；它不是第四种策略质量判断。
3. Preflight 结束后写 `integration_receipt.json`；alpha adapter 结束后写 `optimizer_eligibility.csv`；优化器结束后写 `optimizer_receipt.json`。三份产物不能相互覆盖。
4. 修改 Review 和 reporting 的展示映射：同一行同时展示运行状态、接入状态、优化资格、选择结果，不再把它们压成一个“总评级”。旧字段只做兼容读取，不能再由新流程写出。
5. 为每种非正常状态输出稳定 reason code，例如 `CARD_IDENTITY_MISMATCH`、`ALPHA_SEMANTICS_UNSUPPORTED`、`NOT_SELECTED_ZERO_MARGINAL_VALUE`，避免用自然语言判断机器流程。

**输入与输出**

- 输入：Card 校验结果、运行 manifest、alpha adapter receipt、optimizer receipt、profile run state。
- 输出：上述三类独立结论及其 `reason_codes`、证据路径、合同版本和生成时间。

**测试与验收**

- 覆盖“接入成功但不具备统一 alpha”“具备 alpha 但本次权重为零”“SHADOW 被优化器选中但不允许真实下单”“运行失败所以本次未评估”等状态组合。
- 状态机必须拒绝不可能组合，例如 `integration=BLOCKED` 却 `optimizer=ELIGIBLE`。
- 验收时从 CLI、CSV/JSON、网页 Review 三处看到相同含义；任何地方都不再用 `REJECT` 表示“优化器未选择”。

**不包含的工作**

- 不判断策略本身是否有效；不因为 Sharpe、trial census 或历史收益不足而将 `integration_status` 设为 BLOCKED。

#### P0-02 收敛 Card 最小接入合同

**要解决的问题**

Card 目前包含大量研究、准入和角色字段，但 `card_loader.py` 实际只强校验少数身份及 runtime 字段。目标不是把所有文字都变成 hard block，而是明确哪些字段真的决定“系统能否正确运行这个策略”。

**具体要做的事**

1. 将 Card 字段分成三层：
   - `required_for_integration`：身份、代码入口、参数版本、PIT、信号语义、进出场语义、硬风险、family/lineage、owner；
   - `required_for_optimizer`：alpha 表示、有效期、容量/成本标签、方向和可优化股票池；
   - `optional_research_evidence`：经济逻辑、历史表现、trial census、证伪条件、研究角色。
2. 更新 `schema/strategy_card.schema.md` 并在代码中实现对应的结构化 validator。不能只改文档而继续靠 `dict.get()` 静默补默认值。
3. Card 版本升级采用“先审计、再迁移、最后强制”的流程：先运行全量 Card audit，列出缺失字段；再批量补齐；所有注册 Card 都迁移后才启用 hard validation。
4. `family_id` 允许首次接入时标为 `unknown`，但必须明确是“未知”，不能通过空字符串假装已有谱系。精确重复检查可在 family 未知时继续运行。
5. Card 的参数只记录冻结引用或参数哈希；组合阈值、family cap、优化惩罚放在独立 portfolio policy 中，避免每张 Card 写一份可能冲突的系统规则。
6. 保留旧研究字段，但把缺失处理改成 warning/置信度标签，不再进入技术接入 hard block。

**输入与输出**

- 输入：Card YAML、registry、插件元数据、profile/runtime 配置、源码和参数文件哈希。
- 输出：`card_validation_receipt.json`，包括 schema 版本、required/optional 缺失项、源码/参数哈希和接入结论。

**测试与验收**

- 对仓库内全部注册策略运行参数化测试；任一 required 字段缺失必须有稳定错误路径。
- 测试研究字段全部缺失但技术字段完整时仍为 `INTEGRATION_READY`。
- 测试代码入口、版本、hold days、entry/exit 语义或 PIT 合同冲突时必须 BLOCKED。
- 验收标准不是“Card 字段越多越好”，而是每个 hard block 都能回答“缺它会让系统如何跑错”。

#### P0-03 定义统一 alpha source schema

**要解决的问题**

现有 `signal_board` 同时放 `score_raw`、`score`、`rank_pct` 和 `target_weight`，缺失 score 时还可能补零。零可能表示“中性”、也可能表示“该策略没有 score”，两者对优化器完全不同。统一优化之前必须先定义每个数字的含义。

**具体要做的事**

1. 新增 `contracts/alpha.py`，定义 `AlphaSourceRow`/DataFrame 合同。建议最少字段包括：
   - 标识：`run_id`、`source_id`、`strategy_id`、`strategy_version`、`family_id`；
   - 时点：`signal_date`、`decision_at`、`valid_from`、`valid_until`、`horizon_days`；
   - 标的：`stock_code`、`side`、`universe_id`、`eligible`；
   - 数值：`alpha_raw`、`alpha_normalized`、`alpha_semantics`、`confidence`；
   - 治理：`normalization_method`、`source_fingerprint`、`capacity_tag`、`missing_reason`。
2. `alpha_semantics` 采用有限枚举：`EXPECTED_RETURN`、`ZSCORE`、`PERCENTILE_RANK`、`BINARY_SELECTION`、`TARGET_WEIGHT_PROXY`。不能由优化器猜测字段含义。
3. 明确缺失语义：
   - 没覆盖这只股票是 `NOT_IN_SOURCE_UNIVERSE`；
   - 本日策略不活跃是 `SOURCE_INACTIVE`；
   - 数据缺失是 `DATA_MISSING`；
   - alpha 确实为中性才允许 `alpha_normalized=0`。
4. 每个交易日先在策略自己的可交易股票池内标准化，再进入跨策略对齐。禁止把股票池外空值补零后参与截面相关和优化。
5. 增加严格 validator：数值必须有限，`known_at <= decision_at`，有效期不能倒置，同一 source/date/stock 只能一行，策略无 score 时不能继续用默认零冒充有效 alpha。
6. 新产物为 `alpha_sources.parquet` 和 `alpha_source_manifest.json`；原 `signal_board.parquet` 保留为策略原始输出证据。

**测试与验收**

- 分别为五种 semantics 建 fixture；检查方向、标准化和缺失传播。
- 测试同一批股票只改变数值尺度时，标准化后的排序不变。
- 测试“真实零”和“无信号”不会被混为一类。
- 验收要求优化器只读取 `alpha_sources.parquet`，不得直接选择性读取各策略自定义字段。

#### P0-04 适配现有 target-weight 策略

**要解决的问题**

多数现有策略直接输出入选股票和 `target_weight`，它表达“该策略自己的目标组合”，并不天然等于预期收益。强行把 target weight 当 alpha 会把策略内部的风险约束和选股偏好混在一起，造成二次优化含义不清。

**具体要做的事**

1. 建立 adapter registry，按 Card 声明的 `alpha_semantics` 选择转换器，不按策略名称写 if/else。
2. 对已有明确 score/rank 的策略：保留原值，做截面去极值和标准化，并记录方法版本。
3. 对只有二元选股的策略：输出 `BINARY_SELECTION`，入选股为正偏好，未覆盖股票仍为 missing；是否做横截面中心化由 policy 决定并留 receipt。
4. 对只有 target weight 的策略：第一版标记 `TARGET_WEIGHT_PROXY`，把权重转换成相对偏好而不是声称为预期收益。例如在当日入选集合内做 rank/z-score，并把 adapter 置信度设为保守上限。
5. 无法确定“权重大是更看好，还是仅因风险/容量调整”时，不自动转换。该策略继续走 fixed-sleeve 兼容路径，并标记 `optimizer_eligibility=DEGRADED` 或 `INELIGIBLE`。
6. 为每个策略生成 `alpha_adapter_receipt`：原字段、转换公式、输入分布、输出分布、缺失率、极值处理、语义风险和版本哈希。
7. 逐策略建立小型黄金 fixture，固定输入与期望排序；以后策略代码或 adapter 改动必须显式更新版本。

**测试与验收**

- 增加“等权 Top-N”“按 conviction 加权”“按逆波动加权但无预测分数”三类测试，确保最后一种不会被错误解释为更强 alpha。
- 全量策略盘点必须输出三张清单：可直接适配、只能 proxy、暂不能适配。
- 验收不是强求全部策略立即可优化，而是所有策略都有确定、可审计的处理结果，且不会用默认零悄悄进入优化器。

#### P0-05 构建共同日期和共同股票池的相似性样本

**要解决的问题**

两个策略可能在不同日期活跃、覆盖不同股票池。直接 outer join 后补零会把共同空仓误当相似；只做 inner join又可能只留下极少的重叠股票，产生虚高相关。

**具体要做的事**

1. 新建 `similarity/panel.py`，从统一 alpha source 构建 pairwise 样本，而不是提前做一张全局补零宽表。
2. 每个 source 保留 `active_date_mask` 和 `eligible_universe_mask`。任意两 source 的指标都同时报告：共同活跃日数、共同股票数、各自覆盖数和覆盖比例。
3. 截面相关只在“双方当日都覆盖且都有有效 alpha”的股票上计算；Top-N 重叠在双方各自可选集合上计算；共同空仓不计为正相似。
4. 时间序列 PnL 相似性只在双方都已有可比执行结果的日期上算，并单独报告全日历零填充版本，不能混成一个数字。
5. 设最小样本规则：共同日期、每日期共同股票数、有效 pair 数任一不足时返回 `INSUFFICIENT_EVIDENCE`，不输出伪精确相关系数。
6. 输出 `similarity_sample_receipt.parquet`，记录每对 source 实际使用的日期范围、样本数、排除原因和数据 release。

**测试与验收**

- fixture 覆盖“完全错开活跃期”“相同股票池但反向排序”“不同股票池但共同风格”“共同空仓很多”等情况。
- 加入大量空白日期不能提高相似度；改变股票代码排序不能改变结果。
- 验收要求每个相似性数值都能追到确切样本集合，不允许只有一个相关系数却没有 `n_dates/n_pairs/coverage`。

#### P0-06 输出 alpha similarity board

**要解决的问题**

现有 overlap 主要基于已执行持仓和 PnL。它可以描述结果相似，但不能区分“因子相同”“选股碰巧重叠”“执行约束让最终持仓相同”。需要一张优化前的多视角相似性板。

**具体要做的事**

1. 新建 `similarity/metrics.py` 和 `similarity/board.py`。每对 source 至少输出：
   - alpha：每日 Spearman/Pearson 的均值、分位数和稳定性；
   - 选股：Top-K Jaccard、加权 overlap、方向一致/冲突率；
   - 行为：换手、持有期、活跃日和信号密度距离；
   - 结果：daily PnL、回撤、共同最差日；
   - 风险：行业、风格、市值、beta 暴露距离；
   - 执行：容量桶、流动性、预计冲击重叠；
   - 身份：family、parent、代码/参数/信号指纹。
2. 指标不强行聚成一个黑盒总分。可以另有 `redundancy_score`，但必须同时保留组成项、权重和 policy 版本。
3. board 每个无序 pair 只写一行，并保证 source A/B 交换后数值不变；对方向性指标使用明确的 left/right 字段。
4. 输出 `alpha_similarity_board.parquet/csv`、`similarity_policy_receipt.json` 和可供 Review 展示的摘要。
5. 与现有 `pnl_overlap`、`holding_overlap` 复用经过验证的算法，但不改变旧产物口径；新旧产物名称必须区分。

**测试与验收**

- 使用完全复制、完全反向、仅股票池不同、仅退出不同、仅容量不同的人工 source 验证每类指标。
- 所有 pair 都必须带样本数和证据状态；阈值改变时原始指标不变，只改变分类结果。
- 验收时能够解释“为什么被认为相似”，而不是只看到 `similarity=0.87`。

#### P0-07 相似性分类与 family 治理

**要解决的问题**

指标本身不会产生治理动作。还需要把确定性重复、同源变体、行为冗余、条件差异和证据不足区分开，并明确谁能改 family、什么时候重算。

**具体要做的事**

1. 新建 `similarity/classifier.py`，按明确优先级分类：身份/指纹精确重复优先于 family，再判断行为冗余和条件差异，样本不足最后回到保守状态。
2. `EXACT_DUPLICATE` 使用确定性证据：代码、参数、信号指纹同时一致。它可阻止重复注册，但不通过历史表现判断。
3. `FAMILY_VARIANT` 首先使用 Card/lineage 明示关系；系统推断只能给 `suggested_family_id`，经治理确认后才冻结，避免每天自动换族。
4. `BEHAVIORALLY_REDUNDANT` 使用版本化 policy：例如长期 alpha 相关、Top-K overlap、共同风险暴露同时高于阈值；不能只凭 PnL 相关一个指标。
5. `CONDITIONALLY_DISTINCT` 必须记录差异证据，如仅在不同 regime 活跃、容量层级不同、退出行为不同，而不是作为“其余全部”的垃圾桶。
6. policy 放在独立 portfolio policy 资源中，含阈值、样本下限、稳定窗口、审批人和 hash。Card 只持有 family/lineage 事实。
7. 输出 `alpha_relationships.parquet`、`family_membership.json` 和变更 receipt；历史分类不可原地覆盖。

**测试与验收**

- 分类优先级和边界值必须有表驱动测试；同一 data release + policy hash 重跑得到完全一致结果。
- 短窗口波动不能自动改 family；family 变更必须产生不可变记录。
- 验收要求每个治理动作能回溯到原始指标和 policy 条款，且证据不足默认保留候选、只限制上限。

#### P0-08 定义优化目标函数

> **SUPERSEDED — 禁止在 SAA 实施。** 目标函数、Policy 和求解器归属 FPE。SAA 的可行性投影
> 不得包含 Alpha、预期收益或新的因子观点。

**要解决的问题**

“做组合优化”不是一个算法说明。必须先冻结优化器到底奖励什么、惩罚什么、每个量的单位是什么，否则调参会变成新的回测黑盒。

**具体要做的事**

1. 写独立 ADR，第一版采用可解释的凸目标：
   `最大化 alpha收益 - 风险惩罚 - 交易成本 - 换手惩罚 - 冗余惩罚`。
2. 统一单位：alpha 转成同一持有期或年化前的预期收益尺度；风险使用同一周期协方差；成本以组合净值比例表示；换手为目标权重与当前权重差的 L1 范数。
3. 明确约束：全额/现金范围、long-only 或允许 short、单票、行业、风格、流动性、成交容量、换手和最小持仓。约束与惩罚分开：违反硬风险不能靠更高 alpha 抵消。
4. 对 alpha 没有绝对收益尺度的第一版，允许使用标准化 alpha，但必须相应把 `lambda` 固定在 versioned policy，并做灵敏度区间，而不是每日搜索最优参数。
5. 风险模型第一版建议使用“收缩股票协方差 + 行业/风格暴露硬约束”；若样本不足，降级到对角波动模型并在 receipt 中声明。
6. 定义求解失败策略：数据不完整或不可行时 fail closed，输出诊断并保留现金/上次已批准目标；不得静默改成等权后仍声称是优化结果。
7. 仓库已有 SciPy，可第一版用 `scipy.optimize` 实现连续约束问题；若 ADR 选择专用 QP 求解器，应新增依赖和锁定 solver/version，不能假设环境已有 CVXPY。

**测试与验收**

- 用两股、三股的可手算问题验证最优解、约束和目标分解。
- alpha 全零时优化器应以低风险/低换手/现金为主；成本上升时换手不能反而上升。
- 每次求解输出 objective 各组成项、约束 slack、solver status、迭代次数和 policy hash。
- 验收前必须经 ADR 冻结，不允许 Review 临时用历史收益网格挑选本次权重。

#### P0-09 实现约束型股票优化器

> **SUPERSEDED — 禁止在 SAA 实施。** 股票目标优化归属 FPE。SAA 只接收已批准目标并执行
> 无收益观点的确定性可行性投影。参见
> [Portfolio Decision Boundary](../decisions/PORTFOLIO_DECISION_BOUNDARY.md)。

**要解决的问题**

现有 `control/allocation.py` 解析固定策略 sleeve 权重，`review/combination.py` 做 add-one/leave-one-out；两者都不生成统一的股票级目标仓位。

**具体要做的事**

1. 新建 `portfolio/optimizer.py`、`portfolio/contracts.py` 和 `portfolio/policy.py`。
2. 输入固定为：当日聚合 alpha、当前账户持仓、股票风险/行业/风格暴露、可交易集合、容量和成本曲线、冻结 policy。禁止优化器自行读取各策略私有文件。
3. 输出 `target_portfolio.parquet`，每股包括 `current_weight`、`target_weight`、`delta_weight`、聚合 alpha、风险贡献、容量上限、约束状态。
4. 输出 `optimizer_receipt.json`，包括 solver、目标分解、约束 slack、输入 artifact hashes、policy hash、fallback 状态和选择的 source 列表。
5. 处理离散手数采用两阶段：先求连续目标权重，再由订单层按价格和 lot size 做确定性舍入；舍入后重新跑风险校验。第一版不要直接做混合整数优化。
6. 所有输入排序固定，随机数禁止或固定 seed，确保同一输入可重放。
7. 在 workflow 中新增显式阶段 `alpha -> similarity -> optimizer`；旧 fixed-sleeve 路径保留兼容开关，两个模式产物目录和 manifest 明确区分。

**测试与验收**

- 测试单票/行业/风格/容量/换手约束分别绑定，以及多个约束同时不可行时的诊断。
- 对相同输入重复运行，目标权重和 receipt hash 一致。
- 舍入后的目标若突破约束必须回退或再修复，不能只校验连续解。
- 验收标准是生成可执行的股票级目标，而不是生成一组策略 sleeve 权重。

#### P0-10 加入 source/family 冗余约束

> **SUPERSEDED — 禁止在 SAA 实施。** source/family 对优化目标的合成与约束归属 FPE；SAA
> 可以保留相似性证据和归因，但不得据此生成第二套股票目标。

**要解决的问题**

即使股票优化器有单票和行业约束，复制两份相同 alpha 仍可能让这些股票的聚合分数翻倍。相似性必须在 alpha 合成阶段产生实际约束，不能只做报告。

**具体要做的事**

1. 新建 `portfolio/alpha_blender.py`。推荐流程为：source 内标准化 → family 内合成/选代表 → family 间加权 → 得到股票级聚合 alpha → 股票优化。
2. `EXACT_DUPLICATE` 只允许一个 canonical source 进入合成，其余保留 attribution 但贡献为零。
3. `FAMILY_VARIANT` 应用 family contribution cap；组内可先等权、置信度加权或用冻结的冗余惩罚求权重，但必须在 policy 中明确。
4. `BEHAVIORALLY_REDUNDANT` 使用相似度矩阵构造冗余惩罚，或使用组内稀疏选择。第一版优先连续惩罚，避免引入难以稳定求解的整数“二选一”。
5. `INSUFFICIENT_EVIDENCE` 不删除 source，但设置保守 source cap；`CONDITIONALLY_DISTINCT` 保留其条件活跃信息供 blender 使用。
6. 记录 source 到股票最终 alpha 的 attribution。最终仓位是统一优化结果，但仍能回答每个 source 对聚合 alpha 的贡献。
7. family cap 是“alpha 贡献上限”而不是简单的最终持仓权重上限；文档和代码要定义可计算的贡献口径，防止概念含糊。

**测试与验收**

- 最关键的 clone invariance 测试：加入一份完全复制的 source 后，聚合 alpha 和最终股票目标基本不变。
- 同 family 三个变体的总贡献不能突破 family cap；删除其中一个不应导致无关 family 权重跳变。
- attribution 合计必须回到聚合 alpha，允许误差只来自明确的标准化和数值容差。
- 验收时能证明相似性会改变优化输入，而不是只多出一张 board。

#### P0-11 组合账户级风险校验

**要解决的问题**

现有 `execution/risk.py` 按 `strategy_id` 分组验证单策略 sleeve。两个策略各自都不过限，不代表合并账户后的同一股票、同一行业或同一风格不过限。

**具体要做的事**

1. 新建 `portfolio/risk.py`，对最终股票级目标和舍入后目标分别做账户级校验。
2. 最少覆盖：gross/net exposure、现金、单票、行业、风格因子、beta、市值桶、流动性、容量、集中度、换手和未退出头寸。
3. PIT 行业数据可复用 `attach_pit_industry`，但缺失时必须 fail closed 或按 policy 使用更保守上限，不能把未知行业当成不过限。
4. 优化器内部约束和优化器外部独立校验都要存在。外部校验是防止求解、舍入、订单合并或数据映射错误的第二道检查。
5. 输出 `portfolio_risk_board.parquet` 和 `portfolio_risk_violations.json`，每条包括实际值、上限、超限量、数据状态和来源。
6. 若执行后实际持仓偏离目标，还需对实际持仓再校验一次，并把差异交给 P1-08 Review。

**测试与验收**

- 构造两个各持 6% 同一股票的 sleeve，验证组合账户能识别 12% 暴露。
- 测试行业缺失、股票多重来源归因、short 符号、现金和延迟退出。
- 任何 hard risk breach 都不得生成可执行订单；warning 阈值可继续但必须进入 receipt。
- 验收要求风险校验的输入是账户合并持仓，而不是重新按策略分组。

#### P1-01 从当前持仓到目标持仓求差

**要解决的问题**

现有策略每天各自生成信号并创建 tranche，更接近“每个策略重新开自己的小账户”。统一优化后，系统已有一份账户持仓，只需要交易到新的目标，而不是把所有目标都当成新买入。

**具体要做的事**

1. 新建 `portfolio/rebalance.py`，读取上一个已发布账户快照和本日 `target_portfolio`。
2. 以复权和公司行动处理后的实际 shares 为账本真相，计算 `target_shares - current_shares`。目标权重只作为计算中间值，不能直接当订单。
3. 用本日允许使用的参考价和账户净值将目标权重转换为 shares，再按 lot size 舍入；卖出需考虑可卖数量、T+1 冻结股和未结算交易。
4. 输出 `rebalance_intents.parquet`：`stock_code`、当前/目标 shares、delta、方向、参考价、notional、优先级、不可交易原因。
5. 区分“目标为零所以主动退出”“目标降低所以部分减仓”“现有持仓因停牌无法调整”“目标新增”。这些 reason code 直接影响 Review。
6. 对目标中不存在但账户仍持有的股票生成退出意图；不能因为优化器不再输出该股票而把仓位从账本中消失。

**测试与验收**

- 覆盖新增、加仓、减仓、清仓、目标不变、零股、手数舍入、价格缺失和 T+1 不可卖。
- current=target 时订单必须为空；先有 5% 再目标 7% 时只买 2% 的等价 shares。
- 所有 delta 加回 current 后必须能重建舍入后的 target；无法达到的部分保留为 residual，不得伪装成交。

#### P1-02 同股票订单净额与合并

**要解决的问题**

如果先按 source/策略生成订单，同一天可能出现 A 买某股、B 卖同一股，或多个 source 同向买入。真实共用账户应先在账户层求净变化，否则会虚增成交额、费用和容量占用。

**具体要做的事**

1. 新建 `execution/netting.py`，以账户级 `rebalance_intents` 为主输入。若为了 attribution 保留 source intents，先聚合到 stock，再生成唯一的账户订单。
2. 同股票、同市场、同执行窗口的买卖相抵；净额为零时不向市场发送订单，也不收取虚构交易费用。
3. 不同执行窗口不能盲目抵消，例如开盘必须卖、收盘才买；第一版只对同一 `execution_bucket` 净额。
4. 生成 `netted_orders.parquet` 和 `order_attribution.parquet`。前者是实际市场订单，后者记录各 source 对目标变化的贡献。
5. 成交、成本和滑点先在账户净订单上计算，再按冻结的归因规则分摊回 source。默认按绝对目标贡献比例分摊，不能对冲前的毛订单各算一遍成本。
6. 输出净额节省指标：gross intended notional、net market notional、netting ratio 和 avoided turnover。

**测试与验收**

- A 买 100、B 卖 60，市场订单必须只买 40；A 买 100、B 卖 100 时市场订单为空。
- 两个 source 同向买入能合并为一个订单，attribution 合计等于该订单。
- 不同执行窗口、不同 side 权限或不同账户的订单不能被错误抵消。
- 验收以 `netted_orders` 为执行器唯一输入，旧策略级 fills 不再直接拼成账户 fills。

#### P1-03 合并订单后重新计算容量

**要解决的问题**

当前每个策略独立应用 participation rate，可能让多个策略重复使用同一股票的 ADV 容量。净额后，真实市场只看到一张账户订单，因此容量必须对净订单和当日累计成交重新计算。

**具体要做的事**

1. 在 `execution/capacity.py` 建立账户级容量预算：基于滞后 ADV、当日可用 volume、participation rate、方向和 execution bucket。
2. 容量输入必须是净额订单；若多个订单分时段执行，要扣除同日之前已成交和仍在挂单的数量。
3. 对每股输出 requested、available、filled 和 residual shares/notional；不能只返回 `can_enter` 布尔值。
4. 部分成交后的 residual 进入账户状态，按 policy 决定次日继续、重新优化还是取消。默认不自动追单，避免越过下一日新目标。
5. 容量和最小成交金额使用 signal/decision 时可得的数据，继续保持滞后 ADV，禁止用当日收盘后全量成交额决定早盘 fill。
6. source attribution 在账户 fill 完成后按订单贡献比例分配，确保所有 source 分享同一容量上限。

**测试与验收**

- 两策略各请求同股 2% ADV 时，账户上限 2% ADV 的场景只能总成交 2%，不能成交 4%。
- 买卖净额降低后，容量占用应相应下降；净额为零不占容量。
- 覆盖多 execution bucket、部分成交、无 ADV、停牌和极小订单。
- 验收要求 `sum(filled_notional) <= account_capacity_budget` 在股票/日期/窗口层均成立。

#### P1-04 共用账户资金与未退出占用

**要解决的问题**

已有 accounting 支持 tranche、延迟退出和现金裁剪，但策略仍是独立计算。真实账户中，卖不掉的旧仓继续占用资金和风险，新订单只能使用同一份可用现金。

**具体要做的事**

1. 新建或重构为 `execution/account.py`，定义不可变 `AccountSnapshot`：现金、持仓 shares、冻结 shares、待结算现金、未完成订单、净值、融资/借券状态。
2. 每日流程固定为：载入前一快照 → 公司行动/估值 → 处理可执行退出 → 更新现金/可卖量 → 处理净买入 → 重新估值 → 发布新快照。
3. 明确 A 股 T+1：当天买入的 shares 当天不可卖；卖出所得资金何时可用于当日再买由冻结 settlement policy 决定。
4. 延迟退出仓位继续按市价计入 NAV、单票/行业风险和资本占用；不能到达理论 exit date 就从账本删除。
5. 若可用现金不足，按账户订单优先级统一裁剪；不能每个策略先各自使用完整 capital base 再相加。
6. 输出 `account_snapshot.parquet/json`、`cash_ledger.parquet`、`open_orders.parquet`，全部带前一快照 hash 和本次交易 hash。

**测试与验收**

- 覆盖卖出失败继续占资、卖出部分成交、同日买入不可卖、现金不足统一裁剪、估值价格缺失。
- 每日必须满足会计恒等式：期末现金 + 持仓市值 + 应收/应付 = 期末净值，并能从交易流水重建。
- 重跑同一前置快照和订单得到同一新快照；快照不可原地修改。

#### P1-05 可配置退出价格模型

**要解决的问题**

进场已经有 next open/VWAP/close 选择，退出侧的合同不够独立清晰。持有期到期、止损、目标降仓可能在不同时间触发，也不应统一用同一个模糊价格。

**具体要做的事**

1. 在 Card/runtime 中新增明确退出合同：`scheduled_exit_model`、`risk_exit_model`、`rebalance_exit_model`，第一版支持 `next_open | next_vwap | next_close`。
2. 区分“信号产生时间”“退出意图生成时间”“最早可成交时间”“实际成交时间”。止损若仅使用日线收盘触发，最早成交只能是下一交易日，不得用同日最低价回填。
3. 新建 `execution/exit_models.py`，只负责把退出意图映射到可用市场 bar 和参考价格，不负责容量与费用。
4. 每份退出意图写 `trigger_reason`、`trigger_at`、`earliest_execution_at`、`price_model`、`price_source`。
5. 缺少所选价格时默认不成交并保留仓位；除非 policy 明确允许 fallback，且 fallback 模型和 reason 写入 receipt。
6. target rebalance 产生的卖出与持有期/止损退出在进入 netting 前合并优先级，避免同一股多次卖出。

**测试与验收**

- 对 next open/VWAP/close 分别用固定 bar 验证成交价；周末/停牌顺延使用交易日历。
- 收盘触发止损不能在同日收盘之前成交；价格缺失不能使用未来日期回填。
- 验收要求每一笔 exit fill 都能追溯到触发事件和明确价格模型。

#### P1-06 退出容量与部分成交

**要解决的问题**

现有退出主要判断能不能卖，并允许延迟；但如果只能卖出一部分，系统需要持续持有剩余仓位并计算其风险、成本和 PnL。卖出也会冲击市场，不能假设无限容量。

**具体要做的事**

1. 将账户级容量模块同时用于 BUY 和 SELL，买卖可使用不同 participation rate 和冲击曲线。
2. 卖出 requested shares 先受可卖 shares、停牌、跌停锁定、lot/零股规则和剩余容量限制，再得到 partial fill。
3. 对未成交部分建立 `exit_residual`，保留原 trigger、首次计划退出日、累计延迟日数和每日尝试记录。
4. `max_exit_delay` 只触发风险升级和 Review 告警，不能在第 N 天凭空按收盘价强制清仓；若要估值退出，必须作为单独的分析情景而非真实 fill。
5. 延迟期间持续 mark-to-market、计入风险和现金占用。后续优化器应把这部分当不可立即改变的 current holding。
6. 输出 entry/exit 分开的 fill ratio、delay distribution、residual notional 和因跌停/停牌/容量导致的失败原因。

**测试与验收**

- 1000 股只可卖 400 股时，剩余 600 股必须出现在下一账户快照和 residual 队列。
- 连续跌停五天不能生成虚假成交；解锁后再按当日容量成交。
- 退出容量与同股新增买单净额的先后关系必须由 policy 固定并有测试。
- 验收时持仓数量严格按实际 fill 变化，不按理论 exit date 变化。

#### P1-07 买卖非对称费用与冲击

**要解决的问题**

当前 `ExecutionConfig.one_way_cost` 更接近统一费率，不能准确表示买卖两侧不同的佣金、印花税、过户费、价差和市场冲击；净额前算费用还会重复收费。

**具体要做的事**

1. 新建 `execution/costs.py` 和版本化 `CostPolicy`，至少拆分：买/卖佣金、最低佣金、卖出印花税、过户费、固定滑点、spread、非线性冲击。
2. 所有费用以账户净 fill 为输入；先确定 shares 和成交价，再计算费用，最后更新现金。
3. 冲击函数使用方向、notional/ADV、执行窗口和流动性桶。第一版可采用分段或平方根模型，但参数必须来自冻结 policy，不得在 Review 回看收益后选择。
4. buy 和 sell 分别输出 `explicit_fee`、`slippage_cost`、`impact_cost`、`total_cost`；round-trip 只作为报告汇总，不写回单笔 fill。
5. 支持最低佣金导致的小单非线性，并与 lot size/最小订单策略联动。
6. 保留旧 `one_way_cost` 兼容入口，但新模式启用后不能同时重复收费；manifest 记录实际 cost model/version/hash。

**测试与验收**

- 同 notional 买入和卖出的总费用应因印花税等不同；小单能触发最低佣金。
- 合并两张同向小单后最低佣金只计算一次；完全对冲且不下市场订单时费用为零。
- 冲击随参与率提高不下降；费用分项合计严格等于现金流水中的 total cost。

#### P1-08 组合执行 Review

**要解决的问题**

统一优化的目标收益与真实账户收益会因舍入、净额、容量、现金、停牌、退出延迟和成本产生差异。没有组合执行 Review，就无法判断优化结果到底有没有被真正实现。

**具体要做的事**

1. 新建 `review/portfolio_execution.py`，连接 target、rebalance intents、netted orders、fills、account snapshots、risk boards 和 source attribution。
2. 至少输出以下分解：
   - target vs actual 持仓偏差和 tracking error；
   - gross intents vs net orders 的净额节省；
   - entry/exit fill ratio、容量截断和延迟；
   - 显性费用、滑点、冲击和机会成本；
   - 未退出仓位、现金占用和风险超限；
   - 理论优化组合、可执行目标和实际账户 PnL 的桥接；
   - source/family 对 alpha、目标仓位和实际 PnL 的 attribution。
3. 输出 `portfolio_execution_board.parquet`、`target_actual_bridge.parquet`、`account_pnl_bridge.parquet` 和摘要 JSON。
4. Review 只读既有 receipt 和账本，不重新求解另一组更好看的权重，也不修改 fill。
5. 旧 fixed-sleeve `combo_marginal_board` 可并排保留作历史诊断，但页面必须明确“不是本次统一优化结果”。
6. 对未能量化的 opportunity cost 标记为 unavailable，不用未来最优价格虚构损失。

**测试与验收**

- 用完整小型日序列从 target 到 fill 到 PnL 对账，所有桥接项必须相加还原实际结果。
- 净额节省、部分成交、延迟退出、价格差和费用每项能单独打开/关闭并看到预期变化。
- 验收要求用户能回答“优化器想持有什么、实际持了什么、差异为何产生、差异损失多少”。

#### P1-09 优化器和共用账户回归测试

**要解决的问题**

这些模块彼此耦合，单元测试通过仍可能在端到端流程中重复容量、丢仓位或破坏会计恒等式。需要一组专门针对组合与账户语义的稳定 fixtures。

**具体要做的事**

1. 新建小规模合成市场 fixture：3–8 只股票、2–4 个 alpha source、多个行业、可控 ADV、停牌/涨跌停和明确价格路径。
2. 建立必须长期保留的场景：
   - clone alpha 不放大目标；
   - 同股相反订单净额为零；
   - 多 source 共享容量；
   - 卖不掉的仓位继续占用资金；
   - 部分退出跨日延续；
   - 买卖非对称费用；
   - 当前到目标只交易差额；
   - 优化不可行时 fail closed；
   - 所有 PIT/decision 时间不读取未来数据。
3. 保存关键黄金产物：alpha board、similarity、optimizer receipt、orders、fills、account snapshot 和 Review bridge。只在合同版本明确升级时更新。
4. 增加性质测试/不变量：权重与现金边界、容量上限、会计恒等式、attribution 对账、确定性重跑。
5. CI 分层：快速单元测试每次运行；端到端黄金 fixture 每次提交运行；较长历史回放按计划运行。
6. 新旧 fixed-sleeve 模式保留并行回归，确保迁移期间旧流程没有被意外改变。

**验收标准**

- P0/P1 任一模块没有对应 fixture 和 receipt 断言不能标记完成。
- 端到端 fixture 从相同 immutable inputs 重跑应产生相同关键 artifact hash。
- 故意制造重复 alpha、双重容量、虚假退出或双重收费时，测试必须失败而不是只产生 warning。

#### P2-01 可选 trial census 与研究置信度

**要解决的问题**

trial census 有助于判断研究证据完整性，但外部已验证策略不一定能把全部试验谱系搬进本项目。缺失不应阻止技术接入，也不能被系统解释成“已完整校正过拟合”。

**具体要做的事**

1. 将研究证据状态定义为 `ABSENT | DECLARED | PARTIALLY_VERIFIED | VERIFIED`，与 integration/optimizer 状态分离。
2. 现有 `review/trial_census.py` 保留为证据生成模块，但 `review/decision.py` 不再因 census 缺失把技术接入改成 Watch/Reject。
3. 如果 optimizer policy 使用 `confidence`，研究证据最多影响 source cap 或置信度，不可覆盖 alpha/风险硬约束；具体映射必须有单独 policy 和上限。
4. Card 可声明研究试验数、选择流程和外部报告引用；系统只对可得部分做一致性检查，不推断缺失的试验次数。
5. 报告明确区分“未提供”“仅申报”“本地可验证”，禁止把 absence 展示成 0 次试验。

**测试与验收**

- Card 完全无 census 但技术合同完整时仍 `INTEGRATION_READY`。
- 声明和本地证据冲突时产生研究 warning，不篡改技术运行结果。
- Review 不能声称已做 DSR/PBO/FDR，除非相应输入和计算确实存在。

#### P2-02 外部与本地信号容差对账

**要解决的问题**

外部策略和本地实现可能因数据 release、PIT 修复、股票池或价格口径不同而有合理差异；要求整段收益逐笔完全相同不现实。但没有最小对账，又无法确认 adapter 是否实现错了策略。

**具体要做的事**

1. 为每个接入策略保留小型、可分发的 input fixture 或 source fingerprint，并固定参数/代码版本。
2. 对账层级依次为：日期与股票集合、方向、排序、目标权重、关键中间字段；收益只作为非硬性的结果观察。
3. 每个字段使用明确容差：集合用 precision/recall/Jaccard，排序用 rank correlation，连续权重用绝对/相对误差；容差写入 adapter policy。
4. 输出 `signal_reconciliation_receipt.json/csv`，列出 matched、missing、extra、value mismatch 和归因 reason。
5. 合理差异必须明确归到 `DATA_RELEASE`、`PIT_FIX`、`UNIVERSE_POLICY`、`EXECUTION_CONVENTION` 等稳定类别；无法解释的核心逻辑差异才阻止接入。
6. 外部 fixture 更新必须同时升级其 fingerprint 和批准记录，不能为通过测试随手放宽容差。

**测试与验收**

- 覆盖股票集合少量变化、同集合排序错乱、权重舍入、PIT 修复导致的预期差异。
- 关键方向反转或大面积选股不一致必须失败；收益略有差异但信号一致不应失败。
- 验收要求接入者能解释“本地实现是否还是同一套策略逻辑”，而不是证明外部回测收益完全可复制。

#### P2-03 Schema 与实际输出收敛

**要解决的问题**

文档 schema、writer、reader 和测试若不同步，字段看似存在却可能从未产出，或者实际产物变化后下游静默读取默认值。该项主要是运行规范，不扩大业务门槛。

**具体要做的事**

1. 建立 artifact catalog：每个产物列 owner、writer、reader、schema version、required 字段、可选展示字段和弃用时间。
2. schema 变更必须按顺序提交：定义 vNext → writer 产出 → validator/test 通过 → reader 兼容 → 文档更新 → 旧版弃用。禁止只写 schema 不写代码。
3. 对关键 JSON/CSV/Parquet 增加运行时 schema validator，尤其是 alpha、similarity、optimizer receipt、orders、fills、account 和 Review bridge。
4. 展示性字段可以可选；影响资金、持仓、时间、方向、风险和状态的字段必须 required 且不得静默默认。
5. manifest 记录每个 artifact 的 schema version 和 hash；reader 遇到未知 major version 应拒绝读取。
6. 增加 CI 检查：文档声明的关键字段在 fixture 产物中存在，writer/reader 对 version 的支持矩阵一致。

**测试与验收**

- 删除任一 required 字段、改变类型或写入未知 enum 时 validator 必须失败。
- 老版本 reader 兼容期行为有测试；到期后有明确错误，不做静默字段猜测。
- 验收以真实运行产物为准，书面 schema 不再声称尚未实现的字段已经存在。

#### P2-04 累积 60 个 same-day Forward session

**要解决的问题**

Forward 证据验证系统在真实时间顺序下能否稳定运行，不是策略接入的前置有效性考试。样本只能随交易日自然增长，不能用历史重跑冒充 same-day。

**具体要做的事**

1. 延续现有 immutable paper session，每日记录计划时间、实际运行时间、data release、代码/配置 hash、成功/失败和补跑原因。
2. 只有在该交易日按计划生成、且输入在当时可得的 session 计入 `same_day_count`；事后补跑单列为 replay。
3. 60 日期间若代码、Card、adapter、optimizer policy 有重大版本变化，按版本分段统计，不能把不同合同样本直接混成一个稳定性结论。
4. 每日监控数据缺失、信号数量漂移、相似性漂移、优化可行性、fill、退出 residual、账户对账和风险 breach。
5. 失败日保留且计入运行可靠性分母，不能删除后只累计成功日。
6. 该证据可影响 `ACTIVE` 决策，但不阻止策略注册、技术接入或 SHADOW 运行。

**测试与验收**

- same-day、replay、missing 和 invalid session 分类有确定规则和测试。
- Dashboard/报告能按 contract version 分段，且 60 只统计有效 same-day session。
- 不设虚假完成日期；达到 60 日后再做稳定性复核。

#### P2-05 分钟、竞价和 tick 执行扩展

**要解决的问题**

日频 next open/VWAP/close 足以验证多数短周期策略，但依赖竞价队列、分钟触发或盘中止损的策略不能用日线近似后还声称执行已验证。

**具体要做的事**

1. 只对 Card 明确声明 intraday dependency 的策略启用；其他策略继续使用简单日频模型。
2. 新增独立 execution plugin 和数据合同：事件 timestamp、exchange timezone、auction phase、quote/trade 字段、known_at 和数据完整性。
3. 竞价模型需明确可成交量、价格形成和队列假设；tick/分钟模型需处理撮合顺序、部分成交、撤单和当日累计容量。
4. intraday 结果仍写入统一 orders/fills/account schema，不另建无法对账的账户体系。
5. 缺少必要行情时明确 `UNVERIFIABLE_INTRADAY_EXECUTION`，不自动回退到日线最低/最高价。
6. 计算和存储成本较高，先以策略级 feature flag 和小样本回放验证，再扩到日常运行。

**测试与验收**

- 时间顺序测试禁止触发前成交；竞价未成交能进入后续订单状态；同日多次 fill 累计不突破容量。
- 日频和 intraday 模式对不依赖盘中路径的简单 fixture 应能在合理容差内对账。
- 验收要求 Card 声明、数据能力和实际 simulator 一致，不是所有策略一刀切升级。

#### P2-06 历史文档和旧标签持续清理

**要解决的问题**

项目已有现行架构、旧蓝图、日期证据和 archive。若不标状态，旧的 Promote/Watch、策略有效性准入和 fixed-sleeve 组合说明会被误当成当前设计。

**具体要做的事**

1. 每份非归档文档增加状态：`CURRENT | TARGET | HISTORICAL | EVIDENCE`，并标最近核对日期和权威替代文档。
2. `docs/index.md` 保持唯一权威阅读顺序；新方案必须从入口可达，旧计划入口必须明显指向当前工作盘点。
3. archive 和日期证据保持不可变，不回写历史结论；只在目录/入口说明其历史口径。
4. 增加文档检查脚本：本地链接、失效文件路径、重复术语、旧状态标签、声称已实现但模块不存在的关键句。
5. 代码/Schema 真正实现每个 P0/P1 项时，同一提交更新本文状态、CURRENT_STATE、artifact catalog 和用户指南。
6. 每个版本发布前做一次文档与真实产物抽样对账，避免“方案先写了，后来被误读成代码已经有了”。

**测试与验收**

- CI 中 Markdown 链接和引用路径通过；入口文档不再把历史计划当当前事实。
- 搜索 Promote/Watch/Core/Window 等旧词时，每处要么是明确历史语境，要么有当前定义。
- 验收要求读者只看 README、docs/index 和本文，就能区分当前实现、目标能力和历史证据。

## 7. 建议实施顺序

1. 先完成 P0-01 至 P0-04，明确策略进入系统后到底交付什么。
2. 再完成 P0-05 至 P0-07，把相似性变成独立、可审计的输入层。
3. 实现 P0-08 至 P0-11，形成股票级优化和账户级风险闭环。
4. 完成 P1-01 至 P1-09，让优化结果能在真实共用账户假设下验证。
5. P2 与 Forward 持续推进，不阻塞前四步。

不要先在现有 add-one 表上继续堆规则；该表可以保留作历史 sleeve 诊断，但不应成为新优化架构的核心。

## 8. 文档全量审查结果

本次盘点覆盖 `docs/` 下原有 **39个文件**，按处理方式分为：

- **11个现行文档需直接校正**：架构6个、指南2个、索引1个、当前状态1个、历史蓝图入口提示1个；
- **9个现行专项文档已审阅但不需改变业务语义**：每日刷新、市场状态、数据指南、4个运维说明、2个决策记录；
- **19个日期证据或历史文件保持原文**：10个 `archive/`、3个 `evidence/`、2个 `research/`、4个已标历史的计划。

### 8.1 直接校正范围

| 文档 | 原问题 | 处理原则 |
|---|---|---|
| `README.md` | 把准入描述为策略效果和组合边际终审 | 改为技术接入优先，并声明统一优化尚未实现 |
| `docs/index.md` | 缺少新边界入口 | 把本文加入权威阅读顺序 |
| `PLAIN_LANGUAGE_OVERVIEW.md` | Card、单策略收益、trial、组合录取混为一体 | 按接入、相似性、优化、运行监控重写 |
| `STRATEGY_IMPORT_GUIDE.md` | 强制 trial census 和完全外部对账 | 改为最小技术包，研究证据可选 |
| `ARCHITECTURE.md` | 数据流直接进入单策略/组合终审 | 增加 alpha 标准化、相似性层、优化器和共用账户目标边界 |
| `GLOSSARY.md` | Promote/Watch、生命周期和策略角色继续表示策略好坏 | 增加三种策略级结论并废止混用 |
| `PROJECT_STRUCTURE.md` | 把 combo marginal 当作组合能力 | 明确它只是固定 sleeve 诊断 |
| `TECHNICAL_DESIGN.md` | Core/Window/Reject 规则仍是历史策略有效性门槛 | 标记为历史设计，指向本文 |
| `THREE_STAGE_ARCHITECTURE.md` | “值得运行/达到接受标准”容易被理解为策略有效性准入 | 明确三阶段首先评价运行完整性，不替代 optimizer selection |
| `PYTHON_LAYERING.md` | 缺少目标 similarity/portfolio 模块位置 | 增加目标目录职责，并明确当前尚未建立 |
| `CURRENT_STATE.md` | 下一步仍以旧研究终审和固定组合为中心 | 增加本次边界修正与26项工作入口 |

`schema/strategy_card.schema.md`、`schema/review_outputs.schema.md` 和扩展 Card README 不在上述39个 `docs/` 文件内，但同样需要同步说明当前机器合同与目标合同的差别。

### 8.2 保留原文的范围

日期证据、发布记录和 `docs/archive/` 不因新架构判断而改写历史结论。它们只在入口处被标明为历史口径；否则会破坏当时审计证据的不可变性。

## 9. 验收标准

这轮文档工作完成的标准：

- 任何入口文档都不再把 Card 当作策略有效性证明；
- 任何入口文档都不再声称现有 combo marginal 是统一优化器；
- 相似策略的四层治理位置和责任清楚；
- 技术接入、优化资格、正式选择、运行状态互不混用；
- 26项工作有统一编号，旧计划不再被当成当前待办；
- 当前实现与目标实现始终有明确标签。

## 10. 仍需在实施前定案的问题

以下问题不影响本次架构结论，但会改变代码接口，实施前必须形成独立 ADR 或冻结配置：

1. 统一 alpha 使用预期收益、横截面 z-score、百分位排名，还是同时支持多种表示；
2. 现有只输出 `target_weight` 的策略怎样转换为 alpha，哪些策略只能保留 fixed-sleeve 兼容模式；
3. 相似性分类的共同样本下限、阈值和稳定窗口；
4. family 上限由配置、Card 还是独立 portfolio policy 持有；
5. 优化器采用凸优化、分层组内合成还是带稀疏约束的混合流程；
6. 风险模型使用股票协方差、因子模型还是两阶段近似；
7. 退出模型第一版只做日频 next open/VWAP/close，还是同时覆盖分钟/竞价策略；
8. `SELECTED/ACTIVE` 如何写入 immutable optimizer receipt，并与现有 profile ACTIVE/SHADOW 兼容。

在这些问题定案前，不应把阈值硬编码进 Strategy Card，也不应让 Review 临时求解另一套权重。
