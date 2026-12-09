> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# 下一阶段职责、研究清单与工程路线

> 文档状态：历史计划与备忘，不是当前实现清单。当前执行顺序、状态和入口以
> [CURRENT_STATE.md](../operations/CURRENT_STATE.md) 与
> [THREE_STAGE_ARCHITECTURE.md](../architecture/THREE_STAGE_ARCHITECTURE.md) 为准。2026-09-01 后的 Card 定位、相似策略治理、统一 alpha 和26项工作盘点以
> [STRATEGY_ADMISSION_AND_SIMILARITY.md](../architecture/STRATEGY_ADMISSION_AND_SIMILARITY.md) 为准；本文正文保留当时历史判断，不作为当前待办。

盘点日期：`2026-07-13`。

范围更新：当前阶段暂停新增策略研究和结果展示开发，只实施 [CORE_FRAMEWORK_IMPLEMENTATION_PLAN.md](CORE_FRAMEWORK_IMPLEMENTATION_PLAN.md) 中的通用框架。本文第 2.2 节和第 4 节保留为未来备忘，不进入当前里程碑。

本文回答五个问题：哪些策略在外部独立研究、哪些能力必须留在当前项目、怎样让人看懂真实运行、通用框架还缺什么，以及当前文档怎样保持与代码一致。

## 1. 当前边界

当前项目已经能把 `e5c`、`industry_heat/tradable_diffusion_v1`、`lhb_overlay`、`moneyflow_repair` 放进同一个 registry，生成统一信号，经过 T+1 可成交检查、滚动持仓会计、组合资金占用和历史 paper replay。

这只证明第一版工程链路已经贯通，不代表四个策略都有效，也不代表已经具备自动启停或实盘能力。策略研究和框架工程从现在开始分开：

```text
外部项目：发现和选择策略公式、阈值、参数档案
当前项目：重建固定版本、统一回测、组合终审、市场启停、paper 观测
```

外部研究过程不迁入本项目。候选冻结后，只迁入正式策略模块、策略卡、批准参数和必要的验证证据。

## 2. 需要独立研究的策略线

### 2.1 已迁入但仍需在外部继续研究

| 策略线 | 独立收益来源 | 外部研究要解决的问题 | 当前项目只接收什么 |
|---|---|---|---|
| E5c | 截面趋势/结构延续 | 复现真正的 E5c 生产公式与因子 PIT；研究 D5/D10 固定版本 | 冻结公式、因子版本、参数档案和信号对照 |
| 行业热度 | 情绪扩散的板块 beta + 板块内 alpha | 研究退潮识别、非涨停可成交 alpha、不同市场 profile | 固定候选版本和有限 approved profiles |
| 资金流修复 | 资金承接后的反转 | 把纯资金背离与价值/低波/小市值暴露拆开；审计单位 | 独立候选版本、单位说明、残差暴露报告 |
| LHB overlay | 盘后事件信息 | 按上榜原因、机构席位、净买入强度拆事件；补真实发布时间 | 固定事件定义、PIT 时间戳和 D1/D3 版本 |

四条线不应在当前项目里现场调阈值。当前项目负责用同一把尺子确认：固定版本是否还能赚钱、何时赚钱、和已有策略是否一起亏。

### 2.2 值得新增的独立短周期策略族

优先研究与现有四条线收益机制不同的策略，而不是继续给同一行业热度公式加因子。

