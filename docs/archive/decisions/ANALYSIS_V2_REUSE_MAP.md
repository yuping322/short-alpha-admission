> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# analysis_v2 可复用组件映射

路径：

```text
外部 `analysis_v2` 发布仓库（本项目只消费 `vendor/analysis_v2/` 中锁定的 wheel）
```

## 0. 依赖决策

结论：采用“不可变项目依赖 + 本地 bridge + 选择性内化”，不复制整个 `analysis_v2`，也不直接依赖当前相邻工作目录。

三种方案判断：

| 方案 | 优点 | 主要风险 | 结论 |
|---|---|---|---|
| 整包复制进 qsearch | 当前状态看似冻结 | 形成巨大分叉、修复无法同步、许可证/来源难追、测试责任翻倍 | 不采用 |
| `pip install -e ../analysis_v2` 或 `sys.path` | 开发快 | 任意未提交修改会影响终审结果，环境不可复现 | 仅临时探索，禁止 admission |
| 固定 commit/wheel + bridge | 可复现、可升级、边界清楚 | 需要 contract tests 和升级流程 | 采用 |

当前已经形成可锁定发布版本：

```text
package: analysis_v2 2.0.1
API: analysis_v2.integrations.short_alpha 1.0
branch: codex/analysis-v2-short-alpha-v2.0.1
tag: v2.0.1
commit: befafac075435132fee4ff38640d0c25f77e0cfb
wheel sha256: d259f6383448c75c8fcff63a125547b39f366a0617d125e8a66cf726d31ed6b7
```

发布版本从独立 clean worktree 构建，不包含主工作树里的其他未提交修改。主工作树后续如何变化，不会改变已经锁定的 wheel。

正式 Python API 不得通过修改 `PYTHONPATH` 或 editable install 依赖相邻源码；metrics bridge 使用固定 wheel。E5c 的旧相邻缓存依赖已经删除，当前实现从正式 `MarketDataProvider` 读取 OHLCV 与按变体声明的 `daily_basic` 字段，并在扩展包内计算因子。

发布修复包括：

- 修复没有本地 `data_cache` 时 import 直接失败；
- 增加稳定短周期公共 API；
- 将 backtesting/evaluation 公共入口改为 lazy export，避免拖入可选可视化和机器学习依赖；
- 补回 OverfittingDetector mean-IC 兼容接口；
- 移除缺少可选 AI 插件目录时的 import warning；
- 增加短周期 API contract tests。

原则：

- 第一阶段不强依赖 `analysis_v2` 包内部 API，优先复用思想和数据缓存；
- 能直接稳定 import 的模块再接入；
- 不为了架构优雅而重写已有回测/评估能力；
- 每次复用都要在本系统里包一层 adapter，避免外部 API 变化影响主流程。

## 0.1 固定方式

推荐产物依赖，而不是开发目录依赖：

```text
analysis_v2 source at exact SHA
  -> python -m build --wheel
  -> wheel file + sha256
  -> qsearch lock record
  -> install in qsearch environment
```

锁文件见 `dependency/analysis_v2.lock.yaml`。正式安装可选择内部制品库、git URL 精确 SHA 或本地 wheel；无论渠道如何，必须同时固定 commit 和 artifact hash。

## 0.2 选择性内化条件

一个函数只有同时满足以下条件才复制到本项目：

- 代码短小且语义是本系统核心不变量，例如股票代码转换或单一回撤公式；
- analysis_v2 没有稳定公共 API，bridge 成本反而更高；
- 已确认许可证和来源允许；
- 文件头记录来源 commit、原始路径和本地修改；
- 有独立单元测试与上游结果对照测试。

不内化 `sparse_signal.py`、`walk_forward.py`、`overfitting.py` 这类有状态或算法较重模块。

## 1. 因子与行情缓存

| 需求 | 可参考路径 | 用法 |
|---|---|---|
| E5c 因子缓存（历史） | `analysis_v2/data_cache/factors/**/factors.parquet` | 已停用，仅用于理解旧证据来源 |
| 日行情缓存（历史） | `analysis_v2/data_cache/market_data/daily/stock_daily` | 已停用，不是运行时路径 |
| qsearch bridge | `analysis_v2/analysis_v2/run_qsearch_eval.py` | 参考 qsearch 与 analysis_v2 数据对接 |

以下是已删除实现的历史路径，不可执行：

