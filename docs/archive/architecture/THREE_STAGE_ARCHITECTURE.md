> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# 三阶段运行与 Python 包架构技术方案

> 文档状态：架构方案与当前实现说明（2026-08-10）。稳定核心与 `extensions/` 扩展项目的拆分已经完成；旧 import 和根目录资源兼容层已经删除。
>
> 配套文档：[PYTHON_LAYERING.md](PYTHON_LAYERING.md) 负责依赖方向和维护约束；本文负责定义稳定核心与扩展项目的最终归属。
>
> 2026-09-01 语义补充：三阶段描述的是**一次运行是否可开始、是否完整结束、产物是否可接受**。它不重新证明外部策略有效，也不决定统一优化器是否给策略非零权重。策略技术接入、优化资格和正式选择见 [策略接入与相似性治理](STRATEGY_ADMISSION_AND_SIMILARITY.md)。

## 1. 背景与目标

当前 `src/short_alpha_admission/` 顶层同时放置配置、数据、策略注册、运行编排、成交、会计、复核、paper 和产物管理代码。主要问题不是文件数量本身，而是不同生命周期的职责混在一起：

- 运行前检查、正式运行和运行后复核使用相近的 `status`，含义容易混淆；
- `runner.py`、`runner_integration.py` 和 `paper.py` 同时承担编排与业务计算；
- 通用的 execution、accounting、artifacts 被 admission 和 paper 重复依赖，但没有稳定的公共边界；
- `decision` 一词同时可能表示策略信号、运行控制和事后准入结论，范围过宽；
- 目录位置无法直接说明允许依赖谁、禁止依赖谁。

本方案采用两个相互独立的组织维度：

1. **流程按生命周期分成事先、事中、事后三个阶段**；
2. **代码按功能职责分包，不创建 `before/`、`during/`、`after/` 目录**。

目标是让系统始终能回答三个问题：

```text
事先：这次请求是否具备安全、完整运行的技术条件？
事中：这次是否按照冻结规则正确、完整地运行结束？
事后：完整 RunBundle 是否具备可接受、可审计的证据质量？
```

系统当前不负责研究阶段管理，也不包含 live trading。外部完成的策略进入本系统后，只经历本方案定义的运行前筛查、正式运行和结果复核。

## 2. 核心设计原则

### 2.1 三个阶段使用三套状态

不得使用一个通用 `status` 同时表示“能否开始”“是否跑完”和“结果好坏”。三个字段分别为：

```text
preflight_status   = READY | BLOCKED
run_status         = SUCCEEDED | FAILED | null
review_decision    = OK | REJECT | NO_DECISION | null
```

这三组值是系统唯一对外的流程状态。配置里仍可能出现 `ACTIVE`、`SHADOW`
或历史库存标签，它们只是本次 Run 是否纳入组合、是否只做观察的执行标记，
不是策略生命周期，也不能替代上面的三阶段状态；系统不管理 `RESEARCH`、
`LIVE` 等系统外或尚未存在的生命周期。

后续阶段没有发生时使用 `null`，不额外制造 `NOT_RUN`、`SKIPPED` 等容易扩散的状态。

Paper 账本里的单策略明细可以有 `READY`、`NO_SIGNAL`、`DATA_BLOCKED`、
`FAILED`、`NOT_RUN`、`OBSERVATION_ONLY` 等诊断标签；它们只说明该策略在该日的局部产物，
不改变 Run manifest 的三阶段状态。旧 session 中的 `RESEARCH_ONLY` 只按历史
兼容值读取，当前 runner 不再写入该标签。

### 2.2 阶段逐级进入

- 只有 `preflight_status=READY` 才能开始正式运行；
- 只有 `run_status=SUCCEEDED` 才能开始正式事后复核；
- `BLOCKED` 和 `FAILED` 后不得利用局部产物生成正式复核结论；
- `NO_DECISION` 计为整条流程失败，但不等于策略结果被拒绝。

### 2.3 运行前只做低成本筛查

运行前可以做 smoke test、结构检查和固定口径的轻量 screening run，但不应完整运行一次策略后，再在事中重复运行一次。Screening 只能使用预先确定的短周期和场景，用来挡住无法生成合法信号、明显不可交易或接入合同不完整的实现；它不能以收益好坏产生 `OK`，也不能替代正式 Run 和 Review。

### 2.4 先冻结，后运行

Preflight 通过后生成冻结的 `RunPlan`。事中所有步骤必须使用同一个 RunPlan，不得运行到一半重新读取可能已经变化的配置、策略版本或数据版本。

### 2.5 事后只读

Review 只读取已成功提交的不可变 RunBundle。Review 不重新生成信号、不重新模拟成交、不修改原始运行产物。

### 2.6 稳定核心与高频扩展分离

系统按变化频率再切成两个独立 Python 项目：

- `short-alpha-admission` 是稳定核心，保存三阶段状态机、稳定契约、工作流、成交会计、复核框架和产物协议；
- 根目录 `extensions/` 是独立扩展项目，保存持续新增的具体策略、数据源、策略卡、profile 和来源适配。

日常新增策略或数据源只能修改 `extensions/`，不得修改核心项目。核心不是字面意义上永远不能修复，而是进入兼容性冻结状态：除缺陷修复、安全修复或显式主版本升级外，不再因业务内容增加而变化。