| 优先级 | 候选策略族 | 核心机制 | 关键数据 | 与现有策略的隔离要求 |
|---|---|---|---|---|
| P0 | 涨停生态延续/炸板反转 | 连板高度、封单、炸板率变化驱动 D1-D3 | 完整 `limit_list_d`、封板/开板、涨跌停可成交状态 | 不使用行业热度 gate，单独验证情绪微观结构收益 |
| P0 | 集合竞价与跳空路径 | 隔夜信息在开盘竞价后的延续或回吐 | 竞价、开盘 30 分钟、逐笔或分钟数据 | 不使用 LHB 标签，收益来自开盘路径而非事件筛选 |
| P1 | 公告事件漂移 | 业绩预告、回购、增减持等盘后事件的 D1-D5 后效 | 公告真实发布时间、事件结构化字段 | 与 LHB 分开，按公告类型独立建账 |
| P1 | ETF/行业资金溢出 | ETF 或行业指数资金先动，成分股后反应 | ETF 申赎/成交、行业指数、PIT 成分 | beta 来源必须是可交易资金流，不复用个股 moneyflow 打分 |
| P1 | 流动性冲击修复 | 放量下跌、尾盘冲击、短期流动性枯竭后的反弹 | OHLCV、分钟成交、尾盘成交占比 | 去除价值、低波、小市值暴露后仍需有残差收益 |
| P2 | 指数调整/被动资金事件 | 纳入剔除、权重调整带来的可预期被动交易 | 指数公告时间、PIT 成分权重 | 按事件日历建账，不和普通截面因子混合 |

第一轮建议只并行 P0 两条和 P1 公告事件。每条先形成独立 daily PnL，再讨论组合；若候选必须依赖另一个策略才能产生收益，应登记为 overlay 或 gate，不冒充独立策略。

## 3. 必须在当前项目完成的能力

### 3.1 市场行情与数据健康

当前项目负责读取正式日线、限价、行业、基准和事件数据，并在每次运行保存数据版本、覆盖日期、更新时间和异常。必须补：

- 历史 ST/PIT 状态，替代静态 ST 回退；
- LHB 实际发布时间；
- moneyflow 字段单位和供应商口径；
- option PCR 发布时间；
- 输入文件指纹和数据新鲜度报告；
- 复权、停牌、退市、新股和交易日历的统一规则。

行情特征的“正式计算和每日快照”属于当前项目；阈值如何搜索、哪个新 regime 定义更有效，放在外部研究，冻结后再迁入。

### 3.2 统一回测与组合会计

以下内容不能让每个策略自行实现：

- T+1 open/VWAP/close 执行；
- 涨跌停、停牌、跳空、ST、成交额和参与率过滤；
- D1/D3/D5/D10 滚动 tranche、延迟退出和现金占用；
- 成本、滑点、容量和冲击情景；
- 统一 benchmark、绝对收益与超额收益；
- 日度 PnL、持仓、交易、资金占用和组合净值；
- 收益相关、同亏日、回撤重叠、持仓重叠和边际贡献。

### 3.3 市场状态与启停

当前项目最终必须每天产出不可变的：

```text
regime_snapshot.json
activation_plan.json
```

它们回答“今天是什么环境、哪些策略允许启用、使用哪个批准参数、为什么”。当前 `regime.py` 只是三状态观察性原型，尚未接入通用 runner，也不能据此自动启用策略。

### 3.4 Paper trading 与运行监控

当前历史 replay 已能生成 signal/order/fill/PnL 日志，但正式 paper 还需要：

- 按交易日增量运行，禁止重复写历史 session；
- T 日信号冻结，T+1 再登记模拟成交；
- 模拟滑点真正进入 paper PnL；
- 回测假设与 paper 结果逐日偏差归因；
- 数据缺失、信号异常、成交率下降和策略衰减告警；
- 人工暂停、恢复、批注和审批记录。

## 4. 面向人的结果展示

CSV/Parquet 继续作为审计底稿，但人日常应看一个每次运行生成的静态 HTML review packet。它不重新计算收益，只读取本次 immutable run 的正式产物。

建议输出：

```text
review/
  index.html                 # 组合总览和当前启停
  strategy/e5c.html          # 每个策略一页
  strategy/industry_heat.html
  strategy/lhb_overlay.html
  strategy/moneyflow_repair.html
  execution.html             # 买不到、部分成交、滑点、容量
  overlap.html               # 相关、同亏、持仓重叠和边际贡献
  data_quality.html          # PIT、数据新鲜度和降级项
  review_notes.jsonl         # 人工批注，不修改原始结果
```

首页只回答六件事：

