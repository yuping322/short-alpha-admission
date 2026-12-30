# Unified Forward Paper Trading

## 当前边界

可写 Book、release 合同和 cutover 规则见 [当前状态](CURRENT_STATE.md)。下面只写调用方式。

## 唯一日常入口

```bash
short-alpha-admission daily
```

路径可以通过环境变量提供：

```bash
export SAA_PORTFOLIO_RELEASE_ROOT=/approved/releases
export SAA_PORTFOLIO_APPROVAL=/approved/portfolio_approval.json
short-alpha-admission daily --date YYYY-MM-DD
```

也可以显式传入单日文件：

```bash
short-alpha-admission daily --date YYYY-MM-DD \
  --portfolio-release /approved/portfolio_release.json \
  --portfolio-approval /approved/portfolio_approval.json
```

每日顺序为：交易日和补漏 → release/approval 强校验 → 数据刷新与不可变 release → regime → 统一组合 Paper → 账户级风险投影与成交检查 → Review/Index/告警。数据或组合合同失败为 `BLOCKED`；纯展示失败可为 `DEGRADED`。

## Book 初始化与切版

先用无写入计划确认解析结果：

```bash
short-alpha-admission paper --date YYYY-MM-DD --plan
```

首次建立统一 Book：

```bash
short-alpha-admission paper --date YYYY-MM-DD \
  --set paper.action=cutover \
  --portfolio-release /approved/portfolio_release.json \
  --portfolio-approval /approved/portfolio_approval.json
```

Book 冻结 runtime config hash、策略/Card/source hash、执行合同、activation policy 和 portfolio release 身份。任何资金、权重、成本、滑点、参与率、风险或 policy 不一致都 fail-closed。后续应运行 Session 使用：

```bash
short-alpha-admission paper --date YYYY-MM-DD \
  --portfolio-release /approved/portfolio_release.json \
  --portfolio-approval /approved/portfolio_approval.json
```

## 数据与复核

```bash
# 刷新、发布并验证统一组合依赖
short-alpha-admission data-refresh --date YYYY-MM-DD

# 只验证已有 release
short-alpha-admission data-refresh --date YYYY-MM-DD --set refresh.action=verify

# 生成统一复核入口
short-alpha-admission review --book unified_portfolio_v1 --open
```

每个 Session 以 T 日数据生成 T+1 planned order，下一 Session 结算已保存订单，不回算昨日信号。相同日期、相同配置和相同外部合同的调用幂等；release/approval 文件字节变化会使幂等身份变化并重新强校验。

状态只允许 `COMPLETE`、`SKIPPED`、`DEGRADED`、`BLOCKED`、`FAILED`；退出码分别为 `0`、`0`、`3`、`2`、`1`。

## 统一盘 ETF 对照回放

```bash
short-alpha-admission etf compare-book \
  --source var/etf_book_comparison_20261210/frozen_adjusted \
  --start <首个评估交易日> --end <末个评估交易日> \
  --reserve-weight 0.10 --output var/etf_comparison_run
```

默认读取 `SAA_STATE_ROOT/short_alpha_review/paper/unified_portfolio_v1`。账本副本可用 `--book` 指定。回放要求区间及上一交易日的完整 `FORWARD` Session，校验已批准释放记录、工件哈希、账本资金连续性及可用资金。输出独立的逐日账本、目标、汇总和输入哈希。研究工件写在源 Book 外。

四组共用股票持仓、成交和费用。对照期初从现金圈定 10% 净资产，分别留现金或用于固定无权益、月度无权益动量、月度无权益风险平价。固定组每月复位为黄金 25%、10 年国债 25%、30 年国债 15%、货币 ETF 35%。ETF 子账户按次日开盘近似计价，向实际买卖金额计提单边 10／20 bp，包含首次建仓及每月再平衡，按前 20 日均额的 2% 限制成交。受限卖单保持持仓，受限买单保留现金。股票与 ETF 子账户之间期中没有资金划转，股票绝对数量和市值路径可逐日核对。

