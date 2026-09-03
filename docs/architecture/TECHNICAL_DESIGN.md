# 详细技术设计

## 状态说明

本文是混合文档：同时包含稳定设计、当前已实现事实和早期迁移阶段留下的历史伪代码。为避免误用，阅读时请按以下优先级解释：

1. **当前实现事实**：只以 [CURRENT_STATE.md](../operations/CURRENT_STATE.md) 为权威来源；本文凡涉及已完成能力、正式 run、paper book、artifact 根目录和生产边界，均应回到该文件核对。
2. **当前实施计划**：2026-09-01 后以 [策略接入、相似性治理与统一 Alpha 工作盘点](STRATEGY_ADMISSION_AND_SIMILARITY.md) 为准；`CORE_FRAMEWORK_IMPLEMENTATION_PLAN.md` 只保留早期施工记录。
3. **目标设计**：本文中的目标 schema、目标接口和目标运行目录表示希望收敛到的边界，不自动代表代码已经具备。
4. **历史设计草图**：本文保留的 class、目录、CLI 和伪代码若尚未出现在代码中，均是历史设计说明或待实现接口，不是当前文件名、函数名或产物名的权威清单。

2026-09-01 后，Card 定位、相似策略治理、统一 alpha 和共用账户目标架构优先以 [策略接入、相似性治理与统一 Alpha 工作盘点](STRATEGY_ADMISSION_AND_SIMILARITY.md) 为准。本文中的 Core/Window/Overlay、Promote/Watch/Reject、lockbox 收益和 combo delta 规则属于旧的“策略有效性终审”设计，不再定义技术接入门槛。

> 快速校验：当前输出根目录、paper profile、三阶段状态和仍待完成事项，请先看 [CURRENT_STATE.md](../operations/CURRENT_STATE.md)。

## 1. 设计目标

目标不是重写大框架，而是在版本化 market-data release 和可选 `analysis_v2` 指标包基础上，搭一条短周期进攻策略准入流水线。

第一版技术目标：

```text
1. 固化 strategy_card 和 signal_board schema；
2. 所有策略统一成 daily_strategy_pnl；
3. 加入可成交性过滤；
4. 加入 holdout / lockbox；
5. gate 单独评审；
6. 输出标准 review outputs、decision_table 和 decision_memo；
7. 能复用 analysis_v2 的成熟组件，但主流程不被它卡死。
```

## 2. 总体实现路径

项目按三阶段演进；迁移期入口已经删除，当前只维护统一工作流。

### Stage 1：历史迁移阶段（已结束）

该阶段入口已删除，不再提供兼容调用。

增加：

- `strategy_card` 读取；
- `entry_model`；
- `tradability`；
- `daily_strategy_pnl`；
- `lockbox split`；
- `gate_review_board`；
- `style_attribution` 占位。

### Stage 2：抽核心模块（已完成第一版）

当脚本超过维护边界后，迁移到：

```text
src/short_alpha_admission/
```

拆分：

```text
schema.py
adapters/
execution/
accounting/
review/
decision.py
runner.py
```

### Stage 3：三阶段运行与 paper 观察（当前）

加入：

- `READY/BLOCKED` preflight；
- `SUCCEEDED/FAILED` run receipt；
- `OK/REJECT/NO_DECISION` review receipt；
- paper trading protocol（不含 live routing）。

## 3. 核心数据对象

### 3.1 StrategyCard

用途：

接入说明书和版本合同，保证系统能够稳定运行、解释和限制该策略；可继续保存先验研究说明，但不负责重新证明策略有效。

稳定对象至少需要下列字段；完整定义只以 [schema/strategy_card.schema.md](../../schema/strategy_card.schema.md) 为准：

```python
@dataclass(frozen=True)
class StrategyCard:
    strategy_id: str
    version: str
    family_id: str
    parent_version: str | None
    signal_semantics: SignalSemantics
    execution: ExecutionIntent
    risk_budget: RiskBudget
    evidence: EvidenceDeclaration | None
    status: str
```

存储：

