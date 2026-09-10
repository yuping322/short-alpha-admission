# Paper Book Config 2.0

`paper_book_config/2.0` 冻结一个新 Book 的可执行合同。Book 初始化后，下列字段不可覆盖：

- `config_id`、`config_schema_version`、`config_sha256` 与 `resolved_config`；
- 策略 ID/版本/Card/source hash 和组合权重；
- 资金、成本、滑点、参与率、成交额、跳空和风险限制；
- activation/portfolio policy ID 与 hash；
- 对统一组合盘适用的 portfolio release/approval 身份。

不匹配必须 fail-closed。旧 Book 仅支持只读展示；cutover 后不得新增 Session，也不得把旧持仓、NAV 或 pending order 迁入新 Book。