行情可使用 `etf fetch` 冻结的快照，或 `saa_etf_adjusted_prices/1.0` 清单加 `adjusted_bars.parquet` 和 `trade_calendar.parquet`。调整后行情列为 `ts_code,trade_date,open_adj,close_adj,amount_cny`，交易日历列为 `trade_date`，两个文件均需在清单中提供 SHA-256。连续份额和日线开盘近似适用于研究，正式执行仍需按手数、实际费用、限价和成交时段验证。[首轮历史检查](../archive/research/UNIFIED_ETF_BOOK_COMPARISON_20261210.md)

## GitHub 例行模拟盘

### 稳定代码和补丁

GitHub 从默认分支 `main` 加载定时入口。十套模拟盘和共享 C2 盘前检查分别检出自己工作流内的 `RUNTIME_TAG`，在读取账本前核对 `RUNTIME_SHA`。标签缺失或提交号不符就停止。运行摘要记录标签和实际提交。新结算的 manifest 使用实际运行代码的提交号。历史账本不改写。

| 任务 | 运行代码标签 | 工作流 |
| --- | --- | --- |
| 38 | `paper-v0138-r1` | `daily_paper.yml` |
| 39 | `paper-v0139-r1` | `daily_paper_v0139.yml` |
| 40 | `paper-v0140-r1` | `daily_paper_v0140.yml` |
| 41-B | `paper-v0141-b-r2` | `daily_paper_v0141_b.yml` |
| 42 | `paper-v0142-r1` | `daily_paper_v0142.yml` |
| 43-B | `paper-v0143-b-r2` | `daily_paper_v0143.yml` |
| ATK v0100 | `paper-atk-v0100-r2` | `daily_paper_atk_v0100.yml` |
| ATK v0201 | `paper-atk-v0201-r2` | `daily_paper_atk_v0201.yml` |
| SPEAR v0100 | `paper-spear-v0100-r3` | `daily_paper_spear_v0100.yml` |
| SPEAR v0200 | `paper-spear-v0200-r4` | `daily_paper_spear_v0200.yml` |
| C2 盘前检查 | `paper-c2-r2` | `c2_premarket_gapguard.yml` |

原七套模拟盘和 C2 的首版共用已验证的 `9c8c59d`。当前部署以各工作流的标签和完整 SHA 为准。`paper-state-*` 仅用于滚动账本备份。CI、只读账本巡检和按开关运行的候选任务继续使用开发分支。修改 `main` 上的工作流定义仍会影响调度、依赖安装和运行环境。

1. 单线修复从该工作流当前标签切出临时维护分支，例如 `release/paper-v0143-b-r3`。只合入该修复和测试，完成回归验证。常规开发继续在 `main`。
2. 在修复提交上新建带注释标签，如 `paper-v0143-b-r3`。保留旧版本，禁止覆盖已发布的代码标签。将修复同步回 `main`，仅修改目标工作流的 `RUNTIME_TAG` 和 `RUNTIME_SHA`。先推送标签或与工作流原子推送。
3. 从 `main` 手动复核最新已发布交易日，38、39 勾选 `verify_only`，其他账户保持 `initialize=false`。核对摘要、CI 和账本日期后删除临时分支。回滚代码时同时恢复之前的标签和 SHA，先确认账本格式兼容。
4. 公共修复需在各受影响版本上分别验证并发布。共享 C2 标签只控制独立的盘前检查，41-B、43-B 收盘任务内的 C2 逻辑由各自标签控制。

补账任务 `paper_recovery.yml` 仅在定时执行时下发缺失的场次，手工运行只预览。下发后间隔 90 秒再读取下一本账，减少不同托管执行器同时访问数据源造成的 IP 限额冲突。全部下发后再等待最多 10 分钟，按 Release 文件、摘要及结算日期复核。未确认发布时任务失败，后续轮次会重新检查进度。

### 38 和 39

38 的 `live_low_turnover_v1_rehearsal` 延续原记账方式，39 的 `live_low_turnover_50w_v0139` 按账户净额股数结算。两条线均为 `REHEARSAL`，不向券商下单，补跑结果不能当作当日冻结的前瞻证据。