### 2.7 核心依赖扩展协议，不依赖具体扩展

核心业务只认识稳定的 StrategyPlugin、DataSourcePlugin 等协议。扩展项目依赖核心协议并实现它们；核心业务实现不得反向 import `short_alpha_admission_extensions`，源码 checkout 通过插件发现机制加载扩展。

```text
允许：short_alpha_admission_extensions -> short_alpha_admission.contracts
禁止：short_alpha_admission -> short_alpha_admission_extensions
```

核心通过 Python package entry points 发现已安装扩展，并在 Preflight 时完成兼容性、唯一性和完整性检查。策略、数据源和 policy 都通过各自的 catalog 解析；新增 policy 只修改扩展项目。

## 3. 三阶段总体流程

```text
输入策略与运行请求
        |
        v
+-------------------------------+
| 事先：Preflight               |
| 配置 / 版本 / 数据 / 初筛     |
+-------------------------------+
        | READY                         | BLOCKED
        v                               v
+-------------------------------+    停止并记录原因
| 事中：Run                     |
| 信号 / 控制 / 成交 / 会计     |
+-------------------------------+
        | SUCCEEDED                     | FAILED
        v                               v
+-------------------------------+    停止并记录故障
| 事后：Review                  |
  | 完整性 / 执行 / 风险 / 诊断证据 |
+-------------------------------+
        |
        +----------+-----------+
        |          |           |
        v          v           v
       OK        REJECT   NO_DECISION
```

### 3.1 五种最终结果

| 最终结果 | 所在阶段 | 含义 | 是否说明策略表现差 |
|---|---|---|---:|
| `BLOCKED` | 事先 | 没有开始正式运行，原因可能是配置、数据、版本、运行规则或明显初筛问题 | 不一定 |
| `FAILED` | 事中 | 已开始运行，但没有形成完整可信的 RunBundle | 否 |
| `OK` | 事后 | 运行完整且产物可信，可供后续观察或优化使用 | 否 |
| `REJECT` | 事后 | 运行完整，但按当前兼容复核规则不接受这批证据 | 不一定；不能直接等同策略无效 |
| `NO_DECISION` | 事后 | 运行成功，但复核证据不足、不一致或复核本身失败，无法形成结论 | 不能判断 |

其中：

- `REJECT` 是当前兼容复核规则下的业务结论，但不是技术接入阻断或优化器零权重的同义词；
- `NO_DECISION` 是复核阶段失败；
- 两者不得合并，否则无法区分“策略确实不好”和“系统没有能力判断”。

## 4. 事先阶段：Preflight

### 4.1 功能定位

Preflight 是正式运行前的低成本筛查，回答：

> 本次请求是否具备开始正式运行的基本条件？

它不负责完整计算策略收益，也不负责最终准入结论。

### 4.2 输入

- 请求运行的策略 ID；
- 运行配置和 profile；
- Strategy Card；
- 插件 entry point、策略注册信息与扩展项目版本；
- 数据 catalog、release 和 PIT 信息；
- 已存在且允许用于前置筛查的历史结论；
- 运行模式、日期范围和输出位置。

### 4.3 检查内容

#### 技术完整性

- 策略能够从 registry 解析；
- 策略插件能够通过 entry point 发现；
- plugin API 版本与核心兼容；
- 策略代码和 builder 存在且 ID 唯一；
- Strategy Card 存在；
- 策略 ID、版本、持仓周期和 entry model 一致；
- 配置能够加载且值域合法；
- 输出目标不会覆盖已提交的正式 run。

#### 数据完整性

- 必需数据集存在；
- 日期覆盖满足要求；
- 数据 release 完整；
- PIT 时间和发布时间假设合法；
- 主键、必需字段和单位契约满足要求。

#### 低成本技术初筛

- smoke test 能正常生成信号；
- 信号不是完全为空；
- 有足够样本证明接口能够运行；稀疏策略允许合法零信号日；
- 信号 schema 合法且没有未来收益字段；
- 没有明显无法成交或容量为零的问题；
- 已存在的有效 gate 结论没有明确禁止继续运行。

如需要实现“先跑一下，太差就不跑”，可以增加固定口径的 screening run：

- screening 日期范围和 execution scenario 必须由配置预先确定；
- 只计算信号数、粗略净收益、最大回撤、拒单率和容量等少量硬指标；
- 只允许得出“继续”或 `BLOCKED`，不能得出最终 `OK`；
- screening 结果单独保存，不进入正式 ReviewBundle；
- 禁止根据 screening 结果临时改参数后在同一请求中重新筛选。

实现约束：启用 screening 时必须在配置中预先给出固定 `start`、`end` 和
`thresholds`。核心实际调用扩展策略 builder 生成短区间信号，并计算信号数、
信号日数及可选的粗略持有期收益；配置中的自报 `status` 会被忽略。结果写入
`screening_report.json` 并冻结进 `run_plan.json`。

### 4.4 状态

#### `READY`

所有硬检查通过，允许生成 RunPlan 并开始正式运行。非阻断 warning 必须进入 PreflightReport 和最终 Manifest。

#### `BLOCKED`

