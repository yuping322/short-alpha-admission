# 统一 StrategyBundle 合同与跨项目迁移设计

> 状态：目标合同草案，尚未实现  
> 合同版本：`strategy_bundle/1.0-draft`  
> 日期：2026-09-10  
> 临时文档所有者：`short-alpha-admission`  
> 目标代码所有者：独立、轻量的 `strategy-contracts` 包

## 1. 结论

`StrategyBundle` 是一个**不可变、可安装、可校验、可重放的策略发布制品**。它把来自
`analysis_v2`、独立 Python 项目、SAA 扩展、ETF 策略或遗留平台的策略转换成统一运行输入，
但不要求所有策略重写成同一种内部算法。

统一后分为发布链和每日运行链：

```text
发布链：
外部研究策略
  -> StrategyBundle
  -> Bundle Validator / Admission
  -> StrategyRelease（绑定确切 Bundle digest）

每日运行链：
StrategyBundle + 有效 StrategyRelease + DataRelease
  -> RuntimeSpec + PIT StrategyRequest
  -> StrategyRunResult
  -> AlphaForecast / TargetPortfolio / ExposureOverlay
  -> Factor Portfolio Engine
  -> Execution Runtime
```

第一版固定以下决策：

1. Bundle 是发布制品，不是 Python 基类、Strategy Card、运行配置或研究目录；
2. 策略实现通过统一 callable 或 Adapter 接入，运行核心不得识别 `analysis_v2`、ETF、SAA、JK2BT 等具体框架；
3. 策略只输出决策意图，不输出订单、成交、持仓、PnL 或 NAV；
4. 策略逻辑、参数、数据语义、输出语义发生变化时必须产生新策略版本和新 Bundle；
5. allocation、运行模式、输出目录等部署配置不属于策略定义，放在 Bundle 外部；
6. Bundle 可以证明“这是什么、怎样运行、输入输出是什么”，不能证明策略优秀或已经获准实盘；
7. `analysis_v2` 策略通过版本化 Adapter 使用，不复制其实现，也不让统一合同依赖 `analysis_v2`；
8. 正式 paper/live 只加载安装制品及固定 hash，不读取相邻工作树、不修改 `sys.path`、不解析可变 `latest`。

## 2. 为什么需要独立 StrategyBundle

当前项目已有多种策略形态：

- `analysis_v2.strategies.Strategy.generate(...) -> date × symbol weight matrix`；
- `analysis_v2.domain.etf.BaseETFStrategy -> TargetPortfolio`；
- ETF admission 的 `generate_intent(StrategyRequest) -> IntentBuildResult`；
- SAA 的短周期稀疏信号和固定持有期策略；
- JK2BT/聚宽的事件回调策略；
- qsearch 和独立研究项目生成的候选因子或组合。

这些形态不应直接成为跨项目合同。否则每次修改某个研究框架，准入、组合和 paper 系统都会被迫同步修改。

`StrategyBundle` 在中间建立稳定边界：

```text
研究框架私有对象  --Adapter-->  统一 StrategyRequest / StrategyRunResult
```

运行核心只认识 Bundle 合同；来源差异全部留在可替换、可锁定、可测试的 Adapter 中。

### 2.1 从 ETF 参考实现保留和调整什么

现有 `etf-strategy-admission/strategies/<strategy_id>/` 已经验证了 Bundle 的基本形态：
`strategy.yaml`、`data_requirements.yaml`、`profiles/`、单文件策略实现、独立 `pyproject.toml` 和
Python entry point。统一合同在此基础上收敛：

| ETF 参考能力 | 统一合同处理 |
|---|---|
| Card、数据需求、实现一起发布 | 保留 |
| 每策略独立 wheel 和 entry point | 保留，并改用通用 entry-point group |
| `StrategyRequest -> IntentBuildResult` | 提升为来源无关的 `StrategyRequest -> StrategyRunResult` |
| Runtime 只给 PIT-bounded DataView | 保留并成为硬要求 |
| Profile 可以覆盖 `signal/rebalance` | 取消；语义参数冻结到 `parameters.yaml` |
| 入口 import `etf_strategy_admission.strategy_api` | 改为依赖独立 `strategy-contracts`，或通过锁定 Adapter 转换 |
| Intent 必需 ETF sleeve/底层指数/clone 字段 | 降为 ETF 资产域扩展列 |
| 源码目录扫描并修改 `sys.path` | 仅限开发；forward/live 只接受安装制品和固定 hash |

