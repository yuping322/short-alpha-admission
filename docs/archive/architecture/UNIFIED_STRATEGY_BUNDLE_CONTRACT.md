> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# StrategyBundle 规范、验证器与双运行时接入设计

> 状态：Draft
> 规范版本：`strategy_bundle/1.0-draft`
> 建议共享依赖名：`strategy-bundle-contracts`
> 首批使用方：ETF 策略平台、SAA 短周期策略平台

## 1. 结论

StrategyBundle 应建设成一个共享的“策略交付物规范与验证器”，而不是第三套策略运行时。

最终依赖关系：

```text
                  strategy-bundle-contracts
                  规范 / 构建 / 哈希 / 静态验证
                         ↑              ↑
                         │              │
              ETF 策略平台          SAA 短周期策略平台
              ETF 自有运行时         SAA 自有运行时
```

核心原则：

1. ETF 和 SAA 都依赖 `strategy-bundle-contracts`。
2. 共享包不依赖 ETF、SAA、`analysis_v2`、FPE 或任何研究项目。
3. ETF 和 SAA 不互相依赖，各自保留自己的请求、输出、数据、会计和执行语义。
4. 只有通过共享验证和目标平台验证的 Bundle，才能进入该平台的策略注册表。
5. 共享验证器不导入、不执行策略代码；策略试跑由 ETF 或 SAA 自己完成。
6. `analysis_v2` 等研究项目无须采用统一运行时，只需在策略迁出时生成符合规范的 Bundle。

因此，“别人都遵守吗”的答案不是要求所有项目内部都按同一种方式开发，而是：

- 项目内部可以保留自己的研究框架；
- 一旦要把策略交付给 ETF 或 SAA，必须输出标准 StrategyBundle；
- ETF、SAA 的注册入口只接受验证通过的 Bundle；
- 不符合规范的策略在系统边界被拒绝，无法靠人工跳过。

## 2. 项目职责边界

### 2.1 `strategy-bundle-contracts` 负责

- StrategyBundle 目录规范；
- 基础元数据模型与 JSON Schema；
- Bundle 构建、规范化和内容哈希；
- 文件完整性、身份、依赖和安全声明的静态验证；
- 验证结果与 `BundleValidationReceipt`；
- 命令行工具和 Python API；
- ETF、SAA 消费者扩展声明的发现和基础校验。

### 2.2 `strategy-bundle-contracts` 不负责

- 策略运行时；
- 统一的 `Request`、`Context` 或 `Result`；
- 行情和因子数据访问；
- 回测、模拟盘或实盘；
- ETF 调仓意图的计算和校验；
- SAA 信号、持有期、分层批次或退出逻辑；
- 组合构建、订单生成、账户与交易通道；
- 策略准入结论、PAPER/ACTIVE 生命周期；
- 执行第三方策略代码。

这些能力属于 ETF、SAA、FPE 或交易系统，而不属于 StrategyBundle。

### 2.3 ETF 策略平台负责

- ETF 的 `StrategyRequest`、`DataView` 和运行上下文；
- ETF 策略入口加载；
- `TargetPortfolioIntent` 等 ETF 输出协议；
- ETF 数据时点、调仓日和可交易性校验；
- ETF 策略的动态夹具测试、确定性测试和等价性测试；
- ETF 注册表、准入评审、影子运行和 paper trading；
- ETF 组合、会计、执行和生命周期管理。

### 2.4 SAA 短周期策略平台负责

- SAA 自己的信号或 Alpha 协议；
- T+1、固定持有期、分层批次、退出规则等短周期语义；
- SAA 策略入口加载；
- SAA 的动态夹具测试、确定性测试和等价性测试；
- SAA 注册表、准入评审、影子运行和 paper trading；
- 与 FPE、组合、执行系统的衔接。

## 3. “符合规范才能用”的门禁

一个 Bundle 被某个平台使用，必须经过两层验证。

```text
外部或研究策略
      │
      ▼
构建 StrategyBundle
      │
      ▼
共享静态验证
      │
      ├── FAIL：拒绝
      ▼
BundleValidationReceipt = PASS
      │
      ▼
目标平台兼容性验证（ETF 或 SAA）
      │
      ├── FAIL：拒绝
      ▼
ConsumerIntegrationReceipt = PASS
      │
      ▼
进入目标平台 Registry
      │
      ▼
Shadow / Paper / Active 生命周期
```

### 3.1 第一层：共享静态验证

由 `strategy-bundle-contracts` 完成。它检查 Bundle 是不是完整、可识别、不可歧义和可复现，但不执行策略。