至少一个硬检查失败，不创建正式 RunBundle，不进入事中阶段。典型原因码：

```text
STRATEGY_NOT_REGISTERED
STRATEGY_LOAD_FAILED
PLUGIN_API_INCOMPATIBLE
PLUGIN_ID_CONFLICT
PLUGIN_DEPENDENCY_MISSING
CONFIG_INVALID
VERSION_MISMATCH
DATA_MISSING
DATA_TOO_STALE
PIT_INVALID
SCHEMA_INVALID
NO_SIGNALS
TOO_FEW_SIGNALS
OBVIOUSLY_UNTRADABLE
SCREENING_GATE_FAILED
PREVIOUS_GATE_FAILED
OUTPUT_CONFLICT
```

### 4.5 输出

#### PreflightReport

```text
preflight_report.json
  request_id
  checked_at
  strategy_ids
  requested_period
  config_status
  strategy_status
  data_status
  schema_status
  screening_status
  warnings[]
  blocking_reasons[]
  preflight_status
```

#### RunPlan

仅在 `READY` 时生成：

```text
run_plan.json
  run_id
  strategy roster and versions
  plugin distributions, entry points and API versions
  plugin source or wheel hashes
  card hashes
  resolved config and hash
  data release and snapshot identity
  periods
  execution scenarios
  allocation inputs
  expected artifacts
  source revision
```

## 5. 事中阶段：Run

### 5.1 功能定位

Run 按冻结的 RunPlan 执行完整计算，回答：

> 本次运行是否按照既定规则正确、完整地结束？

`SUCCEEDED` 只代表技术和流程成功，不代表策略表现达到要求。

### 5.2 标准步骤

```text
加载冻结 RunPlan
  -> 获取冻结数据快照
  -> 策略生成 SignalBoard
  -> 应用市场状态、启停和权重控制
  -> 生成订单请求
  -> 执行可成交性和容量模拟
  -> 生成 Fill / Rejection
  -> 计算持仓、tranche、PnL 和 NAV
  -> 校验必需产物
  -> 生成 Manifest 与 hashes
  -> 原子提交 RunBundle
```

### 5.3 运行中健康检查

事中只检查运行是否正确，不提前评价策略是否应该通过：

- 所有必要策略步骤是否完成；
- SignalBoard 是否满足契约；
- 是否出现意外空信号；
- execution 和 accounting 是否正常；
- 主键是否重复；
- 风险预算是否出现结构性违规；
- 必需产物是否齐全；
- Manifest 与 artifact hash 是否完整；
- 输出是否成功原子提交。

不得因为中途收益不好而修改参数、删除日期、替换策略版本、替换数据 release 或改变 primary scenario。

### 5.4 状态

#### `SUCCEEDED`

完整 RunBundle 已成功提交，可以进入正式 Review。即使策略收益很差，只要流程完整，也应为 `SUCCEEDED`。

#### `FAILED`

正式运行没有形成完整可信的 RunBundle。典型原因码：

```text
STRATEGY_RUNTIME_ERROR
SIGNAL_CONTRACT_ERROR
CONTROL_ERROR
EXECUTION_ERROR
ACCOUNTING_ERROR
RISK_VALIDATION_ERROR
REQUIRED_ARTIFACT_MISSING
MANIFEST_INVALID
OUTPUT_COMMIT_FAILED
```

`FAILED` 后可以生成故障诊断，但不得生成正式 `OK` 或 `REJECT`。

### 5.5 输出：RunBundle

```text
run_plan.json
preflight_report.json
signal_board.parquet
allocation_ledger.parquet
execution_records.parquet
holdings.parquet
daily_strategy_pnl.parquet
portfolio_daily_pnl.parquet
data_snapshot.json
runtime_health.json
manifest.json
```

具体文件可以随现有契约调整，但 RunBundle 必须区分原始信号、运行控制、成交记录、持仓会计和运行身份。

## 6. 事后阶段：Review

### 6.1 功能定位

Review 只读取 `SUCCEEDED` 的不可变 RunBundle，回答：

> 这次 RunBundle 是否完整可信，能够作为后续观察、相似性分析或优化输入？

### 6.2 复核顺序

#### 第一步：证据是否可信

- Manifest 与 hashes 是否完整；
- 策略和配置版本是否一致；
- 数据 release 是否一致；
- 是否存在未来数据泄漏；
- 技术接入所需样本和时间覆盖是否足够；
- trial census 等可选研究证据是否被如实标记，缺失时不得声称精确过拟合校正；
- paper evidence 是否被正确标记，replay 不得冒充真实 forward 证据。

技术证据不足时不继续强行得出业务结论，应为 `NO_DECISION`。可选研究证据缺失只降低研究置信度，不自动阻止 `INTEGRATION_READY`。

#### 第二步：策略表现诊断

- 总收益、年化收益、Sharpe、最大回撤和胜率；
- research/validation/lockbox 等既定期间表现；
- 收益是否集中在少数日期、股票或单一市场状态；
- 参数和时间段变化后的稳定性。

这里的 research/validation/lockbox 是一次运行内部的数据分段名称，不是系统管理的策略生命周期状态，也不是技术接入的必过收益门槛。

#### 第三步：成交与容量

