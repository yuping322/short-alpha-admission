> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# Factor Portfolio Engine：框架与组件技术设计

## 文档状态

| 项目 | 内容 |
|---|---|
| 文档性质 | `factor-portfolio-engine` 工程实现设计 |
| 上位规格 | `PORTFOLIO_ENGINE_ULTIMATE_TECHNICAL_SPEC.md` |
| 文档版本 | `1.0` |
| 日期 | 2026-09-02 |
| 实施状态 | 设计基线；目标项目尚未创建 |
| 首版范围 | A 股日频、Paper-only、离线文件合同、单进程模块化应用 |

本文回答三个工程问题：

1. 核心能力、技术组件和业务功能如何分层；
2. 哪些属于完成后冻结的稳定框架，哪些必须通过扩展点持续演进；
3. 对外接口、内部接口、依赖方向和运行流程如何保持简洁清晰。

本文不重新讨论投资理论和准入阈值。收益、风险、角色和治理原则以上位规格为准。

---

## 1. 设计结论

### 1.1 架构形态

首版采用：

> 单进程模块化内核 + 六边形端口 + 显式运行流水线 + 版本化文件合同。

不采用微服务。当前主要复杂性来自数据语义、模型版本、约束和审计，而不是网络吞吐。过早拆成服务只会增加一致性、部署和 replay 成本。

### 1.2 稳定与变化的边界

系统分成三类：

| 类别 | 变化策略 | 内容 |
|---|---|---|
| 稳定框架 Kernel | v1 冻结；业务需求不得直接修改 | 合同、运行图、上下文、状态机、插件 SPI、审计协议、产物与 replay |
| 可扩展业务组件 Business Packs | 按版本增加或替换 | 角色评价、收益模型、风险模型、优化模式、成本、压力、约束、归因 |
| 基础设施适配器 Adapters | 可替换，不影响领域语义 | SAA/analysis_v2 文件适配、Parquet/JSON、求解器、日志、存储 |

“框架完成后不变”在工程上定义为：

- 稳定 Kernel 的公共类型和 SPI 在 `1.x` 内只做向后兼容增加；
- 新业务需求只能通过 Business Pack、Policy 或 Adapter 实现；
- Bug、安全和数值正确性修复允许修改实现，但不得改变既有合同语义；
- 必须破坏兼容时发布新的 Major 版本，并提供双读、迁移和 replay 方案。

### 1.3 两种业务模式

```text
STRATEGY_BUDGET  优化策略版本和静态策略预算
STOCK_TARGET     优化股票目标权重和交易
```

两种模式共享同一个 Kernel，但由不同 Business Pack 提供决策组件。同一次运行只能选择一个模式。

### 1.4 对外接口原则

对外只提供四个稳定用例：

```text
validate
optimize
replay
attribute
```

外部调用者不接触风险模型对象、求解器变量、内部 DataFrame 或插件实例，只读写稳定 DTO 和不可变 Run Bundle。

---

## 2. 业务能力分层

### 2.1 业务能力地图

```mermaid
flowchart LR
    A[策略与研究输入] --> B[输入准入]
    B --> C[角色资格]
    C --> D[收益与风险建模]
    D --> E[组合决策]
    E --> F[独立审计]
    F --> G[Portfolio Release]
    G --> H[Paper 执行]
    H --> I[实现归因]
    I --> J[监控与再审]

    subgraph Upstream[上游]
      A
    end

    subgraph FPE[FPE 业务能力]
      B
      C
      D
      E
      F
      G
      I
      J
    end

    subgraph SAA[short-alpha-admission]
      H
    end
```

### 2.2 能力分层

| 业务层 | 核心问题 | 主要输入 | 主要输出 |
|---|---|---|---|
| 输入准入 | 输入是否完整、PIT、可重放 | Strategy/Alpha/Factor/Portfolio 快照 | ValidatedInputSet |
| 角色资格 | 策略有资格以什么作用进入组合 | 策略证据、参考组合、Policy | RoleEvidence |
| 收益建模 | 预计赚什么钱，置信度多少 | Alpha、因子、策略收益 | ExpectedReturnSnapshot |
| 风险建模 | 承担什么风险 | 暴露、收益、持仓 | RiskSnapshot |
| 组合决策 | 风险预算如何分配 | 收益、风险、成本、约束 | CandidateSolution |
| 独立审计 | 解是否合法、稳定 | CandidateSolution 和原始输入 | AuditReport |
| 发布 | 如何形成不可变决策 | 审计通过解、manifest | PortfolioRelease |
| 归因 | 预期与实现差在哪里 | Release、Paper feedback | AttributionReport |
| 监控 | 是否漂移或需要再审 | 历史 run、反馈、阈值 | HealthReport |

### 2.3 不属于 FPE 的业务能力

- 因子发现和大规模研究；
- 原始行情下载；
- 策略准入终审和人工签字；
- Broker 实盘订单生命周期；
- Paper 资金会计；
- 根据短期 PnL 在线训练或自动改风险预算。

---

## 3. 技术分层

### 3.1 总体组件图

```mermaid
flowchart TB
    EXT[External Callers<br/>CLI / Python / Scheduler / SAA]

    subgraph API[Interface Layer]
      CLI[CLI]
      FACADE[Engine Facade]
      FILEAPI[Run Bundle File API]
    end

    subgraph APP[Application Layer]
      VALIDATE[Validate Use Case]
      OPTIMIZE[Optimize Use Case]
      REPLAY[Replay Use Case]
      ATTRIBUTE[Attribute Use Case]
    end

    subgraph KERNEL[Stable Framework Kernel]
      CONTRACTS[Contracts and Value Objects]
      CONTEXT[Run Context]
      GRAPH[Pipeline Graph]
      REGISTRY[Capability Registry]
      POLICY[Policy Compiler]
      STATUS[Status and Error Model]
      ARTIFACT[Artifact and Replay Protocol]
      AUDITPROTO[Audit Protocol]
    end

    subgraph PACKS[Versioned Business Packs]
      ROLE[Role Qualification]
      RETURN[Expected Return]
      RISK[Risk Model]
      DECISION[Decision Model]
      CONSTRAINT[Constraints]
      COST[Cost and Capacity]
      STRESS[Stress]
      ATTR[Attribution]
    end

    subgraph ADAPTERS[Infrastructure Adapters]
      SAAAD[SAA Adapter]
      ANALYSIS[analysis_v2 Adapter]
      STORE[Parquet/JSON Run Store]
      SOLVER[CVXPY / Solver Adapter]
      CLOCK[Clock / Hash / Logging]
    end

    EXT --> API
    API --> APP
    APP --> KERNEL
    APP --> PACKS
    PACKS --> KERNEL
    ADAPTERS --> KERNEL
    APP --> ADAPTERS
```

