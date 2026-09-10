# Daily Run 1.0

`daily_run/1.0` 是每日统一组合工作流的总清单。每个交易日保存一份 manifest，至少包含：

- `trade_date`、`status`、开始/结束时间；
- AppConfig 的 `config_id`/schema/hash、`resolved_config` 与 `config_sources`；
- `unified_portfolio_v1` 的 config schema、hash 与完整 `resolved_config`；
- `portfolio`：唯一 profile/book、portfolio release/approval 路径与文件 hash；
- 数据刷新、regime、组合 Paper、检查、复核、索引和告警各阶段结果；
- 错误与降级原因、Book/Session/Review 产物路径以及 cutover 边界。

状态只允许 `COMPLETE`、`SKIPPED`、`DEGRADED`、`BLOCKED`、`FAILED`。对应退出码依次为 `0`、`0`、`3`、`2`、`1`。数据、组合合同或正式执行检查失败必须 fail-closed；纯展示阶段可以按配置降级。

同一交易日仅在 AppConfig、release 文件 hash 和 approval 文件 hash 均未变化时允许复用
已有 `COMPLETE/SKIPPED` 清单。manifest 不再含 formal/candidate 双 Book 或 isolation 字段。