主要检查：

1. 目录结构和必需文件；
2. Schema 版本是否受支持；
3. `strategy_id`、`strategy_version` 和消费者声明是否合法；
4. Bundle 中所有文件是否被 Manifest 覆盖；
5. 文件摘要和 Bundle 摘要是否一致；
6. Wheel 名称、版本、摘要和 Python 元数据是否一致；
7. 声明的 entry point 是否存在于包元数据；
8. 依赖锁定文件是否完整；
9. 是否声明网络、文件系统、子进程等能力；
10. 是否包含目标消费者所要求的描述文件和夹具；
11. 同一 `strategy_id + strategy_version` 是否出现不同摘要；
12. 是否存在绝对路径、机器私有路径、凭据或未声明的外部资源。

通过后生成 `BundleValidationReceipt`。

### 3.2 第二层：目标平台兼容性验证

由 ETF 或 SAA 完成。这里需要安装并执行一次策略，但使用的是目标平台自己的运行时，不是共享运行时。

平台应当：

1. 在隔离环境中安装策略 Wheel 和必要 Adapter；
2. 通过平台自己的 entry point 加载策略；
3. 使用平台自己的 Request、DataView 和固定夹具执行；
4. 校验平台自己的输出协议；
5. 检查数据时点和未来数据泄漏；
6. 至少重复运行两次，检查确定性；
7. 迁移已有策略时执行新旧实现等价性测试；
8. 生成 `ConsumerIntegrationReceipt`；
9. 只有验证通过才允许写入平台 Registry。

所以答案是：需要“执行一下”，但执行动作属于 ETF/SAA 的接入验证，不属于共享 StrategyBundle 验证器。

## 4. 共享依赖的建议结构

```text
strategy-bundle-contracts/
├── pyproject.toml
├── src/strategy_bundle_contracts/
│   ├── models/
│   │   ├── identity.py
│   │   ├── bundle.py
│   │   ├── manifest.py
│   │   └── receipt.py
│   ├── schemas/
│   │   ├── bundle.schema.json
│   │   ├── strategy_card_base.schema.json
│   │   ├── data_requirements_base.schema.json
│   │   ├── parameters.schema.json
│   │   ├── manifest.schema.json
│   │   └── validation_receipt.schema.json
│   ├── packaging/
│   │   ├── builder.py
│   │   ├── canonical.py
│   │   └── hashing.py
│   ├── validation/
│   │   ├── structure.py
│   │   ├── identity.py
│   │   ├── package_metadata.py
│   │   ├── dependencies.py
│   │   ├── security.py
│   │   └── validator.py
│   ├── errors.py
│   └── cli.py
└── tests/
```

建议最小 Python API：

```python
from strategy_bundle_contracts import (
    BundleDescriptor,
    BundleValidationError,
    BundleValidationReceipt,
    build_bundle,
    inspect_bundle,
    validate_bundle,
    verify_validation_receipt,
)
```

建议 CLI：

```bash
strategy-bundle build ./strategy_source --output ./dist
strategy-bundle inspect ./dist/my_strategy.bundle
strategy-bundle validate ./dist/my_strategy.bundle
strategy-bundle verify-receipt ./dist/my_strategy.bundle ./receipt.json
```

验证器必须保证：上述命令不会 import 或执行 Bundle 中的策略模块。

## 5. Bundle 目录规范

建议标准目录：

```text
<strategy-id>-<version>-<digest>/
├── bundle.yaml
├── strategy.yaml
├── data_requirements.yaml
├── parameters.yaml
├── evidence_refs.yaml              # 可选，只记录外部证据引用
├── consumers/
│   ├── etf.yaml                    # 目标为 ETF 时必需
│   └── saa.yaml                    # 目标为 SAA 时必需
├── fixtures/
│   ├── etf_smoke/                  # ETF 消费者声明时必需
│   └── saa_smoke/                  # SAA 消费者声明时必需
├── wheels/
│   ├── strategy_package.whl
│   └── consumer_adapter.whl        # 可选
├── dependency-locks/
│   └── python.lock
├── MANIFEST.json
└── SIGNATURE.json                  # 后续可选
```

规则：

- 至少声明一个消费者；
- 一般建议一个 Bundle 服务于一个运行时；
- 同时服务 ETF 和 SAA 时，必须分别提供消费者描述、entry point 和夹具；
- 不能因为两个平台都使用 Python，就假定两者运行协议相同；
- `MANIFEST.json` 必须覆盖除签名和验证回执外的全部交付文件；
- Bundle 内容一旦通过验证不得原地修改。

