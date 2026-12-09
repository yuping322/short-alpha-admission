> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# Extensions 自发现插件与策略包重构技术方案

> 文档状态：历史实施方案（已完成）。本文保留迁移前的代码证据、目标架构和阶段记录；不再作为待实施清单。当前边界以 [PYTHON_LAYERING.md](../architecture/PYTHON_LAYERING.md) 和 [CURRENT_STATE.md](../operations/CURRENT_STATE.md) 为准。
>
> 编写日期：2026-08-06。
>
> 本轮复核：2026-08-09；已按当前工作树的 AST、entry point、资源和运行路径重新校正。
>
> 适用范围：稳定核心的 plugin contracts/discovery/CLI，以及
> `extensions/src/short_alpha_admission_extensions/` 的策略、数据和市场实现。
>
> 本文按“核心拥有注册机制，扩展只提供自描述实现”的原则重写。它取代
> [REGISTRY_BUILDER_UNIFICATION.md](REGISTRY_BUILDER_UNIFICATION.md)
> 和本文早期草案在当前重构上的指导；历史文档只保留迁移记录。

## 1. 最终方向

目标不是继续整理扩展项目里的中央 registry，而是取消“新增实现后还要编辑中央注册表”的开发模式。

核心原则：

1. 注册契约、发现、去重、兼容性校验和 CLI 解析全部属于稳定核心。
2. 一个策略族是一个自包含 Python package；包内可以有多个冻结 release/variant。
3. 策略 package 之间禁止直接 import，尤其禁止 import 另一个策略的私有函数。
4. 数据、市场状态、Activation、集成也使用核心定义的协议和相同的 namespace 自发现方式。
5. CLI 只提供通用命令；新增策略后，`strategies list` 和 `run --strategies ID` 自动发现，不增加 CLI 代码。
6. 扩展项目只实现业务能力并自描述身份，不维护第二套平台级 registry/catalog/command dispatcher。

这里的“自描述”不是手工登记。每个 package 必须导出一个符合核心协议的 `plugin` 对象，核心扫描 namespace 后自动收集。新增策略只增加 package，不编辑中央 Python 映射、`strategies/__init__.py`、CLI 或每策略 entry point。

## 2. 用户侧认知模型

用户只需要理解五类插件：

```text
Strategy Plugin
  产生标准信号；一个 package 可以发布一个或多个版本/variant。

Data Source Plugin
  提供标准数据集、刷新、标准化、校验和发布能力。

Market Context Plugin
  计算全局市场状态；不隐式改变 Admission 历史信号。

Activation Policy Plugin
  根据市场状态和策略状态生成启停/权重建议。

Integration Plugin
  隔离外部系统；不把外部 API 泄漏给策略或核心 workflow。

Portfolio Coordination Plugin
  在标准化信号之上处理跨策略组合规则；不导入任一策略的 builder 或私有函数。

Run Profile / Runtime Config（不是插件）
  由核心定义 schema 和加载流程；可以由扩展随包提供 profile 文件，但只选择已发现的插件和
  运行参数，不注册策略、不实现市场/数据逻辑。
```

稳定核心负责：

```text
发现插件
-> 校验 API/version/ID
-> 建立只读 catalog
-> CLI 按 ID 选择
-> 统一运行、成交、会计、评审、Paper 和产物
```

## 3. 对五个架构判断的回答

### 3.1 注册接口应放到主干代码

同意。

当前 `extensions/.../registry.py` 手工导入和登记全部策略，使扩展项目同时承担“策略实现”和“平台注册机制”。目标状态中：

- `StrategyPlugin`、`StrategyRelease`、`DataSourcePlugin`、`MarketContextPlugin`、`ActivationPolicyPlugin` 等协议在核心 `contracts/`；
- namespace 扫描、插件加载、重复 ID 检查、API 兼容检查和 distribution 指纹在核心 `plugins/`；
- extension 不再有中央 `registry.py`；
- 新策略只增加自包含 package。

### 3.2 每个策略应作为文件夹打包

同意，但 package 的合理边界是“策略族”，不一定是每一个参数 variant。

例如 E5c 有大量共享实现和多个 variant。将每个 variant 做成完全独立 package 会复制大型实现。推荐：

```text
strategies/e5c/
  __init__.py
  plugin.py
  implementation.py
  factors.py
  cards/
    e5c.yaml
    e5c_value_heavy.yaml
    e5c_e6_gate_60_40.yaml
```

该 package 可以发布多个 CLI 可见 release：

```text
e5c
e5c_value_heavy
e5c_e6_gate_60_40
```

因此要区分两个概念：`strategy_id/version` 是运行和审计的最小单位；目录/package 是代码隔离和
分发的边界。没有共享实现的策略可以“一策略一 package”，有大量冻结 variant 的策略族则用
“一策略族一 package、多 release”。无论采用哪一种，跨 package import 规则不变。

包内复用允许；跨策略 package 复用禁止。

### 3.3 数据由平台给接口，实现只注册进去

同意。

核心定义单个 provider/source 插件协议，并自动建立 `provider_id -> plugin` catalog。新增数据源只增加：

```text
data_sources/wind/
  __init__.py
  plugin.py
  provider.py
  normalize.py
  validate.py
  source_definition.yaml
```

不再修改 `data_sources/__init__.py::provider_factory()` 的 `if provider_id == ...`。

### 3.4 市场状态和其它能力采用相同机制

同意。

市场状态、Activation、Portfolio Coordination 和外部集成都由核心协议约束，并从各自 namespace
自动发现。扩展项目只写实现 package。

当前 `extensions/.../coordination.py` 直接 import `strategies.e5c`，并按 `e5c`、
`structure_repair` 等策略 ID 编写规则。它不属于“策略之间复用代码”，而是一个跨策略组合层；
但目标架构中也不能让它依赖策略 package 私有函数。应把它迁移为 Coordination Plugin，输入
标准 signal frames/strategy IDs，或把 `compute_cross_strategy_*` 移到该 plugin 内部；策略包
只负责生成自己的信号。

### 3.5 CLI 自动发现策略 ID

同意。

CLI 是核心通用入口。新增策略后应自动出现在：

```bash
short-alpha-admission strategies list
short-alpha-admission strategies show STRATEGY_ID
short-alpha-admission strategies validate STRATEGY_ID
short-alpha-admission admission --profile PYTHON_PRESET_ID
short-alpha-admission paper --strategies STRATEGY_ID
```

不得为单个策略新增 CLI command，也不得编辑 CLI command mapping。

### 3.6 唯一权威：descriptor/registry 驱动，Card/Profile 不负责注册

为了避免“源码、Card、Profile 三处都能创建一个策略”的歧义，本方案固定以下权威顺序：

```text
StrategyPluginDescriptor.releases
  -> 核心 catalog（唯一注册/发现权威）
  -> StrategySpec（运行时解析结果）
  -> Run Profile（只选择已注册的 strategy_id/version，并覆盖允许的运行参数）
  -> Strategy Card（治理与契约校验；不产生新 ID）
```

也就是说：

- descriptor 决定“这个实现是否存在、ID/version 是什么、builder 和资源在哪里”；
- Card 决定“该 release 的可审计说明、数据依赖、风险/执行约束是否完整”，并必须与 descriptor 一致；
- Profile 决定“这次运行选哪些已存在的 release 以及分配/运行开关”；
- 任一处不一致都在 discovery/validate 阶段 fail closed，不用最后加载到的文件覆盖前面的定义。