因此 ETF 项目是第一个迁移样本，不是通用合同的永久所有者。

## 3. 与相邻对象的边界

| 对象 | 回答的问题 | 是否属于 Bundle |
|---|---|---:|
| Strategy Card | 策略是谁、经济逻辑和固定交易语义是什么 | 是 |
| Data Requirements | 运行需要哪些逻辑数据、字段、历史和 PIT 规则 | 是 |
| Parameters | 本策略版本实际使用的语义参数 | 是 |
| Implementation | 哪个不可变代码制品实现策略 | 是 |
| Smoke Fixture | 给定小型输入时应产生什么稳定输出 | 是 |
| Evidence References | 研究、验证、lockbox、trial census 在哪里 | 可选，只存引用 |
| Deployment Profile | 本次分配多少资金、以何种模式运行、输出到哪里 | 否 |
| RuntimeSpec | Card、Bundle、Profile、Roster 和运行参数编译后的单次运行事实 | 否 |
| StrategyRelease | 是否通过准入、允许哪些 horizon/功能和最大边界 | 否 |
| PortfolioRelease | 账户最终策略预算或股票目标 | 否 |
| Order/Fill/Position/PnL | 执行和账户事实 | 否 |

特别约束：Bundle 中的 `status`、历史收益或 evidence 不得自动产生 `PAPER`、`ACTIVE` 或
`LIVE` 权限。策略批准由独立 `StrategyRelease` 表达，并绑定确切 Bundle hash。

## 4. 标准发布目录

一个正式发布目录必须满足：

```text
<strategy_id>-<strategy_version>-<bundle_digest>/
  bundle.yaml                    # 必需：技术清单和入口
  strategy.yaml                  # 必需：Strategy Card
  data_requirements.yaml         # 必需：逻辑数据和 PIT 合同
  parameters.yaml                # 必需：该版本冻结的语义参数；无参数时为 {}
  evidence_refs.yaml             # 可选：只存不可变证据引用和 hash
  fixtures/
    smoke/
      request/                   # 建议必需：最小 PIT 输入
      expected/                  # 建议必需：期望状态、意图和诊断
  wheels/
    <strategy-wheel>.whl         # 必需：native 实现或薄包装实现
    <adapter-wheel>.whl          # adapted 策略需要；native 可无
  MANIFEST.json                  # 必需：全部发布文件的 path/size/sha256
  SIGNATURE.json                 # 可选：签名或外部可信发布凭据
```

### 4.1 发布目录规则

- `MANIFEST.json` 最后生成，不把自身 hash 递归写入自身；
- manifest 中路径必须是 `/` 分隔的相对路径；
- 禁止绝对路径、目录逃逸、逃出 Bundle 的符号链接；
- 禁止包含凭据、`.env`、账户信息、生产数据、可变缓存和 paper/live 状态；
- Bundle 可以包含最小 fixture，但不得把完整研究数据或历史 output 打包进来；
- 正式运行从 release 目录或归档包加载，不从研究源码目录加载；
- 文件内容相同必须得到相同 digest；打包时间和本机绝对路径不得进入内容 digest。

### 4.2 Bundle 身份

```text
strategy_key  = strategy_id + "@" + strategy_version
bundle_digest = sha256(canonical bundle.yaml + MANIFEST entries)
bundle_id     = strategy_key + "+" + bundle_digest[0:12]
```

同一个 `strategy_id + strategy_version` 只能对应一个有效内容 digest。若内容不同，必须修复未发布的
构建错误，或者升级策略 patch/version 后生成新 Bundle。不得让同一版本在不同机器上对应不同代码或参数。

