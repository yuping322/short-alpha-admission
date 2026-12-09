> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# 市场环境、策略启停与参数档案

## 1. 归属判断

市场环境识别、paper 观察是否生成候选启停计划、使用哪个已批准参数档案，属于当前运行的一部分，必须在当前项目中。

参数搜索、阈值扫描和新 profile 的发现放在工程外。当前项目不做自动调参，只执行已批准 profile 的选择。

## 2. 每日运行链

```text
T 日正式市场数据
  -> RegimeSnapshot
  -> ActivationPolicy
  -> StrategyActivationPlan
  -> paper 观察使用 approved profile 生成 T 日信号
  -> T+1 执行
```

每日保存两个不可变产物：

```text
regime_snapshot.json
activation_plan.json
```

这样事后可以回答：当日判断是什么环境、为什么启用某策略、为什么选择某套参数。

## 3. 第一版环境维度

不使用单一“牛/熊”标签，拆成对短周期策略有直接意义的状态：

| 维度 | 指标例子 | 作用 |
|---|---|---|
| 趋势 | CSI1000/全A 5/20 日收益、均线位置 | 判断顺势/逆势 |
| 波动 | 指数实现波动、QVIX | 判断风险和仓位 |
| 流动性 | 全A成交额、换手、缩放量 | 判断容量和信号可靠性 |
| 涨停生态 | 涨停/跌停数、炸板率、连板高度 | 决定情绪进攻是否开启 |
| 行业扩散 | 上涨行业占比、行业热度集中度 | 决定行业 beta 是否有效 |
| 资金承接 | 大单净流入广度、下跌承接 | 判断修复类窗口 |
| 极端风险 | 跌停扩散、指数大跌、基差/QVIX 异常 | 总体降仓或关闭 |

第一版离散状态：

```text
RISK_ON_DIFFUSION       情绪扩散、流动性正常
RISK_ON_CONCENTRATED    有行情但集中于少数板块
NEUTRAL_ROTATION        震荡轮动
REPAIR_WINDOW           下跌后承接修复
RECESSION               涨停退潮、赚钱效应下降
STRESS                  极端风险或流动性异常
UNKNOWN                 数据不足或状态冲突
```

## 4. RegimeSnapshot

必需字段：

```text
as_of_date
known_at
regime_id
confidence
trend_score
volatility_score
liquidity_score
limit_ecology_score
industry_diffusion_score
repair_score
stress_flags
input_fingerprints
model_version
```

`UNKNOWN` 不是异常兜底后继续满仓，而是保守状态：只允许明确支持 unknown 的策略，否则关闭或降至最小仓位。

## 5. ActivationPlan

每个策略每天输出：

```text
strategy_id
strategy_version
review_decision
enabled
weight_multiplier
profile_id
reason_codes
hard_blocks
effective_from
policy_version
```

启用条件按顺序：

1. strategy version 的复核证据没有明确阻塞；
2. 数据/PIT/执行健康检查通过；
3. 当前 regime 不在 forbidden regimes；
4. 存在适用于当前 regime 的 approved profile；
5. 策略和组合风险预算未超限；
6. paper profile 和人工开关没有阻止本次观察。

任何 hard block 都优先于收益判断。

## 6. 四个当前策略的环境映射

这是设计映射，不表示已经批准上线：

| 策略 | 倾向启用环境 | 倾向关闭环境 | 参数行为 |
|---|---|---|---|
| E5c | neutral rotation、正常 risk-on | stress；未验证弱期 | default/reduced 两档，暂不现场调参 |
| 行业热度 | risk-on diffusion/concentrated | recession、stress | legacy 运行口径仍可用 TopN/权重；current research skeleton 对应 `diffusion + low_turn_strong + pullback_strong` |
| 资金流修复 | repair window | systematic selloff、stress | 只有新版本重新准入后才可启用 |
| LHB overlay | risk-on event window、流动性正常 | gap/limit 不可买、stress | 只做小权重 overlay，无事件自然为 0 |

当前卡片中的 `admission_validated`、`import_validation` 等只是迁入/证据元数据；ActivationPlan 只用于 paper 观察和审计，不能把这些标签变成生产启用。系统没有 live trading。

## 7. 参数应放哪里

### 工程外

- 参数搜索；
- 新阈值发现；
- walk-forward 选择；
- regime 和参数的交互研究；
- 大量失败 profile。

### 当前项目

- 参数字段 schema；
- 最终 approved profiles；
- 每个 profile 的证据 run 和适用 regime；
- profile 的版本、hash、容量和风险上限；
- 运行时 profile 选择规则；
- 参数变更和生效审计。

## 8. 禁止在线自适应调参

第一阶段不允许根据最近收益自动连续调整阈值，也不允许在生产环境重新搜索 TopN、持有期或 gate。允许的自适应只有：

```text
当前 regime -> 从有限 approved profiles 中选择一个
```

若没有适合当前环境的 profile，正确动作是关闭或降仓 paper 观察，不是现场创造一组参数。

## 9. 参数更新流程

```text
外部完成新参数研究
  -> 作为新 profile/strategy version 迁入
  -> 统一终审
  -> 与旧 profile 做差异和切换成本评估
  -> approved
  -> activation policy 增加映射
  -> 指定 effective_from
```

不能在原 YAML 上直接覆盖旧参数，否则历史 activation plan 无法重放。

## 10. Paper 观察后的监控

市场状态适配不能只管“打开”，还要管退出：

- 当前 regime 下 rolling performance 是否落入历史分布尾部；
- paper fill/slippage 是否超过 profile 假设；
- 信号数量和容量是否异常；
- 与其他启用策略的同亏日是否上升；
- regime confidence 是否过低；
- 数据是否缺失或延迟。

触发后按 `normal -> reduced -> disabled -> review_required` 降级，禁止自动扩大权重。
