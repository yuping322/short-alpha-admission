> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# 通用框架实施技术方案

> 文档状态：历史阶段实施计划（2026-07-13）。完成度以 [CURRENT_STATE.md](../operations/CURRENT_STATE.md) 为准；本文中的旧目录、版本和入口仅作迁移依据，不是当前实现清单。

盘点日期：`2026-07-13`。

## 1. 本阶段范围

本阶段只完成四条现有策略共用的正式框架：

```text
e5c/d10_v1
industry_heat/tradable_diffusion_v1
lhb_overlay/vendor_event_v1
moneyflow_repair/v1
```

明确不做：

- 不新增策略，不在本项目中挖因子或搜索参数；
- 不开发 HTML、Dashboard、图表或人工批注界面；
- 不接真实券商下单；
- 不以提高某个策略收益作为本阶段验收条件；
- 不重写 analysis_v2，也不复制其整套代码。

本阶段的完成标准是：四条固定策略可以在同一份配置下，通过可复现的数据/PIT、执行、资金会计、统一终审、组合分析、市场启停和增量 paper 链路；工程是否正确与策略是否赚钱必须分别给结论。

## 2. 当前基础与主要差距

| 领域 | 已有基础 | 本阶段必须补齐 |
|---|---|---|
| 策略注册 | 四策略 registry，card 基础校验 | card/config/profile/runtime spec 单一事实源，风险预算强校验 |
| 信号 | 统一列、主键、未来收益拦截 | 补 run/schema/decision/PIT lineage，输出 rejection 表 |
| 数据 | 日线、limit、行业、benchmark、LHB、moneyflow loader | data catalog、输入快照、发布时间规则、数据健康与 DataBlocked |
| 执行 | T+1、涨跌停、停牌、跳空、ADV 部分成交 | 按 entry model 判断锁板、交易单位、费用拆分、冲击情景、退出原因 |
| 会计 | 滚动 tranche、延迟退出、资金占用 | trade/tranche/holding 可重建账本、换手、两种超额口径、场景 ID |
| 回测评审 | 基础收益、分年、组合 PnL | period/cost/tradability/capacity/overlap/marginal/style/decision 全表 |
| 市场环境 | 三状态观察原型 | 正式 RegimeSnapshot、版本化阈值、ActivationPlan、默认关闭 |
| Paper | 历史 replay 和模拟日志 | 每日增量、幂等、T/T+1 两阶段、模拟成交价进入 PnL、偏差归因 |
| 可复现 | 输出 hash、card hash、固定 analysis_v2 wheel | 原始输入快照、Git/config/rule hash、原子发布、partial failure |

## 3. 目标运行链

```mermaid
flowchart TD
  A["Admission YAML"] --> B["Config Validation"]
  C["Strategy Cards"] --> D["Runtime Spec Builder"]
  E["Approved Risk Profiles"] --> D
  B --> D
  D --> F["Data Catalog + PIT Snapshot"]
  F --> G["Four Fixed Strategy Builders"]
  G --> H["Signal Validation + Rejections"]
  H --> I["Execution Scenarios"]
  I --> J["Trade / Tranche / Holding Ledger"]
  J --> K["Calendarized Daily PnL"]
  K --> L["Single Strategy Review"]
  K --> M["Overlap + Combo Marginal"]
  F --> N["Regime Snapshot"]
  L --> O["Decision Engine"]
  M --> O
  N --> P["Activation Plan"]
  O --> P
  P --> Q["Incremental Paper Ledger"]
  Q --> R["Deviation + Health Monitoring"]
```

严格依赖方向：策略 builder 只生成信号；execution 不判断策略好坏；review 只读账本；decision 不重新计算收益；activation 不现场调参。

## 4. 代码结构：在现有包上增量完善

不进行大规模领域建模，保留当前扁平结构，只增加必要模块：