1. 当前市场状态及置信度；
2. 每个策略当前是启用、降仓、暂停还是 DataBlocked；
3. 当日选了什么、计划权重、实际可成交多少；
4. 近 20/60 日真实 paper 收益、回撤和回测偏差；
5. 最近共同大亏日及原因；
6. 哪些数据或执行假设正在失真。

每个策略页必须同时展示：净值与回撤、滚动收益、信号数量、持仓数量、空仓天数、成交拒绝原因、容量、行业/风格暴露、最近选股和逐笔解释。回测、历史 replay、真实 paper 三种模式必须用明显标签区分，不能画在一起却不标来源。

主观参与通过 sidecar 批注完成：记录 reviewer、时间、run ID、结论、原因和有效期，不允许人工直接改 `decision_table` 或 manifest。

## 5. 通用框架缺口

### P0：先补，决定结果是否可信

| 缺口 | 当前事实 | 完成标准 |
|---|---|---|
| Card/registry 双重配置 | 过去已出现 entry model、hold days 漂移 | card、registry、signal 三方运行前强校验；最终逐步由 card/profile 生成 runtime spec |
| 通用终审表不足 | generic runner 目前主要输出单策略/分年表和组合 PnL | 四策略统一生成 period、成本、可成交、容量、重叠、边际贡献和 decision 表 |
| PIT 只校验日期 | `known_at` 多数被统一写成 16:00，未证明源数据当时已发布 | 每个数据源有 source timestamp 或明确降级状态；违规为 DataBlocked |
| 风险预算未执行 | registry 默认组合权重与部分 card 上限不一致 | 明确 standalone sleeve 与 portfolio allocation 两种口径，并在组合运行强制 card 上限 |
| Paper PnL 偏差 | 日志记录额外滑点，但 PnL 仍使用模型成交价 | paper fill price 进入持仓账本，形成 backtest-vs-paper attribution |

### P1：补齐组合与日常运行

| 缺口 | 当前事实 | 完成标准 |
|---|---|---|
| 市场状态未接通 | 三状态原型和 generic runner 分离 | 每日 snapshot + activation plan 可重放，数据不足自动关闭 |
| 组合风险表缺失 | 有组合 PnL/holdings，未生成重叠和边际表 | 输出普通/压力期相关、同亏日、持仓重叠和 leave-one-out 边际贡献 |
| 执行模型仍粗 | 日线 VWAP、静态 ST、线性 ADV 容量 | 补历史 ST、退出可成交原因、分层冲击模型和成交失败归因 |
| 运行失败隔离 | 任一策略异常会终止整个 run | Admission 可输出 partial run；Live readiness 对异常策略 hard block |
| 人类可读报告缺失 | 主要是 CSV/Parquet | 自动生成静态 review packet，并支持 run-to-run 对比和批注 |

### P2：提高研究纪律和长期可维护性

- trial census、DSR/PBO/FDR 和失败候选台账尚未进入 generic runner；
- 风格归因和残差收益未进入准入决策；
- strategy lifecycle、profile version、degrade/kill 状态机仍是文档设计；
- 单元测试覆盖会计核心，但缺四策略固定小型 fixtures 和输出 schema contract tests；
- manifest 尚未完整记录 qsearch Git 状态、所有原始输入指纹和运行参数来源；
- 没有 run catalog、原子 `latest` 发布和历史结果比较页。

## 6. 下一步顺序

1. 完成 card/profile/runtime spec 单一事实源和风险预算口径；
2. 在 generic runner 补齐统一终审表、组合重叠和边际贡献；
3. 补数据健康/PIT 报告及历史 ST、LHB 时间、moneyflow 单位；
4. 把 regime snapshot 和 activation plan 接入，但保持全部自动启用关闭；
5. 把 paper 改为增量账本，并让真实模拟成交价进入 PnL；
6. 完成四策略全量工程回归、schema contract 和 manifest 冻结。

本阶段不实施新增策略和 HTML review packet。在以上步骤完成前，四策略组合只作为工程回放组合，不应解释为推荐投资组合。
