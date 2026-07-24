# 短周期进攻策略准入系统

> 本仓库已从 `qsearch` 独立。qsearch 只负责因子搜索和候选发布；本项目负责策略准入、paper、审计和生命周期管理。运行状态默认写入 `var/`，生产环境应通过 `SAA_STATE_ROOT`、`SAA_DATA_ROOT` 和 `SAA_FACTOR_CACHE_ROOT` 指向独立存储。

## 快速开始

本项目的代码、环境和运行状态独立管理。数据可以放在独立数据盘；本机若要复用 qsearch 的只读市场数据，创建一次本地软链接即可（该链接被 Git 忽略，不是代码依赖）：

```bash
cd /path/to/short-alpha-admission
ln -s ../qsearch/data data
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e '.[dev,ops]'
export SAA_DATA_ROOT="$PWD/data"
export SAA_FACTOR_CACHE_ROOT="$PWD/data/factor_cache/e5c_embedded_v2"
export SAA_STATE_ROOT="$PWD/var"
```

每日数据刷新还需要在环境中设置 `TUSHARE_TOKEN`。`data/` 只是一条本机数据挂载点；迁移、CI 和发布包都不依赖 qsearch 的目录结构。

锁定的 `analysis_v2` bridge 只在需要其指标契约时使用。日常代码完整性检查可运行 `python dependency/verify_analysis_v2.py --hash-only`；若要执行完整 bridge 契约校验，先将 `vendor/analysis_v2/` 的 wheel 安装到专门的验证环境中。

## 0. 项目文件索引

这个目录是短周期进攻策略准入系统的独立方案包。

核心文件：

| 文件 | 作用 |
|---|---|
| [文档索引](docs/index.md) | 全部文档的分类、权威顺序和状态 |
| [PLAIN_LANGUAGE_OVERVIEW.md](docs/guides/PLAIN_LANGUAGE_OVERVIEW.md) | 先用大白话理解完整制度、当前边界和关键术语 |
| [PROJECT_STRUCTURE.md](docs/architecture/PROJECT_STRUCTURE.md) | 项目文件结构、阶段产物、目录职责 |
| [ARCHITECTURE.md](docs/architecture/ARCHITECTURE.md) | 系统架构图、数据流、模块边界 |
| [TECHNICAL_DESIGN.md](docs/architecture/TECHNICAL_DESIGN.md) | 详细技术设计，后续开发按这份落地 |
| [STRATEGY_IMPORT_GUIDE.md](docs/guides/STRATEGY_IMPORT_GUIDE.md) | 外部候选最后一步迁入当前工程的规范 |
| [MARKET_REGIME_AND_ACTIVATION.md](docs/architecture/MARKET_REGIME_AND_ACTIVATION.md) | 当前市场环境、策略启停和参数档案设计 |
| [PYTHON_LAYERING.md](docs/architecture/PYTHON_LAYERING.md) | Python 模块分层整理建议、依赖方向和迁移批次 |
| [ANALYSIS_V2_REUSE_MAP.md](docs/decisions/ANALYSIS_V2_REUSE_MAP.md) | 锁定 `analysis_v2` wheel 的可复用组件映射 |
| [LOCAL_TUSHARE_PROVIDER.md](docs/guides/LOCAL_TUSHARE_PROVIDER.md) | 本地 Tushare 数据契约、PIT/单位规则和迁移边界 |
| [FORWARD_PAPER_TRADING.md](docs/operations/FORWARD_PAPER_TRADING.md) | 固定四策略的日级 Forward Shadow Paper 操作、数据门槛与账本约定 |
| [CURRENT_STATE.md](docs/operations/CURRENT_STATE.md) | 当前程序真实完成度、结果可信边界和已知技术债 |
| [MIGRATION_PLAN.md](docs/archive/MIGRATION_PLAN.md) | 把现有单脚本和研究成果迁入正式包的逐函数计划（历史） |
| [LEGACY_BASELINE.md](docs/archive/LEGACY_BASELINE.md) | 已冻结旧程序基线、hash 和验证命令（历史） |
| [NEXT_STAGE_BLUEPRINT.md](docs/plans/NEXT_STAGE_BLUEPRINT.md) | 外部策略研究、当前项目职责、展示方案和框架缺口 |
| [schema/review_packet.schema.md](schema/review_packet.schema.md) | 人类可读 review packet 契约 |
| [schema/review_note.schema.md](schema/review_note.schema.md) | 追加式人工批注契约 |
| [CORE_FRAMEWORK_IMPLEMENTATION_PLAN.md](docs/plans/CORE_FRAMEWORK_IMPLEMENTATION_PLAN.md) | 当前阶段冻结范围与通用框架逐批开发方案 |
| [schema/](schema/) | strategy、signal、daily PnL、终审和最终迁入契约 |
| [strategy_cards/](strategy_cards/) | 四个现有策略的正式登记卡，不是示例配置 |
| [config/admission.example.yaml](config/admission.example.yaml) | Admission 模式配置示例 |