Card 中的 `top_n`、gate、风险上限等参数也不能在运行时偷偷改写 builder。若参数会改变信号
算法，它必须进入 descriptor 的 release 配置/冻结 builder，并由 Card 做一致性校验；只改 Card
而不改 release 不会产生新策略，参数变更应创建新的 version/release。Card 只承载治理和约束，
Profile 只做本次运行选择与允许的运行级覆盖。

`family_id` 是包边界/组合分析的稳定标签，最终由 descriptor release 定义；Profile 中的同名字段
只能作为选择时的可选校验，不能反过来决定 Python import 路径。Profile 省略 `family_id` 不影响
策略解析，Profile 填写但与 release 不一致则 fail closed。

版本解析也必须固定：核心 catalog 的规范键是 `(strategy_id, version)`，不是只用一个字符串
覆盖多个版本。为保持当前配置兼容，可以暂时保留 `dict[str, StrategySpec]` 作为“每个 ID 只有
一个 release”时的快捷视图，同时新增 `resolve_release(strategy_id, version)`；当 Profile 给出
`version` 时必须精确匹配，省略 version 只有在该 ID 恰好只有一个 release 时才允许，不能静默
选择最新版本或字典第一项。CLI 可接受 `ID` 和 `ID@version` 两种形式，但最终都解析成同一个
二元键。

这是最小改动的选择：保留现有 Profile/Card 校验习惯，同时把注册接口从 extension registry 移到核心。

### 3.7 用户五项要求的验收矩阵

| 要求 | 当前证据 | 目标完成证据 |
|---|---|---|
| 注册接口在主干；新增策略不改 extension 注册表 | core `plugins/registry.py` 仍加载 legacy catalog；extension `registry.py` 仍有手工映射 | 新 package 只导出 descriptor；核心 namespace discovery 测试通过；extension registry 被删除 |
| 策略按文件夹打包；策略间不复用代码 | 当前仍是 flat `strategies/*.py`，但 builder-to-builder import 审计为 0 | 新增 package 不改中央文件；边界 AST 测试禁止 sibling import；策略族内复用有明确范围 |
| 数据由平台接口，扩展只实现/注册 | core `DataSourcePlugin` 和 extension aggregate catalog 仍是 legacy 形态 | `provider_id -> plugin` 由核心 catalog 建立；新 provider package 无 core/CLI 改动即可发现 |
| 市场状态等同样处理 | regime/activation 仍在 extension policy aggregate 下 | Market Context/Activation/Integration namespace 均有同一发现、去重、API 校验路径 |
| CLI 自动找到策略 ID/代码 | CLI dispatcher 已通用，但 ID 仍来自 legacy registry | `strategies list/show/validate` 与 `run/paper` 都来自 core catalog；新增 package 不改 CLI |

系统运行配置的边界：core 拥有 `RunConfig`、Profile schema、默认值和校验；extension 可以打包
profile 资源，但不得通过 profile YAML 反向注册 builder、provider 或 policy。Profile 只引用
`strategy_id/version`、provider/policy IDs 和运行级参数。

表中“当前证据”是本轮审查结论，不把目标设计误报为现有功能；每一行都必须由对应的测试或
构建产物证明后，才能进入最终删除 legacy 层的阶段。

## 4. 当前代码复用审计

### 4.1 跨策略私有函数依赖：历史问题与当前状态

历史版本曾存在以下依赖，应作为迁移背景记录：

```text
c7_regime_adaptive
  -> rolling_ic_fusion._compute_daily_rank_ic
  -> rolling_ic_fusion._compute_rolling_ic
  -> rolling_ic_fusion._cross_sectional_zscore
  -> rolling_ic_fusion._ic_to_weights

pv_short_cycle
  -> rolling_ic_fusion._cross_sectional_zscore
  -> rolling_ic_fusion._industry_neutralize
```

这是策略 A 直接依赖策略 B 私有实现。它会导致：

- 修改 B 时静默改变 A；
- A 无法独立打包和回放；
- 私有函数没有稳定版本契约；
- manifest 不能准确表达实际依赖边界。

当前工作树的 AST 审计已经显示 builder-to-builder import 数量为 0：相关逻辑已被移到
`strategies/factor_utils.py`。因此这里不是“仍待删除的两处 import”，而是“已经完成的局部解耦，尚待完成 helper 归属”。
目标状态仍然不允许这类 import，并应把这个审计作为 CI 边界测试固定下来。

需要区分两类仍然存在的 aggregate 依赖：legacy `extensions/registry.py` 仍集中 import 大量
strategy builder，`extensions/coordination.py` 仍 import `.strategies.e5c`。它们不属于上面
“builder 文件互相 import”的计数，但正是本方案要移除/改造的中央注册和组合层；最终隔离测试
必须同时检查 aggregate/coordination 不能绕过 package boundary。

### 4.2 当前共享 helper 模块

当前 `strategies/` 下有 10 个没有 builder 的业务 helper 模块（不计 `__init__.py`，含当前工作树新增的两个共享 helper）：

```text
gdhs_factors.py
industry_signals.py
limit_up_ecology.py
market_regime_signals.py
quality_factors.py
small_cap_universe.py
st_risk_filter.py
tradable_universe.py
factor_utils.py
strategy_utils.py
```

它们不是策略，却与策略实现平铺在同一目录。迁移时按三类处理：

| 当前 helper | 目标归属 |
|---|---|
| `industry_signals` | industry 策略族 package 内部 |
| `limit_up_ecology` | limit-up 策略族 package 内部 |
| `gdhs_factors`、`small_cap_universe` | small-cap/GDHS 策略族内部，或 provider 暴露的版本化派生数据 |
| `market_regime_signals` | Market Context Plugin 或明确依赖它的单一策略族内部 |
| `quality_factors` | provider 的版本化派生数据，或各策略包内部冻结实现 |
| `st_risk_filter`、`tradable_universe` | 核心 Strategy SDK/PIT universe 工具 |
| `factor_utils` | 先拆分：无业务语义的 z-score、top-N、IC 等进入核心 SDK；provider/PIT 相关逻辑进入数据契约；剩余专属公式回到策略族包 |
| `strategy_utils` | 先拆分：通用 rebalance/calendar 原语进入核心 SDK；市场 gate 等业务逻辑留在明确的策略族或 Market Context 包 |

### 4.3 重复函数的当前状态与迁移规则

历史 AST 审计曾发现：

```text
gdhs_quality_fusion._select_top
  == small_cap_momentum._select_top
  == zhihu_momentum_fusion._select_top

gdhs_quality_fusion._zscore_components
  == small_cap_momentum._zscore_components

moneyflow._zscore_components
  == small_cap_enhanced._zscore_components
  == zhihu_gdhs_small_cap._zscore_components

moneyflow._select_top
  == small_cap_enhanced._select_top
  == zhihu_gdhs_small_cap._select_top

linear_trend_momentum._weekly_rebalance_mask
  == micro_cap_core._weekly_rebalance_mask

rolling_ic_fusion._compute_f1_amount
  == small_cap_fusion._compute_f1_amount

rolling_ic_fusion._compute_f2_mom20
  == small_cap_fusion._compute_f2_mom20

rolling_ic_fusion._compute_f3_lowvol_20
  == small_cap_fusion._compute_f3_lowvol_20
```

当前工作树已把其中一部分合并进 `factor_utils.py`；最新精确重复审计没有再报告完全相同的函数体。
这不等于复用边界已经完成，因为共享 helper 仍位于 extension 的平铺目录。剩余同名但实现不完全相同的模式包括：

```text
_select_top
_rolling_price_volume_corr / _rolling_price_volume_correlation
_has_min_history
_market_gate
_momentum_20d
_weekly_rebalance_mask
_industry_neutralize
_cross_sectional_zscore
```

