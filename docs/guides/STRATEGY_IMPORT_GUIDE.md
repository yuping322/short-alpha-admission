# 正式策略迁入规范

## 1. 边界

本项目不管理外部研究过程。候选可以来自任何仓库、notebook、临时脚本或人工研究，开发方式不受本项目约束。

只有当候选准备进入统一终审时，才执行一次正式迁入。迁入对象是最终可维护实现和必要证据，不包括试错脚本、失败参数、探索 notebook、临时报告和中间缓存。

## 2. 迁入前提

外部候选至少已经明确：

- 固定策略逻辑和版本；
- 固定输入数据及可知时间；
- 固定股票池、进入价格、持有期和退出规则；
- 一份可以重建的信号结果；
- 已知主要缺点和禁用环境；
- 候选参数，不再在本项目内搜索；
- 一份最小 trial census，说明同一假设下试过多少变体、搜索过什么以及最终候选怎样选出。

外部项目不需要交付失败代码、notebook 或完整研发目录，但必须按 [schema/trial_census.schema.md](../../schema/trial_census.schema.md) 提供搜索历史普查。若无法完整提供，必须声明遗漏，系统将过拟合证据降级，不能假装 DSR/PBO/FDR 已被精确校正。

## 3. 正式迁入包

迁入时提供一个临时只读目录：

```text
import_package/
  import_manifest.json
  strategy_card.yaml
  signal_board.parquet
  reference_daily_pnl.parquet
  reference_metrics.json
  parameter_profiles.yaml
  trial_census.json
  trial_metrics.parquet          # 声称 DSR/PBO/FDR 时必需
  evidence_summary.md
```

`reference_daily_pnl` 只用于对照。正式收益必须由本项目使用统一 execution/accounting 重算。

如果策略可以从正式数据源稳定重建，还需提供信号构造代码或精确定义。迁入人员将其整理成正式策略模块，不直接把外部目录复制进来。

## 4. 迁入后的正式文件

一个策略最终只增加：

```text
extensions/src/short_alpha_admission_extensions/resources/strategy_cards/{strategy_id}.yaml
extensions/src/short_alpha_admission_extensions/resources/profiles/{strategy_id}.yaml
extensions/src/short_alpha_admission_extensions/strategies/{strategy_id}.py
tests/strategies/test_{strategy_id}.py
```

必要时再增加固定小型 fixture。正式代码不携带外部研究框架、绘图逻辑、参数扫描器或自定义回测引擎。

## 5. 代码整理要求

正式策略模块只负责：

```python
validate_inputs(card, catalog) -> InputValidationResult
build_signals(card, profile, context) -> SignalBuildResult
```

禁止策略模块自行：

- 读取未来收益；
- 扣成本或计算净值；
- 不在策略模块中判断自己是否通过；
- 根据全历史现场调参；
- 修改市场状态；
- 写固定个人绝对路径；
- 复制一套 execution、accounting 或 metrics。

## 6. 迁入检查

1. 校验 manifest、card、参数和 signal schema；
2. 检查 PIT、主键、权重和数据依赖；
3. 本项目重建信号，与外部 signal 比较；
4. 用统一执行和资金会计重算收益；
5. 生成 `external_vs_admission_diff.csv`；
6. 校验 trial census，并按完整性决定过拟合证据等级；
7. 使用外部已经完成的 research/validation/lockbox 证据，系统只复核迁入后的正式实现；
8. 评估当前组合边际贡献和同 family 变体重复度；
9. 评估适用市场环境和参数档案；
10. 生成事后 `OK/REJECT/NO_DECISION`；
11. 只有 `OK` 才能由人工把策略加入 paper profile；系统不把它自动变成 live 或 production。

## 7. 差异处理

允许的差异来源：统一代码、成交过滤、成本、资金占用、基准、PIT 修复。任何无法归因的收益提升或信号差异都阻止迁入。

本项目不要求外部研究代码变规范，但迁入后的正式实现必须通过本项目测试、类型和 schema 约束。

## 8. 参数迁入

参数搜索在外部完成。迁入时只接收有限个已验证参数档案：

```text
default
offensive_hot
defensive_or_reduced
```

每个档案必须记录适用 regime、证据 run、有效日期、容量和风险限制。生产运行只能选择已批准档案，不能生成新参数。

## 9. 外部更新

策略逻辑或参数改变时，按新版本重新迁入。不能直接覆盖现有 card/profile。旧版本保留，以便回放历史 activation plan。
