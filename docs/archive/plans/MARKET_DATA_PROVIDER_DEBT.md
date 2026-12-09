> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# Market Data Provider Debt — 历史绕过统一接口清单

> 文档状态：历史债务盘点（2026-07-24）。本文记录当时发现的问题和修复方向，
> 不代表当前代码仍存在这些问题，也不是当前数据接口的路径清单。当前实现和
> 当前待办以 [CURRENT_STATE.md](../operations/CURRENT_STATE.md) 为准。

当前生产实现位于扩展包：
`extensions/src/short_alpha_admission_extensions/data_sources/local_tushare.py`；
核心只保留数据契约和 provider 接口：
`src/short_alpha_admission/market_data/`。本文中的旧路径（如
`src/short_alpha_admission/data.py`、`run_admission.py`）均为盘点时的历史路径。

当前处理结果：benchmark 读取、PIT/ST 文件 mtime 和 daily-refresh overlay
mtime 已收口到 Provider；旧的 `focused_d3_v2` 实现及其直接 parquet 数据 API
已经删除，PIT ST 缺失也不再降级到静态快照。其余条目仅保留为历史审计背景。

## 背景

`MarketDataProvider`（`src/short_alpha_admission/market_data/provider.py`，`typing.Protocol`）是项目对行情/基本面数据访问的统一边界，`LocalTushareProvider`（`extensions/src/short_alpha_admission_extensions/data_sources/local_tushare.py`）是扩展包中的唯一生产实现。统一接口承担：

- `contract_for` / `validate_contract` 数据契约校验
- `ReadRecord` 与 `_paths` 上报
- `known_at` 的 PIT 决策时点
- `_source_file_mtimes` 文件级 mtime 证据（供 `source_file_mtimes` / `published_at` / `data_catalog` 使用）
- `snapshot()` 对源文件做 SHA-256 与 coverage 审计

凡是绕过 `MarketDataProvider`、直接以 `pd.read_parquet` / `pd.read_csv` 读取源数据，或在 `data.py` 旧通道里读 parquet 的位置，都会**绕开契约校验与 PIT/mtime 审计**。本文列出目前仓库里所有这类问题，并在最后一节给出建议处理顺序。

---

## 问题清单

### 1. `rolling_ic_fusion` 直读 zz500 基准（局部债）

- 位置：`src/short_alpha_admission/strategies/rolling_ic_fusion.py:341-347`
- 现状：
  ```python
  bm_path = root / "data" / "tushare" / "benchmark" / "benchmark_zz500.parquet"
  bm_df = pd.read_parquet(bm_path)
  ```
- 原因：`LocalTushareProvider.read()` 的 dispatch 里只实现了 `benchmark_csi1000`，没有 `benchmark_zz500`。策略需要中证 500 收益做波动率风险控制，于是绕过 provider 直读 parquet。
- 后果：不经过 `benchmark_zz500` 的契约校验；不进 `ReadRecord` 与 `snapshot.source_files`；`known_at` / `published_at` 都拿不到这条基准的源证据；`runner` 的 PIT 复核也漏掉它。
- 修复方向：在 `LocalTushareProvider` 增加 `benchmark_zz500` dataset（dispatch + 对应数据契约），让 `rolling_ic_fusion` 改走 `data_provider.read("benchmark_zz500", request)`。

### 2. `industry_heat.py` 整个文件走老 `data.py` 通道（最大孤岛）

- 位置：`src/short_alpha_admission/strategies/industry_heat.py:8, 19-146`
  - 引用：`from ..data import amount_to_cny, daily_basic, industry, limit_panel, require_unique, static_st_flags, stock_panel, universe, zscore`
  - `universe(root, pool)` 直读 `root/data/universe/*.txt` 文本
  - `stock_panel(root, codes, start, end)` 直读 `root/data/stocks/*.parquet`
  - `daily_basic / industry / limit_panel / static_st_flags` 全部走 `src/short_alpha_admission/data.py` 的本地 parquet 直读
- 与 `industry_heat_regime.py` / `industry_heat_enhanced.py` / `industry_heat_v4` 形成并存且不一致的同类实现：后三者均通过 `data_provider.read(...)` 走统一接口。
- 危险点：
  - `run_admission.py:34-45` 的 `VARIANTS["focused_d3_v2"]` 直接将 `build_industry_heat` 绑为 `builder`，**完全绕过 `registry.py` 的统一建设路径与 `MarketDataProvider` 注入**。任何用 `focused_d3_v2` variant 跑的回顾测试拿到的都是**未做 PIT 提升、未做契约校验、未登记 mtime** 的面板。
  - `__init__.py:2` 仍导出 `build_industry_heat`，新人/工具脚本可能继续沿用老路径。