建议阅读顺序：

```text
README
  -> PLAIN_LANGUAGE_OVERVIEW
  -> PROJECT_STRUCTURE
  -> ARCHITECTURE
  -> TECHNICAL_DESIGN
  -> STRATEGY_IMPORT_GUIDE
  -> MARKET_REGIME_AND_ACTIVATION
  -> ANALYSIS_V2_REUSE_MAP
  -> CURRENT_STATE
  -> CORE_FRAMEWORK_IMPLEMENTATION_PLAN
  -> MIGRATION_PLAN
```

当前定位：

```text
README = 目标和原则
PLAIN_LANGUAGE_OVERVIEW = 用大白话解释整套制度，并区分目标状态和当前状态
PROJECT_STRUCTURE = 这个项目包以后怎么组织
ARCHITECTURE = 系统长什么样
TECHNICAL_DESIGN = 程序怎么写
STRATEGY_IMPORT_GUIDE = 外部已验证策略最后怎样整理进来
MARKET_REGIME_AND_ACTIVATION = 每天启用什么策略、使用哪个已批准参数档案
ANALYSIS_V2_REUSE_MAP = 哪些已有代码能复用
CURRENT_STATE = 今天已经能跑什么、哪些结果还不能信
CORE_FRAMEWORK_IMPLEMENTATION_PLAN = 当前冻结范围内具体开发什么、按什么顺序验收
MIGRATION_PLAN = 下一步具体移动哪些代码、怎么保持结果不变
```

## 0.1 当前基线（2026-07-19）

当前状态以 [CURRENT_STATE.md](docs/operations/CURRENT_STATE.md) 的盘点为准：统一 admission 框架、配置权重、执行会计、review、数据 release 和 forward paper book 已具备；当前四策略研究基线为 `unified_four_strategy_long_v1_20260718c`，配套当前源码版本 paper replay 为 `paper_four_strategy_current_v1_20260718c`。这些产物用于建立可比较的长期证据，不代表已经允许实盘。

当前主要入口是：

```text
run_multi_admission.py   # 构建统一 admission / review 证据 run
run_paper.py             # 初始化或追加 forward / rehearsal paper book
run_review.py            # 从 immutable admission run 和可选 paper run 生成人类 review packet
run_daily_refresh.py     # 执行日常数据刷新、校验和 release 包装入口
```

`scripts/short_alpha_review.py` 仅保留为冻结的 legacy 研究基线；`run_admission.py` 保留 Industry Heat 专项回归模式。四条正式策略线已经接入统一 runner / paper，并按冻结 profile 与 Strategy Card 记录权重、版本、成本和数据快照证据。当前 review 产物不再只是迁移占位：generic runner 已在 run staging 目录写出 `review_single_strategy_board.csv`、`review_period_board.csv`、`review_yearly_board.csv`、`review_execution_board.csv`、`review_capacity_board.csv`、`review_overlap_risk_board.csv`、`review_portfolio_contribution_board.csv`、`review_style_attribution.csv`、`review_combo_marginal.csv`、`review_health_check_board.csv`、`review_lhb_diagnosis.csv`、`review_activation_gate_board.csv` 以及 `decision_table.csv` 等终审证据表。