### 3.2 依赖规则

只允许以下依赖方向：

```text
Interface -> Application -> Kernel
Application -> Business Pack -> Kernel
Application -> Adapter -> Kernel Ports
```

禁止：

- Kernel 导入 Business Pack；
- Kernel 导入 SAA、analysis_v2、CVXPY、Pandas 或供应商 SDK；
- Business Pack 直接写文件或调用外部项目；
- Adapter 包含投资决策规则；
- 插件之间直接调用具体实现；
- CLI 绕过 Application Use Case 直接调用求解器。

### 3.3 数据对象边界

跨层对象必须是冻结 DTO/Value Object：

```text
RunRequest
ValidatedInputSet
RoleEvidenceSet
ExpectedReturnSnapshot
RiskSnapshot
CompiledPolicy
OptimizationProblem
CandidateSolution
AuditReport
PortfolioRelease
RealizedFeedback
AttributionReport
```

DataFrame、CVXPY Expression 和求解器对象不得穿过公开边界。

---

## 4. 稳定框架 Kernel

### 4.1 Kernel 的职责

Kernel 只负责运行和一致性，不包含某个具体投资模型。

```mermaid
flowchart LR
    RR[RunRequest] --> PC[Policy Compiler]
    RR --> RC[Run Context]
    PC --> PG[Pipeline Graph]
    CR[Capability Registry] --> PG
    PG --> ST[Stage Executor]
    ST --> AR[Artifact Recorder]
    ST --> SM[Status Machine]
    AR --> RP[Replay Protocol]
    SM --> PR[Publish Gate]
```

### 4.2 Kernel 组件

#### `contracts`

定义稳定的不可变类型、Schema 版本、时间和单位语义。合同对象必须可序列化、可哈希、可进行 Major/Minor 兼容检查。

#### `run_context`

每次运行唯一上下文：

```python
@dataclass(frozen=True)
class RunContext:
    run_id: str
    decision_at: datetime
    known_at_cutoff: datetime
    mode: DecisionLevel
    policy_id: str
    seed: int
    workspace: ArtifactNamespace
```

禁止从全局变量、当前目录或系统时间隐式获取上述信息。

#### `pipeline_graph`

把能力组件编译成有向无环图，负责：

- 输入/输出类型匹配；
- 阶段顺序；
- 必需能力是否存在；
- 失败传播；
- 阶段产物记录；
- 确定性 replay。

图结构由 Kernel 固定，节点实现由 Business Pack 提供。

#### `capability_registry`

按稳定的 `CapabilityId` 解析实现。注册表在运行开始时冻结，运行中不得热替换。

#### `policy_compiler`

把外部 YAML Policy 编译成强类型 `CompiledPolicy`，完成默认值展开、单位转换、范围检查、模式兼容和插件配置校验。

#### `status_model`

统一表达成功、降级和失败：

```text
OPTIMAL / SOFT_RELAXED / ANCHOR_FALLBACK / CASH_FALLBACK
DATA_BLOCKED / MODEL_BLOCKED / INFEASIBLE
SOLVER_FAILED / AUDIT_FAILED / NO_DECISION
```

#### `artifact_protocol`

规定阶段输入输出、哈希、manifest、原子发布和 replay。业务组件只能返回对象，不能自行选择文件路径。

#### `audit_protocol`

定义发布前必须完成的独立验证集合。Business Pack 可以增加审计项，但不能删除 Kernel 要求的完整性和硬约束审计。

### 4.3 Kernel 永久不包含的内容

- Alpha 估计公式；
- 风险协方差算法；
- Hedge/Timing 阈值；
- 具体行业和风格因子；
- 目标函数参数；
- 供应商字段映射；
- CVXPY 表达式；
- SAA profile 字段拼接规则。

---

## 5. 可扩展业务组件框架

### 5.1 扩展模型

每类变化能力通过一个 Port 和一个或多个版本化实现扩展。

| 扩展点 | 稳定 Port | 示例实现 |
|---|---|---|
| 输入读取 | `InputAdapter` | SAA RunBundle、analysis_v2 evidence |
| 角色资格 | `RoleEvaluator` | Return、Protection、Diversification、Execution |
| 收益模型 | `ExpectedReturnModel` | Bootstrap LCB、Bayesian shrinkage、factor premia |
| 风险模型 | `RiskModelBuilder` | Strategy covariance、B/F/D factor risk |
| 成本容量 | `CostModel` | Linear cost、piecewise impact、borrow cost |
| 压力情景 | `StressModel` | Style reversal、liquidity shock、correlation shock |
| 约束 | `ConstraintProvider` | Long-only、index enhance、role/family limits |
| 决策 | `DecisionModel` | Strategy Budget、Stock Target |
| 求解器 | `SolverAdapter` | OSQP、Clarabel、商业求解器 |
| 独立审计 | `SolutionAuditor` | Risk、constraints、time/hash、sensitivity |
| 归因 | `AttributionModel` | Expected/realized/deviation |
| 输出 | `OutputAdapter` | Portfolio Release、SAA profile |

### 5.2 插件清单

每个扩展实现提供静态 manifest：

```yaml
plugin_id: fpe.risk.strategy_covariance
plugin_version: 1.2.0
spi_version: 1.0
capability: RISK_MODEL
supported_modes: [STRATEGY_BUDGET]
input_contracts:
  - ValidatedInputSet/1.0
output_contract: RiskSnapshot/1.0
config_schema: strategy_covariance_policy/1.0
deterministic: true
owner: portfolio-platform
```

插件必须显式注册。禁止扫描任意目录、执行配置中给出的 Python 路径，或在运行中下载代码。