```text
extensions/src/short_alpha_admission_extensions/resources/strategy_cards/{strategy_id}.yaml
```

### 3.2 SignalBoard

用途：

所有策略统一信号表。

字段、主键、时间规则和拒绝表只以 [schema/signal_board.schema.md](../../schema/signal_board.schema.md) 为准。核心语义是：一行表示某个 `strategy_id + strategy_version` 在 `signal_date` 对一只股票做出的目标仓位决策；它不是成交，也不包含未来收益。

SignalBoard 保存 `entry_model/known_at/decision_at` 等决策意图。`entry_price/open_gap/limit_state/can_enter/fill_ratio/fee/impact/reject_reason` 由 execution 层写入独立 ExecutionRecord。同一信号需要压测多种执行场景，执行结果不得回写覆盖原始信号。

### 3.3 TrancheLedger

用途：

把一个信号日的一批持仓记录下来。

字段：

```text
tranche_id
strategy_id
signal_date
entry_date
exit_date
hold_days
target_capital
filled_capital
fill_ratio
gross_return
net_return
tradable_return
benchmark_return
excess_return
```

### 3.4 DailyStrategyPnl

用途：

统一 daily PnL，所有组合和相关性都基于它。

字段：

```text
trade_date
strategy_id
daily_gross_ret
daily_net_ret
daily_tradable_ret
daily_benchmark_ret
daily_excess_ret
active_tranches
active_names
capital_usage
turnover
source_quality
```

### 3.5 ReviewBoards

输出：

```text
single_strategy_board
period_board
execution_cost_board
tradability_board
overlap_risk_board
gate_review_board
style_attribution_board
combo_marginal_board
decision_table
```

## 4. Adapter 设计

Adapter 统一接口：

```python
class StrategyAdapter(Protocol):
    strategy_id: str

    def load_card(self) -> StrategyCard:
        ...

    def build_signals(self, cfg: AdmissionConfig) -> pd.DataFrame:
        ...
```

要求：

- adapter 只负责生成信号；
- 不在 adapter 内做准入判断；
- 不在 adapter 内选择参数；
- 参数来自 `strategy_card` 或 config。

第一批：

```text
E5cAdapter
IndustryHeatAdapter
MoneyflowRepairAdapter
LHBOverlayAdapter
```

## 5. Execution / Tradability 设计

### 5.1 输入

```text
signal_board
daily_market_panel
stk_limit
daily_basic
```

### 5.2 规则

```python
can_enter = (
    not is_suspended
    and not is_st
    and not is_limit_open
    and open_gap <= max_open_gap
    and amount >= min_amount
)
```

默认参数：

```yaml
tradability:
  max_open_gap: 0.07
  limit_open_buffer: 0.001
  min_amount_cny: 20000000
  participation_rate: 0.02
  drop_untradable: true
```

### 5.3 输出

```text
tradability_board
```

字段：

```text
strategy_id
raw_signal_count
tradable_signal_count
tradable_ratio
raw_return
tradable_return
tradable_decay
main_block_reason
```

## 6. 持有期资金会计

### 6.1 为什么需要

D1、D3、D10 不能直接把持有期收益拼起来算组合。

必须转成 daily PnL。

### 6.2 算法

#### Historical design sketch / not authoritative for current file names

伪代码：

```python
for signal_date in signal_dates:
    tranche = build_tranche(signal_date)
    active_tranches.add(tranche)

for trade_date in calendar:
    active = tranches where entry_date <= trade_date <= exit_date
    daily_ret = weighted_average(each_tranche_daily_return)
    capital_usage = sum(active_tranche_capital)
```

### 6.3 资金分摊

同一策略内部：

```text
target_strategy_capital / hold_days
```

例如 D10 每天开仓：

```text
每日新 tranche 使用 1/10 资金
```

不同策略之间：

```text
strategy_weight
```

来自 combo config。

## 7. Holdout / Lockbox

配置：

```yaml
periods:
  research:
    start: 2021-01-01
    end: 2023-12-31
  validation:
    start: 2024-01-01
    end: 2024-12-31
  lockbox:
    start: 2025-01-01
    end: 2026-12-31
```