| 策略 | 工程状态 | 当前可用证据 | 仍不可越过的边界 |
|---|---|---|---|
| `e5c/d10_v2_top30` | 已接入统一 runner / paper | 固定 Top 30、T+1 执行、成本、allocation、manifest、review 和 paper replay 证据可重放；当前结论为 `Watch` | 长期成本后表现仍弱，`current_production_eligible=false`，不可 production |
| `industry_heat/tradable_diffusion_v1` | 已接入统一 runner / paper | PIT 行业映射、PCR 输入、T+1 执行、窗口型稀疏 alpha、小权重 paper 观察链路已接通 | PCR 发布时间、弱期和独立 forward 样本仍需继续积累，不可 production |
| `lhb_overlay/vendor_event_v1` | 已接入统一 runner / paper | 供应商未来收益不入账，LHB 诊断与 gate/review 证据已能生成 | 当前为 `PAUSE_CANDIDATE`，真实发布时间和长期收益未通过，不可 production |
| `structure_repair/v2_local_tushare` | 已接入统一 runner / paper | 本地数据契约、资金流输入、T+1 执行、legacy 对照和 paper-only 账本可审计 | 当前不属于已获准策略，paper NAV 20% 只作观察，NOT_APPROVED / 不可 production |

必须保留的准入边界：`current_production_eligible` 在 live policy 中仍全部为 `false`；系统没有 broker routing，所有订单和成交均为模拟。工程链路完成、回测有收益、允许 paper 和允许 production 是四个不同结论；当前状态仍是 fail-closed，不能把已生成 review artifacts 误写成实盘准入完成。

详细证据、固定账本、数据 release、forward gate 和下一步顺序见 [CURRENT_STATE.md](docs/operations/CURRENT_STATE.md)。

文档权威顺序：实际完成度以 [CURRENT_STATE.md](docs/operations/CURRENT_STATE.md) 为准；字段语义以 `schema/` 为准；[TECHNICAL_DESIGN.md](docs/architecture/TECHNICAL_DESIGN.md) 和 [ARCHITECTURE.md](docs/architecture/ARCHITECTURE.md) 描述目标状态；[MIGRATION_PLAN.md](docs/archive/MIGRATION_PLAN.md) 与 [LEGACY_BASELINE.md](docs/archive/LEGACY_BASELINE.md) 保留历史迁移依据。

## 0.3 人类 Review Packet

从一个 immutable admission run 和可选 historical paper run 生成静态报告：

```bash
PYTHONPATH=src \
  python run_review.py build \
  --run-dir var/short_alpha_review/runs/<run_id> \
  --paper-dir var/short_alpha_review/paper/<paper_run_id> \
  --output-dir var/short_alpha_review/reviews/<packet_id>
```

本地打开静态文件即可阅读；需要追加人工批注时启动：

```bash
PYTHONPATH=src \
  python run_review.py serve \
  --packet var/short_alpha_review/reviews/<packet_id>
```

报告不会改变源 run。缺少 regime、decision、overlap 或归因 artifact 时，页面显示明确的 `DataBlocked`。

## 0.2 代码和策略卡的关系

`strategy_cards/*.yaml` 不是策略代码。它描述策略身份、公式、版本、数据、执行假设、缺点和准入状态，相当于策略的“身份证和合同”。

正式策略代码最终位于：

```text
src/short_alpha_admission/strategies/
```

探索代码不放在本项目。首批四条线（E5c、industry_heat、structure_repair、lhb_overlay）只是第一批迁移基线，需要保留当前终审结论的可复现实现。迁移的是最终信号构造和必要 adapter，不是历史脚本、参数扫描和研究过程。