### 5.3 版本解析

Policy 引用精确插件版本或批准的兼容范围：

```yaml
components:
  risk_model:
    plugin_id: fpe.risk.strategy_covariance
    version: 1.2.0
    config: {}
```

解析规则：

1. 找不到精确实现则 `MODEL_BLOCKED`；
2. SPI Major 不匹配则拒绝；
3. 不允许静默降级到默认插件；
4. 最终解析结果和代码哈希进入 manifest；
5. replay 必须解析到同一实现和配置。

### 5.4 扩展组件的限制

Business Pack 不得：

- 直接写 Artifact Store；
- 修改 RunContext；
- 访问未声明输入；
- 捕获异常后返回伪成功；
- 自行改变硬约束；
- 在 `decision_at` 之后读取数据；
- 在运行中搜索参数或切换模型。

---

## 6. 对外接口设计

### 6.1 Python Facade

唯一稳定入口：

```python
class PortfolioEngine(Protocol):
    def validate(self, request: RunRequest) -> ValidationReport: ...
    def optimize(self, request: RunRequest) -> RunResult: ...
    def replay(self, request: ReplayRequest) -> ReplayReport: ...
    def attribute(self, request: AttributionRequest) -> AttributionReport: ...
```

```python
@dataclass(frozen=True)
class RunRequest:
    run_spec_uri: str
    expected_policy_sha256: str | None = None
    publish: bool = True

@dataclass(frozen=True)
class RunResult:
    run_id: str
    status: RunStatus
    portfolio_release_uri: str | None
    manifest_uri: str
    diagnostics_uri: str
```

Facade 只接受 URI 和稳定 DTO，避免调用者与本地路径、DataFrame 或内部类耦合。

### 6.2 CLI

首版只暴露：

```text
fpe validate --run-spec RUN_SPEC
fpe optimize --run-spec RUN_SPEC
fpe replay --run-id RUN_ID
fpe attribute --release RELEASE --feedback FEEDBACK
```

诊断型子命令可存在，但不属于稳定自动化接口：

```text
fpe inspect manifest ...
fpe inspect policy ...
fpe inspect capabilities ...
```

CLI 输出一行机器可读 JSON 到 stdout；详细日志写 stderr；退出码稳定。

### 6.3 文件接口

外部系统通过一个 `RunSpec` 指向输入：

```yaml
schema_version: run_spec/1.0
run_id: fpe_20260902_001
decision_at: 2026-09-02T15:30:00+08:00
known_at_cutoff: 2026-09-02T15:00:00+08:00
decision_level: STRATEGY_BUDGET
policy:
  uri: file:///approved/policies/strategy_budget_v1.yaml
  sha256: abc
inputs:
  strategy_releases:
    uri: file:///frozen/releases/manifest.json
    sha256: def
publish_root: file:///fpe/runs
```

输出只暴露不可变 Run Bundle 和 Portfolio Release，不暴露中间临时目录。

### 6.4 HTTP API

首版不实现。未来若增加 HTTP，只允许包装相同 Facade：

```text
POST /v1/validations
POST /v1/runs
GET  /v1/runs/{run_id}
POST /v1/replays
POST /v1/attributions
```

HTTP 请求仍提交 RunSpec URI 和哈希，不上传无法审计的任意对象。

---

## 7. 内部组件接口

### 7.1 接口设计规则

1. Port 定义在 Kernel，Implementation 定义在 Business Pack 或 Adapter。
2. 每个 Port 单一职责，只接受不可变 DTO。
3. 返回值必须包含状态和诊断，不使用 `None` 表示业务失败。
4. 组件不得读取未通过参数传入的全局上下文。
5. 数值数组必须携带轴标签、单位和 as-of，不能只传裸 `ndarray`。
6. 数据量较大的矩阵可以使用只读 Arrow/Numpy view，但其 schema 由合同定义。
7. 组件异常只表示程序缺陷或基础设施故障；可预期业务失败使用强类型结果。

### 7.2 输入端口

```python
class InputAdapter(Protocol):
    capability_id: CapabilityId

    def load(
        self,
        source: InputReference,
        context: RunContext,
    ) -> InputLoadResult: ...
```

```python
@dataclass(frozen=True)
class InputLoadResult:
    status: InputStatus
    snapshots: tuple[Snapshot, ...]
    diagnostics: tuple[Diagnostic, ...]
    observed_hashes: Mapping[str, str]
```

Input Adapter 只做格式转换和来源校验，不做收益筛选、风险判断或优化。

### 7.3 输入验证端口

```python
class InputValidator(Protocol):
    def validate(
        self,
        inputs: RawInputSet,
        policy: CompiledPolicy,
        context: RunContext,
    ) -> InputValidationResult: ...
```

验证内容包括 schema、哈希、时间、PIT、单位、轴标签、重复键、缺失率、universe 和依赖完整性。

### 7.4 角色评价端口

```python
class RoleEvaluator(Protocol):
    role: EconomicFunction

    def evaluate(
        self,
        strategy: StrategyRelease,
        references: ReferencePortfolioSet,
        policy: RolePolicy,
        context: RunContext,
    ) -> RoleEvaluationResult: ...
```

每个角色单独实现，最终由 `RoleQualificationService` 合并：

```python
class RoleQualificationService:
    def qualify(
        self,
        strategies: StrategyReleaseSet,
        evaluators: Mapping[EconomicFunction, RoleEvaluator],
        policy: RoleQualificationPolicy,
    ) -> RoleEvidenceSet: ...
```

### 7.5 预期收益端口

```python
class ExpectedReturnModel(Protocol):
    def build(
        self,
        inputs: ValidatedInputSet,
        role_evidence: RoleEvidenceSet,
        policy: ExpectedReturnPolicy,
        context: RunContext,
    ) -> ExpectedReturnResult: ...
```

输出必须拆分 core premium、tactical factor、specific alpha、持续性费用和不确定性折扣。

### 7.6 风险端口

```python
class RiskModelBuilder(Protocol):
    def build(
        self,
        inputs: ValidatedInputSet,
        policy: RiskPolicy,
        context: RunContext,
    ) -> RiskModelResult: ...
```