工作日北京时间 38 在 20:23、21:17、22:05 调度，39 在 20:37、21:31、22:11 调度。20:00 前只处理之前的交易日。遇到日历缺口时先核对上交所日历，无法确认则阻断，不写休市标记。每次检查以摘要中的结算日和 `state.json` 的 `last_trade_date` 为准。

日报上传后才生成发布校验记录并备份账本。缓存过旧或失效时从 `paper-state-v0138` 或 `paper-state-v0139` 恢复，两者均不可用时停止。手动补跑从 `main` 触发，使用默认账本并将 `code_ref` 留空。显式覆盖代码版本仅适用于独立实验账本。仓库公开，Release 和运行产物不得包含真实账户资料或凭证。

### 40 纯股票模拟盘

`daily_paper_v0140.yml` 按固定代码标签运行 `live_pure_equity_v0140`，按账户净额股数结算。初始资金为 100 万元，5 个有权重的策略合计 90%，另有 8 个零权重观察策略。跳过 ETF 刷新。北京时间工作日 20:51、21:47、22:29 调度。首轮可以复用 39 或 38 的行情缓存，账本、缓存写入、报告和 `paper-state-v0140` 备份均独立。

第一次在开市日收盘后手动运行并勾选 `initialize`。当缓存或备份标签已存在时，初始化会被拒绝。此后例行任务和手动补跑都不勾选该项。沪深 300 成分股取结算日及之前的最新快照，超过 40 天或覆盖率不足 95% 时停止结算。

### 新增模拟盘和版本命名

版本后缀沿用 41 的区分方式。A 表示纯股票路线，B 表示正交混合路线。这是展示名称，保留已有配置 ID、工作流文件名和备份标签。以下时间均为工作日北京时间的计划触发时间，Actions 可能排队。

| 展示名称 | 配置及账本 | 定时结算 | Release 标签 |
| --- | --- | --- | --- |
| v0.1.41-B 正交混合 | `live_ortho_hybrid_v0141` | 20:55、21:51、22:33 | `paper-state-v0141-b` |
| v0.1.42 纯股票 Slim4 | `live_pure_equity_v0142` | 21:03、21:59、22:41 | `paper-state-v0142` |
| v0.1.43-A 纯股票 Micro-BRAR | `live_pure_equity_v0143` | 仅配置，无独立调度 | 无 |
| v0.1.43-B 正交混合 C2 + Engine 8 | `live_ortho_hybrid_v0143` | 20:59、21:55、22:37 | `paper-state-v0143` |
| ATK v0100 进攻型 | `live_attack_v0100` | 21:07、22:03、22:45 | `paper-state-atk-v0100` |
| ATK v0201 五策略 | `live_attack_v0201` | 21:13、22:23、22:57 | `paper-state-atk-v0201` |
| SPEAR v0100 | `live_spear_v0100` | 21:19、22:17、22:53 | `paper-state-spear-v0100` |
| SPEAR v0200 | `live_spear_v0200` | 21:25、22:27、22:59 | `paper-state-spear-v0200` |

推送到 `main` 的 CI 和早间巡检均核对十套账本与共享 C2 的运行标签。可在仓库内执行 `python scripts/check_paper_ledgers.py --runtime-only` 只读检查远端提交，包括带注释标签。

SPEAR v0200 分配主线 40%、回购 40%、缺口 20%，双核心策略仅观察。收盘前置检查按交易日逐一核实最近 60 个交易日的回购公告文件和采集凭证，不能用行情缓存日期推断事件覆盖。明确查无公告可保留空表，请求失败则阻断。手动指定已结算日和 `warm_only=true` 可以单独修复缓存，不生成历史订单，不覆盖已发布的模拟账本。12 月 21 日首日使用 r3，无挂单，r4 补齐历史数据供后续结算使用。

41-B、43-B、ATK 两套及 SPEAR v0100 的收盘 C2 输入必须包含三只 ETF 在目标日的有效开盘价与收盘价。Yahoo 历史未覆盖时使用 Tushare 基金日线，再尝试腾讯不复权日线。日志中的 `etf_target_sources` 逐只记录实际来源。缺失时停止，不借用前后交易日的价格。