```text
analysis_v2/data_cache/factors
analysis_v2/data_cache/market_data/daily/stock_daily
```

## 2. Backtesting

可参考：

```text
analysis_v2/analysis_v2/backtesting/
```

重点文件：

| 文件 | 可复用点 |
|---|---|
| `sparse_signal.py` | 稀疏信号处理，适合 LHB / 事件策略 |
| `execution.py` | 执行假设、交易处理 |
| `market_impact.py` | 容量和冲击成本 |
| `walk_forward.py` | walk-forward / OOS 测试 |
| `metrics.py` | 收益风险指标 |
| `risk_drawdown.py` | 回撤指标 |
| `risk_position.py` | 持仓风险 |
| `risk_benchmark.py` | 基准风险 |
| `attribution.py` | 归因 |
| `trade_analyzer.py` | 逐笔交易分析 |
| `validation.py` | 回测输入校验 |
| `position.py` | 持仓对象和资金会计参考 |
| `weights.py` | 权重构造 |

优先复用方向：

1. `sparse_signal.py`：LHB / 涨停事件；
2. `execution.py` + `market_impact.py`：可成交性和容量；
3. `walk_forward.py`：holdout / lockbox；
4. `attribution.py`：风格归因；
5. `metrics.py`：统一指标。

## 3. Evaluation / Gates

可参考：

```text
analysis_v2/analysis_v2/evaluation/
```

重点文件：

| 文件 | 可复用点 |
|---|---|
| `overfitting.py` | PBO / 过拟合检查思路 |
| `fdr.py` | 多重检验 / FDR |
| `factor_quality.py` | 因子质量评估 |
| `capacity_analysis.py` | 容量分析 |
| `neutralization.py` | 风格中性化 |
| `factor_correlation.py` | 因子相关性 |
| `ic_stability.py` | IC 稳定性 |
| `temporal_scoring.py` | 时间稳定性评分 |
| `monitoring.py` | 上线后监控 |
| `pit.py` | point-in-time 检查思路 |
| `quality_gate.py` | 质量门控 |

映射到本系统：

| 本系统需求 | analysis_v2 参考 |
|---|---|
| holdout / lockbox | `overfitting.py`, `temporal_scoring.py`, `walk_forward.py` |
| DSR/PBO/FDR 惩罚 | `overfitting.py`, `fdr.py` |
| 风格中性化 | `neutralization.py` |
| 容量表 | `capacity_analysis.py`, `market_impact.py` |
| 上线衰减监控 | `monitoring.py` |
| point-in-time | `pit.py` |

DSR/PBO/FDR 的算法可以复用，但输入范围由本项目的 [schema/trial_census.schema.md](../../schema/trial_census.schema.md) 约束。trial census 或逐试验指标不完整时，bridge 必须降级证据状态，不能只把最终候选传给算法后输出精确校正值。

## 4. Timing Engine

可参考：

```text
analysis_v2/analysis_v2/timing_engine/
```

重点文件：

| 文件 | 可复用点 |
|---|---|
| `signal_validator.py` | 信号校验 |
| `signal_evaluator.py` | timing 信号评估 |
| `market_regime.py` | 市场状态 |
| `position_monitor.py` | 仓位监控 |
| `trading_simulator.py` | 简单交易模拟 |
| `out_of_sample.py` | OOS 验证 |
| `cross_validator.py` | 交叉验证 |
| `parameter_calibrator.py` | 参数校准，注意避免过拟合 |
| `replay_verifier.py` | 回放验证 |

映射到本系统：

- `market_regime.py` 可用于 market down 10% / regime split；
- `signal_validator.py` 可参考统一信号校验；
- `out_of_sample.py` 可用于 lockbox；
- `position_monitor.py` 可用于上线后衰减监控。

## 5. Signals

可参考：

```text
analysis_v2/analysis_v2/signals/
```

可能有价值的方向：

| 文件 | 方向 |
|---|---|
| `events.py` | LHB / 事件类 |
| `smart_money.py` | 资金流 / 聪明钱 |
| `market_breadth.py` | 市场宽度 / 情绪扩散 |
| `volume_signals.py` | 量价 |
| `divergence.py` | 背离 |
| `cross_sectional.py` | 截面信号 |
| `regime.py` | 状态切换 |
| `intraday_signals.py` | 若后续需要分钟形态 |