```text
src/short_alpha_admission/
  config.py                   # YAML -> RunConfig，模式和场景校验
  cards.py                    # StrategyCard 读取、hash、状态校验
  registry.py                 # builder 映射；不再复制业务参数
  schema.py                   # signal/execution/ledger 输出契约
  data.py                     # 现有 loader，逐步去掉隐式路径
  data_catalog.py             # logical source -> path/schema/known-at
  data_health.py              # 覆盖率、新鲜度、主键、单位和 PIT 状态
  pit.py                      # source timestamp 与 decision timestamp 校验
  execution.py                # 订单、成交、拒绝和费用
  accounting.py               # trade/tranche/holding/daily PnL
  review.py                   # 基础 metrics，保持兼容入口
  review_periods.py           # research/validation/lockbox
  review_execution.py         # 成本、成交、容量
  review_overlap.py           # 收益/回撤/同亏/持仓重叠
  review_combination.py       # 固定权重与 leave-one-out 边际贡献
  review_style.py             # 基础风格暴露与残差收益
  decision.py                 # 工程状态与策略准入分离
  regime.py                   # 正式市场状态特征和 snapshot
  activation.py               # approved policy -> activation plan
  paper.py                    # 增量 paper 状态机
  artifacts.py                # 原子 run、manifest、hash、run status
  runner.py                   # 通用编排，不写策略专属逻辑
```

运行入口现已收敛为五个平级命令，其中准入使用 `short-alpha-admission admission`，每日调度使用 `short-alpha-admission daily`；历史专项入口已删除。

## 5. 核心契约

### 5.1 配置与 RuntimeSpec

正式运行只接受一份已保存的 YAML。CLI 参数只允许覆盖 `run_id/start/end/output_root`，不能覆盖策略公式、持有期和执行价。

```yaml
schema_version: admission_config/1.1
run:
  run_id: four_strategy_20260713
  mode: admission             # engineering/backtest/admission/paper_replay
  start: 2021-01-01
  end: 2026-06-30

strategies:
  - strategy_id: e5c
    version: d10_v1
    allocation: 0.35
  - strategy_id: industry_heat
    version: tradable_diffusion_v1
    allocation: 0.25
  - strategy_id: lhb_overlay
    version: vendor_event_v1
    allocation: 0.05
  - strategy_id: moneyflow_repair
    version: v1
    allocation: 0.20

evaluation:
  sleeve_mode: standalone
  benchmark: csi1000
  periods: fixed_v1

execution:
  primary_scenario: next_vwap_15bp_2pct
  scenarios: [next_open_15bp_2pct, next_vwap_0bp_2pct,
              next_vwap_10bp_2pct, next_vwap_15bp_2pct,
              next_vwap_30bp_2pct]
```

运行时生成不可变 `RuntimeSpec`：

```text
strategy identity + card hash + builder
signal parameters + hold days + entry model
role + lifecycle/admission status
allocation + risk limits
data dependencies + known-at policies
execution scenarios + period definition
```

规则：

- card 是策略逻辑和固定信号参数的事实源；
- registry 只维护 `strategy_id/version -> builder/card path` 映射；
- profile 只能改变已批准的资金和风险参数；改变 TopN、阈值、持有期、gate 或 entry model 必须产生新策略版本；
- card、config、profile、builder signal 四方不一致时运行失败；
- `standalone` 评审中每个策略使用独立 100% sleeve；`portfolio` 模式严格使用显式 allocation，不自动归一化，剩余资金为现金；
- portfolio allocation 不得超过 card 的 `max_portfolio_weight`。

### 5.2 工程状态与策略结论分离

每个策略必须同时有两列状态：

```text
engineering_status = PASS / WARN / DATA_BLOCKED / FAILED
admission_decision = Promote / Watch / Reject / NotEvaluated
```

数据泄漏、源数据缺失、会计不平或依赖错误影响 `engineering_status`；收益、回撤、成本敏感和组合边际贡献影响 `admission_decision`。工程迁移成功但收益为负是合法结果。

### 5.3 SignalBoard

代码实现向 `schema/signal_board.schema.md` 收敛。必需字段：

```text
run_id, schema_version
strategy_id, strategy_version
signal_date, signal_instance, stock_code
side, signal_type, score_raw, score, rank_pct, target_weight
hold_days, entry_model
known_at, decision_at
source_quality, source_artifact, source_fingerprint
beta_tag, alpha_tag, capacity_tag, defect_tags
```

validator 产出：

```text
signal_board.parquet
signal_rejections.parquet
signal_validation_summary.json
```

禁止静默删除重复、非法日期或 PIT 违规行。硬错误导致该策略 `FAILED/DATA_BLOCKED`；允许的缺字段降级必须有明确 rule ID。

### 5.4 DataSnapshot 与 PIT

每个逻辑数据源登记：