每张表都必须带：

```text
period = research / validation / lockbox / all
```

规则：

- `research` 可用于挖掘；
- `validation` 可用于选择；
- `lockbox` 只验一次；
- 一旦用 lockbox 调参，该策略版本作废，生成新版本。

## 8. Gate Review

Gate 输入：

```text
gate_signal_daily
strategy_daily_pnl
```

`gate_signal_daily` 最少包含：

```text
gate_id, gate_version, target_strategy_id, trade_date,
known_at, gate_on, gate_strength, reason_codes, source_quality
```

Gate 不生成逐股票 SignalBoard，也不占用 Core/Window/Overlay admission role。

输出：

```text
gate_review_board
```

字段：

```text
gate_id
gate_version
target_strategy_id
period
gate_on_days
gate_off_days
on_return
off_return
on_minus_off
hit_rate
false_positive_rate
false_negative_rate
yearly_stability
decision
```

Gate 准入：

#### Historical design sketch / not authoritative for current file names

```python
promote = (
    on_minus_off > min_edge
    and gate_on_days >= min_days
    and lockbox_on_minus_off > 0
    and false_positive_rate <= max_fp
)
```

## 9. Overlap Risk

### 9.1 收益相关

```python
pnl_corr = corr(daily_excess_ret | both_strategies_active)
```

共同空仓日不是策略共振观测，不得以 `(0, 0)` 纳入 Pearson 相关。

### 9.2 回撤相关

```python
drawdown_corr = corr(drawdown_series_rebuilt_on_both_active_returns)
```

### 9.3 大亏日重叠

```python
crash_days = daily_ret <= quantile(0.05)
same_crash_day_ratio = intersection / union
```

### 9.4 市场压力期相关

需要市场基准：

```python
market_down_10pct_days = market_ret <= quantile(0.10)
stress_corr = corr(strategy_ret on market_down_10pct_days)
```

### 9.5 持仓重叠

```python
position_jaccard = A_names & B_names / A_names | B_names
weight_overlap = sum(min(weight_a, weight_b))
```

## 10. Style Attribution

第一版可以做轻量暴露。

输入：

```text
holdings
daily_basic
industry
volatility
turnover
```

输出：

```text
style_attribution_board
```

字段：

```text
strategy_id
period
size_exposure
volatility_exposure
turnover_exposure
industry_top1_weight
industry_top3_weight
style_neutral_return
style_neutral_sharpe
```

如果 analysis_v2 可用，优先参考：

```text
analysis_v2/evaluation/neutralization.py
analysis_v2/backtesting/attribution.py
```

## 11. Decision Engine

> 历史设计提醒：本节保留旧的策略有效性终审规则，用于解释现有 `decision_table`。它不再作为目标技术接入或统一优化合同；新分层使用 `INTEGRATION_READY`、`OPTIMIZER_ELIGIBLE` 和 `SELECTED/ZERO_WEIGHT`。

复核明细中的历史决策标签与运行总状态分开保存：

```text
decision: Promote / Watch / DataBlocked / Reject  # decision_table 兼容字段
admission_role: Core / Window / Overlay / None     # 证据明细中的角色建议
review_decision: OK / REJECT / NO_DECISION         # manifest 的事后状态
```

Gate 是独立评审和激活规则，不作为普通持仓 admission role。`DataBlocked` 只保留在
历史 decision table 中表示证据阻塞；正式运行状态使用 `BLOCKED` 或 `NO_DECISION`。
当前系统没有 live trading 生命周期。

### Core 规则（历史兼容）

```python
Core if:
    lockbox_net_sharpe > 0.8
    and tradable_decay < 0.5
    and lockbox_return > 0
    and capacity_tag in ["medium", "large"]
    and combo_delta_sharpe > 0
```

### Window 规则（历史兼容）

```python
Window if:
    gate_on_edge > threshold
    and same_crash_day_ratio_with_core < threshold
    and tradable_return > 0
```

### Overlay 规则（历史兼容）

