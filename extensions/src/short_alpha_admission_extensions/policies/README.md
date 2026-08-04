# Policy extensions

新增 regime、activation、rotation 或 gate policy 时，在本目录增加以稳定 policy id 命名的模块，并暴露核心所需的纯函数或对象。当前 `regime.py`、`activation.py`、`rotation.py` 是从旧核心路径迁来的兼容实现，后续版本应在这里演进，不再修改核心实现。`PolicyCatalog.resolve_policy()` 会按 ID 懒加载模块；核心只依赖 `contracts.PolicyCatalog`，不会因为新增 policy 修改核心代码。