- 后果：契约层、PIT 决策时点、审计快照、coverage 全部失守；与同 registry 下其它 v2/v3/v4 行为不一致。
- 修复方向：
  1. 让 `build_industry_heat` 接 `data_provider: MarketDataProvider` 参数，把 `universe/stock_panel/daily_basic/industry/limit_panel/static_st_flags` 全部换成 `data_provider.read(...)` / `data_provider.universe(...)`。
  2. `run_admission.py` 的 `VARIANTS["focused_d3_v2"]` 改成走 `registry.py` 的 `_build_industry_heat` 路径（即 `build_industry_heat_regime`），或者把改造后的 `build_industry_heat` 也注册进 `registry.py`。
  3. 若改造代价过高且该 variant 已无回测需求，可改计划：保留文件只做 candidate baseline，但删除 `run_admission.py` 中的注册，避免回测出"未经审计"的版本。

### 3. `data.py` 仍是完整的旧数据访问层并存（孤岛的源头）

- 位置：`src/short_alpha_admission/data.py` 约 550 行
- 现状：内部提供 `universe / stock_panel / benchmark_panel / daily_basic / industry / limit_panel / static_st_flags / moneyflow / fina_indicator / gdhs / lhb ...` 等直读 parquet 的访问器。
- 引用面：
  - 大部分策略只用其中的纯函数（`zscore`、`require_unique`、`amount_to_cny`、`normalize_vwap_price`、`stock_code`）——**合理**，是工具，不是数据通道。
  - 唯一仍把"数据访问器"当通道用的是 `industry_heat.py`（问题 #2）。
- 后果：函数仍鲜活，新代码可被意外引导回旧通道（`run_admission.py:21` 也仍 import `data.limit_panel / static_st_flags / stock_panel / normalize_vwap_price / amount_to_cny`）。
- 修复方向：
  - 问题 #2 处理后，把 `data.py` 里的数据访问器（`universe / stock_panel / benchmark_panel / daily_basic / industry / limit_panel / static_st_flags / moneyflow / fina_indicator / gdhs / lhb` 等）逐一标记 `DeprecationWarning` 或迁出文件；保留纯函数工具。
  - 配合一次 import 扫描，确保没有新增策略再 import 这些访问器。

### 4. `pit_st.build_pit_st_flags` 读取的源文件未登记 mtime（snapshot 盲点）

- 位置：`src/short_alpha_admission/pit_st.py:62` 在 `pd.read_parquet(path)` 读取 `namechange/*.parquet`。
  - `LocalTushareProvider._st_flags_pit()` 调用 `build_pit_st_flags(self.data_root, codes, ...)`。
- 现状：`build_pit_st_flags` 内部对 `namechange/*.parquet` 与 `stock_basic/static.parquet` 的读取，没有把任何路径回传给 `LocalTushareProvider._paths` / `_source_file_mtimes`。
- 后果：
  - `snapshot()` 的 `source_files` 漏掉这些被读文件 → SHA-256 审计不完整。
  - `source_file_mtimes("st_flags_pit")` 永远返回空 → `known_at` 在做 `STATIC_SNAPSHOT` / `SNAPSHOT_ASOF_APPROXIMATE` 估计时拿不到任何文件级证据，只能依赖进程读时间，而后者按协议又不得作为 PIT 证据。
  - 影响所有依赖 `st_flags_pit` 的策略（小盘股族基本都用：`small_cap_*`、`zhihu_*`、`gdhs_quality_fusion`、`industry_heat_regime` 等）。
- 与之相对照：`LocalTushareProvider._lhb_detail_summary`（文件内 `local_tushare.py:427-457`）显式登记了 mtime 到 `_source_file_mtimes["lhb_detail_summary"]`，是正确范式。
- 修复方向：让 `build_pit_st_flags` 返回其所读取的路径与各自的 mtime，由 `_st_flags_pit` 上报到 `LocalTushareProvider._source_file_mtimes["st_flags_pit"]` 并 merge 进 `_paths`。