```python
Overlay if:
    standalone may be weak
    but overlay_contribution > 0
    and capacity small accepted
    and crash_overlap not worse
```

### Reject 规则（历史兼容）

```python
Reject if:
    lockbox reverses
    or tradable return disappears
    or known_time invalid
    or high overlap but worse return
```

## 12. Runner 设计

CLI：

```bash
# 当前仓库保留的 admission 入口；CURRENT_STATE.md 中的 forward paper 操作另以
# 以统一 CLI 和 ops/forward_paper_check.py 为准。
short-alpha-admission run \
  --strategies e5c_e6_gate_60_40,industry_heat,lhb_overlay,moneyflow_repair \
  --start 2021-01-01 \
  --end 2026-06-30 \
  --run-id <immutable_run_id>
```

该 CLI 当前已完成信号、执行、会计、终审 boards、Decision、Regime/Activation 和组合输出；下面的 `run_admission` 伪代码保留为模块边界说明。全历史准入仍需在数据补齐和长期 paper 后单独确认。

主流程：

#### Historical design sketch / not authoritative for current file names

下列 `run_admission` 是模块边界草图；当前可运行入口仍以本节上方 CLI 和 [CURRENT_STATE.md](../operations/CURRENT_STATE.md) 的操作入口为准。

```python
def run_admission(cfg):
    cards = load_strategy_cards(cfg)
    signals = build_all_signals(cards, cfg)
    validate_signal_schema(signals)
    executions = apply_execution(signals, cfg)
    daily_pnl = build_daily_pnl(executions, cfg)

    boards = {}
    boards["single"] = single_strategy_review(daily_pnl)
    boards["period"] = period_review(daily_pnl)
    boards["execution"] = execution_cost_review(executions)
    boards["tradability"] = tradability_review(executions)
    boards["overlap"] = overlap_risk_review(daily_pnl, executions)
    boards["gate"] = gate_review(daily_pnl, cfg)
    boards["style"] = style_attribution(executions, cfg)
    boards["combo"] = combo_marginal_review(daily_pnl, cfg)

    decisions = decision_engine(boards, cards)
    write_outputs(signals, daily_pnl, boards, decisions)
```

## 13. 配置设计

```yaml
run:
  mode: admission
  start: 2021-01-01
  end: 2026-12-31

periods:
  research: ["2021-01-01", "2023-12-31"]
  validation: ["2024-01-01", "2024-12-31"]
  lockbox: ["2025-01-01", "2026-12-31"]

execution:
  entry_prices: ["next_open", "next_vwap", "next_close"]
  default_entry: "next_vwap"
  costs: [0.0, 0.001, 0.0015, 0.003]
  max_open_gap: 0.07
  participation_rate: 0.02
  min_amount_cny: 20000000

portfolio:
  e5c: 0.45
  industry_heat: 0.30
  moneyflow_repair: 0.20
  lhb_overlay: 0.05

decision:
  max_tradable_decay_core: 0.50
  min_lockbox_sharpe_core: 0.80
  min_combo_delta_sharpe: 0.0
  max_same_crash_overlap: 0.35
```

## 14. 输出设计

目标 admission run 每次运行必须写下列标准产物；这是目标清单，不等于当前所有运行模式都会生成全部文件。当前权威 artifact 根目录是 `var/short_alpha_review/`，当前 research baseline / paper replay / forward book 名称以 [CURRENT_STATE.md](../operations/CURRENT_STATE.md) 为准。

```text
manifest.json
strategy_cards.jsonl
signal_board.parquet
execution_signal_board.parquet
tranche_ledger.parquet
daily_strategy_pnl.parquet
holdings.parquet

single_strategy_board.csv
period_board.csv
execution_cost_board.csv
tradability_board.csv
overlap_risk_board.csv
gate_review_board.csv
style_attribution_board.csv
combo_marginal_board.csv
decision_table.csv
decision_memo.md
```

`manifest.json` 必须记录：

```json
{
  "run_id": "...",
  "created_at": "...",
  "git_sha": "...",
  "config_hash": "...",
  "strategies": [],
  "input_paths": [],
  "analysis_v2_bridge": "available/unavailable",
  "warnings": []
}
```

