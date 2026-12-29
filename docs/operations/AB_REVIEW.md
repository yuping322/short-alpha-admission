# 可信运行和组合增量复核

独立扩展入口 `short_alpha_admission_extensions.research.ab_review`，只消费本地副本。用途是找出历史模拟中受时间、资金和组合结构影响的结果。没有修改运行账户、策略卡、调度、预算或审批状态的功能。不开展新策略挖掘。

## 从已有资料运行

使用[模拟盘只读回放](PAPER_REVIEW.md)生成的封存目录和对应原账。准备以下环境变量。

| 变量 | 内容 |
|---|---|
| REVIEW | 包含 SHA256SUMS、receipts.jsonl、release_sha256.json、market.json、schedule.csv 和各原账表的完整回放目录 |
| ARCHIVES | 与 release_sha256.json 逐字节一致的各账户发行包 |
| MARKET | 对应的 bars.parquet、calendar.csv、benchmark.csv 和 market.json |
| COHORT | 同批账户资格盘点，使用已有 current.csv、books.csv、summary.json。必须与本次凭证、账本发行包和行情一致 |
| OUT | 单独的新目录，禁止放在输入目录内或复用已有结果 |

```sh
export PYTHONPATH=src:extensions/src:.
.venv/bin/python -m short_alpha_admission_extensions.research.ab_review \
  --review "$REVIEW" --archives "$ARCHIVES" --market "$MARKET" \
  --cohort "$COHORT" --delay 0 --cutoff 09:30 --output "$OUT"
```

按[模拟账升级复验指南](PAPER_COHORT_REVIEW.md)用 `scripts/review_paper_cohort.py` 产出 COHORT，或直接移交同结构的盘点结果。current.csv 每个账户的期末正预算策略一行，至少含 book、signal_date、plan_sha256、strategy_id、allocation、roster_limit（空值表示本轮未发现名单限制）。books.csv 每账户一行，含 book、release_sha256、sessions。summary.json 的 inputs 按文件名记录 receipts.jsonl、release_sha256.json 及盘点所用行情文件的 SHA-256。盘点结果只作研究分类，永远不构成授权。

可选输入包括以下几项。

- `--styles dated.csv` 接收 stock_code、asof、pb_q、vol20_q、circ_rank。分位数用 0 至 1，排名从 1 开始。默认只匹配当日，显式设置 `--max-age-days 21` 才允许回看 21 个自然日。缺样本显示覆盖率，部分覆盖不输出全仓风格。跨日相同截面不能当成独立观察。
- `--source-check report.json` 可重复传入禁回退数据源对账报告。data_checks 按快照记录结果。未匹配或存在回退的快照不能用于绑定该 ID 的研究面板。单日匹配只说明该截面的共同键一致。
- `--studies DIR` 读取下文的完整候选快照。候选决策时点加提交延迟后必须严格早于同一模型和内部截止时间。此处只检查假设决策能否赶上，不提供独立归档证明。没有输入时照常执行冻结意图诊断，登记表逐项标记 missing_panel。缺失不得填零。

## 如何解读报告

1. 先查 summary.json 的输入摘要、模块摘要和结果清单。输出先写入临时目录，全部完成才发布。源目录保持只读。复跑指定不同 OUT，比较各表摘要即可。异常退出保留先前已发布的结果。
2. reproduction 先验证原净额账的股数、批次、成交、拒单、费用及每日权益。旧权重模型只收录账户信息。clock 按每份计划取数据已知、决策、生成、独立归档四者最晚时间，再加提交延迟。开盘模型须严格早于 09:25，全天 VWAP 须严格早于 09:30，内部截止只能收紧。只有完整可核验的归档才计时。排除迟到买入时仍保留既有仓位的退出。日线成交和估算限价均属模型假设。
3. settlement 独立对平现金、费用和期末持仓。存在未识别的公司行动现金差异时单列并阻止该账的增量判断。decisions 和 strategy_index 汇总账户与策略证据。未执行、无成交和未退出不可解释为零贡献。
4. marginal 及 marginal_daily 的差为**完整组合减对照**，对照分别留现金、去受限策略、删除单条策略或成本翻倍。正值表示保留该项的净收益更高。stress 单独比较半资金、双资金、参与率减半和滑点翻倍，只重算执行层，不重新选股。
5. repair_frozen 的差为**筛查后减原路径**。母池冻结在决策日原持仓与全部拟买股票的并集，使用滞后 ADV20、交易金额与整手门槛，不提前读取执行日。实际结算重新计算硬门槛。atk_frozen 的差为**实验减 reference**，只在已投影的意图上删减和按比例缩小，不给缺失候选重新分配资金。两表均分原时点和及时凭证两种情景。
6. timed_risk、recorded_risk 同时报账户与策略内部的市值、估值与波动暴露。overlap 分账户权益交集和股票仓归一交集。pressure 只用两本共同日期，给出基准最差一成日期及共同下跌频率。应同时查看天数与现金比例。events、batches 将同批市场事件跨账户去重，计划和未退出样本单列。

