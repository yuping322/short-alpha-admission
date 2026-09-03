# 项目文件与产物结构

> 文档状态：当前目录与产物索引。稳定核心、扩展项目和真实运行边界以本文及 [CURRENT_STATE.md](../operations/CURRENT_STATE.md) 为准；下方标注“历史”的内容不作为开发路径。
>
> 组合口径：当前 `review/combination.py`、`review_combo_marginal_board.csv` 和候选聚合产物属于固定 sleeve 诊断，不是统一 alpha 优化器。目标相似性、优化和共用账户模块见 [策略接入与相似性治理](STRATEGY_ADMISSION_AND_SIMILARITY.md)。

## 1. 目录目标

本仓库是一个独立方案包，用来沉淀短周期进攻策略准入系统。

它不直接承载大体量数据和回测结果，主要承载：

- 系统设计；
- schema 约定；
- 正式策略迁入契约；
- 市场环境与策略启停规则；
- 已有代码复用地图；
- 后续开发计划；
- 策略准入制度。

大规模运行结果仍然放在：

```text
var/short_alpha_review/
```

当前正式通用入口是安装后的统一 CLI：

```text
short-alpha-admission run
short-alpha-admission paper
short-alpha-admission review
short-alpha-admission data-refresh
```

正式包代码位于：

```text
src/short_alpha_admission/
```

## 2. 当前方案包结构

```text
  AGENTS.md
  README.md
  pyproject.toml
  docs/
    index.md
    architecture/
    guides/
    operations/
    decisions/
    research/
    plans/
    archive/

  ops/
    bin/daily_paper_pipeline.sh
    formal_schedule.py
    candidate_schedule.py
    regime_check.py
    forward_paper_check.py

  tools/
    data/
      pull_csi1000_membership.py
      pull_namechange_data.py

  schema/
    strategy_card.schema.md
    signal_board.schema.md
    daily_pnl.schema.md
    review_outputs.schema.md
    strategy_import_package.schema.md
    trial_census.schema.md
    review_packet.schema.md
    review_note.schema.md

  dependency/
    analysis_v2.lock.yaml
    analysis_v2_api_contract.md

  extensions/
    pyproject.toml
    src/short_alpha_admission_extensions/
      strategies/
      data_sources/
      policies/
      integrations/
      resources/
        config/
        profiles/
        strategy_cards/

  src/short_alpha_admission/
    market_data/
      contracts.py               # 当前项目拥有的 PIT、单位、主键契约
      provider.py                # 可替换 provider 协议
```

上述文件已构成设计基线。后续新增任务文档和示例不能改变既有 schema 语义；schema 变更走版本升级和 change request。

## 3. 当前代码结构

当前实际结构是稳定核心包加根目录 `extensions/` 扩展项目：

```text
src/short_alpha_admission/
  contracts/ config/ data/ market_data/ plugins/
  control/ execution/ review/ paper/ artifacts/
  refresh/ reporting/ workflows/ entry/ commands/ infrastructure/
  cli.py

extensions/src/short_alpha_admission_extensions/
  commands/ strategies/ data_sources/ policies/ integrations/ resources/
  research/         # 仅历史/回归辅助代码，不是运行阶段或默认 roster
```

`src/short_alpha_admission/commands/` 与扩展项目的 `commands/` 是 CLI 的薄适配层；
它们只解析命令并调用稳定 workflow，不承载业务计算。新增策略、数据源、策略卡和
profile 只修改 `extensions/`，不在核心包增加业务实现。

## 3.1 历史目标结构（仅供迁移记录，不是当前目录）

本节保留早期拆包设想，不能作为开发路径；当前实现以本节上方的代码清单和
`CURRENT_STATE.md` 为准。

```text
src/short_alpha_admission/
  __init__.py
  api.py                         # 稳定的程序入口，不放业务实现
  config.py                      # YAML -> 强类型运行配置
  constants.py                   # enum 和固定列名
  errors.py                      # Schema/PIT/Dependency/AdmissionError

  domain/
    strategy_card.py             # StrategyCard
    signal.py                    # SignalRecord / schema validator
    execution.py                 # ExecutionRecord
    ledger.py                    # Tranche/Trade/Holding/DailyPnl
    review.py                    # ReviewResult / Decision

  registry/
    strategy_registry.py         # 发现、校验和版本化策略卡
    lifecycle.py                 # research -> retired 状态机

  strategies/
    base.py                      # FormalStrategy Protocol
    e5c.py
    industry_heat.py
    moneyflow_repair.py
    lhb_overlay.py
    imported.py                  # 正式迁入包转换器

  imports/
    package_reader.py            # 迁入 manifest/artifact 校验
    signal_comparator.py         # 外部信号与本地重建信号差异
    trial_census.py              # 搜索历史普查和证据等级

  data/
    catalog.py                   # 数据逻辑名 -> 物理路径
    loaders.py                   # 已配置 market-data release 的读取
    point_in_time.py             # known_at、发布日期校验
    universe.py                  # 股票池和交易日历

  execution/
    tradability.py
    cost_model.py
    price_model.py
    capacity.py
    tranche_accounting.py

  review/
    metrics.py
    periods.py
    benchmark.py
    overlap.py
    gate.py
    attribution.py
    overfitting.py
    combination.py             # 当前固定 sleeve/add-one/leave-one-out 诊断
    decision.py

  regime/
    features.py                  # 正式市场状态特征
    classifier.py                # 生成 RegimeSnapshot
    snapshot.py                  # schema/序列化/回放

  activation/
    profile_registry.py          # approved parameter profiles
    policy.py                    # 启停策略规则
    planner.py                   # 生成每日 ActivationPlan
    monitor.py                   # normal/reduced/disabled/review_required

  integrations/
    analysis_v2_bridge.py        # 唯一允许 import analysis_v2 的模块
    analysis_v2_contract.py      # 桥接返回值的本地稳定类型

  reporting/
    source.py                   # immutable run/hash reader
    builder.py                  # read-only presentation views
    renderer.py                 # static HTML packet
    server.py                   # localhost notes sidecar service

  orchestration/
    import_validation_runner.py
    admission_runner.py
    daily_activation_runner.py
    live_readiness_runner.py

  runner.py
```

