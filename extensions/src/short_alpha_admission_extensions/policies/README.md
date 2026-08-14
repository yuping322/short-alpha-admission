# Policy extensions

新增 regime、activation 或 gate policy 时，在本目录增加以稳定 policy id 命名的模块，并暴露核心所需的纯函数或对象。`regime.py` 和 `activation.py` 是当前两类 policy 的唯一实现位置。`PolicyCatalog.resolve_policy()` 会按 ID 懒加载模块；核心只依赖 `contracts.PolicyCatalog`，不会因为新增 policy 修改核心代码。

Activation policy 只生成 paper 观察计划和审计证据。`minimum_admission_status`、
`current_production_eligible` 等旧字段仍可出现在冻结配置中，但只是 fail-closed
兼容门槛；最终运行状态必须以核心的 `READY/BLOCKED`、`SUCCEEDED/FAILED`、
`OK/REJECT/NO_DECISION` 为准，当前没有 live routing。