### 4.4 代码复用规则

不采用“完全禁止任何复用”，而采用以下严格边界：

1. **同一策略族 package 内可以复用。** 同一算法族的 releases/variants 共用内部 engine 是正常设计。
2. **策略 package 之间禁止 import。** 包括公开和私有函数；策略不形成依赖图。
3. **只能复用核心 Strategy SDK。** SDK 只放算法无关、稳定且可单测的原语。
4. **数据衍生能力优先通过 provider 逻辑数据集提供。** 策略读取版本化数据，不 import 另一个策略的 factor helper。
5. **小段策略专属逻辑允许复制。** 与其制造跨策略耦合，10-30 行冻结公式的局部重复可以接受。

建议进入核心 Strategy SDK 的通用原语：

```text
cross_sectional_zscore
industry_neutralize（定义清楚 PIT industry contract 后）
select_top_n / equal_weight
rebalance_mask
rolling_rank_ic / rolling_ic_weights
tradable/universe PIT filters
标准 signal normalization
```

不应进入核心 SDK：

```text
E5c variant scoring
GDHS alpha formula
行业繁荣/反转具体公式
涨停生态策略阈值
某策略专属 market gate
某策略研究阶段参数
```

### 4.5 当前代码与目标架构的差距清单

| 主题 | 当前工作树证据 | 目标/处理方式 |
|---|---|---|
| 策略发现 | `plugins/registry.py` 仍加载单个 legacy catalog；策略实现仍主要是 flat `.py` | 增加 namespace discovery，按 package 的 `plugin` 展开 release；迁移期双读并对重复 ID fail closed |
| 中央注册 | `extensions/registry.py` 仍存在且 `extensions/pyproject.toml` 仍声明 legacy entry point | 先冻结 inventory，再逐 ID 删除 legacy 发布；最后删除 aggregate catalog |
| 共享逻辑 | builder-to-builder import 当前为 0；`factor_utils.py`、`strategy_utils.py` 是 extension 平铺 helper | 按契约拆分到核心 SDK、数据契约或策略族 package，并用 AST 边界测试防回归 |
| Card 资源 | `StrategySpec.card_path` 和 loader/reporting 仍以 `Path` 为主；`plugins/resources.py`/extension resource catalog 也把 Traversable 强转成 `Path`；资源仍在 central `resources/strategy_cards` | 先加 `CardResource` adapter，再做 package-local Card 和 wheel/zip 兼容 |
| Card 一致性 | extension registry 当前只在 `_validate_card` 检查 hold/entry/role，identity/version 主要由后续 loader 检查 | discovery 阶段同时校验 Card `strategy_id/version`、release 参数和 resource identity，失败即停止 |
| 资源库存 | 当前工作树有多项 `resources/config`/profile 文件删除或改名；现有 `extensions/tests/test_extension_contract.py` 的 `admission.yaml` 断言已失败 | 阶段 0 先冻结实际 wheel/resource inventory，再决定哪些是正式资源、历史资源或应更新的测试；不能把旧文件清单直接当目标 |
| 数据 | legacy data source catalog/provider factory 仍存在；新 namespace entry point 尚未实现 | 核心定义 provider/source protocol，extension 只增加自描述 provider package |
| 市场/Activation | extension `policies/regime.py`、`policies/activation.py` 仍在；`policies/rotation.py` 与当前核心 `control/rotation.py` 均已删除，配置仍可能保留历史 policy 名称 | 逐一确认真实运行路径后迁移；不为无消费者模块制造新 package |
| 组合协调 | extension `coordination.py` 直接 import `strategies.e5c` 并按策略 ID 编写组合规则 | 增加 Coordination Plugin；只消费标准信号和上下文，不依赖策略 builder/private helper |
| CLI | 通用 dispatcher 已在核心，但 strategy ID 仍来自 legacy registry；`data-refresh` 仍有 extension command | 将 discovery/catalog 和通用 data-refresh 完全收回核心 |

这张表是实施前的“事实基线”；每个迁移阶段完成后应把对应行的当前证据更新为测试结果，
避免把目标目录结构误当成已经存在的代码。

## 5. 核心自发现架构

### 5.1 Namespace entry point

当前代码仍使用 `short_alpha_admission.registry`、`data_sources`、`policies` 等 legacy
aggregate entry point；下列 namespace entry point 是迁移目标，不是现状。第一阶段必须保留
旧 catalog 兼容层，并在 manifest 中记录实际 discovery mode，避免把设计文档误读成已经可用的 API。

每个扩展 distribution 只登记 namespace，不登记每一个实现：

```toml
[project.entry-points."short_alpha_admission.strategy_namespaces"]
default = "short_alpha_admission_extensions.strategies"

[project.entry-points."short_alpha_admission.data_source_namespaces"]
default = "short_alpha_admission_extensions.data_sources"

[project.entry-points."short_alpha_admission.market_context_namespaces"]
default = "short_alpha_admission_extensions.market_contexts"

[project.entry-points."short_alpha_admission.activation_policy_namespaces"]
default = "short_alpha_admission_extensions.activation_policies"

[project.entry-points."short_alpha_admission.integration_namespaces"]
default = "short_alpha_admission_extensions.integrations"

[project.entry-points."short_alpha_admission.coordination_namespaces"]
default = "short_alpha_admission_extensions.coordination"
```

这些 entry point 只在创建一个新的 distribution/namespace 时配置一次。以后添加 package 不修改 `pyproject.toml`。

当前 core `CORE_PLUGIN_API_VERSION` 和现有 aggregate catalog 都是 `"1"`。namespace descriptor
不要直接把 v1 的语义偷偷改掉；引入独立的 `NAMESPACE_PLUGIN_API_VERSION = "2"`（或明确的
capability/version table），迁移期同时校验 legacy v1 和 namespace v2，全部迁移后再删除 v1。

核心对 namespace 的直接子 package 使用 `pkgutil.iter_modules(namespace.__path__)` 扫描，并加载：

```text
{namespace}.{package_name}:plugin
```

规则：

- 只扫描直接子 package，不递归扫描任意模块；
- 迁移期 flat `strategies/foo.py` 不是 v2 package，不会被误收录，继续由 legacy catalog 负责；
- package 名必须是合法 Python identifier；
- namespace root 的 `strategies/__init__.py` 必须先变成无 I/O、无全量 builder import 的兼容 facade；
  每个已迁移子 package 的 `__init__.py` 只导出轻量 `plugin` descriptor；
- descriptor 加载阶段禁止读市场数据、写文件或执行回测；
- 单个 package 导入失败时整个 catalog fail closed，并报告 package 路径；
- 多 distribution 可以贡献 namespace，但 plugin/release ID 不允许重复。

这是迁移前置条件：当前 `strategies/__init__.py` 会 eager re-export 大量 flat builder，若直接把它
当 namespace root，扫描一个新 package 也会导入全部旧策略并破坏隔离。推荐先把旧 facade 改成
按名称 lazy import（或临时使用独立的 `strategy_packages/` namespace），再启用 namespace entry
point；不能把当前 `__init__.py` 原样用于 v2 discovery。

同一规则适用于其它 namespace root：当前 `data_sources/__init__.py`、`integrations/__init__.py`
和 `coordination.py` 仍承担 legacy aggregate/兼容导出。`coordination.py` 必须在 v2 迁移时变成
`coordination/` package（或使用独立 namespace 名），不能同时保留同名模块和目录并指望
`namespace.__path__` 可扫描；旧 aggregate entry point 要等新 package 可独立加载后再删除。