```python
@dataclass(frozen=True)
class RiskSnapshot:
    as_of: datetime
    axis: LabeledAxis
    covariance: LabeledSymmetricMatrix
    factor_model: FactorRiskDecomposition | None
    diagnostics: RiskDiagnostics
    content_sha256: str
```

### 7.7 成本和容量端口

```python
class CostModel(Protocol):
    def estimate(
        self,
        proposed_change: DecisionVector,
        portfolio: PortfolioState,
        market: MarketSnapshot,
        policy: CostPolicy,
    ) -> CostEstimate: ...
```

```python
class CapacityModel(Protocol):
    def evaluate(
        self,
        target: DecisionVector,
        market: MarketSnapshot,
        policy: CapacityPolicy,
    ) -> CapacityAssessment: ...
```

成本模型提供可用于优化的凸表达规格和用于独立审计的数值重算方法。两者必须共享参数，但不能共享同一段计算代码。

### 7.8 压力端口

```python
class StressModel(Protocol):
    def scenarios(
        self,
        inputs: ValidatedInputSet,
        risk: RiskSnapshot,
        policy: StressPolicy,
    ) -> StressScenarioSet: ...

    def evaluate(
        self,
        target: DecisionVector,
        scenarios: StressScenarioSet,
    ) -> StressReport: ...
```

情景生成和持仓评价分开，确保同一冻结情景可用于候选比较和解后审计。

### 7.9 约束端口

```python
class ConstraintProvider(Protocol):
    def compile(
        self,
        inputs: OptimizationInputs,
        policy: ConstraintPolicy,
        context: RunContext,
    ) -> ConstraintSet: ...
```

```python
@dataclass(frozen=True)
class ConstraintSpec:
    constraint_id: str
    kind: ConstraintKind
    hardness: Hardness
    normal_bound: Bound
    maximum_relaxed_bound: Bound | None
    relaxation_priority: int | None
    approval_scope: str
```

具体实现可以增加约束，但所有约束最终必须编译成 Kernel 可审计的 `ConstraintSpec`。

### 7.10 决策模型端口

```python
class DecisionModel(Protocol):
    decision_level: DecisionLevel

    def formulate(
        self,
        inputs: OptimizationInputs,
        constraints: ConstraintSet,
        policy: DecisionPolicy,
        context: RunContext,
    ) -> ProblemFormulationResult: ...
```

`StrategyBudgetDecisionModel` 和 `StockTargetDecisionModel` 是两个独立实现。Decision Model 负责构造标准问题，不负责选择具体求解器或发布结果。

### 7.11 求解器端口

```python
class SolverAdapter(Protocol):
    def solve(
        self,
        problem: OptimizationProblem,
        settings: SolverSettings,
        context: RunContext,
    ) -> SolverResult: ...
```

`SolverResult` 必须保存原始状态、迭代数、容差、原始/对偶残差、目标值、耗时和解向量，不能把求解器的字符串状态直接当成业务成功。

### 7.12 审计端口

```python
class SolutionAuditor(Protocol):
    audit_id: str

    def audit(
        self,
        solution: CandidateSolution,
        inputs: ValidatedInputSet,
        policy: CompiledPolicy,
        context: RunContext,
    ) -> AuditFindingSet: ...
```

```python
class AuditCoordinator:
    def run_all(
        self,
        required: tuple[SolutionAuditor, ...],
        solution: CandidateSolution,
        inputs: ValidatedInputSet,
        policy: CompiledPolicy,
    ) -> AuditReport: ...
```

任何 `BLOCK` finding 都阻止发布。审计器不得调用 Decision Model 的内部计算函数。

### 7.13 发布和输出端口

```python
class ReleasePublisher(Protocol):
    def publish(
        self,
        draft: PortfolioReleaseDraft,
        audit: AuditReport,
        context: RunContext,
    ) -> PublishResult: ...
```

```python
class OutputAdapter(Protocol):
    def export(
        self,
        release: PortfolioRelease,
        destination: OutputReference,
        context: RunContext,
    ) -> ExportResult: ...
```

Publisher 负责原子、不可变发布；Output Adapter 只生成派生兼容格式。兼容格式失败不能修改已经发布的 Portfolio Release。

### 7.14 归因端口

```python
class AttributionModel(Protocol):
    def attribute(
        self,
        release: PortfolioRelease,
        feedback: RealizedFeedback,
        policy: AttributionPolicy,
        context: RunContext,
    ) -> AttributionReport: ...
```

---

## 8. 运行流水线

### 8.1 固定阶段图

```mermaid
flowchart LR
    S0[Resolve RunSpec] --> S1[Load Inputs]
    S1 --> S2[Validate Inputs]
    S2 --> S3[Resolve Capabilities]
    S3 --> S4[Qualify Roles]
    S4 --> S5[Build Expected Returns]
    S4 --> S6[Build Risk]
    S5 --> S7[Compile Costs and Constraints]
    S6 --> S7
    S7 --> S8[Formulate Problem]
    S8 --> S9[Solve]
    S9 --> S10[Independent Audit]
    S10 --> S11[Stress and Sensitivity]
    S11 --> S12[Publish Release]
    S12 --> S13[Export Adapters]

    S2 -. blocked .-> FAIL[Publish Failure Receipt]
    S9 -. infeasible .-> FB[Relaxation and Fallback]
    FB --> S10
    S10 -. blocked .-> FAIL
    S11 -. blocked .-> FAIL
```

阶段图属于 Kernel，在 v1 内固定。某模式不需要的阶段返回强类型 `NOT_APPLICABLE` 产物，不允许通过删除节点改变审计链。

### 8.2 阶段事务规则

每个 Stage：

1. 只读取已冻结上游 Artifact；
2. 在临时 namespace 计算；
3. 返回状态、DTO、诊断和内容哈希；
4. Kernel 原子写入阶段 Artifact；
5. Manifest 记录实现、版本、输入和输出；
6. 下游只能读取已提交阶段。

Stage 失败后不得留下可被 replay 误认为成功的输出。

### 8.3 `STRATEGY_BUDGET` 序列