这些可以作为新策略候选来源，但必须通过本系统准入。

## 6. Tests 可参考

可参考：

```text
analysis_v2/tests/backtesting/
analysis_v2/tests/evaluation/
analysis_v2/tests/test_signals_*.py
```

重点：

| 测试 | 可借鉴内容 |
|---|---|
| `tests/backtesting/test_sparse_signal.py` | 稀疏信号边界 |
| `tests/backtesting/test_walk_forward.py` | OOS / walk-forward |
| `tests/backtesting/test_trade_analyzer.py` | 逐笔交易 |
| `tests/backtesting/test_position.py` | 持仓会计 |
| `tests/backtesting/test_risk_benchmark.py` | 基准风险 |
| `tests/evaluation/test_temporal_scoring.py` | 时间稳定性 |

## 7. 复用优先级

### P0

- `backtesting/sparse_signal.py`
- `backtesting/execution.py`
- `backtesting/market_impact.py`
- `backtesting/walk_forward.py`
- `evaluation/overfitting.py`
- `evaluation/fdr.py`
- `evaluation/neutralization.py`

### P1

- `timing_engine/signal_validator.py`
- `timing_engine/out_of_sample.py`
- `timing_engine/market_regime.py`
- `evaluation/monitoring.py`
- `evaluation/capacity_analysis.py`

### P2

- `signals/events.py`
- `signals/smart_money.py`
- `signals/market_breadth.py`
- `signals/intraday_signals.py`

## 8. 接入方式建议

不要在主 runner 里直接 import analysis_v2 内部模块。

建议做一层适配：

```python
from analysis_v2.integrations import short_alpha
```

本地 bridge 只负责把稳定 API 返回对象转成本项目 dataclass。Admission/live 模式 import 或版本/hash 不一致时必须失败关闭，不允许静默降级到另一套 pandas 公式。

## 9. Bridge 稳定接口

第一版稳定入口：

```python
from analysis_v2.integrations.short_alpha import (
    calculate_metrics,
    estimate_market_impact,
    estimate_trade_capacity_from_factor,
    NeutralizationPipeline,
    OverfittingDetector,
    FDRController,
    WalkForwardConfig,
)
```

第一版不要直接暴露 analysis_v2 类。bridge 必须把返回值转换为本地 dataclass，防止外部字段新增/改名扩散到整个项目。

`run_sparse_backtest` 和 PIT builder 不进入 API 1.0。短周期系统的真实 tranche 会计和 PIT 是自身核心。

## 10. Contract tests

固定版本升级前必须跑：

| 测试 | 固定输入 | 允许差异 |
|---|---|---|
| metrics | 20 日手工收益序列 | `1e-12` 或明确公式差异 |
| capacity | 3 股票、2 日成交 fixture | 容量和 fill reason 完全一致 |
| neutralization | 小型截面 panel | 残差和暴露容差内一致 |
| overfitting | 固定 trial matrix | decision 和核心统计一致 |
| import surface | pinned public imports | 不允许缺失 |

升级流程：新 wheel -> bridge contract tests -> 固定研究 run diff -> 人工确认 -> 更新 lock。禁止直接把依赖版本范围写成 `analysis_v2>=2.0`。

## 11. 数据缓存与代码依赖分离

历史 E5c 曾读取 `analysis_v2/data_cache`。该迁移已完成；下列 YAML 只是当时的设计草案，不是当前配置：

```yaml
datasets:
  e5c_factor_cache:
    uri: /absolute/path/to/factors
    producer: analysis_v2
    producer_commit: befafac075435132fee4ff38640d0c25f77e0cfb
    schema_version: factor_cache_v1
```

长期建议把必要快照放入 qsearch 管理的数据目录或对象存储，并保存 producer metadata。否则即使代码固定，缓存被重算也会改变终审结果。

## 12. 最终责任划分

| 能力 | 归属 |
|---|---|
| 策略 card、统一信号、PIT 规则 | qsearch short_alpha_admission |
| A 股可成交性规则和 tranche 会计 | qsearch short_alpha_admission |
| 通用统计、过拟合、风格中性化算法 | analysis_v2 pinned dependency |
| 外部 API 到本地对象转换 | AnalysisV2Bridge |
| 因子/行情缓存的位置和版本 | qsearch data catalog |
| 依赖升级批准 | 本项目维护者，依据 contract 和 run diff |