策略会持续开发。后续新增短周期进攻策略在按 [STRATEGY_IMPORT_GUIDE.md](docs/guides/STRATEGY_IMPORT_GUIDE.md) 完成外部验证、并补齐 `strategy_card`、`signal_board`、`daily_strategy_pnl` 契约后，即可整理迁入 `src/short_alpha_admission/strategies/` 与 `strategy_cards/`；它们与首批四条线共用同一套 registry、generic runner、执行会计、终审表和生命周期纪律。`strategies/` 目录里出现的不止四个文件，是这套制度正常运作的结果，不是范围扩散——但只有经过准入评审的版本才能进入 forward paper 与小资金阶段。

## 1. 目标定位

这个目录用于承载一个独立目标：

> 构建短周期进攻策略准入系统，把 E5c、行业热度、structure repair、LHB overlay，以及后续挖掘出的所有短周期策略，统一放进同一套评审、过滤、组合和上线纪律里。

它不是新的因子挖掘器，也不是新的大回测框架。

它的核心价值是：

- 不再追求单个全天候神因子；
- 接受每个短周期策略都有缺点；
- 只允许缺点清楚、收益窗口锋利、与现有策略低共振的策略进入组合；
- 把“研究上看起来有效”升级为“可准入、可试跑、可降级、可剔除”。

最终形态应该是：

```text
候选策略
  -> strategy_card 先验登记
  -> unified_signal_schema
  -> execution / tradability filter
  -> daily portfolio pnl
  -> single strategy review
  -> gate review
  -> correlation / crash / holding overlap
  -> style attribution
  -> combo marginal contribution
  -> decision: Promote / Watch / DataBlocked / Reject
  -> admission role: Core / Window / Overlay / None
  -> paper / small live / scale / degrade / kill
```

## 2. 为什么要独立出来

当前仓库已经有很多研究脚本和产物：

- `scripts/short_alpha_review.py`
- `var/short_alpha_review/latest/`
- `scripts/d1d3_alpha_poc.py`
- `scripts/industry_heat_research.py`
- `scripts/moneyflow_*`
- `analysis_v2` 里的因子缓存、回测、归因、timing 组件

但这些更像研究流水线。

这个目录要解决的是另一件事：

> 给短周期进攻策略建立统一准入制度。

也就是说，后续不管策略来自哪里，都必须先进入这套制度，而不是各自拿一份漂亮回测说服人。

## 3. 当前第一版接入对象

首批四条线已经接入通用 registry 和 generic runner。这里的"接入"只表示工程上能使用统一 signal、execution、accounting、benchmark、manifest 和 paper log，不代表策略已经证明赚钱。Strategy 持续开发，新策略通过 [STRATEGY_IMPORT_GUIDE.md](docs/guides/STRATEGY_IMPORT_GUIDE.md) 持续接入；它们与首批四条线使用同一套契约和评审门槛。

首批基线只保留四类，作为后续新策略的对照锚点。

| strategy_id | 定位 | 当前角色 | 当前证据 | 当前问题 |
|---|---|---|---|---|
| `e5c` | 中短周期底座 | Core 候选 | T+1 VWAP、固定 Top 30、滚动 D10 工程链已通 | 因子生产版本与数据新鲜度仍需验证 |
| `industry_heat` | 热板块 beta + 内部 alpha | Window 候选 | tradable diffusion 有首轮准入证据 | 选股少、成本敏感、退潮失效 |
| `structure_repair` | 错杀修复 | Window 候选 | T+1 VWAP、滚动 D5 工程链已通 | 当前固定版本收益弱，单位/风格待审计 |
| `lhb_overlay` | 事件增强 | Overlay / Watch | T+1 VWAP、滚动 D3 工程链已通 | 样本稀疏，真实发布时间未知 |

阶段性判断：

- `E5c` 保留为主线候选，但要先冻结真实公式和因子 PIT；
- `industry_heat` 是当前最接近 Window 准入的版本，仍需长期 paper；
- `structure_repair` 当前版本不能 Promote，但资金修复逻辑可在外部继续研究新版本；moneyflow 只保留为加权或确认项，不再作为主因子；
- `LHB` 当前只按小权重 overlay 评审，不承担主仓位。

## 4. 系统边界

