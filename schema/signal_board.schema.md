# signal_board Schema 1.1

## 1. 语义

一行表示某个策略版本在 `signal_date` 对一只股票做出的一个目标仓位决策。它不是成交，不包含未来收益。执行层可以从一条信号生成零条或多条订单/成交记录。

主键：

```text
run_id + strategy_id + strategy_version + signal_date + stock_code + signal_instance
```

## 2. 必需字段

| 字段 | 类型 | 非空 | 约束 |
|---|---|---:|---|
| `run_id` | string | yes | 本次迁入验证/终审/正式运行唯一 ID |
| `schema_version` | string | yes | 固定 `signal_board/1.1` |
| `strategy_id` | string | yes | `[a-z0-9_]+` |
| `strategy_version` | string | yes | 与 strategy card 完全一致 |
| `signal_date` | date | yes | 产生信号的交易日 T |
| `signal_instance` | string | yes | 默认 `close`；同日多批信号时区分 |
| `stock_code` | string | yes | 股票主键，`sh.600000/sz.000001/bj.430047`；多资产候选暂用 `security_code` 补充 |
| `side` | string | yes | `long/flat`；第一版不支持 short |
| `signal_type` | string | yes | `holding/overlay`；Core/Window 是 admission role，不在这里重复 |
| `score_raw` | float64 | no | 原始分数，不要求跨日可比 |
| `score` | float64 | no | 策略内标准分数 |
| `rank_pct` | float64 | no | `[0,1]`，越大越优 |
| `target_weight` | float64 | yes | 策略内部目标权重，`[0,1]` |
| `hold_days` | int32 | yes | 交易日计数，`>=1` |
| `entry_model` | string | yes | `next_open/next_vwap/next_close/same_day_open/same_day_auction/same_day_intraday` |
| `known_at` | timestamp+tz | yes | 最晚一项特征可知时间 |
| `decision_at` | timestamp+tz | yes | 决策生成时间 |
| `source_quality` | string | yes | `external_unverified/proxy/external_research/import_validated/admission_validated/paper_observed`；当前没有 `live` |
| `source_artifact` | string | yes | 输入 run ID 或相对 artifact 路径 |

当前 `score/score_raw/rank_pct` 只保证**策略内部**语义，不保证跨策略可比较；缺失时现有适配器还可能填零。它们不能直接相加后称为统一 alpha。未来进入 `OPTIMIZER_ELIGIBLE` 前，策略必须另行声明 alpha 方向、标准化方法、有效期、置信度和缺失值语义，详见 [策略接入与相似性治理](../docs/architecture/STRATEGY_ADMISSION_AND_SIMILARITY.md)。

## 3. 分类与追踪字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `beta_tag` | string | beta/gate 来源，例如 `industry_mom5` |
| `alpha_tag` | string | 个股选择逻辑，例如 `limit_low_turn` |
| `regime_tag` | string | 生成信号时的市场状态 |
| `capacity_tag` | string | `tiny/small/medium/large/unknown` |
| `defect_tags` | list[string] 或 JSON string | strategy card 已登记缺点 |
| `experiment_family` | string | 同一经济假设下的搜索/变体家族 |
| `experiment_id` | string | 对应外部 trial census 的最终候选 ID |
| `parent_strategy_version` | string | 从哪个版本派生 |
| `adapter_name` | string | 构造此行的 adapter |
| `adapter_version` | string | adapter 版本/代码 SHA |

## 3.1 外部/短线策略扩展字段

`jk2bt-main/strategies/` 里的很多策略不是标准的“收盘后出信号、次日买入”，而是开盘、竞价、盘中、事件日历或 ETF/基金策略。为了先登记、后验证，允许外部候选补充以下字段。

