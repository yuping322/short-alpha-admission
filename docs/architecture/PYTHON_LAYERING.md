# Python 代码分层整理建议

> 文档状态：当前代码整理建议。它不改变既有 schema、策略结论或运行口径，只约束后续 Python 模块迁移的方向和验收方式。

## 结论

建议做分层，但不要一次性大搬家。当前代码已经有 `market_data/`、`refresh/`、`reporting/`、`strategies/` 等局部包，说明项目在自然长出边界；真正乱的是仍有一批横切模块平铺在 `src/short_alpha_admission/` 根目录，导致 admission、paper、review、activation、execution、data contract 的职责容易互相引用。

推荐采用“先定边界、再薄迁移、最后清理兼容入口”的节奏：

1. 先把新代码按层落位，旧模块保持可导入。
2. 每次只移动一个职责簇，并保留兼容 re-export 或轻量 wrapper。
3. 每次迁移前后跑相同 golden/manifest/hash 测试，确保结果不变。
4. 等入口和测试都迁完，再删除旧平铺模块。

## 推荐层次

```text
src/short_alpha_admission/
  domain/          # 纯业务对象：策略、信号、成交、持仓、评审结果；不得读文件或调外部服务
  data/            # 数据目录、schema release、PIT 校验、数据加载；不得做策略打分
  market_data/     # 当前已存在：可替换行情 provider 与本地 Tushare 契约
  strategies/      # 当前已存在：正式策略实现，只产出统一 signal，不负责组合准入结论
  execution/       # 成交、成本、可交易性、容量、tranche accounting
  review/          # 单策略评审、gate、重叠、归因、组合边际贡献、decision
  regime/          # 市场状态特征、分类、快照回放
  activation/      # 参数档案、启停策略、每日 plan 和 monitor
  refresh/         # 当前已存在：数据刷新、校验和发布编排
  reporting/       # 当前已存在：只读报告构建、渲染、本地批注服务
  integrations/    # 当前已存在：第三方/旧系统桥接，避免外部依赖散落
  orchestration/   # runner 编排层：串起 data -> strategy -> execution -> review -> artifacts
  cli.py           # 只解析命令和调用 orchestration，不放业务逻辑
```

## 依赖方向

分层最重要的是依赖方向，而不是目录名字：

```text
cli / run_*.py
  -> orchestration
    -> activation / review / execution / strategies / refresh / reporting
      -> data / market_data / domain / config / paths / schema
        -> Python 标准库和第三方基础库
```

约束：

- `domain/` 不依赖 pandas 以外的重型 I/O 语义；理想情况下只放 dataclass、enum、协议和纯校验。
- `strategies/` 可以依赖 `data/` 读取输入，但不能直接写 admission artifacts。
- `execution/` 只处理价格、成本、成交、持仓和 PnL，不读取策略卡决策状态。
- `review/` 读取 execution/accounting 结果并输出评审，不回写策略信号。
- `activation/` 消费已批准 profile、regime snapshot 和 review 状态，不重新计算历史回测。
- `reporting/` 只读 immutable run，不改变源 run。
- `integrations/` 是唯一允许接触外部 legacy API 的区域。

## 建议迁移批次

### 第 0 批：只加边界，不搬代码

- 新增本文件并把它作为后续迁移的检查清单。
- 在 PR 描述里说明哪些旧模块属于哪个目标层。
- 不改变任何 import，因此风险最低。

### 第 1 批：抽纯模型和常量

候选迁移：

- `spec.py`、`schema.py` 中的纯契约对象进入 `domain/` 或保留 schema 门面。
- `decision.py` 中的 decision enum/结果对象进入 `domain/review.py`，旧文件 re-export。
- `config.py`、`paths.py` 保持根部稳定基础设施，不急着搬。

验收重点：import 路径兼容、schema fixture 不变。

### 第 2 批：拆 review 职责簇

候选迁移：

- `review.py`、`review_gate.py`、`review_overlap.py`、`review_execution.py`、`review_combination.py`、`review_disposition.py`、`review_health.py`、`review_lhb.py`、`review_periods.py`、`review_style.py` 逐步进入 `review/` 包。
- 根目录旧文件保留 thin wrapper，直到 CLI、runner、测试全部改完。

验收重点：review packet、manifest hash、decision 输出字段不变。

### 第 3 批：拆 execution/accounting 职责簇

候选迁移：

- `execution.py`、`accounting.py`、`risk.py`、`allocation.py` 进入 `execution/` 或 `activation/` 的明确子模块。
- 明确“模拟成交/PnL”和“真实启停/分配”边界，避免 paper 和 activation 互相污染。

验收重点：daily pnl、holding、tranche 账本、成本敏感性结果不变。

### 第 4 批：拆 orchestration

候选迁移：

- `runner.py`、`runner_integration.py`、`paper.py`、`paper_book.py`、`paper_ext.py`、`paper_report.py`、`data_release.py` 中的流程编排进入 `orchestration/`。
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

可以搞，但应该先从 review 和 execution 两条最拥挤、最容易被误用的职责线开始。`market_data/`、`refresh/`、`reporting/`、`strategies/` 已经有包边界，短期不必重拆；根目录中的 `review_*`、`paper_*`、`runner*`、`execution.py`、`accounting.py` 才是收益最高的整理对象。