## 5. `bundle.yaml` 合同

第一版建议结构如下：

```yaml
schema_version: strategy_bundle/1.0

identity:
  strategy_id: etf_momentum_return
  strategy_version: v2
  display_name: ETF Trailing Return and Low Volatility Rotation
  family_id: etf_momentum
  asset_scope: [ETF]
  owner: etf_research

contracts:
  strategy_card: strategy.yaml
  data_requirements: data_requirements.yaml
  parameters: parameters.yaml
  evidence_refs: evidence_refs.yaml
  output_kind: TARGET_PORTFOLIO
  output_schema: target_portfolio_intent/1.0
  runtime_protocol: strategy_runtime/1.0

implementation:
  form: ADAPTED                 # NATIVE | ADAPTED
  language: python
  python_requires: ">=3.10,<3.13"
  distribution: etf-strategy-momentum-return
  distribution_version: 0.1.0
  wheel: wheels/etf_strategy_momentum_return-0.1.0-py3-none-any.whl
  wheel_sha256: "<64 hex>"
  source_entrypoint: analysis_v2.domain.etf.registry:etf_momentum_return
  source_protocol: analysis_v2.etf_target/1.0
  adapter:
    id: analysis_v2_etf_target
    version: 1.0.0
    distribution: strategy-adapter-analysis-v2
    wheel: wheels/strategy_adapter_analysis_v2-1.0.0-py3-none-any.whl
    wheel_sha256: "<64 hex>"
    entrypoint: strategy_adapter_analysis_v2.etf:build_entrypoint

dependencies:
  locks:
    - distribution: analysis_v2
      version: 2.0.1
      wheel_sha256: "<64 hex>"
      contract_version: analysis_v2_public_api/1.0

semantics:
  decision_time: T_close
  effective_from: T_plus_1_open
  calendar_id: XSHG
  timezone: Asia/Shanghai
  state_model: TARGET_WEIGHT
  deterministic: true

capabilities:
  supported_modes: [RESEARCH, BACKTEST, SHADOW, PAPER]
  live_eligible: false
  network_access: false
  filesystem_write: false

fixtures:
  smoke_request: fixtures/smoke/request
  smoke_expected: fixtures/smoke/expected
```

### 5.1 `implementation.form`

`NATIVE`：策略 wheel 直接暴露统一入口：

```python
def generate(request: StrategyRequest) -> StrategyRunResult: ...
```

`ADAPTED`：Adapter wheel 暴露统一入口工厂，并调用被锁定的来源实现。运行核心只调用 Adapter，
不得根据 `source_protocol` 写 `if analysis_v2 ...` 等框架分支。

### 5.2 Python entry point

正式 Python Bundle 使用统一 entry-point group：

```toml
[project.entry-points."quant_strategy_runtime.strategies"]
etf_momentum_return_v2 = "etf_momentum_return.entrypoint:generate"
```

Loader 必须同时核对：

1. distribution 名和版本；
2. wheel SHA-256；
3. entry-point 名和值；
4. Strategy Card、Parameters、Data Requirements 的身份和 hash；
5. entrypoint 返回对象是否满足 `strategy_runtime/1.0`。

开发模式可以从源码构建 Bundle，但 `FORWARD_PAPER` 和 `LIVE` 禁止使用 editable install、相邻工作树或
临时 `PYTHONPATH`。

## 6. Strategy Card 最小统一字段

ETF 和 SAA 现有 Card 内容都可以保留，但跨项目硬合同只要求以下字段组：

```yaml
schema_version: strategy_card/2.0
strategy_id: etf_momentum_return
version: v2
display_name: ETF Trailing Return and Low Volatility Rotation
family_id: etf_momentum
implementation_form: STANDALONE       # STANDALONE | OVERLAY | TIMING

hypothesis:
  economic_logic: "..."
  expected_edge: "..."
  falsification: "..."

decision:
  output_kind: TARGET_PORTFOLIO
  side: LONG_ONLY
  universe_policy: liquid_etf_v1
  rebalance: weekly
  holding_semantics: target_until_replaced

execution_assumptions:
  decision_time: T_close
  earliest_execution: T_plus_1_open
  supported_price_models: [next_open]

risk_bounds:
  max_strategy_weight: 1.0
  max_security_weight: 0.60
  max_turnover: 4.0

lineage:
  source_project: analysis_v2
  source_revision: "analysis_v2@2.0.1"
  parent_strategy_version: null

ownership:
  owner: etf_research
  created_at: 2026-07-31T12:00:00+08:00
```

