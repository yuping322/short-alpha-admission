# P0 / P1 模拟盘独立复核

入口在扩展包的 `research.paper_review`。只读已完成的模拟盘快照。手动运行，输出到一个**尚不存在**的目录。不会初始化账户、改写账本、发布报告、改标签或启动定时任务。保留原始 `REHEARSAL` 分类。无需订阅任何行情服务即可跑第一步。

## 一、核对原始记录

在仓库根目录、已安装两包的环境中运行。每个输入为包含 sessions 的账本目录，或一份独立的 paper-state 压缩包。输出放在所有账本外。

```bash
python -m short_alpha_admission_extensions.research.paper_review \
  --book /path/to/releases/saa_paper_state_*.tar.gz \
  --witness --output /tmp/saa-review-observation-01
```

- `evidence.csv` 每个账本、每天一行。用 session manifest 原始字节的 SHA-256 绑定计划版本，检查其中订单、持仓、成交、收益等文件摘要。同日重算后摘要变化则旧凭证失效。发布时间、生成时间、可用时刻和数据时间分列。
- `--witness` 单独写出 `receipts.jsonl`，仅证明这一次读取时已经看到了文件。不能回填历史时间。早期保存的独立可信凭证可按同格式输入，字段为 book、signal_date、plan_sha256、visible_at 和 source。时间必须带时区，来源须由调用人核验，本工具不认证第三方来源。多个输入中取相同账本、日期和摘要的最早可核实时刻。无时间的历史发布校验不参与。
- `execution.csv` 逐笔审计原账，`recorded.csv` 提供每日快照。净额盘核对现金加持仓市值、前后权益、收益、买卖额、手续费。旧 38 保留原账，不混入股数结算。上海时间 09:30 前为盘前，09:30 至 15:00 前为盘中（含午休），其后为收盘后。时间以**拟交易日**为准。全天成交均价及开盘价均要求盘前已可见。
- `repair.csv` 列出结构修复相关账户净买入意图、原有股数、成本前浮亏、最近两个结算日跌停拒绝数。含多策略的订单单独标记。净买入意图不代表已成交。
- `events.csv` 跟踪右侧趋势 20 日、恐慌反弹 5 日，包含分策略费用、最差累计收益、退出和观察状态。同策略批次重叠无法归因时留空。`batches.csv` 按机制与信号日跨账本去重。完整退出且有盘前计划凭证才计入不重叠候选批次。3 批仅用于首次复盘。收盘指数的起点可能与入场价不同，超额仅作诊断。
- `schedule.csv` 同列原状态、计划数与候选日历。提供交易日历时输出应调、上次和下次应调日。原记录未提供原因时显示 unexplained，不能推断为策略失效。日历范围外的下次调仓留空。

## 二、在有完整行情时重放

```bash
python -m short_alpha_admission_extensions.research.paper_review \
  --book /path/to/book \
  --calendar /path/to/exchange.csv --anchor 2026-12-18 \
  --prices /path/to/prices.parquet --benchmark /path/to/index.csv \
  --receipts /path/to/evidence/receipts.jsonl \
  --output /tmp/saa-review-replay-01
```

日期和路径为示例。选择预先冻结的开市日为起点。交易日历、行情、可选指数均支持 CSV 或 Parquet。复现需要保留输入版本和同一代码版本。

| 输入 | 列和要求 |
|---|---|
| 交易日历 | trade_date、可选 is_open（1 为开市），按日期递增。覆盖所有结算日及起点，需要下一调仓日时再提供未来开市日 |
| 行情 | trade_date、stock_code、open、vwap、close、volume 或 volume_shares、amount_cny、up_limit、down_limit、is_st_pit 或同义的 is_st_static、adj_factor 或 pct_change（百分点）。ST 须按历史当日可知状态，不能使用今日名单。可加 split_ratio。提供首个信号前至少 45 个自然日用于流动性预热。停牌提供当日零量和有效标记价 |
| 指数 | trade_date、benchmark_return（日收益小数），每次运行一个基准。按研究池分别提供相应指数 |
| 计划凭证 | 可选，见上。无可用证据时输出 unavailable，不能根据补跑反推历史可成交 |