扩展 distribution 的 `pyproject.toml` 仍需一次性声明 package data。若最终把 Card 与策略包共置，
应在同一迁移提交中覆盖 YAML/JSON/import package 等资源；不能假设 Python package 被发现后资源会
自动进入 wheel。迁移期可以继续使用 central `resources/strategy_cards`，待 Card resource adapter
通过 wheel/zip 测试后再移动资源。

实施时至少要把资源清单从当前的 `resources/**/*` 扩展为实际共置目录（示意）：

```toml
[tool.setuptools.package-data]
short_alpha_admission_extensions = [
  "resources/**/*",
  "strategies/**/*.yaml",
  "strategies/**/*.json",
  "data_sources/**/*.yaml",
  "market_contexts/**/*.yaml",
  "activation_policies/**/*.yaml",
  "integrations/**/*.yaml",
]
```

最终以构建后 wheel 的文件清单为准，并保留一个 zip/wheel 安装测试；不要只验证源码目录可读。

### 5.2 核心统一发现函数

新增核心 API：

```python
@dataclass(frozen=True)
class LoadedPlugin:
    kind: str
    plugin_id: str
    plugin_version: str
    api_version: str
    value: object
    distribution: str
    distribution_version: str
    module: str
    source_hash: str


def discover_namespace_plugins(
    entry_point_group: str,
    *,
    kind: str,
    required_protocol: type,
) -> tuple[LoadedPlugin, ...]:
    ...
```

`required_protocol` 只用于结构化 contract validation；不能直接依赖 `isinstance(value, Protocol)`
（除非 Protocol 明确 `@runtime_checkable`）。校验必须检查 API/version、必需属性和 callable
方法，并在 descriptor/release 为可变对象或返回重复 ID 时 fail closed。

实现位置：

```text
src/short_alpha_admission/plugins/discovery.py
src/short_alpha_admission/plugins/namespaces.py
```

`plugin_metadata()` 从单个 package 目录计算源码 hash，而不是给整个 extension distribution 共用一个 hash。这样修改策略 A 不会改变策略 B 的源码身份。

## 6. 策略插件契约

### 6.1 核心类型

在核心增加：

```python
from dataclasses import dataclass, field
from importlib.resources.abc import Traversable
from typing import Mapping, Protocol

@dataclass(frozen=True)
class StrategyRelease:
    strategy_id: str
    version: str
    builder: StrategyBuilder
    card: Traversable
    role: str
    entry_model: str
    hold_days: int
    family_id: str
    parameters: Mapping[str, object] = field(default_factory=dict)
    metadata: Mapping[str, object] = field(default_factory=dict)


class StrategyPlugin(Protocol):
    plugin_api_version: str
    plugin_id: str
    plugin_version: str

    releases: tuple[StrategyRelease, ...]


@dataclass(frozen=True)
class StrategyPluginDescriptor:
    plugin_api_version: str
    plugin_id: str
    plugin_version: str
    releases: tuple[StrategyRelease, ...]
```

放置：

```text
src/short_alpha_admission/contracts/strategy.py
```

现有 `StrategySpec` 作为运行时解析结果保留；核心把 `StrategyRelease + plugin metadata` 转换为 `StrategySpec`。扩展 package 不负责 stamping。

`validate_cards(releases)` 至少比较：`strategy_id`、`version`、`hold_days`、`entry_model`、`role`、
family/variant identity、Card 声明的数据依赖和 release 允许的参数；只要任一字段不一致就拒绝
catalog。这样 Card 是治理权威而不是第二个注册表，也避免当前 legacy `_validate_card` 只检查三项
字段造成的半校验状态。

### 6.2 单 release 策略 package

```text
strategies/oversold_rebound/
  __init__.py
  plugin.py
  implementation.py
  strategy_card.yaml
```

`__init__.py`：

```python
from .plugin import plugin

__all__ = ["plugin"]
```

`plugin.py`：

```python
from importlib import resources
from short_alpha_admission.contracts.strategy import (
    StrategyPluginDescriptor,
    StrategyRelease,
)
from .implementation import build

plugin = StrategyPluginDescriptor(
    plugin_api_version="2",
    plugin_id="oversold_rebound",
    plugin_version="1",
    releases=(
        StrategyRelease(
            strategy_id="oversold_rebound_v1",
            version="v1",
            builder=build,
            card=resources.files(__package__) / "strategy_card.yaml",
            role="Window",
            entry_model="next_vwap",
            hold_days=5,
            family_id="oversold_rebound",
        ),
    ),
)
```

`StrategyPlugin` 是供类型检查使用的 Protocol，`StrategyPluginDescriptor` 是核心提供的 frozen dataclass；扩展只能填写 descriptor，不自行实现注册容器。

Card 与 package 共置后，不能只把现有 `StrategySpec.card_path: Path` 的类型标注改成
`Traversable`：当前 loader、hash、reporting 和部分 paper/release 代码仍调用 `Path` API。
应先在核心增加一个 `CardResource` adapter（统一提供 `read_bytes()`、`read_text()`、
`identity`，并在确需外部程序时显式 materialize 到临时文件），再逐步替换这些调用点：

```text
contracts/strategy.py
config/card_loader.py
data/release.py
paper/book.py
paper/main.py
commands/paper.py
workflows/admission.py
workflows/integration.py
reporting/builder.py
plugins/resources.py
infrastructure/files.py
```

运行产物记录稳定的 `package:relative/path` resource identity，不再假设 Card 一定能转换成任意
本地绝对路径。迁移期 `Path` 通过 adapter 兼容；只有 resource adapter 和 wheel/zip 测试通过后，
才把正式 Card 从 central `resources/strategy_cards` 移入策略 package。

`CardResource` 至少提供：`read_bytes()`、`read_text(encoding)`、`sha256`、`identity` 和
`materialize()` context manager。`StrategyCard` 保存 resource identity/hash，不把临时 materialized
Path 写入长期 manifest；仅需要给旧版 YAML/报告函数时在调用边界短暂 materialize，并在退出时清理。

### 6.3 多 release 策略族 package

```text
strategies/e5c/
  __init__.py
  plugin.py
  engine.py
  variants.py
  cards/
    e5c.yaml
    value_heavy.yaml
    e6_gate_60_40.yaml
```

`plugin.releases` 显式列出已治理 releases。文件存在不等于自动发布，避免研究 variant 因扫描目录而进入 catalog。

### 6.4 CLI ID 发现

核心 `plugins/registry.py` 改为：

```python
def build_registry() -> StrategyCatalog:
    plugins = discover_strategy_plugins()
    releases = flatten(plugin.releases for plugin in plugins)
    validate_unique_ids(releases)
    validate_cards(releases)
    return stamp_and_index(releases)
```

实际实现应同时保留两个索引：`by_key[(strategy_id, version)]` 是规范索引，
`by_id[strategy_id]` 仅作为无版本兼容视图；同一 ID 出现多个版本时，`by_id` 不得随意覆盖。
Profile、CLI 和 Run Manifest 都记录二元键。不再加载 extension `StrategyCatalog.build_registry()`。

当前 `config.runtime.StrategyAllocation` 已有可选 `version` 字段，但
`plugins.registry.resolve_registry()`、`data.release.profile_requirements()` 和多个 paper 入口
仍只按 `strategy_id` 查询。迁移的第一条运行时改动应是新增
`resolve_releases(project_root, allocations)`，逐行校验 ID/version，再让旧的
`resolve_registry(project_root, ids)` 作为兼容包装；不能等到 Card 加载时才发现 Profile 选择了
错误版本。`paper/book.py` 的冻结 roster、`data/release.py` 的 release requirements、Run
Manifest 和 review 输入都要记录 `(strategy_id, version)` 与 Card resource identity/hash。