## 15. 测试设计

第一批测试（历史命名，仅作覆盖范围说明，不再作为当前文件名权威清单）：

```text
tests/test_short_alpha_review.py          # historical name; current review/schema coverage is split across tests/test_review_schema.py, tests/test_review_disposition.py, tests/test_longitudinal_review.py, tests/test_runtime_correctness.py
tests/test_short_alpha_schema.py          # historical name; current schema/spec coverage includes tests/test_spec.py and tests/test_manifest_validation.py
tests/test_short_alpha_tradability.py     # historical name; current execution/tradability checks live in strategy/runtime/paper tests such as tests/test_paper_daily.py and tests/test_runtime_correctness.py
tests/test_short_alpha_accounting.py      # historical name; current allocation/accounting coverage includes tests/test_allocation_activation.py and tests/test_paper_daily.py
tests/test_short_alpha_decision.py        # historical name; current decision/disposition coverage includes tests/test_review_disposition.py and tests/test_regime_check.py
```

当前常用 smoke/contract 测试示例：

```text
tests/test_spec.py
tests/test_review_schema.py
tests/test_review_disposition.py
tests/test_runtime_correctness.py
tests/test_paper_daily.py
tests/test_forward_paper_check.py
tests/test_regime_check.py
tests/test_allocation_activation.py
```

必须覆盖：

- amount 单位识别；
- signal schema 缺字段报错；
- D3/D10 tranche overlap；
- 自持仓 overlap = 1；
- 一字板不可买；
- lockbox 结果不允许为空；
- proxy 策略不能直接得到 `OK`，必须先完成正式实现和复核。

## 16. 开发顺序

本节是早期迁移顺序，部分内容已经完成或被后续 forward paper / data release 工作替代。不要把它和当前阻塞项混写；当前仍待完成事项单列如下。

### 当前仍待完成事项

1. 累计同版本 forward paper session，并在足够样本后评价回测偏差。
2. 完成成本、执行敏感性和容量审计，确认收益不依赖理想成交。
3. 复盘 LHB 可成交性、事件类别、缺口风险和持有期，并形成暂停、缩小事件集合或仅保留诊断的结论。
4. 对 E5c、Moneyflow repair、Industry Heat 形成分年、分 period、分 regime 的单策略健康结论。
5. 对 research counterfactual gate 做 research / validation / lockbox 审查；只有 OOS 改善且规则未由结果反推时，才创建 approved policy。
6. 在上述证据稳定前，不新增策略、不做实盘参数优化、不绕过 `current_production_eligible=false`。

### Historical development order / not authoritative for current backlog

### Step 1

补 `strategy_card` schema 和 YAML 示例。

### Step 2

补 `signal_board` schema validator。

### Step 3

补 tradability fields。

### Step 4

补 daily PnL builder，替代单次持有期收益相关性。

### Step 5

补 period split 和 lockbox board。

### Step 6

补 gate review。

### Step 7

补 analysis_v2 bridge。

### Step 8

补 decision engine 和 memo。

## 17. 当前技术判断

本节保留较早 admission-grade 判断。当前更完整的工程收口、数据与 paper 边界见 [CURRENT_STATE.md](../operations/CURRENT_STATE.md)。

当前 generic runner 已经证明：

- 四类策略可以统一进表；
- T+1 可成交过滤和 D3/D5/D10 滚动资金会计可以共用；
- 四策略组合 PnL、持仓、现金和 manifest 可以生成；
- 历史 paper signal/order/fill 日志可以生成。

它已经是可审计的独立策略接入和执行证据链，但固定 sleeve 聚合仍不是统一 alpha 优化或共用账户执行。

下一架构阶段最重要的不是继续增加旧式终审门槛，而是补：

```text
integration/optimizer/selection 三种策略级结论
standardized alpha source contract
alpha similarity and family governance
stock-level constrained optimizer
shared-account target holdings, order netting and aggregate risk
exit-side capacity, partial fills and impact
```