### 做什么

- 统一策略信号格式；
- 统一 daily PnL 口径；
- 统一成本、可成交性、容量、回撤、同亏日、持仓重叠评审；
- 统一策略准入标签；
- 记录策略被试过多少版本，防止框架级过拟合；
- 建立上线后的降级和剔除规则。

### 不做什么

- 不负责自动生成 alpha；
- 不负责把所有长期质量、低波、红利、价值策略纳入主目标；
- 不把漂亮回测自动视为实盘可用；
- 不在第一阶段追求复杂组合优化。

## 5. 核心原则

### 5.1 先验登记，后验评审

每个策略进入终审前，必须有 `strategy_card`。

不能先跑出结果，再解释为什么有效。

`strategy_card` 至少包含：

| 字段 | 说明 |
|---|---|
| `strategy_id` | 唯一 ID |
| `hypothesis` | 经济逻辑 |
| `admission.requested_role` | Core / Window / Overlay / None |
| `expected_regime` | 预期适用市场状态 |
| `expected_defects` | 预期缺点 |
| `forbidden_use` | 禁用场景 |
| `data_sources` | 数据来源 |
| `known_time` | 数据可知时间 |
| `owner_notes` | 人工备注 |

### 5.2 缺点不是问题，未知缺点才是问题

短周期进攻策略允许有缺点：

- 容量小；
- 成本敏感；
- 经常选不满；
- 弱期反向；
- 退潮失效；
- 只在少数窗口爆发；
- 样本稀疏；
- 换手高。

但缺点必须写清楚，并体现在仓位和准入标签里。

### 5.3 组合边际贡献优先于单策略好看

单策略 Sharpe 高，不代表能进入组合。

准入时优先问：

- 加入组合后 Sharpe 是否提升；
- 最大回撤是否下降或不明显恶化；
- 大亏日是否没有明显增加；
- 是否补了已有策略的弱期；
- 是否只是复制已有策略的风险暴露。

### 5.4 同亏日比普通相关更重要

普通收益相关低，不代表真正分散。

必须看：

- `pnl_corr`
- `drawdown_corr`
- `same_crash_day_ratio`
- `market_down_10pct_corr`
- `position_jaccard`
- `weight_overlap`

尤其要看压力期是否一起亏。

## 6. 统一信号 Schema

所有策略必须输出统一 `signal_board`。一行表示一个策略版本在 `signal_date` 对一只股票做出的目标仓位决策；它不是成交，也不包含未来收益。完整字段、主键和校验规则只以 [schema/signal_board.schema.md](schema/signal_board.schema.md) 为准，README 不再复制第二套字段定义。

```text
signal_board: strategy_id/version, signal_date, stock_code, score/weight,
              hold_days, entry_model, known_at, decision_at, source lineage
execution_board: entry price/date, gap/limit/suspension, fill, fee, impact,
                 reject reason
daily_strategy_pnl: daily return, benchmark/excess, capital usage, turnover,
                    active tranches/positions
```

`open_gap/can_enter/fill_ratio/cost/return` 属于 execution 或 accounting，禁止回写覆盖原始信号。同一信号需要压测多种执行场景，分层后才能保持含义唯一。

## 7. 统一 Daily PnL

混合 D1 / D3 / D5 / D10 时，所有策略必须统一成 daily portfolio PnL。

不能直接拿单次信号收益算相关性。

需要区分：

| 口径 | 说明 |
|---|---|
| `signal_return` | 单次信号持有期收益 |
| `tranche_return` | 一批仓位收益 |
| `daily_strategy_pnl.net_return` | 策略每日真实费后收益 |
| `daily_strategy_pnl.net_excess` | 策略每日真实费后超额 |
| `capital_usage` | 策略资金占用 |
| `active_positions` | 活跃持仓数 |

D10 策略如果每天开仓，应理解为同时活着 10 批仓位。

组合层只能用：

```text
daily_strategy_pnl.net_return
daily_strategy_pnl.net_excess
```

来算 Sharpe、回撤、相关性和组合边际贡献。