```mermaid
sequenceDiagram
    participant SAA as short-alpha-admission
    participant API as FPE Facade
    participant K as Kernel
    participant B as Strategy Budget Pack
    participant A as Independent Auditors
    participant O as Output Adapter

    SAA->>API: RunSpec + Strategy Release manifest
    API->>K: optimize(request)
    K->>K: validate hashes / PIT / policy
    K->>B: qualify roles and build strategy inputs
    B-->>K: return / covariance / cost / constraints
    K->>B: formulate and solve budget
    B-->>K: CandidateSolution
    K->>A: independent audit
    A-->>K: AuditReport
    K->>K: publish Portfolio Release
    K->>O: export approved base-profile adapter
    O-->>SAA: admission_config/1.1 + receipt candidate
```

### 8.4 `STOCK_TARGET` 序列

```mermaid
sequenceDiagram
    participant U as Research/Data Inputs
    participant API as FPE Facade
    participant K as Kernel
    participant M as Factor/Stock Pack
    participant A as Independent Auditors
    participant SAA as short-alpha-admission

    U->>API: Universe + Alpha + Factor + Portfolio
    API->>K: optimize(request)
    K->>M: build expected returns and B/F/D risk
    M-->>K: labeled model snapshots
    K->>M: allocate factors and formulate stock problem
    M-->>K: CandidateSolution
    K->>A: risk / constraint / stress / sensitivity audit
    A-->>K: AuditReport
    K->>K: publish stock Portfolio Release
    K-->>SAA: target weights + trades + immutable receipt
    SAA->>SAA: independent validation and Paper feasibility
```

### 8.5 Fallback 状态流

```mermaid
stateDiagram-v2
    [*] --> FULL_PROBLEM
    FULL_PROBLEM --> AUDIT: solved
    FULL_PROBLEM --> RELAX_1: infeasible
    RELAX_1 --> AUDIT: solved
    RELAX_1 --> RELAX_2: infeasible
    RELAX_2 --> AUDIT: solved
    RELAX_2 --> ANCHOR: infeasible
    ANCHOR --> AUDIT
    AUDIT --> PUBLISH: pass
    AUDIT --> CASH: block and cash allowed
    AUDIT --> NO_DECISION: block
    CASH --> PUBLISH: pass
    PUBLISH --> [*]
    NO_DECISION --> [*]
```

硬约束在所有状态不变。每次 transition 形成 `relaxation_event`。

---

## 9. Business Pack 设计

### 9.1 Pack 结构

一个 Business Pack 聚合完成某个业务模式所需的默认组件，但不绕过 Registry：

```python
@dataclass(frozen=True)
class BusinessPackManifest:
    pack_id: str
    version: str
    supported_mode: DecisionLevel
    required_capabilities: tuple[CapabilityRequirement, ...]
    default_bindings: Mapping[CapabilityId, PluginReference]
    required_audits: tuple[str, ...]
```

### 9.2 `strategy_budget_v1`

包含：

- 四类经济功能评价器；
- 完整交易日策略收益对齐；
- 稳健预期收益；
- shrinkage covariance；
- 历史/情景 CVaR；
- 成本、容量和权重变化；
- family 外层有限枚举；
- Strategy Budget 凸内层；
- 角色、风险、约束和敏感性审计；
- SAA profile 输出适配器。

### 9.3 `factor_stock_v1`

包含：

- Universe、Alpha、Factor 和 Portfolio 输入；
- core/timing/specific-alpha 收益拆分；
- PIT `B/F/D` 风险模型；
- long-only 和指数增强约束；
- 股票成本、冲击、容量；
- Factor Target；
- Stock Target 凸优化；
- 股票风险和压力独立审计。

### 9.4 Pack 与 Policy

Pack 决定可用能力集合，Policy 决定本次运行选哪个实现和使用什么参数。不得通过复制 Pack 代码创建产品差异；产品差异应由 Policy 表达。

---

## 10. Policy 与配置体系

### 10.1 配置分层

```text
Framework Defaults     只含技术默认，如数值容差和日志格式
Business Pack Defaults 模式默认组件，不含账户风险额度
Approved Policy        风险预算、约束、目标参数和批准组件
RunSpec                本次时间、输入引用、输出位置
```

后层不能覆盖前层禁止覆盖的字段。RunSpec 不允许临时改变硬风险和审批范围。

### 10.2 Policy 编译

```mermaid
flowchart LR
    RAW[Policy YAML] --> SCHEMA[Schema Validation]
    SCHEMA --> RESOLVE[Plugin Resolution]
    RESOLVE --> UNITS[Unit Normalization]
    UNITS --> RULES[Cross-field Rules]
    RULES --> EXPAND[Defaults Expansion]
    EXPAND --> HASH[Canonical Serialization + Hash]
    HASH --> CP[CompiledPolicy]
```

### 10.3 Policy 的不可变性

- 编译后的 Policy 不可修改；
- 默认值必须全部展开后再哈希；
- 数值必须包含单位；
- 环境变量不得直接改变投资参数；
- 任何风险预算变化生成新 Policy ID；
- 运行产物同时保存原始和规范化 Policy。

### 10.4 模式校验

Policy Compiler 必须拒绝：

- Strategy Budget 使用股票专属约束；
- Stock Target 缺少 Universe/Risk/Portfolio；
- Timing 缺少 core/base 和 deviation budget；
- Overlay 缺少 base release；
- Hedge 缺少 reference portfolio 或压力定义；
- soft constraint 缺少最大放松边界；
- 选择不支持当前模式的插件。

---

## 11. 产物、发布与 Replay

### 11.1 Artifact Namespace

```text
runs/{run_id}/
  request/run_spec.yaml
  request/compiled_policy.json
  stages/{stage_id}/
    status.json
    input_refs.json
    output.*
    diagnostics.json
  release/portfolio_release.json
  adapters/
  manifest.json
```

业务语义目录可以通过索引映射到上位规格中的 `input/`、`risk/`、`output/`、`solver/` 和 `review/` 视图，但底层写入统一由 Artifact Store 管理。

### 11.2 原子发布

```mermaid
sequenceDiagram
    participant K as Kernel
    participant T as Temporary Namespace
    participant A as Audit Coordinator
    participant R as Immutable Run Store

    K->>T: write stage artifacts
    K->>A: request final audit
    A-->>K: PASS + audit hash
    K->>T: write release draft and final manifest
    K->>K: verify complete hash graph
    K->>R: atomic publish
    R-->>K: immutable URI
```