## 7. 数据插件契约

### 7.1 当前问题

当前 extension `DataSourceCatalog.provider_factory()` 通过 `if provider_id != "local_tushare"` 硬编码 provider。新增 provider 仍需修改中央 catalog。
当前核心 `DataSourcePlugin` 仍是 legacy `source_id/source_version/provider_factory` 形态；`provider_id`、
`create_provider` 等名称属于目标契约。迁移时必须提供字段/方法适配器，不能直接把下面的 Protocol
替换掉而让旧 provider 和测试同时失效。
此外，当前 extension `commands/data_refresh.py` 还把 Tushare、Akshare、GDHS 的路由和特殊参数
写在 CLI 中。迁移目标不仅是“把 command 文件搬到 core”，而是让 CLI 只提交通用的 dataset/request
给插件；供应商 SDK、dataset route 和 GDHS 这类重建流程都必须由 Data Source Plugin 自己实现。

### 7.2 目标接口

核心定义：

```python
from typing import Mapping, Protocol

class DataSourcePlugin(Protocol):
    plugin_api_version: str
    provider_id: str
    provider_version: str
    supported_datasets: frozenset[str]

    def create_provider(
        self,
        *,
        root: Path,
        project_root: Path,
        config: DataConfig,
    ) -> MarketDataProvider: ...

    def normalize(self, dataset_id: str, frame: pd.DataFrame) -> pd.DataFrame: ...
    def validate(self, dataset_id: str, frame: pd.DataFrame, trade_date: str) -> object: ...
    def publish_dataset(self, ...) -> list[dict[str, object]]: ...


class DailyDataSourcePlugin(DataSourcePlugin, Protocol):
    def create_daily_source(self, dataset_id: str, config: object) -> DailySource | None: ...

    def refresh_dataset(self, dataset_id: str, request: Mapping[str, object]) -> object: ...
```

核心 catalog：

```python
plugins = discover_data_source_plugins()
providers = {plugin.provider_id: plugin for plugin in plugins}
```

重复 `provider_id` fail closed。

`DataConfig.provider="default"` 是当前兼容别名，不是一个真实 provider。迁移期可以由 core
配置明确指定 `default_provider_id`（当前为 `local_tushare`）；当安装多个 provider 且没有明确
默认值时必须 fail closed，不能按 entry point 顺序选择。

当前 `market_data/runtime.py::local_provider_from_config` 和 `data/release.py` 仍带有
local-provider 命名；迁移期新增通用 `provider_from_config`，保留旧函数作为兼容别名并把调用点
逐步改掉。这样新增 Wind/Akshare 不会在核心 API 名称上继续暗示只有 local Tushare。

核心 `data-refresh` 编排步骤固定为：解析通用参数 → 按 `provider_id/dataset_id` 找 plugin →
调用 `create_daily_source(dataset_id, config)` 或 `refresh_dataset(dataset_id, request)` →
统一 normalize/validate/publish/receipt。核心不得出现 `if dataset_id == "gdhs"`、Tushare/Akshare
import 或 provider-specific flag；特殊参数通过 request/config 透传，并由 plugin 校验。

### 7.3 数据 package

迁移期现有 `data_sources/local_tushare.py` 等 flat module 仍由 adapter/legacy catalog 提供；
namespace v2 只收录 `data_sources/local_tushare/` 这类直接子 package，避免同一 provider 被
模块和 package 同时发现。

```text
data_sources/local_tushare/
  __init__.py
  plugin.py
  provider.py
  refresh.py
  normalize.py
  validate.py
  publish.py
  source_definition.yaml
```

新增 Wind、Akshare 或本地 Parquet provider 只加相应 package。
若 provider package 携带 schema、fixture 或 source definition，须在 `extensions/pyproject.toml`
的 package-data 中显式包含；source code 能被发现不代表非 `.py` 资源会被打包。

### 7.4 派生特征

策略共享的稳定数据衍生优先注册为逻辑数据集，例如：

```text
feature.quality.v1
feature.gdhs_score.v1
feature.industry_pit.v1
```

策略通过 provider 读取并在 Card 声明版本，不 import 其他策略 helper。只有无法成为稳定数据契约的策略专属公式才留在策略 package 内。

Data release manifest 还要记录 `provider_id/provider_version`、dataset plugin/version、API version、
source hash 和实际读取文件集合；否则“数据接口由平台统一发现”仍无法解释同一日期为何产生了
不同结果。策略 Card 的逻辑数据集版本和 provider release snapshot 必须在 preflight 一起校验。

## 8. 市场与 Activation 插件

### 8.1 Market Context

当前 `policies/regime.py` 的 snapshot 入口实际接收价格 DataFrame，history 入口才接收 provider；
因此目标协议中的 `snapshot(provider, trade_date)` 需要一个薄 adapter，统一输入数据读取、
PIT 截止日和 input fingerprint，不能直接改函数签名后丢失历史语义。

核心协议：

```python
class MarketContextPlugin(Protocol):
    plugin_api_version: str
    context_id: str
    context_version: str

    def snapshot(self, provider, trade_date: str) -> Mapping[str, object]: ...
    def history(self, provider, start: str, end: str) -> pd.DataFrame: ...
```

package：

```text
market_contexts/short_alpha_regime_v1/
  __init__.py
  plugin.py
  implementation.py
  definitions.yaml
```

### 8.2 Activation Policy

当前工作树中的 `extensions/.../policies/rotation.py` 已被删除，且审计未发现仍有 extension
消费者；因此迁移阶段不应再把它当作“待搬迁的 production 模块”。应先用测试和 `rg` 固化
“无消费者”的结论；若未来确实需要轮动，再按下面的 `ActivationPolicyPlugin` 新建有明确 ID、
输入输出和时序契约的 package。现有 `control/rotation.py` 或配置中的 policy 名称也必须单独
确认是否仍属核心运行路径，不能因文件名相同自动归类。

核心协议：

```python
class ActivationPolicyPlugin(Protocol):
    plugin_api_version: str
    policy_id: str
    policy_version: str

    def plan(
        self,
        market_context: Mapping[str, object],
        strategy_states: pd.DataFrame,
        config: Mapping[str, object],
    ) -> pd.DataFrame: ...
```

Policy 配置也使用 `(policy_id, policy_version)` 精确解析；`policy_version` 不能只是 YAML 中的
自由字符串而不对应 plugin release。旧的 `resolve_policy("activation")`/按模块名导入只保留在
兼容 adapter，不能成为新 policy 的扩展方式。

当前 `policies/activation.py::build_activation` 还把 `policy_path` 和价格 DataFrame 作为入口；
迁移时由 core 负责加载/校验 policy resource、构造 market context，再调用 plugin `plan`。
这样 policy plugin 不读任意路径，也不会把 YAML 文件路径泄漏到策略或 workflow。
对应的 core 适配点是 `workflows/admission.py` 当前的 `resolve_policy("activation")` 调用，以及
`workflows/integration.py` 当前的 `resolve_policy("regime")`/`regime_history` 调用；两处都应
改为 typed plugin resolver，并把 plugin identity 写入 manifest。

package：

```text
activation_policies/default_v1/
  __init__.py
  plugin.py
  implementation.py
  policy.yaml
```

### 8.3 时序规则

Admission：

```text
策略信号 -> 执行/评审 -> market observation -> activation recommendation
apply=false
```

Paper：

```text
market snapshot -> activation plan -> allocation ledger
apply 由 Run Profile 显式控制，默认 false
```