```text
logical_name, physical_path, schema_version
date_min/date_max, row_count, key_columns
source_timezone, known_at_rule
freshness_rule, required_for
fingerprint_method, unit_contract
```

当前四策略必须登记的源：

| 数据源 | 当前规则 | 本阶段处理 |
|---|---|---|
| stock daily/benchmark | T close | 校验复权、交易日和唯一主键 |
| daily_basic/stk_limit | T after close | 使用保守 18:00 known-at，记录源更新时间 |
| PIT industry | T close/已生效成员 | 校验 membership effective interval |
| option PCR | 当前仅日期 | 无发布时间则 WARN，禁止声称精确盘前可知 |
| LHB summary | 当前按上榜日盘后假设 | 无真实发布时间保持 DATA_BLOCKED，不自动升级 |
| moneyflow | 当前按盘后 | 固定 amount 单位契约并做数量级测试 |
| E5c factor cache | 相邻 analysis_v2 数据目录 | 迁到 data catalog，记录 producer/version/文件指纹 |
| ST | 当前静态名单 | 补历史 PIT 状态；未补前相关运行 WARN/DataBlocked |

每次运行输出 `data_snapshot.json` 和 `data_health_board.csv`。共享行情失败是全局失败；策略专属数据失败只阻断对应策略。

### 5.5 ExecutionRecord

每个 signal/scenario 生成一条执行记录：

```text
scenario_id, signal primary key
entry_date, entry_model, reference_price
requested_notional, requested_shares
capacity_notional, filled_notional, filled_shares, fill_ratio
commission, stamp_tax, slippage_cost, impact_cost
can_enter, reject_reason, execution_status
```

执行规则：

- 股数按 A 股交易单位向下取整；不足一手记 `LOT_TOO_SMALL`；
- `next_open` 在开盘锁涨停时拒绝；
- `next_vwap` 只有全天锁板或没有可交易成交时拒绝，不能仅因开盘触板就拒绝全天；
- 停牌、ST、缺价格、金额不足、跳空过大分别记录原因；
- 未成交资金保持现金，禁止默认重分配；
- 买入佣金、卖出佣金、印花税、滑点和冲击成本分列；
- 容量场景至少保留 `0.5%/1%/2%/5% ADV`，主场景由 config 指定；
- 退出跌停/停牌最多延迟固定交易日，超过后标记 `FORCED_MARK`，不伪造成正常成交。

成本场景必须注明语义，防止重复扣费：研究用 `all_in_one_way_bps=0/10/15/30` 表示单边总摩擦预算，组件之和必须等于该预算；paper 使用真实佣金/税费配置，再额外叠加明确的滑点和冲击。不能先扣 15bp all-in，再重复扣佣金、印花税和滑点。

### 5.6 账本与 DailyPnL

保存三张可重建账本：

```text
trade_ledger.parquet
tranche_ledger.parquet
holdings.parquet
```

`daily_strategy_pnl` 必须包含：

```text
scenario_id, period_label
gross_return
commission_return, tax_return, slippage_return, impact_return
net_return
benchmark_return
full_benchmark_excess
capital_matched_excess
capital_allocated, capital_invested, capital_usage, cash_weight
turnover, requested_notional, filled_notional, fill_ratio
active_positions, active_tranches, is_active, nav
```

同时保留两种超额：

```text
full_benchmark_excess = net_return - benchmark_return
capital_matched_excess = net_return - capital_usage * benchmark_return
```

前者回答整个资金账户是否跑赢满仓基准，后者回答已使用风险资本是否产生 alpha，避免稀疏策略因长期现金被错误解释。

会计不变量：费用恒等式、资金占用不超过 1、空仓日明确、组合 PnL 可由策略日表相加、daily PnL 可由 trade+holding 重建，误差容限 `1e-10`。

## 6. 统一终审

### 6.1 必需输出

generic runner 对所有四策略统一生成：

```text
single_strategy_board.csv
period_board.csv
execution_cost_board.csv
tradability_board.csv
capacity_board.csv
overlap_risk_board.csv
style_attribution_board.csv
combo_marginal_board.csv
decision_table.csv
engineering_status.csv
```

不生成 HTML 或图表。

### 6.2 单策略和执行评审

每个策略、场景、period 输出：收益、Sharpe、最大回撤、胜率、活跃日比例、空仓比例、平均持仓数、换手、资金使用、信号数、成交率和收益集中度。