- 拒单率和部分成交率；
- fill ratio；
- 成本与滑点敏感性；
- 策略容量；
- 涨跌停、停牌和延迟退出影响。

#### 第四步：相似性、固定 sleeve 诊断和风险

- 收益相关性；
- 持仓重叠和回撤重叠；
- 固定 sleeve 加入组合后的边际诊断（不产生优化权重）；
- 单股票、单行业和策略总权重风险；
- 是否只是现有策略的重复暴露；目标架构把该结论交给独立 alpha similarity 层和优化约束。

### 6.3 状态

#### `OK`

RunBundle 完整可信并达到当前复核合同。`OK` 不等于策略已被证明有效，也不等于优化器必须给予非零权重。

#### `REJECT`

证据可信、复核完整，但一个或多个当前兼容业务门槛未通过。迁移到新分层后，收益、Sharpe、组合边际不足应成为研究/选择诊断或 `ZERO_WEIGHT` 原因，不应冒充技术接入失败。历史典型原因码：

```text
RETURN_TOO_LOW
SHARPE_TOO_LOW
DRAWDOWN_TOO_HIGH
CAPACITY_TOO_LOW
EXECUTION_COST_TOO_HIGH
PERFORMANCE_TOO_CONCENTRATED
PORTFOLIO_VALUE_LOW
RISK_LIMIT_FAILED
```

#### `NO_DECISION`

Run 本身成功，但 Review 无法形成可信结论。典型原因码：

```text
SAMPLE_INSUFFICIENT
PERIOD_COVERAGE_INSUFFICIENT
REVIEW_ARTIFACT_MISSING
EVIDENCE_INCONSISTENT
REVIEW_COMPUTATION_FAILED
```

`NO_DECISION` 计为流程失败，但不得解释为策略表现差。

### 6.4 输出：ReviewBundle

```text
evidence_status.json
strategy_board.csv
period_board.csv
execution_quality_board.csv
capacity_board.csv
overlap_board.csv
combination_board.csv
risk_board.csv
review_decision.json
decision_reasons.json
```

Reporting 可以把 ReviewBundle 渲染成 HTML，但不得重新计算或改变正式 review decision。

## 7. 状态机与汇总规则

### 7.1 合法组合

| `preflight_status` | `run_status` | `review_decision` | 最终状态 |
|---|---|---|---|
| `BLOCKED` | `null` | `null` | `BLOCKED` |
| `READY` | `FAILED` | `null` | `FAILED` |
| `READY` | `SUCCEEDED` | `OK` | `OK` |
| `READY` | `SUCCEEDED` | `REJECT` | `REJECT` |
| `READY` | `SUCCEEDED` | `NO_DECISION` | `NO_DECISION` |

其他组合均为非法状态。例如：

- `BLOCKED + SUCCEEDED`：事先被阻断却仍提交正式运行；
- `FAILED + OK`：使用失败运行的局部结果得出正式结论；
- `SUCCEEDED + null`：如果 Review 尚未执行，这是中间状态；如果流程已声明结束，则属于不完整流程。

### 7.2 汇总状态

如外部索引只允许保存一个最终状态，按以下顺序派生：

```text
if preflight_status == BLOCKED:
    overall_status = BLOCKED
elif run_status == FAILED:
    overall_status = FAILED
else:
    overall_status = review_decision
```

三个原始阶段字段仍必须保留，不能只保存 `overall_status`。

核心提供 `validate_stage_state()`，在发布 Manifest 前拒绝非法组合；例如
`BLOCKED + SUCCEEDED`、`FAILED + OK` 和“尚未 Run 却已有 Review”都会直接失败。

## 8. 双项目总体布局

目录按“稳定核心”和“高频扩展”分成两个独立 Python 项目。`extensions/` 有自己的 `pyproject.toml`、包名、依赖和测试，可以在单仓库中独立安装、发布；未来如需拆仓库，不需要修改核心接口。

```text
short-alpha-admission/
├── pyproject.toml                         # 稳定核心项目
├── src/
│   └── short_alpha_admission/
├── tests/                                 # 核心契约与引擎测试
├── extensions/                            # 高频扩展独立项目
│   ├── pyproject.toml
│   ├── src/
│   │   └── short_alpha_admission_extensions/
│   │       ├── strategies/
│   │       ├── data_sources/
│   │       ├── policies/
│   │       ├── integrations/
│   │       └── resources/                 # wheel 随包发布的变动资源
│   └── tests/                             # 每个策略和数据源自己的测试
└── docs/
```

### 8.1 稳定核心项目

核心包只保存稳定规则和扩展点：