策略本身若使用牛熊 gate，该 gate 属于策略 package 内部公式；不得从 Admission 事后 Activation 反向注入同次历史信号。
Market Context、Activation Policy 和 Coordination Plugin 的 ID/version/source hash 也必须进入
同一 Run Manifest；否则市场状态/组合规则变化会被误记成策略源码未变的同一运行。

### 8.4 Portfolio Coordination

核心协议只接收标准化后的信号和可审计上下文：

```python
class CoordinationPlugin(Protocol):
    plugin_api_version: str
    coordination_id: str
    coordination_version: str

    def apply(
        self,
        signals: Mapping[str, pd.DataFrame],
        context: Mapping[str, object],
    ) -> tuple[Mapping[str, pd.DataFrame], pd.DataFrame]: ...
```

它可以实现“重叠去除、双重 gate、组合权重”等组合规则，但不得 import
`short_alpha_admission_extensions.strategies.<other>`，也不得调用某个 builder 的私有函数。
当前 `coordination.py` 的 E5c/industry-specific 规则应先搬到
`coordination/e5c_portfolio_rules_v1/`，并把输出报告写入标准 staging 接口；若某条规则确实是
E5c 自身信号公式，则应回到 E5c family package，而不是留在协调层。

## 9. CLI 技术方案

### 9.1 核心内置命令

当前 CLI 已通过核心 command dispatcher 统一分发基础命令，但策略 ID 仍来自 legacy
registry，`data-refresh` 仍由 extension command entry point 提供。下面是收口后的目标，
不是对当前实现的描述：

所有通用命令由核心实现：

```text
run
paper
review
strategies
data-refresh
plugins
```

extension 不再贡献策略相关 command entry point。

### 9.2 `strategies` 命令

```bash
short-alpha-admission strategies list
short-alpha-admission strategies show e5c
short-alpha-admission strategies validate e5c
```

`list` 输出：

```text
strategy_id
version
family_id
role
plugin_id
distribution
card_status
```

`show` 输出 release、Card resource identity/hash、builder module、数据依赖和 plugin source hash。

`validate` 只做发现、Card、协议和依赖声明校验，不运行市场回测。

### 9.3 通用数据刷新命令

```bash
short-alpha-admission data-refresh \
  --provider local_tushare \
  --trade-date 2026-08-05 \
  --datasets stock_daily,daily_basic
```

核心命令只负责通用参数、编排、幂等发布和状态码；Data Source Plugin 负责具体 fetch/normalize/
validate/publish。供应商专属选项通过受 schema 约束的 plugin config/request 传递，而不在 core
CLI 增加 `--tushare-*`、`--akshare-*` 或某个 dataset 的专属分支。

移除 extension 的 `short_alpha_admission.commands` entry point 后，新增数据源也不需要增加 CLI command。

## 10. 目标目录

```text
src/short_alpha_admission/
  contracts/
    strategy.py
    data_source.py
    market_context.py
    activation.py
    coordination.py
    integration.py
  strategy_sdk/
    cross_section.py
    ranking.py
    rebalance.py
    rolling_ic.py
    universe.py
  plugins/
    discovery.py
    namespaces.py
    registry.py
    data_sources.py
    market_contexts.py
    activation_policies.py
    coordination.py
    integrations.py
  commands/
    admission.py
    paper.py
    review.py
    strategies.py
    data_refresh.py

extensions/src/short_alpha_admission_extensions/
  strategies/
    e5c/
    industry_rotation/
    limit_up/
    small_cap/
    oversold_rebound/
    ...
  data_sources/
    local_tushare/
  market_contexts/
    short_alpha_regime_v1/
  activation_policies/
    default_v1/
  coordination/
    e5c_portfolio_rules_v1/
  integrations/
    analysis_v2/
  resources/
    profiles/
    research_universe.yaml
```

目标状态删除：

```text
extensions/.../registry.py
extensions/.../strategies/__init__.py 的全量 re-export
extensions/.../data_sources/__init__.py 的 provider if/else catalog
extensions/.../policies/__init__.py 的模块名动态 catalog
extensions/.../coordination.py 的跨策略 aggregate 实现
extensions/.../commands/data_refresh.py
extension 的 strategy/data/policy/coordination aggregate entry points
```

## 11. 迁移方案

### 阶段 0：冻结当前行为

新增：

```text
extensions/tests/fixtures/legacy_registry_inventory.json
extensions/tests/test_legacy_registry_inventory.py
```

记录每个现有 ID：

- version；
- builder module/name；
- Card path/hash；
- role；
- hold days；
- entry model；
- metadata；
- registry 顺序。

同时记录当前 extension wheel 里的完整非 Python resource inventory（profiles、configs、Cards、
evidence/import packages 和 source definitions）以及现有测试引用。当前工作树已有资源删除/改名，
例如旧 `resources/config/admission.yaml` 断言失败；在未判断这些变更属于正式清理还是暂时状态前，
不要把资源搬迁与插件 discovery 绑在同一提交。

选择普通、variant、overlay、event、regime、多数据六类策略固定小 fixture。

### 阶段 1：核心增加 namespace discovery（兼容旧 catalog）

修改：

```text
src/short_alpha_admission/contracts/strategy.py
src/short_alpha_admission/plugins/discovery.py
src/short_alpha_admission/plugins/namespaces.py
src/short_alpha_admission/plugins/registry.py
tests/plugins/test_namespace_discovery.py
tests/plugins/fixtures/fake_strategy_namespace/
```

在启用真实 extension namespace 前，先把 `extensions/.../strategies/__init__.py` 的 eager
re-export 改成 side-effect-free lazy compatibility facade；legacy registry 仍可按名称取得旧
builder，但 namespace discovery 不会因此导入整棵策略树。

核心 registry 解析顺序：

1. 若安装了新 strategy namespace，使用新 discovery；
2. 否则回退旧 `short_alpha_admission.registry` catalog；
3. 两种机制同时提供同一 ID 时 fail closed；
4. manifest 标记 `discovery_mode=namespace_v2|legacy_catalog_v1`。

同时把现有 Profile allocation 的可选 `version` 与 legacy registry 做一次 backfill；迁移后的新
Profile 必须填写 version，旧 Profile 只有在该 ID 唯一 release 时才允许兼容读取。

这是迁移期唯一兼容层，目标完成后删除 legacy fallback。

### 阶段 2：迁移一个垂直样板策略

优先迁移 `oversold_rebound_v1`：

```text
strategies/oversold_rebound.py
resources/strategy_cards/oversold_rebound_v1.yaml
```

变为：

```text
strategies/oversold_rebound/
  __init__.py
  plugin.py
  implementation.py
  strategy_card.yaml
```

要求：

- legacy registry 暂时不再发布该 ID；
- namespace discovery 发布该 ID；
- inventory 和信号 fixture 与迁移前一致；
- CLI 自动列出；
- wheel 包含 Card。

### 阶段 3：建立核心 Strategy SDK

当前工作树已完成“消除 builder-to-builder import”的第一步，但把这些函数集中到
extension 的 `factor_utils.py` 仍不是最终归属。下一步按函数的契约拆分：

```text
无业务语义的数学/排序原语 -> 核心 Strategy SDK
provider/PIT/字段拼接逻辑   -> 核心数据/市场契约或版本化逻辑数据集
策略专属公式               -> 所属策略族 package
```

历史跨策略引用涉及的原语包括：

```text
rolling_ic_fusion._cross_sectional_zscore
rolling_ic_fusion._industry_neutralize
rolling_ic_fusion._compute_daily_rank_ic
rolling_ic_fusion._compute_rolling_ic
rolling_ic_fusion._ic_to_weights
```

进入核心 SDK 前必须：