外部已验证候选可以先按技术合同迁入候选池；上述能力完成后，才适合把它们统一交给优化器并解释为共用账户组合结果。

## 18. 当前实现到目标实现的差距

本节只列目标差距，不列日常排期；当前日常顺序见 [CURRENT_STATE.md](../operations/CURRENT_STATE.md) 的“下一步的唯一顺序”。

| 领域 | 当前实现 | admission v1 目标 | 优先级 |
|---|---|---|---:|
| metadata | YAML card + code registry 双重声明，已有强校验 | card/profile 生成 runtime spec，执行风险上限 | P0 |
| signal | schema 1.1 validator | rejection table + source PIT evidence | P0 |
| execution | T+1、limit、gap、fill、线性 ADV | 历史 ST、冲击模型和完整拒绝归因 | P0 |
| accounting | 滚动 tranche/holding/daily PnL | paper fill 和组合交易账本统一 | P0 |
| periods | generic 只有分年，专项入口有 period | 所有策略固定 research/validation/lockbox | P0 |
| inputs | 部分相邻路径和输出 hash | data catalog + 全部原始输入 fingerprint | P0 |
| dependency | metrics 用 pinned wheel；E5c 仍读相邻 factor cache | wheel bridge + 显式只读数据 catalog | P1 |
| gate | 尚无标准表 | gate on/off/误判/lockbox | P1 |
| style | 尚无 | holdings 暴露 + residual return | P1 |
| overfitting | 尚无统一证据 | trial census/metrics + 本项目 lockbox 证据 | P1 |
| lifecycle | 不作为核心运行状态 | 三阶段 receipt + paper profile 观察 | P2 |

旧 baseline 的混合收益仍只作 migration evidence。当前 generic run 已有 strategy version、known_at、entry model 和统一 rolling daily PnL；精确 source publish timestamp 仍未解决。

## 19. 稳定程序接口

### 19.1 Adapter

```python
class StrategyAdapter(Protocol):
    adapter_name: str
    adapter_version: str

    def validate_inputs(
        self, card: StrategyCard, catalog: DataCatalog
    ) -> InputValidationResult: ...

    def build_signals(
        self, card: StrategyCard, profile: ParameterProfile, context: SignalContext
    ) -> SignalBuildResult: ...
```

`SignalBuildResult` 包含 valid candidates、adapter rejections、input fingerprints 和 warnings。adapter 不计算未来收益，不返回 decision。

### 19.2 StrategyImportReader

```python
class StrategyImportReader:
    def inspect_package(path: Path) -> ImportInspection: ...
    def load_manifest(path: Path) -> StrategyImportManifest: ...
    def load_reference_signals(manifest: StrategyImportManifest) -> pd.DataFrame: ...
    def load_trial_census(manifest: StrategyImportManifest) -> TrialCensusResult: ...
```

它只用于候选迁入阶段，读取外部最终信号和证据做对照。迁入完成后，生产运行使用本地正式策略模块，不长期依赖外部包。

### 19.3 Execution

```python
def apply_execution(
    signals: SignalBoard,
    market: ExecutionMarketData,
    config: ExecutionConfig,
) -> ExecutionResult:
    ...
```

返回 accepted/rejected/partial orders。每个拒绝都有稳定 reason code：

```text
NO_NEXT_TRADE_DAY, SUSPENDED, ST_BLOCKED, LIMIT_UP_LOCKED,
LIMIT_DOWN_LOCKED, GAP_TOO_HIGH, PRICE_MISSING, ADV_MISSING,
PARTICIPATION_ZERO, LOT_SIZE_ZERO, KNOWN_TIME_VIOLATION
```

### 19.4 Accounting

```python
def build_portfolio_ledgers(
    executions: ExecutionBoard,
    prices: ValuationPanel,
    calendar: TradingCalendar,
    config: PortfolioConfig,
) -> PortfolioLedgerResult:
    ...
```

返回 tranche、trade、holdings、daily PnL。会计模块不读取策略公式，只处理执行记录。

### 19.5 Review and Decision