成本表固定 `0/10/15/30bp`；容量表固定多档 ADV；可成交表按 reject reason 报信号数、目标金额、损失权重和收益衰减。执行价压测只使用 card 声明允许的 alternatives。

### 6.3 重叠与边际贡献

每对策略统一计算：

```text
calendar pnl correlation
both-active-day correlation
market worst-10%-day correlation
drawdown-state correlation
same-crash-day Jaccard/conditional probability
position Jaccard
absolute weight overlap
industry overlap
active-day overlap
```

大亏日定义写入规则版本，不按策略临时调整：主口径为各策略日收益历史 5% 分位，同时报告固定 `-1%` 阈值。

组合只做确定性计算，不做优化器：

- 当前显式权重组合；
- 每次去掉一个策略的 leave-one-out 组合；
- 单个候选加入其余策略的 add-one 组合；
- 输出年化收益、Sharpe、回撤、最差日、同亏天数、资金使用和容量变化。

边际贡献以 `with - without` 表示，禁止在 lockbox 上重新搜索权重。

### 6.4 风格归因

第一版只做必要暴露，不建复杂风险模型：行业、市值、20 日波动、20 日 beta、换手和流动性。输出每日加权暴露、分 period 平均暴露，以及使用每日截面回归得到的残差收益。

如果残差收益消失，不自动 Reject，但必须在 decision reason 中标记“主要收益来自已知风格”。

### 6.5 Decision Engine

按以下顺序执行：

1. card/schema/dependency 是否有效；
2. PIT、数据健康、lockbox 是否完整；
3. 可成交性和容量是否超过 card hard limit；
4. validation/lockbox 成本后结果；
5. 风格残差和收益集中度；
6. 与现有组合的同亏和边际贡献；
7. trial census/DSR/PBO/FDR 证据等级。

任何 1-3 项失败先给 `DataBlocked`，不能用收益覆盖数据问题。决策规则版本和每条 reason code 写入 manifest。自动决策只形成建议，生命周期状态改变仍需显式批准文件。

## 7. 市场状态与 Activation

### 7.1 RegimeSnapshot

正式 snapshot 使用固定可观察维度：趋势、波动、流动性、涨跌停生态、行业扩散、修复和压力。每个特征包含 value、as-of、known-at、source fingerprint 和 health status。

市场阈值来自扩展包内版本化的 regime policy，本项目不搜索阈值。历史 replay 必须逐日只用当时数据，验证未来数据变化不会改写旧 snapshot。

输出：

```text
regime_snapshot.parquet       # 历史/每日序列
regime_snapshot.json          # 当前交易日
```

### 7.2 ActivationPlan

输入仅包括：当前 snapshot、strategy lifecycle/admission 状态、approved risk profile、数据/执行健康和人工 kill switch。

输出每策略：

```text
strategy_id/version, as_of_date, effective_from
enabled, weight_multiplier, profile_id
reason_codes, hard_blocks, policy_version
```

第一阶段所有 profile 默认 `enabled=false`。框架可以计算“建议启用”，但只有批准文件明确放开后才能生成非零 allocation。`UNKNOWN/STRESS/data stale` 必须自动降为 0，系统只允许自动减仓，不允许自动加仓。

## 8. 增量 Paper

Paper 使用两个日阶段：

```text
T 日盘后：冻结 data snapshot -> regime -> activation -> signals -> planned orders
T+1 数据到齐：模拟 fill -> trade/holding ledger -> daily PnL -> deviation
```

目录按日期分区：

```text
var/short_alpha_review/paper/current/
  state.json
  sessions/trade_date=YYYY-MM-DD/
    data_snapshot.json
    regime_snapshot.json
    activation_plan.json
    signals.parquet
    planned_orders.parquet
    fills.parquet
    daily_pnl.parquet
    deviations.csv
    manifest.json
```

要求：

- 同一 strategy/date/config 重跑必须幂等，hash 相同则 no-op，不同则报冲突；
- T 日信号一旦冻结不得被后续数据覆盖；
- `paper_fill_price = reference_price + configured slippage + impact`，必须进入 trade ledger 和 PnL；
- 记录 model price、paper price、fill ratio、拒绝原因和回测假设偏差；
- 支持历史 replay 重建同一 paper 状态，但 replay 与真正前向 session 使用不同 mode 标签；
- 不发送真实订单，不依赖券商接口。