禁止覆盖已存在的 `run_id`。重试使用新的 attempt ID；幂等请求通过 request fingerprint 返回既有结果或明确冲突。

### 11.3 Replay

Replay 必须：

1. 读取原 RunSpec、规范化 Policy、插件解析表和输入哈希；
2. 验证所有输入仍可访问且内容一致；
3. 使用相同随机种子、线程设置和求解器版本；
4. 在隔离 namespace 运行；
5. 比较阶段哈希和数值容差；
6. 输出 `EXACT_MATCH`、`NUMERICAL_MATCH` 或 `MISMATCH`；
7. 永不覆盖原运行。

---

## 12. 错误与诊断

### 12.1 错误分层

```text
ContractError       schema、版本、哈希、标签或单位错误
TemporalError       PIT、known-at、mature-at 或区间错误
PolicyError         配置矛盾、未批准或插件不兼容
DataBlocked         数据缺失或质量不足
ModelBlocked        模型无法形成可信快照
Infeasible          约束无可行解
SolverFailure       求解器异常或未收敛
AuditFailure        解后独立复核失败
InfrastructureError 存储、权限或运行环境错误
```

### 12.2 诊断对象

```python
@dataclass(frozen=True)
class Diagnostic:
    code: str
    severity: Severity
    component_id: str
    message: str
    evidence_refs: tuple[str, ...]
    remediation: str | None
```

自动化依赖 `code`，人类阅读 `message`。禁止通过解析自由文本决定回退动作。

### 12.3 Fail-closed

以下情况直接阻止发布：

- 输入哈希或版本不匹配；
- known-at 违规；
- 必需风险数据缺失；
- 硬约束违规；
- 独立审计阻断；
- Release 依赖不存在；
- 插件版本无法精确解析；
- manifest 哈希图不闭合。

---

## 13. 可观测性与运行指标

### 13.1 结构化事件

每个 Stage 至少记录：

```text
run_id / stage_id / component_id / plugin_version
started_at / finished_at / duration_ms
input_hashes / output_hashes
status / diagnostic_codes
row_count / asset_count / strategy_count
```

日志不得成为唯一证据；关键状态必须写入 Artifact。

### 13.2 指标

框架指标：

- stage latency、失败率、fallback 率；
- replay mismatch；
- Artifact 完整率；
- 插件解析失败；
- audit reject rate。

业务指标由 Pack 扩展：

- 风险预测偏差；
- 角色资格漂移；
- 约束命中率；
- 目标与可行持仓偏差；
- 换手、成本、容量和现金；
- 事前与事后收益风险偏差。

### 13.3 敏感信息

日志和 Artifact 禁止记录供应商密钥、Broker 凭证、个人访问令牌或未脱敏账户标识。

---

## 14. 确定性、性能与并发

### 14.1 确定性

- 所有集合排序后进入矩阵；
- 资产、策略和因子轴显式保存；
- 随机种子来自 RunContext；
- BLAS 线程数和求解器参数进入 manifest；
- Canonical JSON 用于哈希；
- 时间统一存 UTC，交易日另存市场时区；
- 浮点比较使用合同定义容差。

### 14.2 并发

同一 `run_id` 只允许一个发布者。不同 run 可以并行，但不得共享可变模型对象或临时目录。

Family 外层枚举、角色评价和压力情景可并行；最终排序、选择和发布必须确定性合并。

### 14.3 性能边界

首版优先正确性和 replay：

- Strategy Budget：数百候选策略；
- Stock Target：数千股票、数十风险因子；
- 单次日频运行允许分钟级；
- 只优化必要稀疏结构；
- 大矩阵通过 Arrow/Parquet 和只读 Numpy 传递；
- 性能优化不得改变合同或绕过审计。

---

## 15. 工程目录与模块所有权

### 15.1 目标目录

```text
factor-portfolio-engine/
  pyproject.toml
  README.md
  src/fpe/
    api/
      facade.py
      requests.py
      results.py
    application/
      validate.py
      optimize.py
      replay.py
      attribute.py
    kernel/
      contracts/
      capabilities/
      pipeline/
      policy/
      status/
      audit/
      artifacts/
      errors.py
      context.py
    packs/
      strategy_budget_v1/
        manifest.py
        roles/
        expected_return/
        risk/
        constraints/
        decision.py
        audits/
      factor_stock_v1/
        manifest.py
        expected_return/
        factor_targets/
        risk/
        constraints/
        decision.py
        audits/
    adapters/
      input/
        short_alpha_v1/
        analysis_v2_v1/
      output/
        short_alpha_profile_v1/
      solver/
        cvxpy_v1/
        osqp_v1/
        clarabel_v1/
      storage/
        local_run_store_v1/
    schemas/
    cli.py
  policies/
    examples/
    fixtures/
  tests/
    contract/
    kernel/
    packs/
    adapters/
    property/
    synthetic/
    golden/
    integration/
```

### 15.2 模块所有权

| 模块 | 允许包含 | 禁止包含 |
|---|---|---|
| `api` | 稳定请求和返回 DTO、Facade | 业务公式、文件解析、求解器 |
| `application` | 用例编排、事务边界 | 模型算法、供应商字段 |
| `kernel` | 稳定合同、SPI、流水线、状态、审计和产物协议 | 具体 Alpha/风险/成本算法 |
| `packs` | 业务模型和模式默认绑定 | 外部项目路径、直接文件写入 |
| `adapters` | 外部格式、存储和求解器转换 | 投资决策、准入阈值 |
| `schemas` | 对外和 SPI Schema | Python 运行逻辑 |

### 15.3 导入规则自动检查

CI 必须使用架构测试保证：

```text
fpe.kernel      不导入 fpe.packs / fpe.adapters / pandas / cvxpy
fpe.packs       不导入具体 adapter
fpe.api         不导入具体 pack 或 solver
fpe.adapters    只能依赖 kernel Port 和公开合同
```

任何跨层例外都必须形成 ADR，不能用局部循环导入解决。

---

## 16. 与 `short-alpha-admission` 的适配设计

### 16.1 当前兼容接口