## 8. 可成交性过滤

A 股短周期策略最大的风险之一不是 bp 成本，而是买不进去。

统一执行层必须加入：

| 检查 | 说明 |
|---|---|
| `limit_open_filter` | T+1 一字涨停或接近涨停不可买 |
| `open_gap_filter` | T+1 开盘涨幅过高则降权或剔除 |
| `amount_capacity_filter` | 单票买入不超过成交额 x% |
| `suspension_filter` | 停牌不可交易 |
| `st_filter` | ST 剔除或单独标记 |
| `new_stock_filter` | 新股过滤 |

终审表必须输出：

```text
raw_return
tradable_return
tradable_decay = 1 - tradable_return / raw_return
```

如果 `tradable_decay > 50%`，策略原则上降级。

## 9. Holdout / Lockbox 制度

框架本身会过拟合。

每评审一个新策略，其实都是对同一段历史多做一次选择。

所以需要把数据拆成：

```text
research period
validation period
lockbox period
```

建议第一版：

```text
2021-2023: research
2024: validation
2025-2026: lockbox
```

如果 2025-2026 已经被大量看过，则改成：

```text
2021-2024: research
2025: validation
2026: lockbox
```

策略报告必须同时输出：

| 字段 | 说明 |
|---|---|
| `research_result` | 研究期表现 |
| `validation_result` | 验证期表现 |
| `lockbox_result` | 锁箱期表现 |
| `lockbox_pass` | 是否过锁箱 |

锁箱期原则：

- 只能看一次；
- 看过后不能再调参；
- 如果调参，必须重新定义新一轮 lockbox。

## 10. Gate 单独评审

短周期进攻策略经常是：

```text
策略本体 + gate 开关
```

gate 最容易过拟合，所以 gate 也必须单独评审。

每个 gate 输出：

| 指标 | 说明 |
|---|---|
| `gate_on_days` | 打开天数 |
| `gate_off_days` | 关闭天数 |
| `on_return` | 打开时收益 |
| `off_return` | 关闭时收益 |
| `on_minus_off` | gate 区分度 |
| `hit_rate` | 打开后赚钱比例 |
| `false_positive_rate` | 打开但亏钱 |
| `false_negative_rate` | 关闭但赚钱 |
| `yearly_on_minus_off` | 分年 gate 效果 |

准入规则：

- gate 不能只在单一年份有效；
- gate 打开日不能过少到无法判断；
- gate 本身必须有经济逻辑；
- gate 进入本项目时必须已经固定版本；新增 gate 作为新版本重新迁入。

## 11. 风格归因

短周期进攻策略可能赚的是：

- 小市值；
- 高波动；
- 高换手；
- 行业 beta；
- 题材 beta；
- 低价股；
- 流动性风险。

这不一定是坏事，但必须知道。

终审表应加：

| 指标 | 说明 |
|---|---|
| `size_exposure` | 市值暴露 |
| `volatility_exposure` | 波动暴露 |
| `turnover_exposure` | 换手暴露 |
| `industry_concentration` | 行业集中 |
| `style_neutral_return` | 风格中性后收益 |
| `style_neutral_sharpe` | 风格中性后 Sharpe |

如果中性化后收益消失，策略仍可保留，但定位要从 alpha 改成：

```text
beta timing / style timing / event beta
```

## 12. 标准终审输出

正式输出不是固定“六张表”。当前 Schema 1.1 定义八类证据表加一张决策表，完整主键和共同字段见 [schema/review_outputs.schema.md](schema/review_outputs.schema.md)。当前运行产物以 run manifest 和 [docs/operations/CURRENT_STATE.md](docs/operations/CURRENT_STATE.md) 为准。

### 12.1 单策略终审表

```text
single_strategy_board
```

必须包含：

- gross return
- net return
- tradable return
- excess return
- Sharpe
- max drawdown
- win rate
- turnover
- active days
- empty day ratio
- capacity
- style neutral return

### 12.2 分阶段/分年表

```text
period_board
```

必须包含：

