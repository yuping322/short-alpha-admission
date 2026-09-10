# Portfolio Release 消费合同

SAA 接受 FPE 的 `portfolio_release/1.0`；当前可执行 decision level 为
`STRATEGY_BUDGET`。

release 必须含 ID、decision/policy hash、状态、生效期、cash、allocations 和 audit。
每条 allocation 必须含策略 ID/版本、allocation、selected 和 reason；`selected` 必须等于
`allocation > 1e-9`。allocation 与 cash 合计必须等于 1，post-solve audit 必须 PASS 且无
hard violation。

FORWARD paper 还要求 `portfolio_release_approval/1.0`：状态为 `APPROVED`、用途为
`FORWARD_PAPER`，三个 release 标识及 `portfolio_release_sha256` 完全一致，且
`approved_by/approved_at` 非空。
该批准不产生 broker-live 权限。