## 6. `bundle.yaml`

示例：

```yaml
schema_version: strategy_bundle/1.0

identity:
  strategy_id: etf_momentum_return
  strategy_version: "2.0.0"
  display_name: ETF Momentum Return
  family: etf_momentum
  asset_scope: CN_ETF
  owner: quant-research

files:
  strategy_card: strategy.yaml
  data_requirements: data_requirements.yaml
  parameters: parameters.yaml
  manifest: MANIFEST.json

implementation:
  language: python
  distribution: etf-momentum-return
  distribution_version: "2.0.0"
  wheel: wheels/etf_momentum_return-2.0.0-py3-none-any.whl
  wheel_sha256: "<sha256>"
  source:
    project: analysis_v2
    revision: "<git-commit-or-source-digest>"

dependency_locks:
  - runtime: python
    path: dependency-locks/python.lock
    sha256: "<sha256>"

consumers:
  - consumer_id: etf
    contract: consumers/etf.yaml
    protocol: etf_strategy/2.0
    output_schema: target_portfolio_intent/1.0
    entry_point:
      group: etf_strategy_admission.strategies
      name: etf_momentum_return
    fixture: fixtures/etf_smoke

capabilities:
  network: false
  filesystem_write: false
  subprocess: false
```

`bundle.yaml` 只描述交付物身份和消费者映射，不定义统一运行方法。

## 7. 消费者扩展规范

共享包维护消费者描述文件的通用外壳；具体字段和版本由 ETF、SAA 各自维护。

### 7.1 ETF 示例

```yaml
schema_version: etf_bundle_consumer/1.0
consumer_id: etf
protocol: etf_strategy/2.0
output_schema: target_portfolio_intent/1.0

entry_point:
  group: etf_strategy_admission.strategies
  name: etf_momentum_return

semantics:
  result_kind: target_portfolio
  target_weight_state: post_trade
  accounting_owner: etf_runtime
  timing: close_to_next_trade_day

fixture:
  path: fixtures/etf_smoke
  expected_output: expected_intent.json
```

### 7.2 SAA 示例

```yaml
schema_version: saa_bundle_consumer/1.0
consumer_id: saa
protocol: saa_strategy/1.0
output_schema: saa_alpha_signal/1.0

entry_point:
  group: short_alpha_admission.strategies
  name: short_reversal_v1

semantics:
  result_kind: event_alpha
  entry_timing: next_trade_day
  holding_model: fixed_horizon
  hold_days: 5
  tranche_accounting_owner: saa_runtime

fixture:
  path: fixtures/saa_smoke
  expected_output: expected_signal.parquet
```

共享验证器只检查：

- 文件存在；
- 通用字段合法；
- Schema 版本已登记；
- entry point 声明与 Wheel 元数据一致；
- fixture 路径已进入 Manifest。

ETF/SAA 自己检查字段的业务含义，不把消费者语义塞进共享包。

## 8. 身份、版本和摘要

### 8.1 唯一身份

策略版本的唯一制品身份为：

```text
(strategy_id, strategy_version, bundle_digest)
```

Registry 规则：

- 同一 `strategy_id + strategy_version` 只能对应一个 `bundle_digest`；
- 若摘要不同，必须拒绝覆盖并要求发布新版本；
- Registry 存储并绑定完整摘要，不能只存策略名；
- 运行时启动时重新计算摘要，和准入记录不一致则拒绝加载。

### 8.2 版本规则

兼容现有 ETF 的 `v1`、`v2` 等字符串，`strategy_version` 在规范层先定义为不可变字符串；新策略推荐 SemVer。

以下变化必须发布新策略版本：

- 信号、权重或排序逻辑改变；
- 因子定义或窗口改变；
- 默认语义参数改变；
- 输出含义改变；
- 数据需求改变并可能影响结果；
- Adapter 改变并影响结果。

只调整说明文字且不影响运行结果时，可以保持策略版本，但会产生新的 Bundle 摘要。已通过准入的旧回执仍不适用于新摘要。

## 9. 参数与部署配置边界

### 9.1 必须进入 Bundle 的参数

会改变策略经济语义或输出的参数必须放入 `parameters.yaml`，例如：

- 因子名和组合方式；
- 回看窗口；
- Universe 规则；
- top-k 或阈值；
- 再平衡规则；
- 持有期；
- 信号门控；
- 风险预算算法；
- 缺失值策略。

