# 正式策略迁入规范

## 1. 边界

本项目不管理外部研究过程。候选可以来自任何仓库、notebook、临时脚本或人工研究，开发方式不受本项目约束。

只有当候选准备成为系统中的正式 alpha 输入时，才执行一次正式迁入。迁入首先判断技术接入是否成立，不重新证明外部策略是否优秀，也不在迁入时决定它最终是否获得组合仓位。迁入对象是最终可维护实现、冻结参数和必要的接入证据，不包括试错脚本、失败参数、探索 notebook、临时报告和中间缓存。

## 2. 迁入前提

外部候选至少已经明确：

- 固定策略逻辑和版本；
- 固定输入数据及可知时间；
- 固定股票池、进入价格、持有期和退出规则；
- 一份可以重建的信号结果；
- 候选参数，不再在本项目内搜索；
- 策略家族、父版本或来源标签；
- `score/rank_pct/target_weight` 的明确语义。

外部项目不需要交付失败代码、notebook 或完整研发目录。trial census、研究分段、策略证伪和完整历史指标属于推荐证据，不是技术接入硬门槛；如果提供并声称完成 DSR/PBO/FDR，才必须符合 [trial census schema](../../schema/trial_census.schema.md)。未提供时记录为研究置信度未知，不能声称已经精确校正过拟合。

## 3. 正式迁入包

迁入时提供一个临时只读目录：

```text
import_package/
  import_manifest.json
  strategy_card.yaml
  signal_fixture.parquet         # 固定小样本或正式 signal_board
  parameter_profiles.yaml        # 或等价的冻结参数文件
  evidence_summary.md            # 接入说明和已知差异
  reference_daily_pnl.parquet    # 可选，仅作对照
  reference_metrics.json         # 可选
  trial_census.json              # 可选；声称多重试验校正时提供
  trial_metrics.parquet          # 可选；声称精确 DSR/PBO/FDR 时必需
```

`reference_daily_pnl` 只用于对照。正式执行证据必须由本项目使用统一 execution/accounting 重算；外部收益不要求逐笔完全一致。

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

1. 校验 manifest、Card、参数、插件和 signal schema；
2. 检查 PIT、主键、权重、数据依赖和执行时间语义；
3. 在固定 fixture 或数据 release 上重建信号；
4. 对比股票集合、方向、排序和权重，按声明容差解释差异；
5. 用统一执行和资金会计验证进场、出场、容量、成本和持仓账本；
6. 登记 `family_id`、父版本和 alpha 来源，阻止精确重复注册；
7. 生成 `INTEGRATION_READY/BLOCKED` 技术结论；
8. 当统一 alpha、风险、容量和成本输入完整后，再标记 `OPTIMIZER_ELIGIBLE`；
9. trial census、历史收益和外部 research/validation/lockbox 只更新研究证据等级；
10. 是否进入 SHADOW、ACTIVE 或获得正式仓位由 profile/优化器和人工策略另行决定。

## 7. 差异处理

允许的差异来源：统一代码、数据映射、PIT 修复、成交过滤、成本、资金占用和基准。收益差异本身不阻止接入；无法归因且超过容差的**信号集合、方向、排序或权重差异**才阻止接入。

本项目不要求外部研究代码变规范，但迁入后的正式实现必须通过本项目测试、类型和 schema 约束。

## 8. 参数迁入

参数搜索在外部完成。迁入时只接收有限个已验证参数档案：

```text
default
offensive_hot
defensive_or_reduced
```

每个档案必须记录版本、有效日期、容量和风险限制；适用 regime 与外部证据可以作为推荐元数据。正式运行只能选择已冻结档案，不能现场搜索新参数。

## 9. 外部更新

策略逻辑或参数改变时，按新版本重新迁入。不能直接覆盖现有 card/profile。旧版本保留，以便回放历史 activation plan。

相似策略的完整处理不在迁入阶段完成。迁入只阻止精确重复并登记 family/lineage；行为相似性由独立的 alpha similarity 层计算，最终权重由带 family 和冗余约束的优化器决定。详见 [策略接入、相似性治理与统一 Alpha 工作盘点](../architecture/STRATEGY_ADMISSION_AND_SIMILARITY.md)。
