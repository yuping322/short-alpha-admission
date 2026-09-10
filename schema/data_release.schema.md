# Data Release 2.0

`data_release/2.0` 是由 Python 运行配置标识的数据快照合同，目录为：

```text
trade_date=<YYYY-MM-DD>/config=<config_sha256>/
```

manifest 必须包含 `config_id`、`config_schema_version=runtime_config/2.0`、
`config_sha256`、`resolved_config`、交易日、数据集健康检查、文件 hash 和不可变发布状态。

读取器可以只读解析旧 `profile=<yaml_sha256>` release，但新发布不得再使用 YAML profile 路径身份。验证失败或缺少必需数据集时不得发布为 DATA_READY。