research/validation/lockbox 指标、requested role、历史 status、trial census、expected defects 是治理元数据，
不会自动产生运行权限。

## 7. Parameters 与 Deployment Profile 的硬边界

### 7.1 必须冻结在 `parameters.yaml` 的内容

凡是可能改变策略在同一输入上的输出，都属于策略语义，例如：

- 因子及其版本、方向和组合权重；
- lookback、窗口、阈值、Top-K；
- Universe、过滤、去重和代表证券选择；
- Gate、开关条件、仓位缩放规则；
- 调仓频率、持有期、退出规则；
- 策略内部权重构造和现金目标；
- 决策时间与最早执行时间；
- 策略级风险 overlay。

修改这些字段必须升级 `strategy_version` 并重建 Bundle。

### 7.2 允许放在外部 Deployment Profile 的内容

- `RESEARCH/BACKTEST/SHADOW/PAPER/LIVE` 运行模式；
- FPE 批准范围内的策略资金 allocation；
- 运行日期、run ID、输入 Data Release ID；
- 输出目录、日志级别、CPU/内存/超时；
- primary/stress execution scenario；
- 对 Card 上限的进一步收紧。

Profile 不得覆盖因子、参数、Universe、Top-K、Gate、持有期或调仓逻辑。Profile 如果改变策略输出，
它实际上就是另一个策略版本。

这条规则会替代 ETF Bundle 当前允许 Profile 合并覆盖 `signal` 和 `rebalance` 的做法。

## 8. 数据输入合同

`data_requirements.yaml` 只声明逻辑数据，不声明本机路径或具体 Provider：

```yaml
schema_version: strategy_data_requirements/2.0
strategy_id: etf_momentum_return
strategy_version: v2

datasets:
  - logical_name: market.etf.daily
    schema_version: market_etf_daily/1.0
    fields: [close, amount]
    required: true
    lookback_sessions: 61
    adjustment: none
    known_at_policy: T_close_confirmed

  - logical_name: master.instrument.pit
    schema_version: instrument_master/1.0
    fields: [security_code, listing_date, delisting_date, asset_type,
             sleeve, tracking_index_id, clone_group_id]
    required: true
    known_at_policy: effective_interval

factors:
  - factor_id: trailing_return
    factor_version: 1.0.0
    required: true

pit:
  allow_future_rows: false
  require_timezone: true
  require_effective_interval: true
```

运行平台负责把逻辑数据映射到固定 `DataRelease`，验证 schema、字段、覆盖、单位、时区、PIT 和 fingerprint，
再生成只读 `StrategyDataView`。策略和 Adapter 均不得：

- 自行调用 AKShare、Tushare、JQData 或券商 API；
- 从环境变量猜测数据目录；
- 读取未声明字段；
- 用空值、零值或未来值补齐必需数据；
- 绕过 Data Release 读取可变缓存。

## 9. 统一运行协议

目标 `strategy-contracts` 包只包含稳定值对象、schema、validator 和 hash 工具，不依赖具体研究或交易项目。

### 9.1 `StrategyRequest`

```python
@dataclass(frozen=True)
class StrategyRequest:
    runtime: RuntimeSpec
    context: DecisionContext
    data: StrategyDataView
    factors: FactorView
    state: StrategyStateView
```

`DecisionContext` 至少包含：

```text
run_id
as_of_date
known_cutoff
decision_at
effective_from
calendar_id
timezone
data_release_id
mode
seed
```

硬时间规则：

```text
max(input.known_at) <= known_cutoff <= decision_at < effective_from
```

