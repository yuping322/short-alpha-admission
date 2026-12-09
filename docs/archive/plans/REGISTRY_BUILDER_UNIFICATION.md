> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# Registry Builder 统一接口方案（历史）

> 文档状态：历史设计方案（2026-07-24）。当前策略注册表已经位于
> `extensions/src/short_alpha_admission_extensions/registry.py`，当前入口和
> 运行方式以 [PROJECT_STRUCTURE.md](../architecture/PROJECT_STRUCTURE.md) 与
> [CURRENT_STATE.md](../operations/CURRENT_STATE.md) 为准。本文保留当时的
> 问题分析与方案，不应按其中的旧路径直接执行。

## 背景

`src/short_alpha_admission/registry.py` 当前为每个策略定义一个独立的 `_build_xxx_provider` 薄包装函数,签名固定为 `(root, start, end, *, data_provider, **kwargs)`，仅把 `data_provider` 关键字透传给底层 `strategies.build_xxx`。

截至 2026-07-24，文件里约 35 个这样的薄包装函数,大多数彼此几乎完全一样,只有少数几个 (`_build_e5c`、`_build_industry_heat_v2/v3`、`_make_e5c_variant_builder`) 带有真实后处理逻辑 (改写 `strategy_id` / `strategy_version` 字段)。

## 现状问题

1. **样板代码冗余** —— 35+ 个 `_build_xxx_provider` 函数合计约 80 行纯样板,没有任何业务含义。
2. **命名膨胀** —— 每新增一个策略就要起一个新名字 (`_build_lhb_inst_buy_neglect_hi_variants_provider` 之类),并加进 `from .strategies import (...)` 列表,容易遗漏。
3. **签名漂移** —— `Builder` 类型注释写成 `Callable[[Path, str, Optional[str]], tuple[...]]`,与实际接受的 `data_provider` 关键字参数不一致,类型检查不严。
4. **双重定义** —— `strategies.build_xxx` 与 registry `_build_xxx_provider` 一一对应,实际上是一层接口冗余。

## 目标

- 删除所有纯转发的 `_build_xxx_provider` 包装函数。
- 保留并显式标注少量有真实后处理逻辑的 builder (改写 `strategy_id` / `strategy_version` 等)。
- 统一 `Builder` 协议签名,让类型检查能正确反映 `data_provider` 关键字。
- 新增策略时无需再写薄包装,也无需扩展 `from .strategies import` 列表。

## 非目标

- 不改变 `strategies/build_xxx` 的现有签名与行为。
- 不改变 `StrategySpec` 的字段。
- 不调整策略卡片 (`.yaml`) 与 `_validate_card` 的契约。
- 不改变 `resolve_registry` / `build_registry` 的对外返回值结构与顺序。

## 设计

### 统一 Builder 协议

```python
Builder = Callable[..., tuple[pd.DataFrame, pd.DataFrame]]
```

或更严格 (Attrs/Protocol):

```python
class Builder(Protocol):
    def __call__(
        self,
        root: Path,
        start: str,
        end: str | None,
        *,
        data_provider: object,
        **kwargs: object,
    ) -> tuple[pd.DataFrame, pd.DataFrame]: ...
```

### 引入 `_adapt` 适配器

```python
def _adapt(
    fn: Callable[..., tuple[pd.DataFrame, pd.DataFrame]],
    **fixed_kwargs: object,
) -> Builder:
    """把 strategies.build_xxx 适配成 Builder 协议。

    固定 kwargs (例如 variant="multi_vote_any_two") 在适配时绑定,
    注册者后续传的 kwargs (如有) 会覆盖固定值,方便 variant 复用。
    """
    def _builder(
        root: Path,
        start: str,
        end: str | None,
        *,
        data_provider,
        **kwargs,
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        merged = {**fixed_kwargs, **kwargs}
        return fn(root, start, end, data_provider=data_provider, **merged)
    _builder.__name__ = f"_adapt_{getattr(fn, '__name__', 'unknown')}"
    return _builder
```

### 三种注册路径

| 路径 | 适用 | 用法 |
|------|------|------|
| A. 纯转发 | `build_xxx` 自带标准签名,无后处理 | `builder=_adapt(build_xxx)` |
| B. 绑定固定 kwarg | `build_xxx(..., variant=...)` 一类需要传固定 variant 的 | `builder=_adapt(build_lhb_overlay, variant="multi_vote_any_two")` |
| C. 保留独立函数 | builder 内部需要改写 `strategy_id` / `strategy_version` 等返回字段 | 显式定义 `_build_xxx`,保留现状 |

判断准则:只要 builder 内部对 `signals` / `obs` 做了 `.copy()` + 改字段 → C;否则 → A 或 B。

### 函数归类 (基于当前文件)

**A. 纯转发 (可全部替换为 `_adapt`)** —— 约 30 个:

```
_build_small_cap_enhanced, _build_small_cap_div_lowvol,
_build_small_cap_momentum, _build_gdhs_quality_fusion,
_build_rolling_ic_fusion, _build_small_cap_fusion,
_build_small_cap_quality_flow_fusion, _build_pure_small_mv,
_build_lhb_provider (with variant kwarg -> 走 B),
_build_lhb_enhancement_provider (B, variant="s_grade"),
_build_lhb_overlay_variants_provider, _build_lhb_enhancement_variants_provider,
_build_lhb_inst_buy_top30_provider, _build_lhb_inst_buy_neglect_hi_provider,
_build_lhb_inst_buy_neglect_hi_variants_provider,
_build_lhb_best_reasons_neglect_hi_provider,
_build_lhb_s_grade_neglect_hi_provider, _build_lhb_union_provider,
_build_lhb_s_grade_provider, _build_lhb_net_buy_pos_neglect_hi_provider,
_build_lhb_gap_controlled_5pct_provider, _build_lhb_inst_buy_pos_provider,
_build_lhb_net_buy_ratio_10_provider, _build_industry_heat, _build_industry_heat_v4,
_build_moneyflow, _build_structure, _build_mf_confirm,
_build_flow_netmf, _build_flow_calm,
_build_zhihu_gdhs_small_cap, _build_zhihu_momentum_fusion
```

**C. 保留独立函数**:

- `_build_e5c` (174-193):后处理 `strategy_id="e5c"`、`strategy_version="d10_v2_top30"`。
- `_build_industry_heat_v2` (200-205):改写 `strategy_version="tradable_diffusion_v2"`。
- `_build_industry_heat_v3` (208-213):改写 `strategy_version="tradable_diffusion_v3"`。
- `_make_e5c_variant_builder` (249-268):已经是工厂,内部含后处理,保持现状。

**删除**: `_build_lhb` (109-110) 这种不带 `data_provider` 的旧签名版本——未在 registry 中被引用,属死代码 (实现阶段需用 grep 再确认)。

### 注册示例 (重构后)

```python
"lhb_overlay": StrategySpec(
    strategy_id="lhb_overlay", version="vendor_event_v1",
    builder=_adapt(build_lhb_overlay, variant="multi_vote_any_two"),
    ...
),
"e5c": StrategySpec(
    strategy_id="e5c", version="d10_v2_top30",
    builder=_build_e5c,  # 保留
    ...
),
"industry_heat": StrategySpec(
    strategy_id="industry_heat", version="tradable_diffusion_v1",
    builder=_adapt(build_industry_heat_regime),
    ...
),
```

### 类型签名同步

- `StrategySpec.builder` 字段类型从 `Builder` 同步为新的 `Callable[..., ...]` 或 `Protocol`,确保 `data_provider` 关键字参与校验。
- 现存的 `_build_lhb` (不带 provider) 是签名违规的,删除后顺带把类型收紧。

## 实施步骤 (建议增量推进,每步单独可提交)

1. **步骤 1 —— 加适配器,新旧并存**
   - 在 `registry.py` 顶部加 `Builder` Protocol 与 `_adapt` 函数。
   - 改 5 个最简单的纯转发 builder 试试水 (例如 `_build_moneyflow` / `_build_structure` / `_build_mf_confirm` / `_build_flow_netmf` / `_build_flow_calm`)。
   - 同步删除对应 `_build_xxx` 函数,registry 表中改为 `_adapt(...)`。
   - 运行 `pytest` (聚焦 registry / 回归 smoke)。

2. **步骤 2 —— 推广到全部 A/B 类**
   - 批量替换剩余 25 个纯转发 builder。
   - 同步清理 `from .strategies import (...)` 列表 (仅保留被 C 类或被 `_adapt` 直接引用的名字)。
   - 全量 pytest。

3. **步骤 3 —— 类型收紧与死代码删除**
   - `Builder` 改为 Protocol,添加签名校验。
   - 删除 `_build_lhb` (旧的无 provider 版本, 若确认无引用)。
   - 文件中文 + 英文混用的注释/格式统一 (可选)。

每步对应一次 `main` 提交 (按 AGENTS.md 主干开发规则),提交信息注明步骤号。

## 验证

- `pytest tests/` —— 全量回归 (重点跑 `test_registry*.py`、`test_admission*.py`、`test_run_admission*.py` 套件)。
- `ruff check src/short_alpha_admission/registry.py && mypy src/short_alpha_admission/registry.py`。
- 对每个 spec,手工对比重构前后 builder 调用产物的 `signals.strategy_id` / `strategy_version` 字段是否一致——这是 C 类保留逻辑的等价性证据。

## 风险与回滚

| 风险 | 缓解 |
|------|------|
| `_adapt` 的 kwargs 合并顺序与某些策略现有 `**kwargs` 行为冲突 | 步骤 1 试水后跑回归,确认有 kwargs 转发的策略(目前只有 `_make_e5c_variant_builder` 内部) 不受影响;C 类保留独立函数即可规避。 |
| `Builder` Protocol 收紧导致外部调用方报错 | `Builder` 仅在 `StrategySpec` 内部使用,外部不应直接构造;改类型只影响 registry.py 自身。 |
| 删除 `_build_lhb` 误删活的引用 | 删除前用 `rg "_build_lhb\b"` 全仓搜索确认。 |
| `__name__` 不再是 `_build_xxx_provider`,日志/调试变化 | `_adapt` 中显式 `_builder.__name__ = f"_adapt_{fn.__name__}"`,仍可在 traceback 中识别;若坚持原命名,可在 `_adapt` 增 `name=` 参数。 |

## 影响范围

- 仅改 `src/short_alpha_admission/registry.py`。
- `strategies/` 子包无需改动。
- `strategy_cards/` YAML 无需改动。
- `tests/` 中如有直接 import `_build_xxx_provider` 的用例需同步改 (步骤 2 一并处理)。