```text
src/short_alpha_admission/
├── cli.py
├── commands/
│   ├── admission.py
│   ├── paper.py
│   └── review.py
├── entry/
│   ├── runner.py
│   └── runner_integration.py
├── workflows/
│   ├── preflight.py
│   ├── admission.py
│   └── integration.py
├── config/
│   ├── runtime.py
│   ├── card_loader.py
│   └── profiles.py
├── contracts/
│   ├── status.py
│   ├── runtime.py
│   ├── signals.py
│   ├── strategy.py
│   └── data_source.py
├── plugins/
│   ├── discovery.py
│   ├── registry.py
│   └── data_sources.py
├── data/
│   ├── api.py
│   ├── catalog.py
│   ├── health.py
│   ├── release.py
│   ├── pit.py
│   └── pit_st.py
├── market_data/
│   ├── contracts.py
│   ├── provider.py
│   └── runtime.py
├── control/
│   └── allocation.py
├── execution/
│   ├── simulator.py
│   ├── accounting.py
│   └── risk.py
├── review/
│   ├── core.py
│   ├── periods.py
│   ├── gate.py
│   ├── combination.py
│   ├── overlap.py
│   ├── health.py
│   ├── lhb.py
│   ├── disposition.py
│   ├── style.py
│   ├── execution_quality.py
│   ├── artifact_names.py
│   ├── longitudinal.py
│   ├── trial_census.py
│   └── decision.py
├── paper/
│   ├── main.py
│   ├── book.py
│   ├── evidence.py
│   ├── reconcile.py
│   └── report.py
├── artifacts/
│   ├── store.py
│   └── baseline.py
├── refresh/
│   ├── orchestrator.py
│   ├── normalize.py
│   ├── validate.py
│   └── publish.py
├── reporting/
└── infrastructure/
    └── paths.py
```

核心中不再保存：

- 任何具体策略实现；
- 手工维护的具体策略 registry；
- Tushare、Akshare 等具体数据源实现及其可选依赖；
- 某个策略专属的 Strategy Card、profile 和参数文件；
- 具体的 regime、activation、rotation 和其他会频繁调整的 policy 实现；它们由 `extensions` 的 policy catalog 提供；
- 外部系统的具体 bridge 实现。

### 8.2 高频扩展项目

扩展项目只保存持续增加或经常调整的业务内容：

```text
extensions/src/short_alpha_admission_extensions/
├── commands/
│   └── data_refresh.py
├── strategies/
│   ├── industry_heat.py
│   ├── small_cap_fusion.py
│   └── ...
├── data_sources/
│   ├── local_tushare.py
│   ├── tushare_daily.py
│   ├── akshare_lhb.py
│   └── ...
├── policies/
│   ├── regime.py
│   ├── activation.py
└── integrations/
    └── analysis_v2_bridge.py
```

`resources/` 只位于扩展包内部。源码 checkout 和扩展 wheel 都读取同一个规范资源树，不再维护额外软链接。

策略卡和 profile 与具体策略一起放在扩展项目资源目录中。新增策略时只增加策略模块、Strategy Card、entry point 和扩展测试；新增数据源时只增加 source adapter、source definition、entry point 和扩展测试。

### 8.3 什么属于稳定，什么属于变化

| 稳定核心：原则上冻结 | 高频扩展：允许持续增加 |
|---|---|
| 三阶段状态及合法流转 | 具体策略算法 |
| SignalBoard、ExecutionRecord 等 schema | Strategy Card 和策略 profile |
| StrategyPlugin、DataSourcePlugin 协议 | 具体数据源和字段映射 |
| Preflight、Run、Review 编排顺序 | regime、activation、rotation 政策实现 |
| 通用成交、容量、成本和 accounting 口径 | 外部系统 bridge |
| Review 框架和标准指标定义 | 策略或来源专属依赖 |
| RunPlan、Manifest、RunBundle 协议 | 扩展自己的测试和资源 |
| 插件发现、校验和版本冻结机制 | 插件 entry point 声明 |

Gate 阈值如会随运营调整，应作为版本化 policy/profile 放在扩展项目；Gate 的输入、输出、执行顺序和 `OK/REJECT/NO_DECISION` 语义保持在核心。

## 9. 稳定核心各包功能与边界

### 9.1 `cli.py`

**负责：** 解析命令行、调用 workflow、返回退出码。

**禁止：** 读取行情、计算策略、模拟成交、计算 review decision。

### 9.2 `workflows/`

**负责：** 串联 Preflight、Run、Review 等用例，控制顺序和失败传播。

**禁止：** 在编排代码里实现指标、策略、成交和数据读取细节。

### 9.3 `config/`

**负责：** 运行参数模型、YAML 加载、Strategy Card 加载、profile 解析和值域校验。

**禁止：** 校验市场 DataFrame、计算策略信号、生成业务结论。

### 9.4 `contracts/`

**负责：** RuntimeSpec、SignalBoard、ExecutionRecord、插件协议等跨包数据契约和纯结构校验。

**禁止：** 文件 I/O、外部服务、策略计算和报告生成。

Strategy Card 的 YAML 读取和运行时一致性检查属于 `config/card_loader.py`；
`contracts/` 只定义跨包传递所需的纯类型和协议，避免把文件加载职责混进契约层。

### 9.5 `plugins/`

**负责：** 发现扩展 entry points、建立只读运行 registry、检查 API 版本、ID 唯一性和插件元数据，并把实际使用的扩展冻结进 RunPlan。

**禁止：** 硬编码具体策略或数据源名称，不得依赖扩展项目的 Python 包。

### 9.6 `data/`

**负责：** 面向系统的只读数据接口、catalog、健康度、release、PIT 正确性。

**禁止：** 策略打分、组合分配、准入判断。`data` 不得依赖 `paper`、`strategies` 或 `review`。

### 9.7 `market_data/`

**负责：** MarketDataProvider 和标准数据集契约。