`StrategyStateView` 是只读视图，可以按 Bundle 声明提供上一完整 Intent、策略虚拟 sleeve 当前持仓、
上一次成功运行的版本化状态和 pending execution 摘要。它不提供任意账户写权限。

策略需要更新私有状态时，在结果中返回受 schema 限制的 `state_update`，由平台在运行成功并完成 manifest 后
原子提交。

### 9.2 `StrategyRunResult`

```python
@dataclass(frozen=True)
class StrategyRunResult:
    status: Literal["READY", "NO_ACTION", "DATA_BLOCKED"]
    output_kind: Literal[
        "ALPHA_FORECAST",
        "TARGET_PORTFOLIO",
        "EXPOSURE_OVERLAY",
        "SIGNAL_OBSERVATION",
    ]
    intent: Table | None
    observations: Table | None
    reason_codes: tuple[str, ...]
    warnings: tuple[str, ...]
    state_update: Mapping[str, JSONValue] | None
```

状态语义：

| 状态 | 语义 | Intent |
|---|---|---|
| `READY` | 生成一份新的完整、可验证决策意图 | 必须存在；允许显式全现金目标 |
| `NO_ACTION` | 本时点不发布新目标；保留上一合法目标/状态 | 必须为空 |
| `DATA_BLOCKED` | 必需输入缺失、过期或 PIT 不合法 | 必须为空，运行 fail-closed |

异常、超时、非法输出属于 Run `FAILED`，不能由策略伪装成第四种结果状态。

空表不得自行表达“清仓”“保持不变”或“数据失败”：

- 清仓：`READY + TARGET_PORTFOLIO`，完整快照为空且 `cash_target_weight=1.0`；
- 保持：`NO_ACTION`；
- 数据失败：`DATA_BLOCKED`。

## 10. 四种输出合同

### 10.1 `ALPHA_FORECAST`

适用于股票多因子、短周期事件和交给 FPE 统一优化的策略。每行至少包含：

```text
strategy_id, strategy_version, bundle_id, model_sha256
symbol, horizon, expected_return, forecast_std, confidence
raw_score, decay_half_life_days
max_position_weight, max_adv_fraction
as_of, known_at, valid_until
source_fingerprint
```

`expected_return` 必须是对应 horizon 的累计小数收益，不是百分数、年化收益或未经校准的 rank/score。

### 10.2 `TARGET_PORTFOLIO`

适用于 ETF 轮动、资产配置和已经拥有完整内部 allocation 语义的策略。它是一份以策略自身单位资本表达的
完整 sleeve 目标权重快照，不是订单，也不是账户级最终目标。账户级唯一目标仍只能由 FPE 发布。
至少包含：

```text
strategy_id, strategy_version, bundle_id, intent_id
security_code, asset_type, target_weight
as_of_date, known_at, decision_at, effective_from
is_full_snapshot, cash_target_weight
runtime_spec_hash, data_release_id, intent_hash
```

ETF 的 sleeve、tracking index、clone group 等字段作为资产域扩展列保留，不进入所有资产的通用必需列。

### 10.3 `EXPOSURE_OVERLAY`

适用于市场 Gate、保护层或 timing 策略，只允许表达减少风险、乘数或 veto：

```text
scope, scope_id, exposure_multiplier, gate_state
known_at, decision_at, effective_from, valid_until
reason_codes
```

Overlay 不得直接新增证券，不得突破批准上限，不得把被削减的资金转移给未声明标的。

### 10.4 `SIGNAL_OBSERVATION`

迁移期兼容输出，适用于尚未完成收益校准的 rank、事件、买卖方向或候选列表。它可以进入研究、SHADOW 和
相似性分析，但默认不具备 FPE `OPTIMIZER_ELIGIBLE`，也不能直接生成真实订单。

## 11. Bundle 与 FPE、准入系统的连接

FPE 不直接 import 或执行 StrategyBundle。发布和每日运行职责固定为：

