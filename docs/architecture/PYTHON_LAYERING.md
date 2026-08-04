# Python 代码分层整理建议

> 文档状态：当前实现的分层与维护约束（2026-08-04）。本轮目录迁移已经完成；本文不再作为待执行的搬迁清单，而是约束稳定核心与扩展项目的后续依赖方向。

> 2026-08-04 架构更新：最终结构拆成“稳定核心项目 + 根目录 `extensions/` 高频扩展项目”。三阶段状态、双项目布局、插件协议和模块归属以 [THREE_STAGE_ARCHITECTURE.md](THREE_STAGE_ARCHITECTURE.md) 为准。

## 结论

当前代码已经按职责拆成稳定核心包，并把高频变化内容移到 `extensions/`。旧的平铺模块仍可导入，但只是兼容门面；新的业务实现不应再放回 `src/short_alpha_admission/` 根目录。

当前采用“核心冻结、扩展演进、兼容入口保留”的方式维护：

1. 新代码按稳定核心包或 `extensions/` 扩展项目落位，旧模块保持可导入。
2. 新增策略、数据源、策略卡、profile 和资源只修改 `extensions/`。
3. 核心接口的修改必须先升级 contracts/plugin API，并跑 golden/manifest/hash 回归。
4. 旧平铺模块作为兼容门面保留，不得重新放入业务实现。

新增策略、Strategy Card、profile、具体数据源和外部 bridge 的目标位置统一为根目录 `extensions/` 独立项目。完成扩展协议迁移后，日常增加这些内容不得修改 `src/short_alpha_admission/` 稳定核心。

## 推荐层次

```text
src/short_alpha_admission/
  contracts/       # 稳定业务对象、schema 和扩展协议；不得读文件或调外部服务
  data/            # 数据目录、schema release、PIT 校验、数据加载；不得做策略打分
  market_data/     # 稳定标准数据集与 provider 协议；具体来源迁往 extensions
  plugins/         # 稳定扩展发现、注册、兼容性校验和版本冻结
  control/         # 稳定控制执行框架；regime/activation/rotation 仅为兼容门面
  execution/       # 成交、成本、可交易性、容量、tranche accounting
  review/          # 单策略评审、gate、重叠、归因、组合边际贡献、decision
  paper/           # paper book、状态和证据协议；复用通用 execution/accounting
  artifacts/       # hash、manifest、原子发布和 baseline
  refresh/         # 当前已存在：数据刷新、校验和发布编排
  reporting/       # 当前已存在：只读报告构建、渲染、本地批注服务
  entry/           # CLI 之外的稳定 Python 入口
  workflows/       # 内部编排层：串起 preflight -> run -> review
  cli.py           # 只解析命令和调用 workflows，不放业务逻辑
```

仓库根目录的最终扩展项目：

```text
extensions/
  pyproject.toml
  src/short_alpha_admission_extensions/
    strategies/
    data_sources/
    policies/
    integrations/
  resources/
    strategy_cards/
    profiles/
    config/          # roster、regime policy、研究 artifact
    source_definitions/
```

## 依赖方向

分层最重要的是依赖方向，而不是目录名字：

```text
cli / run_*.py
  -> workflows
    -> plugins / control / review / execution / refresh / reporting
      -> data / market_data / contracts / config / paths
        -> Python 标准库和第三方基础库

short_alpha_admission_extensions
  -> short_alpha_admission 的公开 contracts / plugin API
```

约束：

- `contracts/` 只放 dataclass、enum、协议和纯校验，不做文件 I/O。
- 扩展项目的 `strategies/` 可以使用核心公开数据接口，但不能直接写 admission artifacts。
- `execution/` 只处理价格、成本、成交、持仓和 PnL，不读取策略卡决策状态。
- `review/` 读取 execution/accounting 结果并输出评审，不回写策略信号。
- `control/` 消费版本化 policy 和运行上下文，不重新计算历史回测。
- `reporting/` 只读 immutable run，不改变源 run。
- 扩展项目的 `integrations/` 是唯一允许接触外部 legacy API 的区域。
- 稳定核心业务实现不得直接 import `short_alpha_admission_extensions`；只能通过 entry points 和公开 plugin API 发现扩展。根目录旧路径的兼容门面可以懒加载扩展对象，但不得包含策略/数据源/policy 实现。