### 9.2 可以留在部署 Profile 的参数

平台部署相关参数可以位于 Bundle 外，例如：

- 分配给策略的资本；
- paper/live 模式；
- 启停日期；
- 日志、告警和资源限额；
- 输出目录；
- 数据源实例映射；
- 平台允许的风险上限。

部署 Profile 可以收紧风险，不能暗中覆盖 Bundle 的策略语义参数。否则回测、准入和线上运行将不再指向同一个策略版本。

## 10. 数据需求边界

`data_requirements.yaml` 只声明逻辑数据需求，不包含本机路径或供应商密钥。

示例：

```yaml
schema_version: strategy_data_requirements/1.0
datasets:
  - logical_name: adjusted_close
    frequency: daily
    fields: [close]
    point_in_time: true
    minimum_history_bars: 252
  - logical_name: trade_calendar
    frequency: daily
    fields: [is_trade_day]
```

职责划分：

- 共享验证器检查结构、字段和引用完整性；
- ETF/SAA 把逻辑数据名映射到各自 DataView；
- ETF/SAA 检查数据覆盖、可用时点和未来数据泄漏；
- 策略代码不能自行连接数据库、读取工作站绝对路径或下载数据；
- 需要网络能力时必须声明，并由目标平台决定是否拒绝。

## 11. 两类回执

### 11.1 `BundleValidationReceipt`

共享静态验证器生成：

```json
{
  "schema_version": "bundle_validation_receipt/1.0",
  "strategy_id": "etf_momentum_return",
  "strategy_version": "2.0.0",
  "bundle_digest": "sha256:...",
  "validator": {
    "distribution": "strategy-bundle-contracts",
    "version": "1.0.0"
  },
  "status": "PASS",
  "checks": {
    "structure": "PASS",
    "schemas": "PASS",
    "identity": "PASS",
    "manifest": "PASS",
    "package_metadata": "PASS",
    "dependencies": "PASS",
    "security_declarations": "PASS"
  },
  "validated_at": "2026-09-10T00:00:00Z"
}
```

### 11.2 `ConsumerIntegrationReceipt`

ETF 或 SAA 生成：

```json
{
  "schema_version": "consumer_integration_receipt/1.0",
  "consumer_id": "etf",
  "consumer_runtime_version": "etf-strategy-admission/2.3.0",
  "strategy_id": "etf_momentum_return",
  "strategy_version": "2.0.0",
  "bundle_digest": "sha256:...",
  "status": "PASS",
  "checks": {
    "install": "PASS",
    "entry_point": "PASS",
    "fixture_run": "PASS",
    "output_contract": "PASS",
    "point_in_time": "PASS",
    "determinism": "PASS",
    "equivalence": "PASS"
  },
  "validated_at": "2026-09-10T00:00:00Z"
}
```

注意：

- 两种回执都绑定 `bundle_digest`；
- 回执不是永久信任，平台必须重新核对摘要；
- 平台应维护允许的验证器版本范围；
- `ConsumerIntegrationReceipt` 不是策略上线批准，也不等于 PAPER 或 ACTIVE；
- 生命周期批准仍由 ETF/SAA 自己管理。

## 12. ETF 接入设计

ETF 项目固定依赖共享包，例如：

```toml
dependencies = [
  "strategy-bundle-contracts==1.0.*"
]
```

ETF 注册流程：

```text
发现 bundle.yaml
  → validate_bundle（不 import 策略）
  → 校验 BundleValidationReceipt
  → 读取 consumers/etf.yaml
  → 隔离安装 Wheel
  → ETF entry point 加载
  → ETF Request + DataView 夹具执行
  → TargetPortfolioIntent 校验
  → 时点 / 确定性 / 新旧等价性测试
  → 生成 ETF ConsumerIntegrationReceipt
  → 写入 ETF Registry
```

ETF 现有能力继续保留：

- `StrategyRequest`；
- `IntentBuildResult`；
- `TargetPortfolioIntent`；
- ETF Strategy Card 扩展字段；
- 数据视图和日历；
- 组合与会计；
- 准入、评审、paper trading 和生命周期。

对 `etf-strategy-admission` 现有策略的迁移：

1. 保留现有 `strategy.yaml` 和 `data_requirements.yaml`；
2. 增加 `bundle.yaml`、`parameters.yaml`、`consumers/etf.yaml` 和 `MANIFEST.json`；
3. 将会改变结果的 Profile 参数迁入 `parameters.yaml`；
4. 将现有 Python 模块打成 Wheel，并声明 entry point；
5. Registry 不再把“发现 `strategy.yaml`”当作可用；
6. 先把 `etf_momentum_return/v2` 建成 ETF golden bundle。