- research
- validation
- lockbox
- yearly 2021-2026

### 12.3 成本与执行敏感表

```text
execution_cost_board
```

维度：

- 0bp
- 10bp
- 15bp
- 30bp
- next open
- next VWAP
- next close
- tradable filtered

### 12.4 可成交性表

```text
tradability_board
```

包含不可买、部分成交、主要拒绝原因和 raw-to-tradable 衰减。

### 12.5 相关与同亏表

```text
overlap_risk_board
```

包含：

- pnl correlation
- drawdown correlation
- same crash day ratio
- market down 10% correlation
- holding Jaccard
- weight overlap
- active day overlap
- experiment family overlap

### 12.6 Gate 评审表

```text
gate_review_board
```

包含 gate on/off 的收益差和错误率。

### 12.7 风格归因表

```text
style_attribution_board
```

包含市值、波动、换手和行业暴露，以及风格中性后的收益。

### 12.8 组合边际贡献表

```text
combo_marginal_board
```

逐个加入策略，观察：

- delta Sharpe
- delta return
- delta max drawdown
- delta crash overlap
- delta capacity usage

## 13. 策略准入标签

必须分开记录评审结论、准入角色和生命周期，不能放在一个标签字段里：

| 维度 | 枚举 | 含义 |
|---|---|---|
| 评审结论 | `Promote/Watch/DataBlocked/Reject` | 当前证据是否允许推进 |
| 准入角色 | `Core/Window/Overlay/None` | 通过后在组合中的用途 |
| 生命周期 | `imported/.../paper/shadow/small_live/scale/degrade/retired` | 当前运行阶段 |

`Gate` 是独立评审的开关/激活规则，不是普通持仓角色。`DataBlocked` 表示证据被数据、PIT、执行或会计问题阻塞，不应误写成策略逻辑失败。准入角色可以在重新评审后变化，生命周期也可以随时降级，但必须保留版本和原因。

## 13.1 试验家族和选择偏差

外部研发不需要把失败代码搬进当前项目，但正式迁入必须提供 [schema/trial_census.schema.md](schema/trial_census.schema.md) 定义的最小试验普查。只有完整 census 和逐试验指标都存在时，DSR/PBO/FDR 才能作为正式数值证据；否则必须标记为 `summary_only/insufficient_sample/blocked`。

同一经济假设的不同 TopN、持有期、entry 或小改版属于同一 experiment family。相关、组合边际贡献和最终名额必须同时报告 family 内重复度，不能把高度相关的版本当成多个独立策略。

## 14. 上线生命周期

准入后也不能直接实盘放大。

生命周期：

```text
Imported
  -> Import Validation
  -> Admission Validated
  -> Paper Trading
  -> Shadow Live
  -> Small Capital
  -> Scale
  -> Degrade
  -> Kill / Retired
```

### Paper Trading

要求：

- 至少 1-3 个月；
- 每日记录信号、可成交性、预期收益；
- 不允许再改历史参数。

### Shadow Live

要求：

- 模拟实盘下单；
- 记录成交率；
- 记录滑点；
- 对比回测预期。

### Small Capital

要求：

- 小仓位；
- 检查真实冲击成本；
- 检查实际 fill ratio。

### Scale

要求：

- 容量验证通过；
- rolling live 表现没有显著低于回测；
- 组合风险没有集中。

### Degrade / Kill

触发条件：

- rolling 3/6 个月表现低于历史 10% 分位；
- 实盘滑点显著高于预期；
- fill ratio 长期不达标；
- 原经济逻辑失效；
- 与其他策略同亏显著上升。

## 15. 第一阶段开发路线

### Phase 1：Schema 与行业热度全流程

目标：

- 固化 `strategy_card`；
- 固化 `signal_board`；
- 固化 `daily_strategy_pnl`；
- 用 industry heat 一个策略完整跑通。

产物：

```text
strategy_cards/industry_heat.yaml
schema/signal_board.schema.md
schema/daily_pnl.schema.md
review/industry_heat_first_full_review.md
```