`original_baseline` 将原股数计划交给当前版本的结算器复算。先看每天与原账的权益差额，存在偏差时先排查输入和运行版本，不能直接据此归因。`intent` 按原时间重算可行意图，`created` 仅用生成时间做敏感性分析，`verified` 取数据可得、决策、生成、可见时间的最大值，`skip` 跳过迟到订单。缺少可靠时间证据的买入不进入后两条路径。没有分钟数据，盘中或盘后首次可见的买入最多顺延一个开市日，过期作废。同标的同策略在相同执行日冲突时采用较新的意图。趋势专门的延迟试验再晚一个交易日。

各路径从空仓开始独立重算现金、整手、流动性、费用、风险上限、止损和到期退出。退出按预先给定的机械规则执行。输入为已投影的分策略可行权重，无法重建当时未归档的原始候选、不同持仓下的上游评分和目标投影。回放不改变原证据等级，不能声称是实盘或另一套完整策略重新选股。

| 对照 | 测试内容 |
|---|---|
| liquidity | 决策日以前的 20 个观测日均成交额，不足 5 个时回退当日，检查最低成交额及一手参与容量 |
| locked / loss | 仅限制结构修复的新增腿。连续两日停牌、收盘触及跌停或受限拒绝后暂停，恢复可交易后解除。另一组仅暂停存续持仓浮亏时的补仓 |
| no_trend / trend_lag | 趋势预算留现金，或趋势买入再延迟一日 |
| no_top_industry / no_top_name | 事先按该批可行权重删除最大行业或个股，无再分配 |
| double_cost / fixed_budget | 全账户费用与固定滑点翻倍，或按名义预算缩放冻结的可行意图 |

输出 paths、intents、positions、trades、blocked、comparison，空表省略。blocked 的五日变化为价格诊断，不假设能成交。comparison 中尾部为最差 5% **交易日**均值。等平均仓位基线为事后按比例缩放，指数替代用前日趋势仓位乘当日指数收益，均为分析对照。净收益和仓位均用小数。完整重跑使用新目录，避免覆盖上次结果。

## 三、调仓候选版本

`research.paper_review.candidate.build_candidate(root, sid, provider, calendar, through)` 是供只读数据提供方调用的 Python 接口。calendar 用 `strategies.review_calendar.ReviewCalendar` 构造，传入完整开市日 DatetimeIndex 和 Timestamp 起点。每次从同一起点重建缓冲名单和分批状态。信号、诊断、实际传入的参数分开返回。冻结持仓回放不会自动替换成候选信号。

显式传入 review_calendar 才使用候选日历。趋势采用两份分别按历史日期匹配的成分表，缺表或选股区间内快照超过 40 天会阻断。L3a 按策略卡 3 批、10 日轮换，使用截至调仓日可见的行业。缺少候选或遇停牌不会推迟日历起点。原入口和原固定版本保持原有默认值。候选结果需单独验证后才能讨论发布。

## 四、从历史归档重做验收

下例以 2026 年 12 月末快照为例。准备只读的完整发布包目录 BOOKS。所有输出写入新的临时目录。只在单独调用 github 和 fetch 时联网，常规复核和模拟盘不依赖它们。github 使用已登录的 gh 只读访问本仓库的 Actions。fetch 需要在独立研究环境另装 baostock，会向行情源提交查询代码与日期。已有日线可以直接从 market 开始。

```bash
PKG=short_alpha_admission_extensions.research.paper_review
D=$(mktemp -d)
python -m "$PKG.github" --since 2026-12-01 --output "$D/proof"
python -m "$PKG" --book "$BOOKS"/*.tar.gz --receipts "$D/proof/receipts.jsonl" --output "$D/audit"
python -m "$PKG.fetch" --symbols "$D/audit/symbols.csv" --start 2026-10-20 --end 2026-12-28 \
  --calendar-through 2026-12-31 --output "$D/quotes"
python -m "$PKG.market" --quotes "$D/quotes" --output "$D/prices"
python -m "$PKG" --book "$BOOKS"/*.tar.gz --receipts "$D/proof/receipts.jsonl" \
  --prices "$D/prices/bars.parquet" --benchmark "$D/prices/benchmark.csv" \
  --calendar "$D/prices/calendar.csv" --anchor 2026-12-07 --require-match --output "$D/check"
```