```mermaid
flowchart LR
    RUN[Existing SAA RunBundle] --> IA[SAA Input Adapter]
    IA --> FPE[FPE STRATEGY_BUDGET]
    FPE --> PR[Portfolio Release]
    PR --> OA[SAA Profile Output Adapter]
    BASE[Approved Base Profile] --> OA
    OA --> YAML[admission_config/1.1]
    YAML --> CURRENT[Current SAA CLI]
```

Output Adapter 必须：

1. 读取已批准 `base_profile`；
2. 校验 profile schema 和模板哈希；
3. 原样保留 periods、execution、portfolio、evaluation、data 和 outputs；
4. 只更新 run、strategies 和 optimizer provenance；
5. ACTIVE allocation 总和不超过 1；
6. SHADOW allocation 为 0；
7. 校验 strategy version、family 和 card cap；
8. 输出候选审批文件，不输出最终人工审批；
9. 记录 Portfolio Release 和 adapter 版本哈希。

### 16.2 正式 Release 接口

目标状态：

```mermaid
flowchart LR
    SAA1[SAA Strategy Release Exporter] --> SR[StrategyRelease/1.0]
    SR --> FPE[FPE]
    FPE --> PR[PortfolioRelease/1.0]
    PR --> SAA2[SAA Release Validator]
    SAA2 --> APPROVAL[Human Approval]
    APPROVAL --> BOOK[New Frozen Paper Book]
    BOOK --> FEEDBACK[RealizedFeedback/1.0]
    FEEDBACK --> FPE
```

SAA Release Validator 校验：

- `trained_through < valid_from`；
- Release、策略卡、插件、参数和数据哈希；
- `decision_level`；
- 策略集合、0 权重候选和 family 互斥；
- 策略与总 allocation 上限；
- optimizer audit status；
- Policy 和审批范围；
- `broker_live_eligible=false`；
- 新 Release 创建新 book，不回写旧 session。

### 16.3 `STRATEGY_BUDGET` 每日执行

```text
Portfolio Release
  -> frozen strategy builders
  -> per-strategy normalized stock targets
  -> apply fixed strategy budgets
  -> aggregate duplicate stocks
  -> attach PIT industry/style/tradability
  -> deterministic portfolio feasibility projection
  -> planned orders -> fills -> holdings -> PnL
```

SAA 必须新增：

```text
target_portfolio.parquet
feasible_portfolio.parquet
risk_projection.csv
effective_strategy_weights.csv
planned_orders.parquet
fills.parquet
holdings.parquet
```

约束后留现金，不无条件重新归一化。

### 16.4 `STOCK_TARGET` 每次调仓执行

SAA 不调用策略 builder，不重做投资优化。它只：

1. 校验股票目标和交易；
2. 用独立代码重算风险；
3. 处理调仓当日新出现的停牌、涨跌停和冻结资产；
4. 只能减少交易、冻结持仓或增加现金；
5. 保存 target、feasible、filled 和 actual 的偏差；
6. 异常时 fail-closed 或回到已批准 anchor。

### 16.5 角色迁移

当前 SAA 的 `Core/Window/Overlay` 不直接扩展为更多互斥枚举。迁移期保留旧字段用于运行兼容，同时新增：

```yaml
role_model_version: role_model/1.0
economic_functions: [RETURN]
implementation_form: STANDALONE
return_sources: [SPECIFIC_ALPHA]
```

映射只用于历史展示，不能用字符串映射自动授予新角色资格。

---

## 17. 测试设计

### 17.1 测试金字塔

```mermaid
flowchart TB
    E2E[少量端到端 Golden Runs]
    INT[合同和 Adapter 集成测试]
    PACK[Business Pack 场景与性质测试]
    KERNEL[大量 Kernel 单元和状态测试]
    KERNEL --> PACK --> INT --> E2E
```

### 17.2 Kernel 合同测试

- RunContext 不可变；
- Policy 默认展开和 Canonical Hash；
- Registry 精确解析和版本拒绝；
- Pipeline DAG 无环、类型匹配和失败传播；
- Stage 原子提交；
- Manifest 哈希闭合；
- 同 run ID 冲突；
- Replay exact/numerical/mismatch；
- Block finding 阻止发布；
- Business Pack 无法删除必需 Audit。

### 17.3 扩展兼容测试套件

所有插件必须通过统一 SPI Contract Test：

```python
def test_plugin_contract(plugin: CapabilityPlugin) -> None:
    assert plugin.manifest.spi_version.startswith("1.")
    assert plugin.is_deterministic_for(fixture_context)
    assert_round_trip(plugin.output_contract)
    assert_no_undeclared_io(plugin)
    assert_typed_failure_results(plugin)
```

一个新插件未通过此套件，Registry 不得在批准 Policy 中解析它。

### 17.4 Business Pack 测试

Strategy Budget 必测：

- 完整交易日日历和零收益语义；
- 角色配对和参考组合；
- family 互斥外层枚举；
- 低相关假象；
- Hedge 保护与 carry；
- 成本、容量和换手；
- 约束冲突和现金；
- 输入扰动稳定性。

Factor Stock 必测：

- PIT 暴露和 forward mature-at；
- `B/F/D` 标签、PSD 和 bias；
- core/timing/specific-alpha 不重复计价；
- 行业、风格、Beta 和 tracking error；
- 停牌、涨跌停和冻结持仓；
- 成本冲击和容量；
- 角点解和输入微扰。

### 17.5 Adapter 测试

- 固定 SAA RunBundle fixture；
- 当前 `admission_config/1.1` 可加载；
- base profile 非目标字段字节级或规范化保持；
- profile/card/version/hash 不匹配 fail-closed；
- formal decision candidate 不被视为批准；
- `STRATEGY_BUDGET` 和 `STOCK_TARGET` 不混用；
- target/feasible/filled/actual 归因闭合。

### 17.6 Golden Run

至少冻结以下 Golden：

```text
strategy_budget_normal
strategy_budget_family_conflict
strategy_budget_anchor_fallback
stock_target_long_only
stock_target_index_enhance
audit_failure_no_publish
replay_exact_match
```

Golden 比较合同字段、状态、哈希图和关键数值容差，不比较包含时间戳的非确定文本日志。