**禁止：** 保存 Tushare、Akshare、本地 parquet 等具体来源实现；禁止策略打分、运行编排和产物写入。

### 9.8 `control/`

**负责：** 提供稳定的基础权重分配。市场状态、启停和 rotation policy 由扩展项目提供，并通过 policy catalog 发现。

**禁止：** 在核心中硬编码经常变化的 regime 或 rotation 策略；禁止完整历史回测、成交细节和事后准入结论。

### 9.9 `execution/`

**负责：** ExecutionConfig、可成交性、容量、成本、Fill、持仓、tranche、PnL 和风险限制检查。

**禁止：** 决定策略是否通过，不读取 review decision，不拥有 paper book。

### 9.10 `review/`

**负责：** 只读 RunBundle，生成指标、分期、成交质量、重叠、组合价值、gate 和最终 `OK/REJECT/NO_DECISION`。

**禁止：** 重新生成信号、重新模拟成交、修改源 RunBundle。

### 9.11 `paper/`

**负责：** paper book、连续运行状态、证据等级、pending reconciliation 和 paper 专用展示。

**禁止：** 拥有通用 execution、accounting、PIT 或 artifacts 实现。Paper 是这些能力的使用者。

### 9.12 `artifacts/`

**负责：** 原子写入、hash、manifest、RunBundle 发布和 baseline 身份。

**禁止：** 理解收益门槛或形成业务结论。

### 9.13 `infrastructure/`

**负责：** 项目路径、运行环境等不属于业务规则的基础设施。

### 9.14 `refresh/`

**负责：** 调度 DataSourcePlugin，执行通用标准化、校验和发布流程。

**禁止：** 直接包含某个供应商的 SDK 调用和认证细节；禁止运行策略和形成 review decision。

### 9.15 `reporting/`

**负责：** 把已确定的 RunBundle 或 ReviewBundle 渲染成 HTML、表格和本地服务。

**禁止：** 重新定义正式指标口径或改变 review decision。

## 10. 扩展项目的接口和注册规则

### 10.1 StrategyPlugin

每个策略扩展至少声明：

```text
plugin_api_version
strategy_id
strategy_version
builder
card_resource
required_datasets
optional_dependencies
```

Builder 只接收核心定义的数据请求、配置和运行上下文，只返回符合 SignalBoard 的结果。扩展策略不得 import 核心的 workflow、execution、review 或 artifact writer。

### 10.2 DataSourcePlugin

每个数据源扩展至少声明：

```text
plugin_api_version
source_id
source_version
supported_datasets
provider_factory
source_definition
optional_dependencies
```

数据源负责把供应商或存储格式适配成核心标准数据集，不得包含策略打分或准入逻辑。

### 10.3 PolicyPlugin

经常变化的 regime、activation、rotation 和 gate threshold 通过版本化 policy 扩展提供。核心只提供稳定输入输出和执行顺序。

### 10.4 Python entry points

扩展项目使用稳定的 entry point group 注册，不要求修改核心 registry：

```toml
[project]
name = "short-alpha-admission-extensions"
version = "0.1.1"
dependencies = ["short-alpha-admission>=0.1.31,<1.0"]

[project.entry-points."short_alpha_admission.registry"]
catalog = "short_alpha_admission_extensions.registry:plugin"
[project.entry-points."short_alpha_admission.data_sources"]
catalog = "short_alpha_admission_extensions.data_sources:plugin"

[project.entry-points."short_alpha_admission.policies"]
catalog = "short_alpha_admission_extensions.policies:plugin"
```

### 10.5 发现不等于自动启用

核心可以发现所有已安装扩展，但一次运行只能使用 profile 明确列出的 allow-list。Preflight 必须检查：

- entry point group 正确；
- plugin API 主版本兼容；
- strategy/source/policy ID 唯一；
- 声明版本与 Strategy Card 一致；
- 依赖数据集可由已启用的数据源提供；
- 可选依赖已安装；
- 禁止同一 ID 被多个包静默覆盖。

Profile 只引用稳定 ID 和精确版本，不引用扩展源码路径：

```yaml
extensions:
  strategies:
    - id: industry_heat
      version: 2.0.0
  data_sources:
    - id: local_tushare
      version: 1.3.0
  policies:
    - id: default_activation
      version: 1.0.0
```

### 10.6 可复现性冻结

RunPlan 和 Manifest 必须记录每个实际使用扩展的：

```text
distribution_name
distribution_version
entry_point_name
plugin_api_version
object_id
object_version
source_hash or wheel_hash
resource_hashes
```

因此扩展项目可以持续发布新版本，但已经完成的 Run 仍能证明当时使用的精确实现。

### 10.7 测试边界

核心测试只使用最小 fake plugins，验证协议、状态机、workflow、execution、review 和 artifact 行为，不依赖任何真实策略或供应商 SDK。

扩展项目测试负责：

- 每个策略的信号契约和回归 fixture；
- 每个数据源的映射、PIT、缺字段和供应商异常；
- entry point 可发现性；
- 与声明的核心 plugin API 版本兼容；
- Strategy Card、profile 和 source definition 资源完整性；
- 扩展安装后运行核心提供的统一 contract test suite。

### 10.8 安装与发布

开发环境分别安装两个项目：