- 改成公开命名；
- 明确输入 schema；
- 不读文件/provider；
- 不依赖具体策略 ID；
- 增加数值 fixture；
- 保持 NaN、分组、排序语义一致。

然后让已迁移 package 使用核心 SDK；不要为了“迁移旧依赖”重新引入
`c7_regime_adaptive`、`pv_short_cycle` 到 `rolling_ic_fusion` 的 import。

### 阶段 4：按策略族迁移

推荐顺序：

1. limit-up family；
2. industry family；
3. small-cap/GDHS family；
4. moneyflow/repair family；
5. E5c family；
6. 独立 event/reversal/trend 策略。

每迁移一个 package：

- 移动实现和内部 helpers；
- 先保持 Card 在 central resources，等 `CardResource` adapter 和 wheel/zip 测试通过后再与 package 共置；
- 导出 plugin descriptor；
- 从 legacy registry 删除对应 releases；
- 运行 inventory 和信号回归；
- 禁止新增 sibling strategy import。

### 阶段 5：数据插件迁移

新增核心 data namespace discovery；把 `local_tushare` catalog 拆为自描述 package。

迁移期：

- `provider_from_config()` 优先新 provider catalog；
- 没有新插件时回退 legacy data catalog；
- provider ID 重复 fail closed；
- normalize/validate/publish fixture 不变；
- 将 `commands/data_refresh.py` 的 vendor route 和 GDHS 特殊流程移入 dataset plugin；
- core refresh 只接受通用 request，并用 plugin 返回的 source/receipt 完成同一发布流程；
- 将 `market_data/runtime.py::local_provider_from_config` 改为 generic resolver，并保留兼容别名；
- 先保持现有 `DailyRefresh`/`RoutedSource` 行为，再删除 extension command entry point。

### 阶段 6：市场和 Activation 迁移

把仍被正式运行路径引用的实现：

```text
policies/regime.py
policies/activation.py
policies/rotation.py（当前不存在；仅在未来恢复并确认有正式消费者时处理）
```

分别迁移到 Market Context / Activation packages。

若重新出现无消费者的 rotation 实现，不得继续作为存在但不生效的 production module；要么移入
`research/`，要么接入明确的 Activation plugin。

同时审计并删除 Admission 中当前仍可见的 `daily_activation -> regime_map` 死路径（若迁移期间
确需保留，必须先补上非空 producer 和时序测试，不能仅保留空 DataFrame 分支）。

### 阶段 6.5：迁移 Portfolio Coordination

当前 `coordination.py` 以 extension aggregate entry point 暴露，并直接引用 E5c 的实现函数。
新增 `coordination_namespaces` 后：

- 把跨策略规则迁移到 Coordination package；
- 将输入固定为标准 signal frames、strategy IDs、market/activation context；
- 将 `compute_cross_strategy_*` 等函数从策略模块移出，或改为只依赖标准列的本地实现；
- 先比较组合信号、重叠报告和权重结果，再删除 legacy coordination entry point；
- 组合协调规则的变更必须单独增加版本和 manifest identity，不能随任一策略源码静默变化。

### 阶段 7：CLI 收口

新增核心 `strategies` 和通用 `data-refresh`；移除 extension command entry point。

验证：

- 新增测试策略 package 后，无需修改 CLI 即可 list/show/run；
- 新增测试 provider package 后，无需修改 CLI 即可被 `--provider` 选择；
- 未知 ID 的错误列出相近候选；
- 重复 ID 在执行前失败。

### 阶段 8：删除 legacy aggregate 层

前提：

- 所有正式 registry IDs 已迁移；
- 所有正式 Profile allocation 已补齐并能精确解析 `(strategy_id, version)`；
- inventory parity；
- 正式 profiles 全部可解析；
- core/extension/wheel tests 通过；
- 至少一个固定历史 run 的 signal/execution/PnL 等价。

删除：

```text
short_alpha_admission.registry entry point
short_alpha_admission.data_sources aggregate entry point
short_alpha_admission.policies aggregate entry point
short_alpha_admission.coordination aggregate entry point
extension registry.py
legacy catalog fallback tests
```

## 12. 新增策略的最终开发流程

开发者只做：

```text
1. 新建 strategies/my_strategy/ package。
2. 实现符合 StrategyBuilder 的 build 函数。
3. 写 strategy_card.yaml。
4. 在 package 内导出 plugin descriptor。
5. 写 package 测试。
6. 如果要进入某次运行，Run Profile 引用 strategy_id/version。
```

开发者不做：

```text
不改核心 registry
不改 extension registry
不改 strategies/__init__.py
不改 pyproject entry point
不改 CLI
不改其他策略
不添加策略间 import
```

### 12.1 四种日常变更的落点

| 变更场景 | 只改哪里 | 不应改哪里 |
|---|---|---|
| 新增独立策略 | `strategies/my_strategy/`（实现、plugin、Card、测试） | core registry、extension aggregate、CLI、其它策略 |
| 新增同族 variant | 已有 family package 的 release/variant 实现和 Card；生成新的 `(strategy_id, version)` | 复制到另一个策略 package，或让 Card 单独改变算法 |
| 新增数据 provider/dataset | `data_sources/<provider>/` 的 provider/source/normalize/validate/publish/plugin | core provider `if/else`、data-refresh CLI、策略 builder |
| 新增市场状态/Activation/组合规则 | 对应 `market_contexts/`、`activation_policies/`、`coordination/` package | 策略之间互相 import、Admission 中硬编码 ID 分支 |

只调整某次运行的权重、启停、日期或 provider 选择时，修改 Run Profile/Runtime Config；这不是
新增策略，也不应创建新的 builder package。

## 13. 测试方案

### 13.1 核心 discovery

- 一个 namespace 多个 package；
- 多 distribution namespace 合并；
- 重复 plugin ID；
- 重复 strategy release ID；
- 同一 `strategy_id` 多版本的精确解析、缺省版本歧义和 `ID@version` CLI 解析；
- API version 不兼容；
- package import 失败；
- 缺少 `plugin`；
- descriptor 有副作用检查；
- package source hash 稳定；
- wheel/zip-compatible resource 读取。

### 13.2 策略隔离

新增 AST 测试：

```text
extensions/tests/test_strategy_package_boundaries.py
```

规则：

- 所有 builder module（包括迁移期仍位于 flat `strategies/` 的模块）不得 import 另一个 builder module；
- 对已迁移 package，`package.<a>` 不得 import `package.<b>`；
- 允许 import 自己 package；
- 允许 import `short_alpha_admission.strategy_sdk`；
- 允许 import稳定 contracts/market_data；
- package import 不允许读取本地数据或环境凭证。

### 13.3 插件完整性

每个 discovered strategy release 必须满足：

- 唯一 ID；
- version 非空；
- builder callable；
- Card 存在且包含 identity；
- Card ID/version/hold/entry/role 匹配；
- Card 数据依赖可解析；
- release source hash 和 Card hash 可写入 manifest。
- Profile 的 `(strategy_id, version)` 必须能精确解析到同一 release；无版本仅在唯一 release 时通过。

Coordination Plugin 另需验证：

- 不 import 任一策略 builder/private helper；
- 输入缺少某个可选策略时结果可重复且不改变其它策略信号；
- 输出 signal schema、组合权重和报告 identity 稳定；
- coordination version 进入 manifest，策略源码变更不会伪装成同一个组合规则版本。

### 13.4 行为回归

迁移前后比较：

- signal board；
- observations；
- execution board；
- holdings；
- daily PnL；
- decision table；
- allocation ledger；
- plugin identity 和 manifest。

允许变化：

