# 正式策略迁入规范

迁入判断的是技术接入：固定逻辑、可知时间和可重建信号能否进入本仓库。它不重新证明策略有效，也不决定 FPE 是否给它非零预算。

## 迁入包

临时只读目录的文件以 [strategy_import_package.schema.md](../../schema/strategy_import_package.schema.md) 为准。必需 artifact 是：

```text
strategy_card.yaml
signal_board.parquet
reference_daily_pnl.parquet
reference_metrics.json
parameter_profiles.yaml
trial_census.json
evidence_summary.md
```

`evidence_summary` 或 `reference_metrics` 声称使用 DSR、PBO 或 FDR 时，还要有 `trial_metrics.parquet`。参数档案字段是 schema 第 4 节的 `profile_id`、`parameters`、`capacity_limit`、`risk_limits` 和 `status`，不是一组固定档案名。

`source_quality` 只使用该 schema 列出的值：`external_unverified`、`proxy`、`external_research`、`import_validated`、`admission_validated`、`paper_observed`。

## 落点

迁入后的正式文件是：

```text
extensions/src/short_alpha_admission_extensions/strategies/<module>.py
extensions/src/short_alpha_admission_extensions/resources/strategy_cards/{strategy_id}.yaml
tests/test_<name>.py
```

要进入某次运行，在扩展包 `config.py` 的 `ConfigCatalog` 里登记 Python preset。不新增运行 Profile YAML。外部研究目录、notebook 和参数扫描不进入本仓库。

## 构造协议

策略实现 `contracts/strategy.py` 的 `StrategyBuilder`：

```python
def __call__(self, root, start, end, *, data_provider, **kwargs):
    ...
    return signals, observations
```

运行时描述是 `StrategySpec`：`strategy_id`、`version`、`builder`、`card_path`、`role`、`default_weight`、`entry_model`、`hold_days`。核心通过 entry point 加载扩展 catalog，不在核心包登记具体策略类。

策略模块不读取未来收益，不扣成本，不计算净值，不写复核结论，也不修改 regime。执行、会计和 decision 在核心 `execution/` 与 `review/`。

## 复核

准入复核结论只有 `OK`、`REJECT`、`NO_DECISION`，定义在 `contracts/status.py`。缺 trial census 时，import schema 要求不能记成 `OK`，应记为 `NO_DECISION`。是否获得预算由已批准的 `STRATEGY_BUDGET` Portfolio Release 决定，不由迁入步骤决定。

策略逻辑或参数改变时按新版本迁入。已进入运行的 card 版本不覆盖。
