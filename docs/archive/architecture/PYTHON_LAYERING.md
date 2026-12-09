> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# Python 代码分层整理建议

> 文档状态：当前实现的分层与维护约束（2026-08-10）。本轮目录迁移已经完成；本文不再作为待执行的搬迁清单，而是约束稳定核心与扩展项目的后续依赖方向。

> 2026-08-10 架构更新：最终结构拆成“稳定核心项目 + 根目录 `extensions/` 高频扩展项目”。三阶段状态、双项目布局、插件协议和模块归属以 [THREE_STAGE_ARCHITECTURE.md](THREE_STAGE_ARCHITECTURE.md) 为准。

## 结论

当前代码已经按职责拆成稳定核心包，并把高频变化内容移到 `extensions/`。旧的平铺模块和资源软链接已经删除，仓库只保留规范路径。

当前采用“核心冻结、扩展演进、单一规范入口”的方式维护：

1. 新代码按稳定核心包或 `extensions/` 扩展项目落位，旧模块不再提供兼容导入。
2. 新增策略、数据源、策略卡、profile 和资源只修改 `extensions/`。
3. 核心接口的修改必须先升级 contracts/plugin API，并跑 golden/manifest/hash 回归。
4. 不得重新创建根目录资源软链接或平铺 re-export 模块。

新增策略、Strategy Card、profile、具体数据源和外部 bridge 的目标位置统一为根目录 `extensions/` 独立项目。完成扩展协议迁移后，日常增加这些内容不得修改 `src/short_alpha_admission/` 稳定核心。

## 推荐层次

```text
src/short_alpha_admission/
  contracts/       # 稳定业务对象、schema 和扩展协议；不得读文件或调外部服务
  data/            # 数据目录、schema release、PIT 校验、数据加载；不得做策略打分
  market_data/     # 稳定标准数据集与 provider 协议；具体来源迁往 extensions
  plugins/         # 稳定扩展发现、注册、兼容性校验和版本冻结
  control/         # 稳定 allocation 控制；具体 policy 位于 extensions
  execution/       # 成交、成本、可交易性、容量、tranche accounting
  review/          # 单策略评审、gate、重叠、归因、组合边际贡献、decision
  similarity/      # 目标：alpha source 相似性、family 和冗余分类；当前尚未建立
  portfolio/       # 目标：股票层约束优化、目标持仓和账户级风险；当前尚未建立
  paper/           # paper book、状态和证据协议；复用通用 execution/accounting
  artifacts/       # hash、manifest、原子发布和 baseline
  refresh/         # 当前已存在：数据刷新、校验和发布编排
  reporting/       # 当前已存在：只读报告构建、渲染、本地批注服务
  entry/           # CLI 之外的稳定 Python 入口
  workflows/       # 内部编排层：串起 preflight -> run -> review
  cli.py           # 只分派命令，不放业务逻辑
  commands/        # CLI 薄适配层；分别调用 workflow 或扩展刷新适配器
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
cli / commands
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
- 扩展项目的 `integrations/` 是唯一允许接触外部系统 API 的区域。
- 稳定核心业务实现不得直接 import `short_alpha_admission_extensions`；只能通过 entry points 和公开 plugin API 发现扩展。

## 已完成迁移与当前边界

### 已完成的迁移

- 纯契约已进入 `contracts/`，配置、数据、执行、review、paper、artifacts 和 workflow 已进入对应包。
- 具体策略、LocalTushare、Tushare/Akshare refresh adapter、研究模型和外部 bridge 已进入 `extensions/`。
- 根目录 `config/`、`strategy_cards/` 和核心包中的平铺兼容模块已经删除。

### 规范路径约束

仓库内部调用、测试和运维脚本必须直接使用分层包和扩展资源的规范路径。旧 import 或根目录资源路径出现时，视为结构回归并应在同一变更中修复。

### 历史迁移批次（记录）

已迁移：

- `spec.py`、`schema.py` 中的纯契约对象进入 `contracts/`，旧门面已删除。
- `decision.py` 中的计算逻辑进入 `review/decision.py`，旧 namespace 已删除。
- 配置和路径实现分别固定在 `config/` 与 `infrastructure/paths.py`。

验收重点：规范 import 路径唯一、schema fixture 不变；旧 import 不保留转发层。

### 扩展边界验收

- 核心提供稳定 `StrategyPlugin`、`DataSourcePlugin` 协议和 entry point 发现机制；
- `extensions/` 是独立 Python 项目，新增策略/数据源只修改扩展项目；
- registry 会把扩展 distribution、版本、API 版本和源码 hash 写入运行 manifest；
- 核心 runner、provider factory 和 refresh orchestrator 不再手工维护具体策略/厂商类名。

验收重点：核心业务模块只通过插件 API 加载扩展、profile allow-list 生效、旧运行结果不变。

### 第 2 批：拆 review 职责簇（已完成）

已迁移：

- `review.py`、`review_gate.py`、`review_overlap.py`、`review_execution.py`、`review_combination.py`、`review_disposition.py`、`review_health.py`、`review_lhb.py`、`review_periods.py`、`review_style.py` 逐步进入 `review/` 包。
- 根目录旧文件已在 CLI、runner 和测试切换后删除。

验收重点：review packet、manifest hash、decision 输出字段不变。

### 第 3 批：拆 execution/accounting 职责簇（已完成）

已迁移：

- `execution.py`、`accounting.py`、`risk.py` 进入 `execution/`，`allocation.py` 进入 `control/`。
- 明确“模拟成交/PnL”和“真实启停/分配”边界，避免 paper 和 activation 互相污染。

验收重点：daily pnl、holding、tranche 账本、成本敏感性结果不变。

### 第 4 批：拆 workflows（已完成）

已迁移：

- `runner.py`、`runner_integration.py`、`paper.py`、`paper_book.py`、`paper_ext.py`、`paper_report.py`、`data_release.py` 中的流程编排进入 `workflows/`。
- `commands/` 和扩展项目的 `commands/` 继续作为薄入口；仓库不再保留根目录
  `run_*.py` 兼容脚本。

验收重点：命令行参数、输出目录、manifest、日志兼容。

## 每次迁移的硬性验收

每个搬迁 PR 都应至少满足：

- 单元测试通过，或说明缺失依赖/数据导致的限制。
- 规范 import 唯一：旧路径不得通过转发模块继续导入，破坏性变更写入 release note。
- 对 admission/paper 输出有影响的迁移必须对比 manifest/hash 或固定 fixture。
- 不在同一 PR 里同时改目录结构和业务算法。
- 不提交本地数据、运行状态、凭证或生成缓存。

## 当前优先级判断

后续维护以“核心接口冻结、扩展项目演进”为原则。`market_data/`、`refresh/`、`reporting/` 保留稳定边界；具体策略、数据源、策略卡、roster、regime policy 和研究 artifact 只在 `extensions/` 中新增版本。需要改变核心接口时，必须先升级 contracts/plugin API，再迁移扩展，不能在策略迭代中顺手修改核心语义。