```python
def build_review_bundle(
    cards: list[StrategyCard],
    ledgers: dict[StrategyVersion, PortfolioLedgerResult],
    context: ReviewContext,
) -> ReviewBundle: ...

def decide(bundle: ReviewBundle, rules: DecisionRules) -> list[AdmissionDecision]: ...
```

DecisionRules 有独立 `rule_version`。规则改变后重跑 decision 可以不重建信号，但必须产生新 run ID。

## 20. 配置分层

配置按五层合并，后者只能覆盖允许字段：

```text
system defaults
  -> A-share execution defaults
  -> run mode defaults
  -> strategy card constraints
  -> command-line run overrides
```

card 的信号定义、known_at、持有期硬约束不能被 CLI 偷改。想改必须创建新 strategy version。

当前实现中的配置和资源位置：

| 文件 | 内容 |
|---|---|
| `src/short_alpha_admission/config/runtime.py` | 运行期日期、场景和执行配置对象 |
| `src/short_alpha_admission/config/card_loader.py` | 策略卡读取和结构校验 |
| `extensions/src/short_alpha_admission_extensions/resources/config/paper_roster_v1.yaml` | admission/paper 默认配置和 hard blocks |
| `extensions/src/short_alpha_admission_extensions/resources/profiles/*.yaml` | 可批准的运行 profile |
| `extensions/src/short_alpha_admission_extensions/resources/config/regime/*.yaml` | 市场状态和观察性启停策略 |
| `var/short_alpha_review/`（运行时） | run、paper 和审计产物根目录 |

早期设计中的 `periods.yaml`、`execution_a_share.yaml` 等文件名只表示配置
职责，不是当前仓库中的独立文件。

## 21. 数据 Catalog

代码只引用逻辑数据名：

```yaml
stock_daily:
  uri: data/stocks
  format: parquet_by_symbol
  producer: qsearch
  known_at_rule: T_close
```

DataCatalog 负责路径解析、存在性、schema、覆盖日期和 fingerprint。adapter 不拼相邻项目路径；E5c 从规范化行情面板直接计算，不存在第二套 factor-cache 资源。

## 22. 运行目录与原子发布

Runner 先写临时目录：

```text
var/short_alpha_review/.staging/{run_id}/
```

全部 hard validation 和 manifest hash 完成后，原子移动到：

```text
var/short_alpha_review/runs/{run_id}/
```

失败 run 保留 `run_status.json` 和日志，但不更新 latest。`latest` 只指向最后一个成功完整 run。

## 23. 迁移验收命令

当前可运行命令：

```bash
short-alpha-admission run --strategies industry_heat --run-id <run_id>
short-alpha-admission run --strategies e5c_e6_gate_60_40,industry_heat,lhb_overlay,moneyflow_repair --run-id <run_id>
short-alpha-admission paper --strategies e5c,industry_heat,lhb_overlay,moneyflow_repair --run-id <paper_run_id>
short-alpha-admission review build --run-dir var/short_alpha_review/runs/<run_id>
short-alpha-admission data-refresh --help
.venv/bin/python -m pytest tests/test_plugin_discovery.py tests/test_preflight_stage.py tests/test_stage_status.py tests/test_review_schema.py -q
```

`validate-import` 和统一 `compare` 仍是未来接口；分层 package CLI 已通过
`short-alpha-admission` 提供，不再使用根目录 `run_*.py`。

以下是早期迁移验收记录，不是当前可执行路径或现行兼容要求：

- 当时的行业热度迁移信号主键完全一致；
- 核心旧指标在设定容差内一致；
- admission D3 daily PnL 可由 ledger 重建；
- raw/tradable 差异可归因；
- lockbox 非空且不可在 config override 中改写；
- run manifest 可重放；
- 外部 import package 通过 StrategyImportReader contract test；
- 能生成 RegimeSnapshot 和 ActivationPlan；
- 没有完成正式复核或存在硬阻塞的策略不能进入 paper 观察；当前没有 live 启用。

## 24. 分批开发与提交边界