---

## 18. 框架冻结标准

### 18.1 Kernel v1 Freeze Gate

以下全部通过后才能把 Kernel 标记为 `1.0-stable`：

1. 四个 Facade 用例完成并拥有合同测试；
2. RunSpec、RunContext、Policy、Status、Diagnostic、Artifact 和 Release 合同冻结；
3. Pipeline DAG、Stage 事务和失败传播测试完备；
4. Capability Registry 能加载至少两个同类替换实现；
5. Strategy Budget 和一个最小示例 Pack 都能不修改 Kernel 完成注册；
6. SAA input/output adapter 能不修改 Kernel 接入；
7. 独立 Audit 可增加但不能被 Pack 删除；
8. 原子发布和 replay Golden 通过；
9. 架构依赖测试无违规；
10. 性能达到首版边界且无共享可变状态。

### 18.2 Freeze 后的变更规则

允许：

- 新增插件；
- 新增 Business Pack；
- 新增可选合同字段；
- 新增 Diagnostic code；
- 修复不改变语义的 Kernel bug；
- 增加 Adapter 和传输协议。

禁止在 `1.x`：

- 改变既有字段含义；
- 删除公开接口；
- 改变 Stage 顺序和发布门禁；
- 让 Kernel 依赖业务 Pack；
- 改变失败状态的含义；
- 让 replay 静默使用不同插件。

### 18.3 扩展验证

框架冻结前必须完成两个证明性扩展：

1. 在不修改 Kernel 的情况下，将 Strategy Risk 从 sample covariance 替换为 shrinkage covariance；
2. 在不修改 Kernel 的情况下，增加一个新的 Stress Model 和一个新的 Output Adapter。

若做不到，说明扩展点仍不完整，Kernel 不能冻结。

---

## 19. 实施顺序

### Phase A：Kernel 骨架

实现：

- `api` 稳定 DTO；
- RunContext、Status、Diagnostic；
- Capability SPI/Registry；
- Policy Compiler；
- Pipeline DAG 和 Stage 事务；
- Artifact Store、Manifest、Publish 和 Replay；
- Audit Coordinator；
- 架构依赖测试。

验收：使用 Dummy Pack 完成 validate、optimize、publish 和 replay，不包含真实投资模型。

### Phase B：Strategy Budget Business Pack

实现：

- SAA RunBundle 输入 Adapter；
- Strategy Release 和 Role Evidence；
- Return/Protection/Diversification/Execution evaluator；
- 策略收益、风险、成本、容量和压力；
- family 外层选择；
- 凸预算优化；
- 独立审计；
- SAA profile 输出 Adapter。

验收：当前 SAA 可读取生成 profile；相同输入 replay；0 权重和未选原因完整。

### Phase C：Kernel Freeze

完成第 18 节全部 Freeze Gate，发布 `kernel-spi/1.0` 和兼容测试包。此后业务开发不得直接改 Kernel 公共边界。

### Phase D：SAA 正式集成

实现 Strategy Release exporter、Portfolio Release validator、新 book cutover、组合级每日约束投影和四层持仓 Review。

### Phase E：Factor Stock Business Pack

实现因子护照、Alpha/Factor/Universe 合同、PIT `B/F/D`、Factor Target、股票凸优化、股票风险审计和 `STOCK_TARGET` Release。

### Phase F：长期 Paper 和扩展

增加 bounded Timing、多空、商业风险模型对照、更多求解器和长期 forward 校准，全部通过插件或新 Pack 完成。

---

## 20. 技术验收标准

### 20.1 分层

- Kernel 中不存在具体业务模型和供应商代码；
- 新风险模型、角色 evaluator 和 Output Adapter 无需修改 Kernel；
- 两种 Decision Level 共用运行、状态、审计和产物框架；
- 架构依赖由 CI 自动检查。

### 20.2 接口

- 外部只需理解 RunSpec、四个用例和 Run Bundle；
- 对外错误具有稳定 code；
- 内部 Port 全部强类型、单职责和可替换；
- DataFrame/CVXPY/供应商对象不穿越公开边界；
- 文件、Python 和未来 HTTP 接口语义一致。

### 20.3 稳定性

- 硬约束和 Audit 无法被插件绕过；
- 输入、插件、Policy、求解器和输出均可追溯；
- 同输入可 exact 或 numerical replay；
- 异常不发布非法权重；
- Fallback 和 NO_DECISION 有确定状态。

### 20.4 业务完整性

- 角色先声明、后 OOS 资格、再 forward 观察；
- 收益、风险、尾损、成本、容量、换手、稳定性和集中度进入决策；
- Strategy Budget 和 Stock Target 不重复优化；
- SAA 兼容输出不绕过正式人工审批；
- target、feasible、filled 和 actual 可以闭环归因。

---

## 21. 架构决策记录清单

项目创建后必须形成：

```text
ADR-001  Modular monolith instead of microservices
ADR-002  Stable Kernel and versioned Business Packs
ADR-003  File contract as primary integration
ADR-004  DecisionLevel separation
ADR-005  Immutable DTO and labeled numerical arrays
ADR-006  Capability Registry and plugin version resolution
ADR-007  Convex inner solver and family outer enumeration
ADR-008  Independent audit implementation boundary
ADR-009  Artifact hashing, atomic publish and replay
ADR-010  SAA approval and Paper ownership
ADR-011  Policy layering and immutable compiled policy
ADR-012  Kernel v1 freeze and Major-version policy
```

---

## 22. 最终工程原则

1. Kernel 管运行和一致性，不懂具体策略好坏。
2. Business Pack 管投资逻辑，不管理文件和发布事务。
3. Adapter 管格式和基础设施，不做投资决策。
4. 对外接口少而稳定，内部接口小而强类型。
5. 新业务通过扩展实现，不能把临时需求塞回 Kernel。
6. 配置决定组件和参数，但不能加载任意代码或关闭硬约束。
7. 求解成功不等于业务成功，独立审计通过后才能发布。
8. Replay 是核心能力，不是事后补充工具。
9. 框架冻结以真实替换扩展成功为依据，不以目录搭完为依据。
10. 系统允许模型失败，但不允许失败时输出不可解释、不可审计的组合。