### Phase 2：可成交性过滤

目标：

- 加入 T+1 open gap；
- 加入一字板/涨停不可买；
- 加入成交额限量；
- 输出 raw vs tradable。

产物：

```text
execution/tradability_rules.md
execution/tradable_return_board.csv
```

### Phase 3：四策略统一终审

目标：

- E5c；
- industry_heat；
- structure_repair；
- LHB overlay；
- 全部进入同一口径。

产物示例（当前 runner artifact 路径）：

```text
review_single_strategy_board.csv
review_overlap_risk_board.csv
review_combo_marginal.csv
decision_table.csv
```

若使用 `review/` 子目录组织这些表（例如 `review/single_strategy_board.csv`），应明确标注为目标结构，非当前 artifact 路径。

### Phase 4：Gate 评审

目标：

- 行业热度 gate；
- 情绪扩散 gate；
- 资金修复 gate；
- 市场风险 gate。

产物示例（当前 runner artifact 路径）：

```text
review_activation_gate_board.csv
activation_plan.csv
regime_snapshot.json
```

若使用 `gates/` 子目录组织 gate 评审材料（例如 `gates/gate_review_board.csv`），应明确标注为目标结构，非当前 artifact 路径。

### Phase 5：上线纪律

目标：

- paper trading；
- shadow live；
- degrade / kill 规则；
- live decay monitor。

产物：

```text
live/paper_trading_protocol.md
live/decay_monitor_rules.md
live/strategy_lifecycle.md
```

## 16. 第一版通过标准

### Core

必须满足：

- 成本后仍为正；
- 可成交过滤后不崩；
- daily PnL 有稳定样本；
- 不是单一年份贡献；
- 加入组合后提升 Sharpe 或降低回撤；
- 容量至少 medium；
- lockbox 不反向。

### Window

必须满足：

- 非全天候可以接受；
- gate on 明显优于 gate off；
- 强窗口收益足够厚；
- 与 Core 的同亏日不高；
- 成本后仍保留一部分收益。

### Overlay

必须满足：

- 单独不要求强；
- 叠加已有信号能提高胜率或收益；
- 样本稀疏必须小仓位；
- 不能显著增加 crash overlap。

### Reject

任一触发即可：

- 成本后完全消失；
- 可成交过滤后收益消失；
- lockbox 反向；
- gate 只靠事后调参；
- 与已有策略高度重叠但更差；
- 数据 known_time 不可信。

## 17. 当前最大风险

按重要性排序：

1. 框架级过拟合；
2. 可成交性缺失；
3. gate 规则事后优化；
4. 混合持有期资金会计不清；
5. LHB / 资金流 point-in-time 问题；
6. 风格暴露伪装成 alpha；
7. 上线后没有退出纪律。

## 18. 当前最该做的下一步

首批四条线的工程迁移已完成第一版，但策略研发是长期持续过程。新短周期进攻策略会按 [STRATEGY_IMPORT_GUIDE.md](docs/guides/STRATEGY_IMPORT_GUIDE.md) 不断加入 `strategies/` 与 `strategy_cards/`，与首批四条线共用同一套 admission 框架。当前范围冻结为通用框架：配置与契约、PIT 数据健康、统一执行会计、终审表、组合重叠/边际贡献、市场状态接入和增量 paper。

新增策略的结果展示暂缓到通用框架完成后；逐批开发和验收标准见 [CORE_FRAMEWORK_IMPLEMENTATION_PLAN.md](docs/plans/CORE_FRAMEWORK_IMPLEMENTATION_PLAN.md)。

## 19. 一句话结论

这套系统的目标不是证明某个策略完美，而是防止不该进实盘的策略混进去，同时让有明显缺点但互补的进攻策略，以小仓位、窗口化、可降级的方式进入组合。

如果能严格执行：

```text
先验登记
holdout 锁箱
可成交过滤
gate 单独评审
daily PnL 统一
组合边际贡献
上线后衰减监控
```

那么它就能从“研究评审表”升级成真正的短周期进攻策略准入制度。
