# Portfolio Decision Boundary

- 状态：已接受
- 日期：2026-09-03
- 对应决策：FPE `ADR-0001：组合决策层唯一所有权`

## 决策

`factor-portfolio-engine`（FPE）是跨策略组合数值优化的唯一所有者；`short-alpha-admission`（SAA）不实现第二套策略预算或股票目标优化器。

每个已批准 Portfolio Release 必须且只能有一个权威 `decision_level`：

| `decision_level` | FPE 输出 | SAA 行为 |
|---|---|---|
| `STRATEGY_BUDGET` | 策略版本和静态预算 | 调用冻结 builder，缩放并合并股票意图，只做确定性硬约束投影 |
| `STOCK_TARGET` | 账户级股票目标和交易差额 | 不调用 builder，不重新优化，只做独立复核和执行可行性处理 |

SAA 的可行性处理可以减少交易、冻结持仓、执行 T+1/停牌/涨跌停/手数约束或保留现金，但不得：

- 使用 Alpha、历史收益或风险调整收益重新选择股票；
- 把被削减的预算转移给替代股票；
- 添加权威目标中不存在的股票；
- 为填满仓位而增加风险；
- 覆盖原始目标而不保留差异和原因；
- 发布第二个 `STOCK_TARGET`。

即使可行性投影使用 QP，其目标也只能是最小化对已批准目标的偏离并满足硬约束，不得包含收益观点。SAA 的实现应使用 projection、feasibility、netting 或 execution 命名，不得新增 `portfolio/optimizer.py`。

## 证据分层

SAA 必须分别保留：

```text
target    权威目标
feasible  最新执行约束下的可执行目标
filled    实际或模拟成交
actual    账户真实持仓
```

层间变化必须带稳定 reason code，并保留 `portfolio_release_id`、输入哈希和审批记录。任何失败都不得触发新的收益寻优；只能保留最近合法 book 或执行已批准的减风险动作。

## 被取代的设计

`docs/archive/architecture/STRATEGY_ADMISSION_AND_SIMILARITY.md` 中要求在 SAA 新建 `portfolio/optimizer.py` 的 P0-08/P0-09/P0-10 组合优化方案已经被本决策取代。该文已归档，不作为现行设计。

## 实现注记

2026-12-09：`load_portfolio_release` 只接受 `STRATEGY_BUDGET`。`STOCK_TARGET` 仍是本决策允许的未来合同，当前加载会失败。上表不因这条注记改变。