## 已完成迁移与兼容边界

### 已完成的迁移

- 纯契约已进入 `contracts/`，配置、数据、执行、review、paper、artifacts 和 workflow 已进入对应包。
- 具体策略、LocalTushare、Tushare/Akshare refresh adapter、研究模型和外部 bridge 已进入 `extensions/`。
- `config/`、`strategy_cards/`、`src/short_alpha_admission/strategies/` 等旧路径只保留软链接或兼容门面；新代码不得把实现放回这些路径。

### 兼容门面说明

以下旧路径仍存在，是为了让现有 CLI、脚本和测试平滑过渡；它们只 re-export 新包或懒加载扩展对象：

- `short_alpha_admission.strategies.*` -> `extensions` 中的策略；
- `short_alpha_admission.market_data.local_tushare` -> `extensions` 中的 provider；
- 根目录的 `review_*`、`paper_*`、`runner*` 等模块 -> 新的 `review/`、`paper/`、`workflows/` 包。

兼容门面不能新增策略算法、厂商 SDK 依赖或新的配置规则。

### 历史迁移批次（记录）

已迁移：

- `spec.py`、`schema.py` 中的纯契约对象进入 `contracts/` 或保留 schema 门面。
- `decision.py` 中的 decision enum/结果对象进入 `contracts/`，计算逻辑进入 `review/decision.py`，旧文件 re-export。
- `config.py`、`paths.py` 保持根部稳定基础设施，不急着搬。

验收重点：import 路径兼容、schema fixture 不变。

### 扩展边界验收

- 核心提供稳定 `StrategyPlugin`、`DataSourcePlugin` 协议和 entry point 发现机制；
- `extensions/` 是独立 Python 项目，新增策略/数据源只修改扩展项目；
- registry 会把扩展 distribution、版本、API 版本和源码 hash 写入运行 manifest；
- 核心 runner、provider factory 和 refresh orchestrator 不再手工维护具体策略/厂商类名。

验收重点：核心业务模块不 import 扩展包、profile allow-list 生效、旧运行结果不变。仅兼容门面和 checkout fallback 可以懒加载扩展。

### 第 2 批：拆 review 职责簇（已完成）

已迁移：

- `review.py`、`review_gate.py`、`review_overlap.py`、`review_execution.py`、`review_combination.py`、`review_disposition.py`、`review_health.py`、`review_lhb.py`、`review_periods.py`、`review_style.py` 逐步进入 `review/` 包。
- 根目录旧文件保留 thin wrapper，直到 CLI、runner、测试全部改完。

验收重点：review packet、manifest hash、decision 输出字段不变。

### 第 3 批：拆 execution/accounting 职责簇（已完成）

已迁移：

- `execution.py`、`accounting.py`、`risk.py` 进入 `execution/`，`allocation.py` 进入 `control/`。
- 明确“模拟成交/PnL”和“真实启停/分配”边界，避免 paper 和 activation 互相污染。

验收重点：daily pnl、holding、tranche 账本、成本敏感性结果不变。

### 第 4 批：拆 workflows（已完成）

已迁移：

- `runner.py`、`runner_integration.py`、`paper.py`、`paper_book.py`、`paper_ext.py`、`paper_report.py`、`data_release.py` 中的流程编排进入 `workflows/`。
- 根目录 `run_multi_admission.py`、`run_paper.py` 继续作为薄入口。

验收重点：命令行参数、输出目录、manifest、日志兼容。

## 每次迁移的硬性验收

每个搬迁 PR 都应至少满足：

- 单元测试通过，或说明缺失依赖/数据导致的限制。
- 关键 import 兼容：旧路径要么仍可导入，要么在 release note 中明确破坏性变更。
- 对 admission/paper 输出有影响的迁移必须对比 manifest/hash 或固定 fixture。
- 不在同一 PR 里同时改目录结构和业务算法。
- 不提交本地数据、运行状态、凭证或生成缓存。

## 当前优先级判断

后续维护以“核心接口冻结、扩展项目演进”为原则。`market_data/`、`refresh/`、`reporting/` 保留稳定边界；具体策略、数据源、策略卡、roster、regime policy 和研究 artifact 只在 `extensions/` 中新增版本。需要改变核心接口时，必须先升级 contracts/plugin API，再迁移扩展，不能在策略迭代中顺手修改核心语义。