- builder module path；
- Card package resource path；
- plugin discovery mode；
- package-level source hash。

不允许变化：

- strategy ID/version；
- 信号内容；
- 执行和收益；
- 风险限制；
- profile 选择语义。

### 13.5 现有测试和构建门禁的迁移清单

当前仓库已有若干测试把 legacy 结构当作契约，迁移时必须明确改测目标，而不是让它们继续
阻止新架构或被简单删除：

| 当前测试/门禁 | 当前假设 | 迁移后的断言 |
|---|---|---|
| `tests/test_architecture.py::test_every_strategy_card_is_registered_and_evidence_packages_are_owned` | 所有 Card 位于 central `resources/strategy_cards`，且 `Path(spec.card_path)` | 遍历 discovered releases，验证 descriptor Card resource 与 Card identity 一致；evidence package 仍必须被 Card 引用且随 wheel 存在 |
| `tests/test_architecture.py::test_wheels_contain_commands_resources_and_run_without_repository_pythonpath` | `data-refresh` 来自 extension wheel | `data-refresh` 的实现和帮助信息来自 core wheel；extension wheel 只提供 provider/strategy package 及其资源 |
| `tests/test_plugin_discovery.py` | 每个能力只有一个 legacy aggregate entry point | 同时覆盖 namespace entry point、多 package 合并、重复 ID fail closed，以及迁移期 legacy fallback |
| `extensions/tests/test_extension_contract.py` | 直接 import `registry`/data-source aggregate plugin | 分别加载 strategy/data namespace package 的 descriptor，并验证实现仍只依赖 core contracts |
| 各策略测试中的 `spec.card_path.exists()/read_text()` | Card 一定是真实本地文件 | 使用 `CardResource.read_*()`/identity；只在显式 materialize 测试中检查临时 `Path` |
| `tests/test_paper_roster.py`、release/book 测试 | roster 和 hash 主要按 strategy ID/Path | 按 `(strategy_id, version)` 和稳定 resource hash 冻结、恢复和比对 |

这样可以区分“行为回归”与“旧实现形状回归”：前者必须保持，后者应随迁移更新。

## 14. 分批提交边界

所有修改遵守仓库主干开发规则，直接提交 `main`；每批独立验证。

建议提交序列：

1. `test: freeze legacy plugin inventory and strategy boundaries`
2. `feat: add core namespace plugin discovery contracts`
3. `refactor: migrate oversold rebound to self-contained strategy package`
4. `refactor: promote stable factor primitives to strategy sdk`
5. `refactor: migrate <family> strategy plugin package`（逐族）
6. `feat: discover data source packages by provider id`
7. `refactor: package market context and activation policies`
8. `refactor: package portfolio coordination plugin`
9. `feat: add core strategy and data refresh cli commands`
10. `refactor: remove legacy extension aggregate catalogs`

不得在同一提交混合：

- discovery 基础设施与策略算法修改；
- package 搬迁与参数调整；
- data provider 迁移与字段语义改变；
- market plugin 迁移与 Activation 策略改变。

## 15. 验收标准

### 15.1 新增策略零中央修改

创建一个测试策略 package 后：

- 不改核心/extension registry；
- 不改 CLI；
- 不改 entry points；
- `strategies list` 自动出现；
- `run --strategies ID` 能解析；
- 删除 package 后 ID 自动消失。

### 15.2 策略隔离

- 策略 package 间 import 数量为 0；
- 全局 builder-to-builder import 数量为 0（当前工作树已满足，需由 CI 固化）；
- 历史两处对 `rolling_ic_fusion` 私有函数的依赖不回归；
- 10 个平铺 helper 全部有明确归属，`factor_utils` 和 `strategy_utils` 完成拆分；
- Coordination Plugin 不再 import `strategies.e5c` 或其它策略实现；
- 通用原语只从核心 Strategy SDK 导入。

### 15.3 数据和市场一致机制

- 新 provider package 自动被 `--provider` 发现；
- 新 market context/policy package 自动按 ID 发现；
- aggregate `if provider_id` 和按模块名 import policy 消失；
- 重复 ID、API 不兼容和缺失 descriptor 均在运行前 fail closed。

### 15.4 CLI

- CLI 无策略专属代码；
- CLI 无 provider 专属代码；
- ID 列表来自核心只读 catalogs；
- profiles 只引用 ID/version，不引用 Python module path。

### 15.5 行为安全

- legacy inventory 完整迁移；
- 代表策略信号等价；
- execution/PnL/decision 等价；
- wheel 安装模式通过；
- 核心与扩展测试通过；
- manifest 能定位到具体 package、distribution、version 和 source hash。

## 16. 风险与回退

| 风险 | 缓解 | 回退单位 |
|---|---|---|
| namespace 扫描产生 import 副作用 | descriptor 轻量规则和 import 测试 | 核心 discovery 提交 |
| wheel 中 Card 路径不可用 | 使用 `importlib.resources.Traversable`，不假设真实文件路径 | 单策略 package |
| 多 release package 重新制造 registry | release list 只存在 package 内，禁止中央汇总 | 单策略族 package |
| Strategy SDK 变成业务杂物层 | 只接收无策略 ID、无 I/O、稳定数学原语 | 单个 SDK primitive |
| 数据派生过度进入 provider | 必须有版本化逻辑数据集和 PIT contract | 单个 data plugin |
| legacy/new catalog 双重发布 | 重复 ID fail closed，迁移一个删一个 | 单策略迁移提交 |
| source hash 因搬迁改变 | manifest 明确 discovery v2；行为用 signal golden 验证 | 单 package |
| 用户已有工作区修改 | 逐文件检查，不 reset、不覆盖无关改动 | 单提交/单文件 |

## 17. 推荐首轮最小实现

第一轮只证明机制，不全面搬迁：

1. 冻结 legacy registry inventory；
2. 在核心增加 `StrategyPluginDescriptor`、`StrategyRelease` 和 namespace discovery；
3. 新增核心 `strategies list/show/validate`；
4. 迁移 `oversold_rebound_v1` 一个策略 package；
5. legacy registry 删除这一个 ID；
6. 增加策略包禁止跨 import 的 AST 测试，但先只对已迁移 package 强制；
7. 比较迁移前后信号、执行和 PnL；
8. 暂不迁移 data、market、其它策略和 CLI data-refresh。

这轮涉及核心发现机制，但业务行为只移动一个策略，回退边界清楚。验证成功后再逐族推广。

## 18. 最终判断

目标架构不是“一个更小的 extension registry”，而是：

```text
核心拥有插件协议、发现、catalog 和 CLI；
扩展只提供独立、自描述、可打包的实现；
策略族包内可复用，策略包之间完全隔离；
数据和市场能力使用同一发现范式；
新增实现不修改任何中央映射。
```

这比继续维护一个拆分后的 registry 更符合插件系统本身的目的，也更符合“新增策略只写策略”的使用预期。

### 18.1 本轮复核证据

- 当前策略目录有 39 个 builder；builder-to-builder import 为 0，精确重复函数体审计无结果。
- 核心架构/插件发现相关的 7 个定向测试通过。
- 当前 `extensions/tests/test_extension_contract.py` 有 2 个测试通过、1 个因旧
  `resources/config/admission.yaml` 已被工作树删除而失败；这属于当前资源库存待确认项，不能伪装成方案已落地。
- wheel 试跑被本地环境缺少 `setuptools.build_meta` 阻断，尚未证明目标 wheel 资源布局；方案因此保留
  明确的 wheel/zip 门禁。
- 本文没有修改业务源码；工作树中其它修改均保留，待资源库存和 legacy 迁移阶段单独处理。