CLI 保持很薄；所有 admission 运行统一走安装后的
`short-alpha-admission run`。仓库内不再保留 Python/Shell 转发入口。

## 3.2 配置和登记文件

```text
extensions/src/short_alpha_admission_extensions/resources/
  config/                 # roster、regime policy、运行配置
  profiles/               # 策略组合与参数 profile
  strategy_cards/         # 策略身份与准入契约


  dependency/
    analysis_v2.lock.yaml
    analysis_v2_api_contract.md
  schema/
```

配置负责“本次怎么跑”，strategy card 负责“策略是什么”，strategy profile 负责“该策略在已批准环境下用哪组参数”。三者不得混用：调成本压测不产生策略新版本，改信号公式必须产生新版本，新增参数档案必须重新终审。

## 3.3 测试目录

```text
tests/short_alpha_admission/
  unit/
    test_strategy_card.py
    test_signal_schema.py
    test_point_in_time.py
    test_tradability.py
    test_tranche_accounting.py
    test_metrics.py
    test_decision.py
  contract/
    test_analysis_v2_bridge.py
    test_strategy_import_package.py
    test_trial_census.py
    test_regime_snapshot.py
    test_activation_policy.py
    test_output_schema.py
  integration/
    test_industry_heat_end_to_end.py
    test_architecture.py
  fixtures/
    signals_small.parquet
    prices_small.parquet
    limits_small.parquet
```

单元测试不能读取全量本地数据；端到端测试用固定小样本。真实数据 smoke 作为显式命令运行，不放进默认 `pytest`。

## 4. 运行产物结构

运行产物分为“当前真实输出”和“目标/规范命名”两层描述：

- **当前真实输出**：以 `src/short_alpha_admission/workflows/admission.py`、`src/short_alpha_admission/paper/main.py` 中实际 `to_csv(...)`、`to_parquet(...)` 写出的文件名为准，用于对齐当前工作流的落盘结果。
- **目标/规范命名**：描述架构希望长期稳定的产物语义。若保留 `schema/*.schema.md` 中的 schema 目标文件名，它们表示 schema 名称或规范概念，不保证与当前 artifact 文件名一一相同。

### 4.1 当前真实输出

当前 runner 会在 `var/short_alpha_review/latest/` 与 `var/short_alpha_review/runs/<run_id>/` 对应 staging 目录下写出表格产物。下列文件名来自 runner 中的 `to_csv(...)`、`to_parquet(...)` 调用：

```text
var/short_alpha_review/
  latest/
    data_declared_health_board.csv
    standalone_strategy_daily_pnl.parquet
    standalone_execution_board.parquet
    standalone_holdings.parquet
    portfolio_daily_pnl.parquet
    portfolio_holdings.parquet
    all_strategy_daily_pnl.parquet
    all_execution_board.parquet

    review_single_strategy_board.csv
    review_period_board.csv
    review_yearly_board.csv
    review_execution_board.csv
    review_capacity_board.csv
    review_overlap_risk_board.csv
    review_portfolio_contribution_board.csv
    review_style_attribution.csv
    review_combo_marginal.csv
    review_health_check_board.csv
    review_lhb_diagnosis.csv
    review_activation_gate_board.csv

    engineering_status.csv
    trial_census_board.csv
    trial_census_signal_detail.csv
    trial_census_signal_outcomes.csv
    decision_table.csv
    allocation_ledger.csv
    data_read_audit.csv
    data_health_board.csv
    data_coverage_board.csv
    activation_plan.csv
    activation_plan_daily.csv
    pit_publish_time_assumptions.csv
    coordination_warnings.csv

    strategies/
      <strategy_id>/
        signal_rejections.parquet
        signal_observations.parquet
        migration_diff.csv
        scenarios/
          <scenario_id>/
            signal_board.parquet
            execution_board.parquet
            holdings.parquet
            daily_strategy_pnl.parquet
        standalone/
          signal_board.parquet
          execution_board.parquet
          holdings.parquet
          daily_strategy_pnl.parquet
  runs/
    <run_id>/
      ... same table artifact layout as latest/
```