再次采集时使用 `python -m "$PKG.github" --previous "$D/proof/inventory.csv" --since 2026-12-01 --output "$D/proof-next"`。保留同目录下的 receipts.jsonl。新目录继承核验成功的记录和无清单的归档，失败项重试。下载不全时返回非零，检查 inventory.csv。过期且从未采集的凭证无法靠新快照恢复。增量模式信任上次本地导出，需保证来源可靠。

- 对每日归档核对 GitHub 给出的 ZIP 摘要、清单、账户订单和分策略计划。39 的旧归档只含净额订单及分策略文件摘要，标为 net_with_allocation_digest，读取原账时再校验分策略文件。缺清单的归档不产生凭证。可见时刻上界取工作流完成后的更新时间和归档更新时间中较晚者。它证明文件已存档，不证明有人读取或下单。
- 行情目录提供每只股票的不复权日线、sh.000906.csv 和 calendar.csv。成交量为股，成交额为元，pctChg 为百分数，需含 preclose、tradestatus、isST。market.json 记录来源摘要。建议用 --limits 提供含 stock_code、trade_date、up_limit、down_limit 的逐日限价表。省略时仅允许 2026 年第四季度指定板块，按前收盘价、主板 10% 和创业板及科创板 20% 估算并逐日核对高低价。特殊交易日须用真实限价，估算不能证明限价精确。示例起点用于对照，不能反推旧版调仓日期。
- --require-match 遇到净额盘的原股数路径与原账不符时中止。reproduction.csv 比较每日订单方向、股数、内部撮合、状态、拒单原因、各策略分批持仓以及现金、权益、买卖额与费用。钱款绝对误差上限为 0.01 元。第一天仅校验空仓起点。旧 38 单列，仅保留原始记录。
- pending_repair.csv 只看末日原账与已知行情，列出尚待执行的结构修复意图会触发的各条规则。repair_events.csv 逐盘逐情景按股票从首个拒单或拦截起合并五个交易日内的重复事件。包含结构修复意图的净额拒单可能同时涉及其他策略。repair_stats.csv 分别列出起始日和随后首个有量且收盘位于涨跌停之间的交易日起算的五日价格变动、最差值、最差 5% 均值与可用样本数。计量从当日 VWAP 到第 5 日收盘，空值表示未满窗口或缺数据。无法成交时仍只作为价格压力观察，不能算作可执行收益。
- 每次用完整冻结快照从头重建。趋势同日跨盘只计一批，需盘前有凭证、能独立归因、观察满 20 个交易日且有实际模拟退出才计入有效样本。提前退出也保留整个观察窗口。三批只触发人工复盘，不自动切换策略或预算。

## 只用发布回执复核

在既有命令加 `--artifact-only`。输入使用 github 收集器核过原始字节的回执，复盘时核对账本、信号日、计划摘要、来源格式、范围与时间。离线复盘依赖保存的收集器输出，不会联网重新认证手工编辑过的回执。local_read 不参与这一口径。v0139 的净额计划可按已提交的分配摘要重估，但缺少完整分腿发布证据，不能通过完整时点检查。

execution.csv 按成交保留 verified_phase 和 timing_gate。计划在 09:30 整才可见即为迟到。按 known_at、decision_at、生成时间和最早匹配发布回执的最晚者确定可执行时间。演练、补算、未分类、证据不足、日期不符与迟到分列。timing_only 仅表示满足必要时间条件。verified_baseline 最多顺延一个开盘，skip_baseline 放弃迟到计划。两者都只用于模拟对照。

`python -m short_alpha_admission_extensions.research.paper_review.trials --roster roster.csv --cards cards.csv --through YYYY-MM-DD --output audit.csv` 按策略ID对照清单和研究卡。卡片提供尝试数、入选数、研究、验证、锁箱，区间写作 YYYY-MM-DD 至 YYYY-MM-DD。保留缺卡、日期交叠与未到期状态。日期顺序正确也不能证明锁箱从未被查看。