## 9. Run、Manifest 与失败处理

每次 run 先写：

```text
var/short_alpha_review/.staging/{run_id}/
```

通过 hard validation 后原子移动到 `runs/{run_id}`。输出至少包括：

```text
run_status.json
config_snapshot.yaml
runtime_specs.json
data_snapshot.json
manifest.json
strategies/{strategy_id}/...
portfolio/...
review/...
activation/...
```

`manifest` 记录 qsearch SHA/dirty、analysis_v2 wheel/API/hash、card/config/policy hash、输入快照、scenario、period、规则版本和全部输出 hash。

失败级别：

- 共享行情/日历/benchmark 失败：整个 run `FAILED`；
- 某策略专属数据或 builder 失败：该策略 `DATA_BLOCKED/FAILED`，admission run 可形成 `PARTIAL`；
- portfolio 运行若配置声明 required strategy 缺失：组合结果不生成；
- paper 中单策略失败：该策略 allocation 归零，其他策略继续；共享数据失败则全局归零；
- 失败 run 不更新 `latest`，但保留 `run_status`、错误类型和已完成 artifacts。

## 10. 分批实施

### Batch 1：配置、卡片和资金口径

开发：`config.py/cards.py/registry.py`，让 runner 真正读取 YAML；区分 standalone 与 portfolio；执行 card 风险上限。

验收：任意 card/config/builder 的 hold days、entry、version、allocation 冲突都在读行情前失败；单策略运行不再隐式改变组合 allocation。

### Batch 2：Data Catalog、PIT 与 Data Health

开发：`data_catalog.py/data_health.py/pit.py`；迁出 E5c 硬编码 cache 路径；输出 data snapshot；补历史 ST 接口、LHB/PCR/moneyflow 明确降级。

验收：每条信号能追溯到数据源和 known-at；PIT 不明的策略稳定得到 DataBlocked/WARN；输入变化会改变 snapshot hash。

### Batch 3：执行与账本补强

开发：execution scenario、交易单位、按 entry model 锁板逻辑、费用拆分、trade/tranche/holding ledger、两种超额和会计校验。

验收：固定小样本手算完全一致；D3/D5/D10 混合不加杠杆；部分成交和延迟退出可重建；四策略旧新差异有 reason code。

### Batch 4：通用单策略终审

开发：period、成本、可成交、容量、收益集中度；所有策略使用相同函数生成标准表。

验收：四策略在同一 run 生成完整表；专项 Industry Heat 与 generic 同场景指标一致；lockbox 定义不可被 CLI 临时覆盖。

### Batch 5：组合、风格与 Decision

开发：重叠、同亏、持仓重叠、leave-one-out、基础风格归因、engineering/admission 双状态、trial census bridge。

验收：人工构造两策略 fixture 可准确得到 0/1 重叠和已知边际贡献；缺 trial census 不计算伪精确 DSR/PBO/FDR；负收益不会被误报为迁移失败。

### Batch 6：Regime 与 Activation

开发：正式 snapshot、policy replay、approved risk profile、hard blocks、默认关闭。

验收：任意历史日可重放；UNKNOWN/STRESS/数据过期不产生非零 allocation；策略状态和 policy 原因完整可追溯。

### Batch 7：增量 Paper

开发：T/T+1 两阶段状态机、日期分区、幂等、paper fill 进入 PnL、偏差表和失败降仓。

验收：连续运行至少 5 个 fixture 交易日；重复运行无重复订单/持仓；修改冻结 session 会报 hash conflict；paper PnL 可由 fill/holding 重建。

### Batch 8：四策略全量回归与冻结

开发：全量 run、legacy/current diff、manifest 完整性、文档同步和旧专项入口 deprecation 标记。

验收：四策略 2021-2026 全链路成功或明确 DataBlocked；所有主键唯一；无未来收益列；所有输出 hash 稳定；测试、compile 和 diff check 通过。

批次依赖关系：`Batch 1 -> Batch 2 -> Batch 3 -> Batch 4 -> Batch 5 -> Batch 8`；Batch 6 在 Batch 2 后可并行，Batch 7 必须等待 Batch 3 和 Batch 6。任何后续批次不得绕过前序 schema 和会计验收。

## 11. 测试矩阵

### Unit