| 批次 | 代码 | 不在本批做 | 验收 |
|---|---|---|---|
| 0 | baseline snapshot/diff | 改策略 | 基线可复跑 |
| 1 | domain/config/registry | execution | cards + schema tests |
| 2 | industry adapter/report legacy | 新因子 | legacy parity |
| 3 | execution/accounting | gate/style | D3 ledger fixture |
| 4 | periods/decision | analysis_v2 算法改造 | admission run |
| 5 | bridge/overfitting/style | 扩候选 | contract + upgrade diff |
| 6 | 其余 adapters | 改公式 | 四策略统一 |

每批次都可以独立回退。迁移和策略优化不放在同一提交，避免无法判断收益变化来自框架还是信号。

## 25. 安全和质量约束

- parquet/csv 只从配置允许根目录读取，manifest 路径需防止越界；
- YAML 使用安全 loader；
- 不执行外部 import manifest 中的任意命令，reproduce command 仅记录；
- 外部 bundle 文件大小、schema 和 hash 先校验再读取；
- 明确限制单次 signals 行数，防止错误笛卡尔积耗尽内存；
- 对日期/股票分区读取，避免四策略全量一次性 concat；
- 决策输出保留数据缺失和降级警告，禁止 warning 被 memo 隐藏。

## 26. 最终技术选择

本项目保持轻量，但关键边界要硬：策略研究可灵活，交付 schema、真实资金会计、lockbox、依赖版本和决策证据不可灵活。当前正式入口只有 `short-alpha-admission`；早期根目录 review 脚本已删除。`analysis_v2` 按固定 artifact 使用，具体见 [ANALYSIS_V2_REUSE_MAP.md](../decisions/ANALYSIS_V2_REUSE_MAP.md)。

## 27. 市场状态与启停接口

```python
def build_regime_snapshot(
    as_of_date: date,
    market: RegimeMarketData,
    config: RegimeConfig,
) -> RegimeSnapshot: ...

def build_activation_plan(
    snapshot: RegimeSnapshot,
    strategies: list[StrategyRuntimeState],
    profiles: ApprovedProfileRegistry,
    policy: ActivationPolicy,
) -> ActivationPlan: ...
```

`RegimeSnapshot` 只描述市场，不读取策略收益后修改状态。`ActivationPlan` 负责策略启停、权重倍率和 profile 选择，不修改参数内容。

运行时序：

```text
market data health check
  -> regime features
  -> regime snapshot
  -> preflight/review health
  -> approved profile lookup
  -> activation policy
  -> activation plan
  -> strategy signals
```

若市场数据缺失、regime 为 UNKNOWN、没有 approved profile 或策略存在硬阻塞，默认 `enabled=false`；该计划只用于 paper 观察，不产生 live 订单。

## 28. 参数档案接口

```python
@dataclass(frozen=True)
class ParameterProfile:
    profile_id: str
    strategy_id: str
    strategy_version: str
    parameters: Mapping[str, JsonValue]
    eligible_regimes: tuple[str, ...]
    forbidden_regimes: tuple[str, ...]
    evidence_run_id: str
    capacity_limit: float | None
    risk_limits: RiskLimits
    approved_at: datetime
    status: Literal["approved", "retired"]
```

Profile 读取后不可修改，内容 hash 写入 activation plan。当前 activation policy 不提供 optimizer、grid search 或最近收益自动调参接口；未来股票层组合优化器是独立模块，只使用冻结 alpha/风险/成本输入，不修改策略参数。参数变化仍必须从外部以新 profile 或新 strategy version 重新迁入。

## 29. 每日正式输出

```text
var/short_alpha_review/runtime/{trade_date}/
  regime_snapshot.json
  activation_plan.json
  active_strategy_signals.parquet
  health_checks.json
  manifest.json
```

`activation_plan.json` 对每个策略记录：是否启用、profile ID、权重倍率、reason codes、hard blocks、policy version 和 profile hash。策略无信号与策略被关闭是两个不同状态，必须分别记录。

详细规则见 [MARKET_REGIME_AND_ACTIVATION.md](MARKET_REGIME_AND_ACTIVATION.md)。