### 5. `_per_stock` 的 `daily_refresh` overlay 文件未上报 mtime（与 #4 同型）

- 位置：`src/short_alpha_admission/market_data/local_tushare.py:581-658`（`_per_stock`）；overlay 读取见 `:599-611`。
- 现状：overlay 路径 `daily_refresh/<source>/trade_date=*.parquet` 已被加入 `paths_to_read` 并归到 `_paths`（进 `snapshot.source_files` 的 SHA-256 列表 + 字节统计），但**没有逐文件 mtime 上报到 `_source_file_mtimes`**。
- 后果：
  - `known_at` 对 overlay 增量文件的世界可见时间只能依赖进程读时间——按协议不得当 PIT 证据 → 退到 `_POLICY_HOURS["STATIC_SNAPSHOT"]` 等兜底策略。
  - 与 `_lhb_detail_summary` 的做法不一致，且与 PIT 协议有真空。
- 修复方向：`_per_stock` 把每个 overlay path 的 mtime 上报到 `_source_file_mtimes[source]`，与 #4 一起做一次接口规范化（让 `LocalTushareProvider` 内部"凡读必有 mtime 上报"成为不变量）。

### 6. Protocol 上已声明方法的 `hasattr` / `getattr` 回退防御（非 bug，但需澄清）

- 位置：
  - `src/short_alpha_admission/strategies/small_cap_universe.py:16`：`getattr(provider, "universe_history", None)`
  - `src/short_alpha_admission/data_catalog.py:249`：`hasattr(provider, "published_at")`
  - `src/short_alpha_admission/runner.py:582`：`hasattr(provider, "published_at")`
- 现状：`MarketDataProvider` 已经声明了 `universe_history` 与 `published_at`；按 Protocol 契约，规范 provider 都该实现。这三个守卫理论上永远为真。
- 问题：保持现状等于允许"不完整 provider"在运行时被静默接受，容易让人误以为可写 mock 不用补全方法；也使 reader 读代码时困惑这是允许哪类回退。
- 修复方向（任选其一）：
  1. 把 dead branch 删掉，假设所有 provider 已实现 Protocol 全部方法；
  2. 给 Protocol 套 `@runtime_checkable` 并在测试中 `isinstance(x, MarketDataProvider)` 断言；
  3. 在 Protocol 文档注释里明确：这些 `hasattr / getattr` 是为 test stub / mock / 简陋 mock provider 留的口子，并在 mock 那里补全方法，避免长期保留 dead branch。

---

## 建议修复顺序

1. **高优先级 — 问题 #2 + #3**：先把 `industry_heat.py` 改造为 Provider 通道（或让 `run_admission.py` 全面改走 `registry.py` 的 `_build_industry_heat_regime` 路径），把 `data.py` 的数据访问器层标 deprecated。一次提交把"老 `data.py` 数据通道"从生产路径拆掉。
2. **中优先级 — 问题 #4 + #5**：在 `LocalTushareProvider` 内部立"凡读必上报 mtime"不变量：`build_pit_st_flags` 与 `_per_stock` 的 overlay 都补报 `_source_file_mtimes`，恢复 snapshot/known_at 的完整证据链。
3. **低优先级 — 问题 #1**：把 `benchmark_zz500` 加入 `LocalTushareProvider.read()` 的 dispatch + 对应契约，让 `rolling_ic_fusion` 走统一接口。可在 #2 / #4 同期顺手完成。
4. **低优先级 — 问题 #6**：再统一一次 Protocol / 测试策略后清理 dead branch。

---

## 备查：相关文件清单

- `src/short_alpha_admission/market_data/provider.py`
- `src/short_alpha_admission/market_data/local_tushare.py`
- `src/short_alpha_admission/market_data/contracts.py`
- `src/short_alpha_admission/data.py`
- `src/short_alpha_admission/pit_st.py`
- `src/short_alpha_admission/data_catalog.py`
- `src/short_alpha_admission/runner.py`
- `src/short_alpha_admission/registry.py`
- `src/short_alpha_admission/strategies/industry_heat.py`
- `src/short_alpha_admission/strategies/industry_heat_regime.py`
- `src/short_alpha_admission/strategies/industry_heat_enhanced.py`
- `src/short_alpha_admission/strategies/small_cap_universe.py`
- `src/short_alpha_admission/strategies/rolling_ic_fusion.py`
- `run_admission.py`