说明：`manifest.json`、`run_status.json`、`strategy_cards.jsonl`、`runtime_specs.json` 等 JSON/JSONL 产物也由 runner 写出，但不属于本小节按 `to_csv(...)` / `to_parquet(...)` 盘点的表格 artifact 清单。

当前与目标之间的具体命名缺口：

- schema/架构中的 `single_strategy_board.csv`、`period_board.csv`、`execution_cost_board.csv`、`style_attribution_board.csv`、`combo_marginal_board.csv` 当前分别以 `review_single_strategy_board.csv`、`review_period_board.csv`、`review_execution_board.csv`、`review_style_attribution.csv`、`review_combo_marginal.csv` 输出。
- schema/架构中的 `trade_ledger.parquet`、`tranche_ledger.parquet` 当前拆分或近似体现为 `execution_board.parquet`、`holdings.parquet`、`all_execution_board.parquet`、`portfolio_holdings.parquet` 等执行/持仓表。
- schema/架构中的 `tradability_board.csv`、`gate_review_board.csv` 当前没有同名 artifact；相关能力分别落在 `review_capacity_board.csv`、`review_activation_gate_board.csv`、`data_health_board.csv`、`activation_plan*.csv` 等更具体的表中。

`latest/` 用来快速阅读。

`runs/` 用来保留每次终审的可追溯快照。

### 4.2 目标/规范命名

目标运行结果的规范语义固定如下；这里的名称对应文档和 schema 层面的长期概念，不一定等于当前 runner 的 artifact 文件名：

```text
var/short_alpha_review/
  latest/
    manifest.json
    strategy_cards.jsonl
    signal_board.parquet
    daily_strategy_pnl.parquet
    tranche_ledger.parquet
    trade_ledger.parquet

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

  runs/
    <run_id>/
      ...
```

## 5. 策略登记文件

当前登记卡使用正式策略 ID；同一 family 的不同版本允许使用独立文件：

```text
extensions/src/short_alpha_admission_extensions/resources/strategy_cards/
  e5c.yaml
  industry_heat_tradable_diffusion.yaml
  moneyflow_repair.yaml
  lhb_overlay.yaml
```

登记卡必须先于终审表存在。

核心字段：

```yaml
strategy_id:
version:
hypothesis:
expected_regime:
expected_defects:
forbidden_use:
data_sources:
known_time:
owner_notes:
status:
admission:
  minimum_decision:
  requested_role:
```

## 6. 外部策略迁入

本项目不放外部研发代码，也不要求外部项目采用本项目目录和开发流程。候选准备技术接入时只提供一次性 `import_package`，本项目完成 schema/PIT、固定 fixture 信号差异和统一执行验证；不重新证明策略研究结论。

迁入通过后，只保留正式 card、approved profiles、策略模块、测试和 admission run。临时 import package 可归档到外部制品存储，不进入正式源码目录。

## 7. 当前最小可交付

第一版迁移最小可交付已经完成：

```text
1. 有 strategy_card schema
2. 有 signal_board schema
3. 有 daily PnL 统一口径
4. 有 tradability filter
5. 四策略 registry 和 manifest
6. 四策略组合资金占用
7. 历史 paper replay
```

下一阶段最小可交付是策略级结论分层、统一 alpha source、独立 similarity layer、股票层约束优化、账户级风险和合并订单执行。完整26项工作见 [策略接入与相似性治理](STRATEGY_ADMISSION_AND_SIMILARITY.md)。

## 8. 目录所有权规则

| 目录 | 可以放什么 | 禁止放什么 |
|---|---|---|
| `strategies/` | 正式信号定义和输入声明 | 收益门槛、组合决策、调参 |
| `domain/` | 稳定数据类型和不变量 | 文件路径、全量 IO |
| `execution/` | 成交、成本、资金会计 | 策略信号构造 |
| `review/` | 只读评测和准入证据 | 修改原始信号 |
| `integrations/` | 外部项目隔离 | 业务规则扩散到外部包 |
| `orchestration/` | 编排步骤和失败传播 | 指标公式细节 |
| `reporting/` | 表和 memo 渲染 | 重新计算核心指标 |

## 9. 新策略接入后的文件落点

一个外部候选冻结并准备统一终审后，最多新增四类正式文件：

```text
extensions/src/short_alpha_admission_extensions/resources/strategy_cards/{strategy_id}.yaml
extensions/src/short_alpha_admission_extensions/strategies/{strategy_id}.py
tests/strategies/test_{strategy_id}.py
var/short_alpha_review/runs/{run_id}/...
```

外部 `signal_board.parquet` 只用于迁入对照。正式启用策略必须有本地稳定信号实现；不允许生产系统长期依赖某个外部项目的 latest 输出。

## 10. 数据与代码禁止混放

- `src/short_alpha_admission/` 不放 parquet/csv 研究结果；
- `` 不放运行产生的大表；
- `var/short_alpha_review/runs/` 不作为代码输入的隐式 latest；
- 生产运行必须通过 manifest 指向明确的输入 run ID；
- 外部绝对路径只允许出现在配置或数据 catalog，不写死在模块中。