新增账本仅首次建档使用 `initialize=true`，恢复及同日复核使用默认值。已有账本不要重新初始化。43-A、41-A、ATK v0200 未加入上述调度。以上账户均为模拟账本。

SPEAR v0100 从 r2 起仅对同名配置和账本的净额模拟交易使用独立策略额度。基础配置为 60% / 30% / 10%。线性趋势和恐慌策略分别按 40% 和 20% 的额度乘以各自信号使用比例，剩余额度分配给主趋势策略。总仓、单票、行业上限分别为 100%、15%、40%。实际下单仍受信号、持仓、整手及账户风控限制。订单 `strategy_allocation` 保存信号日的策略额度，T+1 使用这份记录。公共策略卡和其他账户维持原有限额。

### 混合账户的核验边界

- 盘前 C2 在工作日北京时间 09:26 执行。预热探针提前等待，窗口外探针不代表有决策。08:53 和 09:26 两轮即使延迟到达，也必须找到当日已按时发布的凭据，或自行完成盘前检查。缺数据时在 09:30 前按剩余时间重试。SPY 和 VIX 必须覆盖 XNYS 最近两个已结束交易日，主源缺失时分别回查 Yahoo 短期图表及 Cboe 历史数据。禁止退回更早的共同交易日。仅在有效产物上传成功后写入当日成功缓存。历史回放和 09:30 之后的结果标记为仅复核。盘前报告不会写入收盘账本。收盘策略适配器只读取已完成的隔夜区间，不能用次日开盘数据生成当晚订单。盘前建议和债券停泊目标均不能当作账户成交。
- Engine 8 查询中证指数公司公告目录。核验无相关公告时保存原始响应、散列和实际查询时间，以便区分无事件与缺来源。检出可能相关的公告时，需要核对真实公告名单和当日发布凭证。来自指数权重快照的变动不能替代公告日。没有合格证据时，有正权重的账户会阻断，观察策略在日报单独标注。
- 账本巡检 `paper_ledger_health.yml` 计划于周二至周六 10:43 读取上交所上一交易日，并核对十套工作流启用状态和 Release 附件的日期、大小、上传状态及 SHA-256 元数据。失败时查看 Actions 摘要，不写账本，不自动重建。此检查不重新计算每笔成交或替代备份恢复演练。GitHub 整体调度停用时同平台巡检也无法运行。

## GitHub 候选模拟盘

`Daily Paper Candidate` 在 `main` 使用独立的 `live_low_turnover_v1_candidate` 账本、行情缓存和产物。

首次启动用手动入口勾选 `initialize`，并配置专用 `PAPER_CANDIDATE_TUSHARE_TOKEN`。如供应商限制出口 IP，可将 `PAPER_CANDIDATE_RUNNER` 指向具备获准固定出口的 Linux runner。手动连续验证后，可设置 `PAPER_CANDIDATE_SCHEDULE=true` 启用候选任务的北京时间工作日 20:26 和 21:20 两轮调度。

补跑依据已上传且通过散列校验的报表发布凭证跳过。账本与发布凭证通过候选 checkpoint artifact 恢复，保留期为 90 天。行情缓存丢失后可从数据种子补齐当前输入。历史补跑还需要对应交易日的同日 `DATA_READY` 发布凭证和与锁定散列匹配的源文件，缺失时任务会阻断。缺失 checkpoint 时需要恢复备份或显式初始化候选账本。

候选账本按 T 日冻结的账户股数在 T+1 模拟成交。未到期的持仓占用风险预算，同一股票到期持仓和新目标的重叠部分可内部划转。只有外部成交计入交易费用和实际换手。科创板外部买单最低 200 股，之后以 1 股为单位。ETF 月度目标仅用于观察，ETF 报警时保留已核验的旧快照并把本次任务标记为降级。

切换稳定版本前，使用同一冻结数据和策略配置逐日验证订单、成交、费用、现金和基准对齐。候选账本以独立净值序列验收，再结合实际定时运行结果决定是否切版。