```text
pip install -e .
pip install -e ./extensions
```

生产或固定运行环境分别锁定核心版本和扩展版本。扩展可以高频发布，核心无需同步发版；只有 plugin API 主版本变化时才需要协调升级。

## 11. 依赖方向

目标主依赖方向：

```text
cli
  -> workflows
      -> config
      -> plugins
      -> data / market_data
      -> control
      -> execution
      -> review
      -> paper
      -> artifacts
      -> reporting

plugins / control / execution / review
  -> contracts

data
  -> market_data / contracts

reporting
  -> immutable RunBundle / ReviewBundle readers

short_alpha_admission_extensions
  -> short_alpha_admission.contracts
```

硬性禁止的反向依赖：

```text
core        -/-> short_alpha_admission_extensions
data        -/-> paper / concrete strategies / review
plugins     -/-> hard-coded concrete plugin imports
strategy plugins -/-> execution / review / artifacts writers
execution   -/-> review / paper
review      -/-> strategy builders / execution simulator
reporting   -/-> formal decision calculation
```

扩展依赖核心的公开 contracts 是允许的；核心通过 entry point 元数据加载扩展对象，不构成对扩展包的源码依赖。

## 12. 当前模块到目标项目的归属（历史映射）

> 本节是迁移过程记录，不是当前目录清单。当前路径以本章的稳定边界、
> [PROJECT_STRUCTURE.md](PROJECT_STRUCTURE.md) 和代码本身为准；其中的旧模块名
> 只用于解释当时如何拆分，不能作为新的 import 或运行入口。

| 当前模块 | 目标位置 | 说明 |
|---|---|---|
| `runner.py` | `workflows/admission.py` | 只保留流程编排，内部计算继续拆到各功能包 |
| `runner_integration.py` | 拆分到 `workflows/preflight.py`、`artifacts/manifest.py`、`review/` | 当前文件不是单一职责，不能只改路径 |
| `config.py` | `config/models.py` + `config/loader.py` | 分开声明与加载 |
| `profiles.py` | `config/profiles.py` | profile 属于运行参数 |
| `spec.py` | `contracts/runtime.py` | RuntimeSpec 是跨层契约 |
| `schema.py` | `contracts/signals.py` | SignalBoard 是业务交接契约，不是普通配置 |
| `cards.py` | 核心 `contracts/strategy_card.py` + `config/card_loader.py` | 分开跨层数据契约与通用 YAML/hash 加载 |
| 已删除的根目录 `strategy_cards/` | `extensions/src/short_alpha_admission_extensions/resources/strategy_cards/` | 策略专属资源只有一个真实来源 |
| 已删除的根目录 `config/strategy_profiles/` | `extensions/src/short_alpha_admission_extensions/resources/profiles/` | 高频变化的策略 roster/profile 不进入核心包 |
| 已删除的根目录 `config/*.yaml`、`config/regime/` | `extensions/src/short_alpha_admission_extensions/resources/config/` | admission roster、regime policy、研究 artifact 随扩展项目版本化 |
| `data.py` | `data/api.py` | 系统只读数据门面 |
| `data_catalog.py` | `data/catalog.py` | 数据目录与快照 |
| `data_release.py` | `data/release.py` | 移动前先移除对 `paper._source_health` 的反向依赖 |
| `market_data/contracts.py`、`provider.py` | 核心 `market_data/` | 保留标准数据集和 provider 协议 |
| `market_data/local_tushare.py` | `extensions/.../data_sources/local_tushare.py` | 具体来源实现属于高频扩展 |
| `refresh/sources.py` 中具体 source | `extensions/.../data_sources/refresh_sources.py` | 核心只保留 `DailySource` 和 `RoutedSource` |
| `market_data/runtime.py` | 核心 `plugins/registry.py` + 扩展 provider factory | 不再由核心硬编码 LocalTushareProvider |
| `refresh/sources.py` 中具体 source | `extensions/.../data_sources/` | Tushare、Akshare 等来源随扩展演进 |
| `registry.py` | 核心 `plugins/registry.py` + 扩展 entry points | 删除手工导入全部策略的中央 registry |
| `strategies/*.py` | `extensions/.../strategies/` | 新增和修改策略不再触碰核心项目 |
| `regime.py` | 核心 `control/engine.py` + `extensions/.../policies/regime.py` | 稳定执行框架与变化规则分开 |
| `activation.py` | 核心 `control/engine.py` + `extensions/.../policies/activation.py` | 启停 policy 版本化发布 |
| `allocation.py` | `control/allocation.py` | 资金分配 |
| `execution.py` | `execution/config.py` + `execution/simulator.py` | 配置与成交模拟分开 |
| `accounting.py` | `execution/accounting.py` | admission 和 paper 共享 |
| `risk.py` | `execution/risk.py` | 纯检查与文件写入应进一步分开 |
| `review.py`、`review_*` | `review/` | 按复核子职责收拢 |
| `review_artifacts.py` | `review/artifact_names.py` | 只定义复核产物名称，避免与通用 `artifacts/` 混淆 |
| `decision.py` | `review/decision.py` | 当前 decision 消费 review evidence，属于事后结论 |
| `longitudinal.py` | `review/longitudinal.py` | 跨 run 长期复核 |
| `trial_census.py` | `review/trial_census.py` | 研究证据完整性检查 |
| `paper.py` | `workflows/paper.py` + `paper/state.py` | 拆开流程编排与 book 状态能力 |
| `paper_book.py` | `paper/book.py` | paper book 身份和冻结规则 |
| `paper_evidence.py` | `paper/evidence.py` | forward/replay 证据分类 |
| `paper_ext.py` | `paper/reconcile.py` | pending 与对账 |
| `paper_report.py` | `paper/report.py` | paper 专用展示 |
| `artifacts.py` | `artifacts/store.py` + `artifacts/hashing.py` + `artifacts/manifest.py` | 通用运行产物基础设施 |
| `baseline.py` | `artifacts/baseline.py` | 不可变 run 身份比较 |
| `paths.py` | `infrastructure/paths.py` | 环境路径，不是业务配置 |
| `integrations/analysis_v2_bridge.py` | `extensions/.../integrations/` | 外部系统的具体 bridge 不进入稳定核心 |
| `cascade_*`、`style_rotation_features.py` | 目标正式项目之外 | 当前声明为 research channel；研究在本系统外完成，未通过外部验证前不得注册成正式扩展 |