## 完整候选对照的输入合同

按[登记表](INTEGRITY_PAIRS.csv)为各研究组提供同名的 `<study>.json` 和 `<study>.parquet`。每组绑定一本账户。各组可以缺席，已提供的输入必须完整。历史成交后的持仓表无法还原当时的全池排名。

- JSON 包含 study、book、sha256（面板原始文件摘要）、plans（逐交易日原账 manifest 摘要，有序含末日）、pool_counts（交易日到全池总行数，含空日，不含末日）、decision_at（非空决策日到带时区时刻）。使用 QData 的面板需注明 qdata_snapshot_id。按冻结规则提供 top_n、exit_rank，必要时指定 industry_slots、sleeve_fraction。
- Parquet 每个 signal_date、strategy_id、stock_code 至多一行，含 strategy_version、tranche_id、industry、hold_days、target_weight、score 和带时区 known_at。每个新批次腿使用唯一 ID。目标策略传入决策日当时可用的完整合格池，同账户其他策略传入风险投影前的原始目标。上游负责按版本保存日历、分批、资格过滤、缓冲初态和数据来源，不能把后来的公告或成分倒填。执行模块复用原资金集中、组合投影、整手、净额与持有到退出逻辑。当前入口适用从空仓开始的完整静态预算历史。
- repair 传入原有排序分数。screen_cash 在原名单内剔除，screen_refill 从合格池按原分数递补。atk 使用原 BRAR 25% 和行业量价 15%，等额替换各限 15%。risk_reference 需一条可交易参照腿，strategy_id 为 risk_reference，risk60、index60 为截至当时的 60 日波动。比例上限为 1，余款留现金。
- csi500 传入当期指数池及 amt20_med、amt5_med、ret60_skip5、pe_ttm、pb。替换项由决策日及以前 20 日行情计算。l3a 提供原评分、原始 roe 代理、cashflow_ttm、assets、cashflow_period、assets_period。只替换原 20% 分项，行业内排名。
- spear6 和 spear7 的上游按相同持股数、行业与风格做匹配，提供 size_rank、value_rank、reversal_rank、event_gate、event_rank。6 号用 PS，7 号用 PS 和 PE 的混合排名。6 号事件强度需要上游按计划去重并保留 plan_id。当前模块分开比较资格和排序，不能从累计公告自行推断实际新增回购。
- sue 提供 eps_sue、yoy_fallback、ocf_to_profit。可用 selection.seasonal_eps 从 stock_code、stat_date、published_at、quarter_eps 按时点生成季度意外，需连续 13 个单季 EPS 形成当期及过去八个同比差值。缺基期或历史标准差为零时不产生该值。
- experiment_projection、experiment_intents、experiment_trades、experiment_positions、experiment_paths 可逐层核对。各组 daily_deltas 为实验减参照的每日扣费差。可交给共用 selection_review 的 paired_blocks，先登记完整检验族、最低有意义改善量、样本要求、区块长度及随机种子。validation.rolling_selection 接受 purged_folds 返回的以日期为索引的训练、验证、测试区间，输出每折候选供连续重放，不能把独立账户的历史收益直接拼接成换仓净值。

所有结果为离线诊断。调参后需建立新版本。缺真实数据、完整退出或独立验证时维持观察。即使通过统计检查也须另走正式准入、组合发布和审批。

## 验证

```sh
.venv/bin/python -m pytest -q tests/test_ab_review.py tests/test_paper_review.py
.venv/bin/python -m ruff check extensions/src/short_alpha_admission_extensions/research/ab_review tests/test_ab_review.py
```