| 字段 | 类型 | 说明 |
|---|---|---|
| `security_code` | string | 通用证券代码；股票可与 `stock_code` 相同，ETF/基金/期货用此字段表达真实标的 |
| `asset_type` | string | `stock/etf/fund/future/index` |
| `source_strategy_id` | string | 外部来源策略 ID，例如 `jk2bt_d01_first_limit_low_open` |
| `source_path` | string | 原始策略文件路径 |
| `strategy_family` | string | `D/R/E/A/T/I/X/F` |
| `loss_cluster` | string | `退潮亏/阴跌亏/震荡亏/切换亏/结构亏/独立/未知` |
| `role_tier` | string | `S1/S2/S3/S4/S5/F` |
| `entry_time_hint` | string | 原策略期望入场时点，例如 `09:30/09:26/13:00/next_open` |
| `exit_time_hint` | string | 原策略期望退出时点，例如 `11:25/14:50/D3_close` |
| `exit_rule_hint` | string | 原策略退出规则摘要 |
| `requires_intraday_data` | bool | 是否需要分钟、竞价或 tick 数据才能真实复现 |
| `requires_external_data` | bool | 是否依赖 LHB、财报、IOPV、北向、人工标签等 |
| `is_proxy_signal` | bool | 当前行是否只是替代口径，不是原始策略真实信号 |
| `admission_blocker` | string | 当前无法进入 admission 的主要原因 |

兼容规则：

- 股票策略仍以 `stock_code` 为主键；
- Gate 不写逐股票 `signal_board`，使用独立 `gate_id + gate_version` 的日频开关记录；
- ETF/基金/期货策略必须填 `security_code + asset_type`，并在进入正式多资产回测前单独评审；
- `same_day_open/same_day_auction/same_day_intraday` 只能在 `decision_at < entry_at` 被严格证明时使用；
- 竞价、排板、午盘卖出等策略如果没有对应分钟/竞价/tick 数据，必须 `source_quality=external_unverified` 或 `proxy`；
- `is_proxy_signal=true` 的结果只能进入外部/迁入证据表，不能进入正式 paper 观察。

## 4. 执行字段不属于 signal_board

下列字段由 execution 层生成，写入 `execution_board.parquet`，不得回写覆盖原始信号：

```text
entry_date, entry_price, open_gap, limit_state, is_suspended,
is_st, can_enter, requested_notional, filled_notional, fill_ratio,
commission, stamp_tax, impact_cost, reject_reason
```

分离原因：同一信号需要压测多种 entry/cost/capacity 配置。如果把执行结果塞回 signal board，会造成一条信号多套含义。

## 5. 时间规则

- 时区固定 `Asia/Shanghai`；
- 仅使用日频且无精确发布时间时，盘后数据默认 `T 18:00`，不得默认为收盘前可知；
- `known_at <= decision_at`；
- `entry_model=next_*` 时必须 `decision_at < T+1 entry_at`；
- LHB 没有可靠发布时间时按 `T after_close` 处理，最早 T+1 进入；
- 信号日不是交易日时整批拒绝。

## 6. 权重规则

- 同策略版本、同信号实例、同日 long 权重和 `<= 1 + 1e-9`；
- 空仓日不强制生成伪股票行，另由 daily PnL 记录 `is_active=false`；
- overlay 的权重语义必须在 card 中声明 `additive/replacement/filter`；
- 未成交权重不得自动分配给其他股票，除非 card 明确允许 renormalize；
- 重复股票必须由 adapter 在进入 schema 前处理，并记录聚合规则。

## 7. 校验结果

validator 输出：

```text
valid_signal_board.parquet
signal_rejections.parquet
signal_validation_summary.json
```

rejection 表保留原主键、`rule_id`、`severity`、`message` 和原始值。禁止静默 drop。

硬错误包括：主键重复、日期非法、known_at 泄漏、权重越界、未知 enum、版本与 card 不一致。软警告包括：score 全空、某日权重明显低、股票数异常和 source_quality 降级。

## 8. 与现有脚本的映射

现有 `trade_date` 迁为 `signal_date`；补 `run_id/schema_version/strategy_version/signal_instance/entry_model/decision_at/source_artifact/experiment_family/experiment_id`。现有 `known_time="T_close_or_after_close"` 必须拆为可比较 timestamp，不能继续用模糊文本进入 admission mode。
