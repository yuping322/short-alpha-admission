# 现有工作迁移计划

> 文档状态：历史迁移记录。当前实现和下一步顺序以 [CURRENT_STATE.md](../operations/CURRENT_STATE.md) 与 [NEXT_STAGE_BLUEPRINT.md](../plans/NEXT_STAGE_BLUEPRINT.md) 为准。

状态说明（`2026-07-13`）：Batch 0-3 已完成第一版；Batch 4 只完成 analysis_v2 metrics bridge 和部分 Industry Heat 专项终审，通用 lockbox/gate/style/overfitting 尚未完成；Batch 5 已有新通用入口，但旧入口仍保留为 reference。本文保留迁移历史。

## 1. 迁移目标

把 `scripts/short_alpha_review.py` 已完成的能力移入 `src/short_alpha_admission/`，同时保留原始结果作为回归基线。迁移不是重写研究逻辑，也不在同一批提交里改变策略公式。

## 2. 当前函数到目标模块

| 当前函数/对象 | 目标位置 | 迁移动作 | 行为变化 |
|---|---|---|---|
| `ReviewConfig` | `config.py` | 改为强类型配置并支持 YAML | 无 |
| `STRATEGY_META` | `registry/strategy_registry.py` + YAML cards | 从代码移出 | 元数据来源改变，值保持一致 |
| `to_stock_code` | `data/loaders.py` 或现有 qsearch 公共工具 | 先找现有公共实现，再迁 | 增加异常代码测试 |
| `read_universe` | `data/universe.py` | 迁移 | 不再写死月份，manifest 记录实际文件 |
| `cross_z` | 本地 metrics utility | 迁移 | 无 |
| `amount_to_cny_m` | `data/loaders.py` | 迁移并增加显式单位配置 | heuristic 保留为兼容模式 |
| `calc_metrics/max_drawdown` | `review/metrics.py` | 迁移；可选调用 analysis_v2 bridge | 先保持旧结果 |
| `standard_daily` | `domain/ledger.py` | 被强类型 builder 取代 | admission_v1 增加会计字段 |
| `empty_signal/finalize_signal` | `domain/signal.py` | 迁移为 validator + normalizer | 严格校验，错误落表 |
| `load_industry_heat` | `strategies/industry_heat.py` | 第一批迁移 | 先保持已有 D3 输入 |
| `load_e5c` | `strategies/e5c.py` | 第二批迁移 | proxy 明确标记，后续另加真实执行版本 |
| `load_structure_repair` | `strategies/moneyflow_repair.py` | 第三批迁移 | ID 统一为 `moneyflow_repair` |
| `load_lhb_overlay` | `strategies/lhb_overlay.py` | 第四批迁移 | vendor return 只能作为迁入对照证据 |
| `cost_sensitivity` | `review/metrics.py` | 兼容迁移；新成本走 execution | legacy 行为保持 |
| `yearly_board` | `review/periods.py` | 迁移并增加固定阶段 | 增加 research/validation/lockbox |
| `holding_overlap` | `review/overlap.py` | 迁移 | 后续改为真实 holdings 输入 |
| `capacity_board` | `execution/capacity.py` + review table | 拆分计算和汇总 | 增加 participation/impact |
| `combo_board` | `review/combination.py` | 迁移 | admission_v1 使用 daily PnL 与资金占用 |
| `decision_table` | `review/decision.py` | 改为配置规则 | 规则版本写入 manifest |
| `write_memo/write_outputs` | `reporting/` | 迁移 | 输出 schema 固定化 |
| `run/main` | `orchestration/admission_runner.py` + 薄 CLI | 迁移 | 支持模式和 run ID |

## 3. 迁移批次

### Batch 0：冻结基线

状态：已完成，基线为 `legacy_baseline_20260712`。

1. 运行旧脚本一次并保存为 `var/short_alpha_review/runs/legacy_baseline_20260712/`。
2. 保存输入路径、文件大小、mtime、可计算时保存 sha256。
3. 保存旧程序参数和 qsearch git 状态。
4. 增加 golden comparison 工具，比较表结构、主键和数值容差。

验收：旧脚本可重复得到相同主键集合；若外部数据变化，必须在 manifest 中识别出来。

冻结 manifest SHA256：`58cc89022ada73ecdc3d00dd262927b64df24fc836eec961b7522a43e761d0e0`。后续比较禁止引用可变的 `latest/`。

### Batch 1：骨架和行业热度

迁入 config、domain schema、registry、reporting、industry heat adapter 和 legacy metrics。行业热度作为第一条完整链路，因为它已有信号和日收益文件、数据量小、调试成本最低。

验收：`legacy_compat` 下 industry heat 的信号数、交易日、核心指标与基线一致。

### Batch 2：真实 D3 会计

加入交易日历、tranche ledger、daily holdings、成本和可成交性接口。先使用固定小样本验证每日滚动三批仓位，再跑全量行业热度。

验收：手算 fixture 完全一致；旧非重叠 D3 与真实滚动 D3 的差异有归因表。

### Batch 3：其余三个 adapter

按 E5c -> LHB -> moneyflow 的顺序迁入。每个 adapter 单独提交和验收，不能同时修改信号公式。

### Batch 4：lockbox、gate、style、overfitting

接入 admission 评审能力、trial census 校验和 analysis_v2 bridge。只有 trial census/metrics 的完整性等级已明确，且统一 lockbox 证据存在时，决策表才允许从研究标签升级为正式准入标签。

### Batch 5：旧入口退役

旧脚本变为兼容 wrapper，输出 deprecation warning。至少保留两个完整运行周期，再考虑删除内部实现。

## 4. 迁移中的结果差异管理

每次运行生成 `migration_diff.csv`：

| 字段 | 说明 |
|---|---|
| `strategy_id` | 策略 |
| `metric` | 比较指标 |
| `legacy_value` | 旧值 |
| `new_value` | 新值 |
| `delta` | 差值 |
| `reason_code` | schema/execution/accounting/cost/benchmark/data_change |
| `accepted` | 是否符合本批预期 |
| `note` | 人工解释 |

任何无法归因的收益改善都视为迁移失败，而不是“新框架更好”。

## 5. 首批实际开发顺序

```text
1. 建 src/short_alpha_admission 包骨架
2. 加 StrategyCard 与 SignalBoard validator
3. 迁 industry_heat adapter
4. 迁 legacy metrics/reporting
5. 加 legacy baseline comparison
6. 加 rolling D3 tranche accounting
7. 加 tradability
8. 再迁 E5c/LHB/moneyflow
```

## 6. 完成定义

迁移完成必须同时满足：

- 四个策略都通过 registry 和 schema；
- `legacy_compat` 有可解释的回归结果；
- `admission_v1` 使用统一 daily PnL；
- 不再从主业务模块直接读取相邻 `analysis_v2` 源码路径；
- 主 runner 中不存在某个策略专属判断；
- 外部最终迁入包可由 `StrategyImportReader` 校验和读取；
- trial census 缺失或不完整时能稳定降级过拟合证据，不能静默计算精确 DSR/PBO/FDR；
- 旧脚本只作为兼容入口。