## 13. 错误传播与退出规则

### 13.1 Preflight 错误

- 写入 PreflightReport；
- 状态设为 `BLOCKED`；
- 不创建正式 staging run；
- CLI 返回非零退出码；
- 不触发 Review。

CLI 退出码固定为 `2`。

### 13.2 Run 错误

- 状态设为 `FAILED`；
- staging 保留或隔离为诊断材料，但不得发布成正式 RunBundle；
- CLI 返回非零退出码；
- 不触发正式 Review。

CLI 退出码固定为 `3`；若异常在 CLI 边界直接传播，任何非零值都视为运行失败。

### 13.3 Review 错误

- 若证据可信且门槛失败，返回 `REJECT`；
- 若证据不足或 Review 计算失败，返回 `NO_DECISION`；
- `NO_DECISION` 的 CLI 退出码固定为 `4`；`OK` 与 `REJECT` 都是已完成的业务结论，退出码为 `0`。
- `NO_DECISION` 返回非零流程结果或进入明确的人工处理队列；
- 不得将 `NO_DECISION` 自动转换成 `REJECT`。

## 14. 已完成迁移与后续维护规则

本轮重构已经完成以下结构迁移：

1. 三阶段状态、插件协议、运行契约进入稳定核心；
2. 配置、数据、执行、复核、paper、产物和 workflow 按职责进入核心包；
3. 具体策略、数据源适配器、策略卡、profile、roster 和 regime 资源进入 `extensions/`；
4. 核心 registry 改为 entry point 发现，RunPlan/Manifest 记录扩展版本和源码指纹；
5. 旧 import 路径和根目录资源软链接已经删除；
6. 已通过完整回归测试后，核心进入 API 冻结。

以后新增或频繁调整内容必须遵循：

1. 新策略只改 `extensions/src/.../strategies/`、对应 Strategy Card/profile 和扩展测试；
2. 新数据源只改 `extensions/src/.../data_sources/`、source definition 和扩展测试；
3. 新的阈值、roster 或参数版本只改 `extensions/src/short_alpha_admission_extensions/resources/`；
4. 核心只接受向后兼容的 bug/security 修复；业务新增不得修改核心；
5. 如确需修改核心契约，先升级 plugin API/核心版本，再同步迁移扩展，不在策略迭代中顺手改语义。

当最后一个具体策略和具体数据源移出后，核心进入 API 冻结：

- 新增扩展不允许修改核心；
- 核心公开协议采用语义化版本；
- 同一主版本内只能做向后兼容增加；
- 破坏性变化必须提升 plugin API 主版本，并提供并行兼容期；
- 核心版本与扩展版本独立发布。

## 15. 架构验收标准

目标架构完成后应满足：

- 任意一次流程都能独立看到 `preflight_status`、`run_status` 和 `review_decision`；
- 只有本文列出的五种最终状态；
- `REJECT` 和 `NO_DECISION` 在数据、CLI 退出码和报告中明确区分；
- Strategy 只输出 SignalBoard；
- 核心业务源码中不存在具体策略 ID、数据源 ID 或直接扩展包 import；扩展只通过已安装 distribution 的 entry point 发现，不存在 checkout fallback；
- 新增一个策略只改 `extensions/`，核心 `git diff` 必须为空；
- 新增一个数据源只改 `extensions/`，核心 `git diff` 必须为空；
- 扩展项目具有独立 `pyproject.toml`、版本、依赖和测试；
- Preflight 能拒绝 API 不兼容、ID 冲突、缺失依赖和资源 hash 不一致的插件；
- RunPlan 和 Manifest 记录实际插件 distribution、版本、entry point 和指纹；
- Execution 不读取 review decision；
- Review 不重新调用 strategy builder 或 execution simulator；
- Paper 复用通用 execution/accounting，不复制实现；
- Reporting 不产生正式业务结论；
- Data 不依赖 Paper；
- 系统外研究模块未注册为正式扩展前不被 workflow 导入；
- 旧 CLI 行为、关键产物字段和运行结果在纯迁移期间保持兼容。
