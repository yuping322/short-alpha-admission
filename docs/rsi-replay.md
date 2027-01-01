# 股票策略交接与逐日资格

仅在隔离环境安装已审查的导出目录。把 extensions/src 的导出文件覆盖到独立的同版扩展包副本，保留 docs/evidence 原件。不要把来源不明的策略放入 Python 搜索路径。以下命令须在仓库根下运行，依赖为本仓运行环境。

```sh
PYTHONPATH=src:$ISOLATED/extensions/src:. python -m scripts.check_exported_targets \
  --folder "$ISOLATED" --market "$MARKET" --weights "$SE_WEIGHTS" --pin "$PROVENANCE_SHA" --sources "$INPUT"
PYTHONPATH=src:extensions/src:. python -m scripts.build_verified_reference "$INPUT" \
  --approval-pin "$REVIEWER_SHA" --output "$NEW_BUNDLE"
```

第一条命令只执行已安装的策略，按导出的 factor_provenance.json 外部摘要校验市场。核对上游 PASS、逻辑、CSI800、预设、权重摘要、首日和中途重启。正式交接还需 --sources 指向审批原件所在目录。三张业务表须含带时区的 known_at。用 factor_provenance.json 绑定的摘要重验原件，逐项核对价格、量额、复权尺度、股票池、行业与因子，再从原表回放。合成测试可省略 --sources，报告会保留空的来源摘要。EvaluationPanel 只供离线核对。真实观察需在经批准的数据提供方实现 stock_daily、industry_l1_pit、admitted_factor_pit 和时间戳查询。股票日线价格以未复权元每股提供，金额以元提供，行业为一级，因子值和 eligible 来自同一审核版本。策略适配层只对连续收盘价乘一次 adj_scale。

第二条命令的 policy.json 在独立窗口之前封存，固定 approved_at、start、through、engines（策略到版本的映射）、factors（五列）、benchmark、benchmark_basis、source_version、feeds、version 和 factor_id。窗口结束后审核人核对原始日账，另出 approval.json，包含全部政策字段、policy_sha256、schema=se-source-approval/v1、approved=true、reviewer、snapshot_id 和 files。files 将文件主名映射到原始 Parquet 文件的 SHA-256。独立传入审核件摘要。净收益长表 net_ledger 含 date、known_at、strategy_id、strategy_version、net_of_costs、status 和 net_return。factors 和 benchmark 同样包含日期和可知时刻。benchmark 还需 benchmark=CSI800 和 net_return。market 与各同名供数文件逐个提供。测试夹具见 tests/test_se_reference_export.py。原 export_se_reference 仅打包文件，单独使用不能满足正式来源审核。

纸盘每次汇总时从不可变会话重建 forward_eligibility.json，纳入账本摘要。SHADOW 的初始意图写入 pre_sizing_signals，配置权重为零。历史缺版、补跑和未获批会话不能追认。既有会话无需重写。