## 13. SAA 接入设计

SAA 项目同样固定依赖共享包：

```toml
dependencies = [
  "strategy-bundle-contracts==1.0.*"
]
```

SAA 注册流程：

```text
发现 bundle.yaml
  → validate_bundle（不 import 策略）
  → 校验 BundleValidationReceipt
  → 读取 consumers/saa.yaml
  → 隔离安装 Wheel
  → SAA entry point 加载
  → SAA 数据与事件夹具执行
  → SAA Alpha/Signal 输出校验
  → T+1 / 持有期 / 分层批次 / 确定性测试
  → 生成 SAA ConsumerIntegrationReceipt
  → 写入 SAA Registry
```

SAA 继续拥有：

- Alpha/Signal 输出协议；
- T+1 进入规则；
- 固定持有期、分层批次和退出规则；
- FPE 输入转换；
- 短周期组合与执行约束；
- 准入、评审、paper trading 和生命周期。

第一个 SAA golden bundle 应选择当前信息最完整、外部副作用最少的策略。策略内部若包含数据库连接、文件写入或可变全局状态，应先通过 Adapter 移到 SAA Runtime 边界。

## 14. 从 `analysis_v2` 和其他项目迁移

`analysis_v2` 不需要依赖 `strategy-bundle-contracts`，除非希望直接使用官方 Builder。

推荐迁移流程：

```text
研究项目中的策略
  → 冻结代码与语义参数
  → 确定目标消费者（ETF 或 SAA）
  → 编写目标平台 Adapter
  → 打包策略 Wheel / Adapter Wheel
  → strategy-bundle build
  → 共享静态验证
  → 目标平台动态验证
  → 进入目标 Registry
```

适配原则：

| 来源形态 | 目标 | 处理方式 |
|---|---|---|
| `analysis_v2 Strategy.generate(...) -> date×symbol weights` | ETF | Adapter 选择请求日期权重，转换为 ETF TargetPortfolioIntent |
| `analysis_v2` 短周期事件或分数输出 | SAA | Adapter 转换为 SAA Signal/Alpha，并显式声明时点与持有规则 |
| 旧 ETF 模块 | ETF | 保留算法，实现 ETF entry point，补齐 Bundle 元数据 |
| 独立研究脚本 | ETF/SAA | 先移除脚本式 I/O 和全局状态，再封装为可加载实现 |

Adapter 属于目标消费者集成层。共享验证器不得为 `analysis_v2`、qsearch、JK2BT 等来源项目增加特例。

## 15. 何时验证，何时运行

| 阶段 | 共享静态验证 | 平台动态夹具 | 正常策略运行 |
|---|---:|---:|---:|
| 构建 Bundle | 必须 | 否 | 否 |
| ETF/SAA 首次接入 | 必须 | 必须 | 否 |
| Bundle 任一字节变化 | 必须重跑 | 必须重跑 | 否 |
| 平台运行时升级 | 摘要复核 | 按兼容策略重跑 | 否 |
| 每日 paper/live 启动 | 摘要与回执快速复核 | 不必全量重跑 | 必须 |
| 定期回归 | 可复核 | 必须 | 可并行 |

每日运行不需要第三套 StrategyBundle Runtime。ETF 或 SAA 在启动前只做快速门禁：

1. 重新计算 Bundle 摘要；
2. 确认静态回执和平台回执都为 PASS；
3. 确认回执版本在允许范围；
4. 确认 Registry 状态允许运行；
5. 然后由本平台运行时执行策略。

## 16. 强制门禁位置

规范要真正生效，至少需要四道代码门禁。

### 16.1 Builder 门禁

无法生成完整 Manifest、依赖锁和消费者声明时，构建失败。

### 16.2 CI 门禁

ETF/SAA 仓库中的 Bundle 或引用版本变化时，CI 必须运行：

- 共享静态验证；
- 对应消费者的动态夹具；
- 确定性与输出 Schema 测试；
- 迁移策略的新旧等价性测试。

### 16.3 Registry 门禁

Registry 的写接口必须同时要求：

- Bundle 摘要；
- PASS 的 `BundleValidationReceipt`；
- 本消费者 PASS 的 `ConsumerIntegrationReceipt`。

不能提供“管理员跳过验证后直接注册”的普通入口。紧急豁免若未来确需支持，应是单独的审计流程，并默认禁止进入实盘。

