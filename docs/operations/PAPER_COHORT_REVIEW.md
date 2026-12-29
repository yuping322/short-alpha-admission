# 模拟账升级复验指南

按[原计划](../plans/SAA_LIVE_READINESS_UPGRADE_20261229.md)核查冻结账、候选和历史反证。以下工具只在研究目录生成结果。运行前安装 SAA 与 extensions，使用锁定的 quant-core、requirements-qdata.txt 及项目依赖。输出均使用新目录。每份结论保留代码版本、来源摘要、口径、截止日和缺口。旧日盘继续用冻结标签，切换到本次源码须另行评审。

## 11 本原账与 40、42

先用 [paper_review](PAPER_REVIEW.md) 的独立导出准备归档、可信下载摘要、收据和行情。归档目录下文件名对应 daily_paper 工作流的资产名。哈希清单是文件名到 SHA-256 的 JSON 对象，须独立于所检文件取得。收据必须来自可信采集器，脚本不会联网重新认证来源。市场目录使用 bars.parquet 与 calendar.csv。

```bash
python -m scripts.review_paper_cohort --as-of 2026-12-28 \
  --archives "$ARCHIVES" --hashes "$HASHES" --receipts "$RECEIPTS" \
  --market "$MARKET" --latency-seconds 60 \
  --pilot live_pure_equity_v0140 --pilot live_pure_equity_v0142 \
  --output "$NEW_DIR/cohort"
```

去掉两个 `--pilot` 和 `--market` 可只核对版本。只读取 daily_paper 系列，未把独立 C2 或新 parallel-stock 实例混入分母。检查归档摘要、各会话声明文件、前序路径和最终冻结版本，策略卡取当期 Git 对象。缺历史 Git 对象时需完整克隆。工作流与账户版本变化时，用对应历史提交复验旧时点。

| 文件 | 用法 |
|---|---|
| books、current、strategies、version_map | 账户、正预算、策略卡版本和逐日对应关系。准入限制按复核时的统一名单。窗口日期有序仍需核对原始试验及锁箱访问。 |
| reproduction | 按历史计划股数复算股数、现金、费用、买卖额和净值。任一账日超出既有复核容差，停止情景比较。 |
| timing、sensitivity | 对已有的投影后意图，按账户入场模型筛选，再独立计算每条路径。剔除策略不重配预算。最后计划单列待执行，不计入已结算样本。 |
| summary | 输入摘要、代码版本、行数和时延假设。 |

示例额外时延为 60 秒。开盘和 VWAP 分别要求可信可见、创建、数据已知与决策时点中的最晚者加时延严格早于上海时间 09:25 和 09:30。这是时点敏感性实验，演练、手工及补跑均不升级为前瞻证据。只支持两个静态试点。无意图、无买入、无卖出分别标明。金额、成交和拒绝基于模型，不能证明实盘成交。

新生成的会话保留 `pre_sizing_signals.parquet`，包含经校验的当日 ACTIVE 信号、原顺序、原权重、资金筛选后权重与止损排除原因。结合策略、版本、日期、证券和 signal_instance，依次关联 signals、planned_orders、netted_orders 和 fills。观察数量、资金筛选前信号、投影后信号、执行意图、净额订单与成交分别计数。旧文件缺失时 pre_sizing_count 为空，不补造原始候选。拆并股及兜底卖出的成交比例使用实际执行请求股数，original_* 保留原始净额意图和拒绝原因。

## 信号与数据

```bash
QDATA_SNAPSHOT_ID="$SNAPSHOT" python -m scripts.review_qdata_parity \
  --qdata-root "$QDATA_PUBLICATION" --start 2026-06-11 --end 2026-09-10
python -m short_alpha_admission_extensions.research.paper_review.panic_pcr \
  --root . --start 2026-10-01 --end 2026-12-07 --output "$NEW_DIR/panic"
```

- qdata 对照禁回退，按日期、证券比较原价、股数、金额与均价。成交日的均价与金额除以股数都要落在高低价范围，报价及成交额允许小量取整差。异常阻断该次读数，保留原始分区交给数据发布方修复。相同比例的量额错误仍需与独立来源比对。
- 恐慌信号的宽度按复权价与同口径均线比较，价格门槛和交易限制保留原价。PCR 参考窗口止于前一日，另列只用 510050 的对照。报告按信号日解释变化，不对交易盈亏作推断。
- 固定日历复验调用 `research.paper_review.calendar_replay.replay_calendar`，传入带预热的完整交易日历及固定锚点。续跑传上次返回的 checkpoint。L3a 用 single_tranche 切换 1×30 日与 3×10 日。缺成分、行业、预热或检查点不一致时中止。仅在候选研究入口启用。
- SPEAR 到复核日若无合格新事件，禁止复用上一批信号。缺输入与选股为空分列，已有持仓沿用原退出合同。开盘与 VWAP 仍需分开做交易复验。
- C2 用 `research.paper_review.c2_shadow.replay_c2_shadow`，逐实例输入 ShadowPolicy、可信决策收据、分钟行情和中美交易日历，显式指定延迟、资金、费用及上限。第一日预热，缺证据不记交易。指数调样用 `strategies.idx_rebal_semiannual.audit_index_market` 逐证券核对未匹配行情。

## 发布包与历史反证

```bash
python -m scripts.review_fpe_compatibility "$FPE_DEMO" --timed-bundle "$FPE_TIMED"
python -m short_alpha_admission_extensions.research.paper_review.selection_review \
  "$HISTORICAL_RUN" "$NEW_DIR/history" --block 20 --seed 20261229
```

- FPE 采用 9967837 演示包及 e2e3ef6 带截止字段原包。后者应被当前消费端拒绝。禁止为兼容而删除原字段。通过演示不签发任何真实预算、授权或护照。
- 历史入口读取 standalone_strategy_daily_pnl.parquet、decision_table.csv 和 review_single_strategy_board.csv。核对整段复利收益、最好年份与去最好年份算术年化，同时另算去最好年份的复利累计收益。按同一交易日对所有策略的资金匹配超额同步循环分块，输出 10、20、40 日块长各一万次的边际区间。历史样本已查看，不做确认性检验。
- `selection_review.purged_folds` 接受完整交易日历与标签实际可知日、实际退出日。缺失、越界、落入隔离期的样本不能进入选型。默认训练、验证、外层窗口依次为 36、6、6 个月。无完整窗口时返回零折。调用方负责当时可见的候选、连续持仓与预登记。只有具备完整同族矩阵和事先固定的经济门槛才可对指定主块长向 paired_blocks 提供 thresholds 作单侧 Holm 校正。

## 2026-12-28 截面结论

11 本原账共 87 个会话。60 项正预算中 13 项涉及 8 个研究限定 ID。25 张冻结卡有 10 张时间窗口有序、10 张缺项、3 张未结束、2 张重叠。试点 40 和 42 分别有 8 和 6 个结算日可对账。40 缺真实退出验证，42 期末 6 条意图尚未结算。旧账缺失的投影前明细、真实分钟成交凭证、完整试验族和未见数据均不能由代码测试替代。所有账户继续研究观察，未产生任何实盘准入结论。