- card/config/runtime spec 冲突；
- signal 主键、权重、未来收益、known-at/decision-at；
- open/VWAP 锁板、停牌、ST、跳空、交易单位和部分成交；
- 买卖费用、印花税、冲击和延迟退出；
- 重叠 tranche、空仓日、现金、benchmark 两种超额；
- period 边界、成本/容量场景；
- PnL/同亏/持仓重叠和边际贡献手算；
- UNKNOWN/STRESS activation；
- paper 幂等和 hash conflict。

### Contract

- 四张 strategy card schema；
- analysis_v2 `2.0.1/API 1.0`；
- data catalog 每个逻辑源的列、单位、主键和 known-at；
- signal/execution/trade/holding/daily/review output schema；
- manifest 必需 hash 和规则版本。

### Integration

- 四策略固定小型 migration fixtures；
- 单策略/四策略、standalone/portfolio；
- 某策略 DataBlocked 的 partial run；
- 2024、2025 弱期固定回放；
- 历史 paper replay 与逐日增量结果一致；
- full-data smoke 显式运行，不放默认 pytest。

## 12. 开发纪律

- 本阶段冻结四个 builder 的公式和默认参数；发现策略 bug 先记录，不夹在框架提交里调优；
- 每个 Batch 单独生成 migration diff，收益变化必须归因到 schema/data/execution/accounting/benchmark；
- 复用现有 `data.py/execution.py/accounting.py/runner.py`，不另造第二套回测引擎；
- analysis_v2 只通过固定 wheel bridge 调用 metrics/overfitting API；factor cache 作为带指纹的数据源，不当成 Python 依赖；
- 不读取可变 `latest` 作为正式输入；不覆盖 immutable run；
- 每批同时更新 [CURRENT_STATE.md](../operations/CURRENT_STATE.md)，只在验收通过后把能力标成已完成。

## 13. 最终 Definition of Done

## 13A. 本轮实施状态（2026-07-13）

| Batch | 状态 | 交付物/边界 |
|---|---|---|
| 1 配置、卡片、资金口径 | 已完成第一版 | `config/runtime.py`、`config/card_loader.py`、Python preset `paper_roster_v1`、scenario/portfolio 校验 |
| 2 Data Catalog、PIT、健康 | 已完成第一版 | `data_catalog.py`、`pit.py`、`data_snapshot.json`、`data_health_board.csv`；源公告时间仍由数据源决定，WARN 不会被隐藏 |
| 3 执行与账本 | 已完成第一版 | 手数取整、部分成交、参与率、执行状态、tranche、turnover、两种超额 |
| 4 单策略终审 | 已完成第一版 | period/year、执行/capacity、统一 cost/entry 场景输出 |
| 5 组合、风格、Decision | 已完成第一版 | PnL/drawdown/holding overlap、style、leave-one-out、decision table；trial census 只记录缺失，不伪造 DSR/PBO/FDR |
| 6 Regime/Activation | 已完成第一版 | `regime_snapshot.json`、`activation_plan.csv`；默认关闭、数据 hard block 传递 |
| 7 增量 Paper | 已完成第一版 | `run_paper_daily`、按交易日 session、幂等/hash conflict、模拟滑点进入 PnL |
| 8 四策略冻结回归 | 短区间修复后 smoke 已通过，全历史待长期 paper 前执行 | `framework_fixed_v4_20260713` 已通过组合恒等式、场景隔离、turnover、Decision 和重叠输出检查；LHB/PCR WARN、benchmark-only regime UNKNOWN 仍需长期处理 |

本轮“已完成第一版”表示通用框架可运行和可审计，不表示四个策略已经收益 Promote，也不解除 card 中的策略/数据硬阻塞。

以下条件全部满足，才算通用框架完成：

1. 四策略固定版本可由同一 YAML 和同一 runner 运行；
2. card/config/profile/runtime spec 无重复且能强校验；
3. 所有输入有 data snapshot、PIT/单位/健康状态；
4. signal 到 trade/tranche/holding/daily PnL 可逐层重建；
5. 单策略、执行、容量、重叠、风格、组合和 decision 标准表齐全；
6. 工程状态与收益准入结论严格分离；
7. 市场状态和 activation 可历史重放，默认不会自动开仓；
8. paper 可每日增量、幂等，模拟成交价真实进入 PnL；
9. partial failure、DataBlocked 和全局 hard block 行为可预测；
10. 四策略全量回归、固定 fixtures、schema contract 和 manifest 校验全部通过。