```text
发布：
Bundle Validator / Admission
  -> 发布绑定 bundle_digest 的 StrategyRelease

每日运行：
Strategy Runtime 先验证有效 StrategyRelease，再执行 Bundle
  -> 生成 AlphaForecast / TargetPortfolio
  -> FPE 同时验证 StrategyRelease、Bundle hash 和策略输出身份
  -> 发布唯一 PortfolioRelease
```

研究和 SHADOW 可以在尚无 `ACTIVE` Release 时执行 Bundle 以积累证据，但进入正式组合决策前，必须先有
对该 bundle digest 有效的 StrategyRelease。策略级 `TARGET_PORTFOLIO` 只能作为 sleeve 候选或预算模式输入；
不得绕过 FPE 冒充账户 `STOCK_TARGET`。

`StrategyRelease` 至少应增加：

```text
bundle_id
bundle_digest
output_kind
output_schema
approved_horizons
approved_bounds
approval_state
valid_from / valid_until
```

FPE 的 `model_sha256` 在过渡期可以继续使用，但长期应明确：

- `bundle_digest`：完整策略定义和实现；
- `model_sha256`：Bundle 内某个模型制品；
- `intent_hash`：某次策略运行的输出。

三者不能互相代替。

## 12. `analysis_v2` 策略适配方案

### 12.1 `analysis_v2.strategies.Strategy`

现有协议：

```text
generate(factor_panels, close_panel, **kwargs)
  -> date × symbol weight matrix
```

Adapter：`analysis_v2.weight_matrix/1.0`。

映射规则：

1. 从 `data_requirements.yaml` 和 `FactorView` 构造声明过的 panel；
2. 只把 `known_cutoff` 之前的数据传给来源策略；
3. 调用锁定 `analysis_v2` wheel 中的公共 entrypoint/registry；
4. 取 `as_of_date` 对应的最后一行，而不是可变 DataFrame 的最后一行；
5. 校验列是规范证券代码，值有限且符合 long/short 声明；
6. 转换为完整 `TARGET_PORTFOLIO`；
7. 将来源 weight-row hash、Adapter 版本和转换诊断写入 observations。

如果原策略把空 DataFrame 同时用于“无信号”和“清仓”，必须先在 Adapter 配置或新策略版本中消除歧义；
Adapter 不得猜测。

### 12.2 `analysis_v2.domain.etf.BaseETFStrategy`

Adapter：`analysis_v2.etf_target/1.0`。

来源 `TargetPortfolio` 可以直接映射到通用 `TARGET_PORTFOLIO`，但需：

- 统一 `as_of/decision/execution` 字段名和时区；
- 把 ETF 专属字段作为扩展列；
- 去掉来源对象中的数据 Provider 和交易计划；
- 重新按通用 canonical 规则计算 `intent_hash`；
- 验证与 Bundle 参数、Universe、Data Release 一致。

### 12.3 `analysis_v2.BaseStrategy` 及 legacy 策略

`generate_signals(factor, ...)`、`run()` 或内部自行读取缓存的策略，第一阶段只允许映射为
`SIGNAL_OBSERVATION`，用于研究和 SHADOW。

升级为 `ALPHA_FORECAST` 或 `TARGET_PORTFOLIO` 前必须完成：

- 明确输入数据和 PIT；
- 消除内部路径和 Provider；
- 固定参数与 Universe；
- 明确空输出语义；
- 添加确定性 fixture；
- 给 score 做 horizon 和 expected-return 校准，或明确目标权重语义。

## 13. 其他项目迁移矩阵