### 16.4 Runtime 门禁

ETF/SAA Runtime 加载策略前核对：

- Bundle 摘要与 Registry 一致；
- 两类回执仍适用；
- 策略状态允许运行；
- 目标消费者与当前 Runtime 匹配。

这道门禁用于阻止“注册后文件被替换”。

通用的回执核对和 Adapter 调用骨架已经落在 `quant_core.runtime`。SAA 通过
`short_alpha_admission.runtime` 装配它，但 SAA 的 Signal、T+1、持有期和分层批次逻辑
仍由 SAA 自己实现。ETF 通过对应的 `etf_strategy_admission.runtime` 装配同一个薄内核。
这样共享的是 fail-closed 入口，不是业务运行协议。

## 17. 测试要求

### 17.1 共享包测试

- 完整 Bundle 通过；
- 缺文件、额外未登记文件失败；
- 摘要不一致失败；
- Wheel 元数据与声明不一致失败；
- entry point 不存在失败；
- 未锁定依赖失败；
- 绝对路径、疑似凭据和越权能力失败；
- 同版本不同摘要冲突失败；
- 测试证明验证器不会 import 或执行策略模块。

### 17.2 ETF 测试

- `etf_momentum_return/v2` golden bundle；
- ETF entry point 加载；
- 固定 DataView 生成预期 Intent；
- 权重、现金、时点和可交易性校验；
- 两次运行输出完全一致；
- Bundle 不合规时 Registry 拒绝；
- 缺 ETF 平台回执时 Runtime 拒绝。

### 17.3 SAA 测试

- 至少一个 SAA golden bundle；
- SAA entry point 加载；
- 固定夹具生成预期 Signal/Alpha；
- T+1、持有期和批次语义校验；
- 两次运行输出完全一致；
- Bundle 不合规时 Registry 拒绝；
- 缺 SAA 平台回执时 Runtime 拒绝。

## 18. 实施顺序

### Phase 0：冻结规范

- 评审本文档；
- 确定共享包正式名称；
- 确定 ETF 与 SAA 第一版消费者 Schema；
- 选择 ETF、SAA 各一个 golden strategy。

### Phase 1：共享包 MVP

实现：

- 基础模型和 Schema；
- Canonical serialization；
- Manifest 与 Bundle digest；
- Builder；
- 静态 Validator；
- Receipt；
- CLI 与单元测试。

### Phase 2：ETF 接入

- ETF 增加共享依赖；
- 改造 Registry 为双回执门禁；
- 增加 ETF 动态验证器；
- 迁移 `etf_momentum_return/v2`；
- 验证 shadow/paper 全链路。

### Phase 3：SAA 接入

- SAA 增加共享依赖；
- 增加 SAA consumer schema 和动态验证器；
- 改造 Registry 为双回执门禁；
- 迁移第一个短周期 golden strategy；
- 验证 shadow/paper 全链路。

### Phase 4：批量迁移

- 从 `analysis_v2`、旧 ETF 和其他研究项目提取策略；
- 为目标平台编写 Adapter；
- 批量构建和验证 Bundle；
- 逐步关闭直接 import 研究仓库策略的旧路径。

## 19. 第一版明确不做

- 不建立统一策略运行时；
- 不统一 ETF 和 SAA 的策略输入输出；
- 不把回测引擎放进共享包；
- 不把 FPE 放进共享包；
- 不处理订单、账户和券商；
- 不建设跨平台万能 Adapter；
- 不允许验证器执行 Bundle 代码；
- 不用 StrategyBundle 回执替代准入评审和 paper trading。

## 20. 完成定义

第一版完成应满足：

1. 独立 `strategy-bundle-contracts` 包可以构建和静态验证 Bundle；
2. 静态验证过程不 import、不执行策略；
3. ETF 和 SAA 都固定依赖该包；
4. 两个平台都只能注册双回执通过的 Bundle；
5. ETF 和 SAA 各有一个 golden bundle；
6. `analysis_v2` 的至少一个策略可通过 Adapter 进入 ETF 或 SAA；
7. 修改 Bundle 任一受保护文件后，旧回执失效；
8. 两个平台保留自己的 Runtime，并持续 paper trading；
9. 没有第三套统一 StrategyBundle Runtime。

---

一句话边界：

> StrategyBundle 统一的是“策略如何被交付、识别和证明合规”，不是“策略如何运行”；ETF 和 SAA 必须依赖同一套合规门禁，但分别用自己的运行时验证和执行。
