# Runtime Config 2.0

`runtime_config/2.0` 是准入、刷新、组合 Paper 和复核共享的运行配置合同。

每份已解析配置必须保存：

- `config_id`：Python preset 的稳定 ID；
- `config_schema_version`：固定为 `runtime_config/2.0`；
- `config_sha256`：对 canonical JSON（UTF-8、键排序、紧凑分隔符、禁止 NaN）计算的 SHA256；
- `resolved_config`：完整强类型配置，不包含配置文件路径；
- `config_sources`：默认值、preset、环境变量、CLI 字段和 `--set` 的来源记录。

运行身份只由配置内容决定。路径/凭证环境变量可以解析存储位置或认证信息，但不得成为策略、权重、执行合同或 policy 的隐式来源。