| 来源 | 首选 Adapter/输出 | 第一阶段权限 | 迁移重点 |
|---|---|---|---|
| ETF admission bundles | native callable 或 `analysis_v2.etf_target` → `TARGET_PORTFOLIO` | PAPER | 拆分语义参数和 Deployment Profile，移除 ETF Runtime 强绑定 |
| SAA 短周期策略 | `saa.event_alpha/1.0` → `ALPHA_FORECAST`；未校准时 `SIGNAL_OBSERVATION` | SHADOW/PAPER | 固定 horizon、持有/退出语义、PIT、容量和 score 校准 |
| qsearch 候选 | `qsearch.factor_alpha/1.0` → `ALPHA_FORECAST` | RESEARCH/SHADOW | 带 trial census、factor release 和校准制品，不直接发布 production 配置 |
| JK2BT/聚宽源码 | `jk2bt.compat/1.0` → `SIGNAL_OBSERVATION` | MIGRATION_VALIDATION | 去除平台隐式 API、全局状态和自行下单；通过 equivalence 后再原生化 |
| 独立 Python 策略 | `python.native/1.0` | 由准入决定 | 实现统一 callable，不读取外部可变状态 |
| 历史研究报告/V9 | 无直接运行；先形成冻结实现 | RESEARCH | 报告不是 Bundle，有效因子先进入 Factor/Alpha Release |

## 14. 安全、确定性和副作用规则

同一 Bundle、同一 `StrategyRequest` 必须产生相同业务结果。第一版要求：

- 随机行为只使用 `DecisionContext.seed`；
- 禁止读取当前系统时间决定策略；
- 禁止网络访问；
- 禁止写文件、数据库或运行状态；
- 禁止读取未声明环境变量；
- 禁止动态安装依赖或加载未锁定插件；
- 禁止在策略内计算正式成交、PnL、NAV；
- 禁止读取 paper/live 结果调节本版本参数；
- 日志和计时可以不同，但 Intent canonical hash 必须一致。

若策略确实需要持久状态，状态 schema 和更新规则必须在 Bundle 中声明，平台通过 append-only artifact 管理，
策略自身不得原地修改状态文件。

## 15. 版本规则

`strategy_version` 在合同层是非空、大小写敏感的 opaque identifier。迁移既有策略时必须保留原身份，
例如现有 `v2` 不得静默改写为 `2.0.0`。新策略推荐使用 SemVer；旧版本若要迁移到 SemVer，必须产生
新策略版本，并通过显式 lineage/alias 指向旧身份。

以下变化必须升级策略版本并产生新 Bundle：

- 公式、模型、特征、因子方向或组合权重；
- 参数、阈值、窗口、Top-K；
- Universe、过滤、去重；
- Gate、持有期、调仓、退出；
- 输出 kind、horizon、score/expected-return 语义；
- decision/effective 时间语义；
- 影响历史输出的 bug 修复；
- Adapter 映射发生业务语义变化。

为避免争议，第一版建议任何代码变化均升级 patch version。等价重打包只用于修复构建系统，
不用于绕过策略版本。

## 16. Validator 与 Registry 验收

Bundle Validator 至少执行：

1. schema version 和必需文件检查；
2. `strategy_id + version` 在所有文件中一致；
3. manifest path/size/hash 全量重算；
4. wheel、distribution、version 和 entrypoint 一致；
5. dependency lock 和 adapter lock 完整；
6. 禁止路径、凭据、可变缓存和逃逸 symlink；
7. Parameters 与 Card 声明一致；
8. Data Requirements 可映射到 Data Catalog；
9. output kind/schema 与 Card、entrypoint 声明一致；
10. isolated environment import smoke；
11. smoke fixture 执行和 canonical output diff；
12. 重复执行结果的 intent hash 相同；
13. 注入未来行、缺字段、过期数据时正确 `DATA_BLOCKED`；
14. 空目标、无动作和数据阻断三种语义不混淆；
15. 外部 Profile 尝试覆盖语义参数时拒绝编译 RuntimeSpec。

Registry 主键固定为：

```text
(strategy_id, strategy_version, bundle_digest)
```

同一 `strategy_id + version` 发现多个 digest 时必须阻断，不按目录顺序或安装顺序猜测。

## 17. 最小跨项目 Contract Tests

第一批必须选择两个黄金 Bundle：

1. ETF：`etf_momentum_return`，输出 `TARGET_PORTFOLIO`；
2. 股票：从 `analysis_v2.strategies.Strategy` 选择一个无内部 I/O 的简单策略，输出
   `TARGET_PORTFOLIO` 或经固定校准输出 `ALPHA_FORECAST`。

共同测试：

- source implementation → Adapter → 通用 Intent 的固定 fixture；
- Card、Parameters、Requirements、entrypoint 任一 hash 漂移均阻断；
- 同一 Data Release 重放结果一致；
- `known_at > decision_at` 阻断；
- profile 只收紧风险时可运行，覆盖 lookback/top-k/rebalance 时阻断；
- 从源码工作树运行与安装 wheel 运行结果一致，但 forward 只接受 wheel；
- Bundle 输出能被对应 StrategyRelease 引用；
- FPE 能验证策略 ID/version/bundle/model/horizon，不 import 策略代码。

## 18. 分阶段实施顺序

### Phase 0：冻结合同

- 评审本文并把 `strategy_bundle/1.0-draft` 冻结为 `1.0`；
- 明确四种输出 kind 是否全部进入 v1；
- 选择第一只 `analysis_v2` 股票策略作为黄金迁移样本。

### Phase 1：建立 `strategy-contracts`

- 创建独立轻量包；
- 实现 dataclass/schema、canonical JSON、hash、Validator；
- 不实现数据下载、研究、准入、组合、执行和报告。

### Phase 2：迁移 ETF 黄金 Bundle

- 以现有 ETF 四件套为输入；
- 将信号参数从 Profile 移到 `parameters.yaml`；
- 把 ETF 专属 `StrategyRequest` 包装成通用协议；
- 构建安装 wheel、MANIFEST 和 smoke fixture；
- 保持现有 Intent 结果在明确容差内一致。

### Phase 3：迁移 `analysis_v2` 黄金策略

- 实现 `analysis_v2.weight_matrix/1.0` Adapter；
- 固定 `analysis_v2` wheel/API/hash；
- 证明同一 Data Release 下来源权重和通用 Intent 等价；
- 禁止 Adapter 读取相邻缓存和私有模块。

### Phase 4：接入 SAA 和 FPE

- SAA/统一 strategy runtime 从 Bundle Registry 发现策略；
- StrategyRelease 绑定 Bundle digest；
- FPE 校验 Bundle identity，但不执行 Bundle；
- 旧 Card/Registry 只读兼容，停止新策略使用旧入口。

### Phase 5：批量迁移与下线旧入口

- ETF、SAA、qsearch 候选按 family 分批迁移；
- JK2BT 只作为迁移验证工具；
- 所有旧项目停止复制 strategy source；
- 达到双跑和回放门槛后删除可写旧 Registry，只保留历史读取。

## 19. 第一版明确不做

- 不把 StrategyBundle 做成远程微服务；
- 不允许 Bundle 直连券商；
- 不统一所有研究框架内部类；
- 不在 Bundle Validator 中判断策略是否赚钱；
- 不把完整研究、回测、paper 或 live 数据复制进 Bundle；
- 不允许生成订单作为策略输出；
- 不支持运行时任意参数覆盖；
- 不承诺 JK2BT/聚宽脚本未经原生化即可进入 paper/live；
- 不把 Factor Release、StrategyRelease、PortfolioRelease 合并成一个“大 manifest”。

## 20. 完成定义

StrategyBundle v1 只有在以下条件同时满足时才算落地：

- 一个 ETF 策略和一个 `analysis_v2` 股票策略由同一个 Registry 发现；
- 两者都通过同一个 `StrategyRequest -> StrategyRunResult` 调用面运行；
- Runtime 不包含任何来源项目特判；
- 所有输入来自固定 Data Release 和声明过的 Factor Release；
- Bundle 可在隔离环境安装、验证、执行和重放；
- semantic Profile override 被阻断；
- Bundle、StrategyRelease、FPE 输入和最终 Intent 的身份/hash 可以完整追踪；
- paper/live 路径不读取研究工作树；
- 旧策略输出与迁移输出的差异有固定 fixture 和可解释报告。

达到这些条件后，`StrategyBundle` 才真正成为各项目之间的稳定边界，而不只是另一种策略目录模板。
