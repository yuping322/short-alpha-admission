# 当前程序进展与可信边界

运行证据盘点日期：`2026-08-14`。架构边界复核日期：`2026-09-01`。

这是 short-alpha admission 的权威状态文档。运行完成、回测有收益、允许 paper 观察和事后 `OK` 是不同的结论；本文只报告有代码或产物证据支持的事实。当前不存在生产交易阶段。

## 2026-09-01 架构边界修正

Strategy Card 现统一定位为接入说明书和版本合同，本项目假定外部策略研究已经完成。技术接入不再等同于证明策略历史有效，也不等同于正式组合选择。目标策略级结论拆为 `INTEGRATION_READY`、`OPTIMIZER_ELIGIBLE` 和 `SELECTED/ACTIVE`；当前代码尚未生成这三个正式字段，现有 `Promote/Watch/Reject` 继续作为兼容复核标签。

当前组合实现仍是配置拥有的固定 sleeve 权重、独立策略执行、重叠分析和 add-one/leave-one-out 边际诊断。它**没有**实现跨策略统一 alpha、相似性治理、股票层约束优化、组合账户级风险和合并订单后重新执行。相似策略不能只依赖普通优化器自动去重；目标架构在入库前阻止精确重复，在优化前建立独立 alpha similarity 层，在优化器中使用 family 上限/冗余约束，并在 Forward 期间监控漂移。

完整目标、文档审查结果和26项工作盘点见 [策略接入、相似性治理与统一 Alpha 工作盘点](../architecture/STRATEGY_ADMISSION_AND_SIMILARITY.md)。以下2026-08-14运行事实继续保留，不因目标架构调整而改写。

## 一句话状态

统一 admission 框架、配置权重、执行会计、review、数据 release 和 forward paper book 已具备。策略、数据源、profile 和 card 属于 `extensions/` 的可变内容；运行结果均保留 manifest、版本、hash、成本和数据快照信息，不代表已经允许实盘。

2026-08-14 准入与成本复核：正式默认 profile 已切换为
`forward_paper_daily_v9.yaml`，对应新账本 ID
`forward_paper_daily_v9_standalone_v1`。只有 `micro_cap_core_v2` 以 10% 权重
进入正式 Forward Paper ACTIVE，`industry_heat` 与 `pead_profit_gap_v1` 以零权重
SHADOW 迁入，剩余 90% 保持现金。三档参与率（0.5%/1%/2%）和四档单边成本
（0/15/30/50bp）均已真实重跑；微盘 v2 在 15/30bp 的 lockbox 为正，但 validation
为负且 50bp lockbox 转负，因此只允许小权重 forward 验证，不具备 broker-live 资格。
Industry validation 为负且 50bp lockbox 失败；PEAD 平均资金使用不足 1% 且 validation
为负，二者仅观察。启动前 `ops/formal_profile_check.py` 会按已审查决策 fail-closed，
阻止未审查策略或权重进入正式盘。

同次修复补齐了 CSI1000 历史成分缺少的 36 份 Tushare `namechange` PIT 历史；
所有依赖 `st_flags_pit` 的策略卡现在必须声明覆盖股票池。Industry Heat 对供应商
`turnover_rate_f` 单点空值改为排除该股票日并记录排除数，不再把空值插补，也不再
让一条非关键缺失使整段策略失败。执行会计分别使用买入和卖出腿成本，已支持未来
非对称费率或卖出税费，避免把买入成本错误镜像到卖出腿。

2026-08-13 复核更新：日级自动补数已覆盖至最后一个完整交易日 `2026-08-12`；
`stock_daily` 增量刷新会联动同步股票主表和缺失的 `namechange` PIT 历史，本轮自动修复
19 只新增/缺失股票。GDHS 公告缓存已按公告日 PIT 规则重建至 `2026-08-12`，共
17,904,930 行、5,520 只股票。磁盘仍约有 37 GiB 可用，因此此前阻塞不是磁盘空间或
完全磁盘访问权限问题，而是日线、低频 PIT 面板和新股名称历史未在同一刷新链路推进。

全量自动刷新现已完成：`fina_indicator` 当日有效 5,543 只全部观察成功；GDHS 股东人数
原始缓存 464,306 行、top10 缓存 1,767,316 行，PIT 日面板 17,913,609 行、5,527 只，
最新可用公告分别为 8 月 12 日和 8 月 5 日，未来公告穿越为 0。正式和 104 定义候选
preflight 均全部 PASS；核心+扩展数据的逐日 receipt 缺口扫描为 `[]`。

Industry Heat 已升级为 `tradable_diffusion_v1r1`。市场趋势门为：
“20 日收益较 5 个交易日前改善且 5 日收益转正，或指数收盘站上 10 日均线”。
在 `2026-07-29` 至 `2026-08-12` 的 11 个完整交易日回放中，全部 session 为
`COMPLETE`；Industry 在 7 月 31 日、8 月 4 日、8 月 7 日分别产生 5、10、6 条信号。
T+1 共尝试 21 笔、16 笔可进入，截至 8 月 12 日按持仓市值计的策略 NAV 为
`1.022459`。这是短期 REHEARSAL 结果，不是准入或收益承诺。

深度复核发现上述旧 rehearsal 账本的部分策略 NAV 没有跨 session 连续复利：LHB 和
Moneyflow 文件中的 NAV 与逐日收益复算不一致。运行时现已从上一不可变 session 的
同策略 NAV 链接当日收益；旧产物保持不可变，必须以修复后的新账本回放结果为准。
Industry 运行时另外补充了 90 日指标预热、不可交易板块过滤、10% 单票硬上限和每日
门控诊断。没有信号时会明确显示 `limit_hot`、趋势恢复、PCR 或候选过滤哪一层关闭，
不能再把“无信号”与“行情未落盘”混为一谈。

修复后新账本 `recent_missing_days_postfix3_20260729_20260812` 的 11 个 session 全部
`COMPLETE`。四策略存储 NAV 与逐日收益复算差值均为 0；截至 8 月 12 日分别为：
E5c `0.994998`、Industry `1.014504`、LHB `1.044645`、Moneyflow `1.040461`。
Industry 在 7 月 31 日、8 月 4 日、8 月 7 日分别产生 4、9、10 条信号；8 月 10-12 日
趋势门为开，但 PCR z-score 为正，因此 PCR 门关闭。这些仍是短期 REHEARSAL 观察。

同日完整候选 inventory 回放覆盖 104/104 个定义：51 `READY`、40
`OBSERVATION_ONLY`、11 `NO_SIGNAL`、2 `NOT_RUN`、0 `FAILED`；91 个定义有当日信号，
合计 2,302 条。`NOT_RUN` 为已声明的 `industry_heat_v2=REJECTED` 和
`cascade_regime_v1=ERROR_BLOCKED`，不是数据丢失。完整 HTML、状态 CSV 与逐策略摘要在
`var/command_execution/paper/candidate_inventory_all_20260812_v1r1/`。

候选索引现将信号拆成“可进入 planned_orders 的组合候选信号”和“研究观察信号”。
Card 最大组合权重为 0 的 4 个 LHB 变体会标记为 `OBSERVATION_ONLY`，仅写研究信号，
不会再显示 `READY` 或产生伪计划单。所有策略的观察诊断均落盘，因此候选很多但订单为零
时，可以直接区分零权重、研究模式、门控关闭和执行拒绝。

修复后完整候选账本 `candidate_inventory_postfix_20260812` 的单日 session 为
`COMPLETE`：47 `READY`、44 `OBSERVATION_ONLY`、11 `NO_SIGNAL`、2 `NOT_RUN`、
0 `FAILED`；可下单信号 1,085 条、研究观察信号 1,217 条。4 个零权重 LHB 变体均有
研究信号，但 planned orders 均为 0。

慢速 PIT 发布链路已补齐自动刷新：GDHS 和 `fina_indicator` 都逐股票观察上游，并以
整批成功凭证参与 source health；仅把旧公告面板延伸到目标日不能再伪装成“数据当前”。
日级 backfill 会逐交易日检查 receipt 中间孔洞；空 ledger 必须给出显式起始边界。
名称变更历史现在校验股票代码、公告日、有效区间和重复项，并在限频下重试、失败时
非零退出。供应商极少数旧记录缺公告日时，以交易所生效日作为保守最早可用日，并在
缓存中保留 `ann_date_imputed=true`，不会提前暴露 ST 状态。

发布链路：正式盘默认使用 `forward_paper_daily_v9_standalone_v1`，候选盘默认使用 `forward_paper_candidates_v3_standalone_v1`。控制器会在结算前按账本中的待处理订单补齐缺失的 Tushare namechange PIT 历史，但不改写冻结策略、执行参数或旧 session。B 股订单在执行会计中必然拒绝，不进入 namechange 结算预检；其他代码缺少权威历史仍保持 fail-closed。候选研究策略的连续无信号是诊断信息，不作为整批 cron 失败条件。控制层和计算层在 manifest 中分别留痕，控制层升级不得把新计算源码直接套到旧账本。发布 runtime 必须通过 `tools/create_runtime_release.sh` 的包版本、pipeline hash 和 CLI shebang 校验。

## 正式运行边界

| 边界 | 当前规则 |
|---|---|
| 基础权重 | 只来自冻结 profile YAML；registry default 只作发现元数据 |
| 生效权重 | `base_weight * activation_multiplier`，暂停资金保留为现金，不再重新分配 |
| Admission 回测 | `regime=observe`；不允许开发态 activation 改写策略准入收益 |
| Activation | 只生成 paper 观察计划并检查 review、数据健康、market regime 和人工观察开关；不产生实盘路由 |
| 运行产物 | 唯一根目录 `var/short_alpha_review/` |
| Paper | 默认 `REHEARSAL`；`FORWARD` 必须预先 `paper-init` 并引用 `DATA_READY` release |
| 实盘 | 当前不存在该阶段；没有 broker routing，所有订单和成交均为模拟 |

## 当前策略与证据状态

Registry 中存在大量策略和变体，它们是扩展项目中的登记项，不等于本次运行都会执行。正式 paper roster 和候选 inventory 都由显式 profile 选择；profile 中的 `ACTIVE`/`SHADOW` 只表示 paper 观察方式，不是三阶段运行状态。运行总状态固定为 `READY/BLOCKED`、`SUCCEEDED/FAILED`、`OK/REJECT/NO_DECISION`。

| 策略 | 代码接入 | 当前结论 | 启用状态 |
|---|---|---|---|
| Micro-cap core v2 | 已接入统一 runner / paper | 15/30bp lockbox 为正；validation 为负、50bp 失败 | Formal Forward Paper ACTIVE 10% / 非实盘 |
| Industry Heat | 已接入统一 runner / paper | validation 为负，50bp lockbox 失败 | Formal SHADOW 0% |
| PEAD profit gap v1 | 已接入统一 runner / paper | validation 为负，平均资金使用不足 1% | Formal SHADOW 0% |
| E5c / LHB / Moneyflow | 已接入统一 runner / paper | 旧正式权重证据不足或已否决 | 不在 v9 正式 roster |

系统没有 live trading，也没有 broker routing；所有订单和成交均为模拟。任何 production eligibility 字段都不能绕过三阶段状态和人工审核。

## 数据与 Forward Paper

共享股票日线缓存曾异常变空，已从 Tushare 按官方交易日历恢复并同时发布 aggregate 与 per-symbol parquet；历史恢复规模和 GDHS 覆盖仍以对应 release manifest 为准。最近一次本地复核使用 `2026-08-07` 交易日：E5c 新增三项真实运行依赖后，正式 paper roster 的 17 项必需数据检查全部 `PASS`，结果保存在
`var/command_execution/logs/paper_check_complete_20260813.log`。配套 `data-refresh verify` 的
25 项检查也全部 `PASS`。这只证明数据检查通过，不会把历史 paper 证据或策略状态自动改写为 `OK`。

Admission 的可执行 E5c 检查比上述单日 paper source check 更严格：Card 现在显式声明
`stk_limit`、`st_flags_pit` 和 `universe_csi1000_pit`，并按 80 日 warm-up 的 PIT
CSI1000 成分逐股票校验 namechange 文件。本轮先验证缺失时会在 preflight 正确 `BLOCKED`，
随后使用 `.env` 中的有效 token 补齐 warm-up 28 个、当日 CSI1000 额外 104 个和全市场
其余历史；最终 stock_basic 的 5528/5528 个代码均有有效 namechange 文件。真实 admission
复跑为 `preflight=READY`、`run_status=SUCCEEDED`、状态 `COMPLETE`；短窗口 review 为
`NO_DECISION`。磁盘仍有约 38 GiB 可用、inode 使用约 1%，此前不是磁盘或文件权限问题。

7 月 29 日正式盘补跑结果为 scheduler/session 双 `COMPLETE`，4 个正式策略共产生 78 条信号和 78 笔 T+1 计划单，首日 fill 为 0。候选盘在 v0.1.26 控制器下补跑并完成 102/102 个 runnable session：45 个 `READY`、17 个 `NO_SIGNAL`、40 个历史观察记录（当前统一写为 `OBSERVATION_ONLY`），合计 2,165 条信号、965 笔 T+1 计划单，`error_count=0`、`failed=0`、`data_blocked=0`。另有 2 个 inventory-only 注册项不创建 session。两盘本次均明确保留为 `historical_catchup` 运维证据，不计入 60 个同日 forward session；PIT receipt 记录真实观察时间 `2026-07-30T10:49:20+08:00`，未回填伪造为 7 月 29 日。

7 月 30 日正式盘于 18:03 完成，候选盘首次运行因 15 只待结算股票缺少本地 namechange 历史而有 8 个分片 fail-closed。根因是 PIT ST 静态回退把 canonical data root 重复拼接为 `data/data`，且混合覆盖会把没有历史文件的代码静默当成非 ST。补齐权威 Tushare 历史后，原冻结 v0.1.24 账本在 21:58 幂等恢复为 scheduler `COMPLETE`、102/102 runnable session `COMPLETE`、`failure_count=0`，原告警转为 `RECOVERED`；所有 102 个 session 均分类为 `same_day_forward`。v0.1.30 控制器增加待结算 namechange 预检，B 股订单在执行前置规则中排除，并将已知冻结运行时无法归档空 PnL 的候选定义以 `ERROR_BLOCKED` 纳入索引，连续无信号不再误报为整批失败；源码回退同时修正 canonical data root 和混合覆盖语义，缺少静态证明的其他代码仍保持 fail-closed。

日期边界已统一：当前各 admission profile 的 Lockbox 截止日均为 `2026-07-10`；`2026-07-11` 起的观测数据不再计入 Lockbox，而作为 OOS/forward 前置观察，不能回写或用于调参。

旧 forward books 不再继续运行，历史 session 和 state 均不重写；版本切换时只追加 `book_closure.json` 与 `cancelled_at_cutover.csv`，明确记录未进入后继账本的 T+1 待处理订单。历史版本账本只读保留；当前命令默认使用 `forward_paper_daily_v9_standalone_v1` 和 `forward_paper_candidates_v3_standalone_v1`。

每日收盘后的市场状态检查已经可以用真实本地数据运行：

```bash
.venv/bin/python -m ops.regime_check --trade-date 2026-07-17
```

从首个 forward 日期开始，daily pipeline 使用冻结的
`extensions/src/short_alpha_admission_extensions/resources/config/regime/activation_policy.forward_holdout_v1.yaml`。它的
`policy_frozen_before=2026-07-18`，仍然是 holdout candidate，不是 approved
或 production policy；首个 forward session 之后禁止原地修改。

产物在 `var/short_alpha_review/regime_checks/trade_date=2026-07-17/`。本次结果为 `STRESS`，候选动作是四个策略均 `PAUSE`；这是观察和 paper 记录的输入，不是生产启停命令，也不会生成实盘启用字段。

纵向 HTML 另有 `review_gate_evidence_status.csv`：当前 policy 明确为
`NOT_INDEPENDENT`，历史 paper replay 的日期不计入 forward paper。只有新的
`FORWARD` book 产生真实连续 session 后，才会增加 forward 天数。

每日 forward session 会把当日 regime 快照、候选启停计划和 regime
manifest hash 一并保存；当前应用模式固定为 `OBSERVE_ONLY`，因此研究中的
`PAUSE` 不会偷偷改变 neutral paper PnL。只有新的 approved policy 经过独立
holdout 后，才允许另行开启 policy PnL 对照。

当前研究证据可以用一条命令审计：

```bash
.venv/bin/python -m ops.research_completion_audit
```

本次审计结果仍为 `INCOMPLETE_RESEARCH`。审计器已修复 fail-open：run 完成状态、baseline
可比性、HTML/manifest、OOS/年度/健康/LHB boards、策略处置、独立 holdout、冻结 forward
policy、有效 forward book、60 个 qualifying sessions 和 regime snapshot 都是明确完成条件；
任一项不满足都会出现在 blockers，不能再概括为“只有两个阻塞项”。结果保存在
`var/short_alpha_review/audits/research_completion_audit.json`。

在正式 forward 开始前做过两次临时真实数据回归：2026-07-17 单日回归
验证了四策略信号、计划订单、regime 快照和 manifest 链路；2026-06-22
到 2026-06-23 的连续回归进一步触发了 T+1 结算，生成了 fills 和 PnL。
其中 2026-06-23 的 `option_pcr` 缺失，`industry_heat` 被标记为
`DATA_BLOCKED`，该 session 为 `PARTIAL`，没有被计入 forward 证据。这是
预期的数据门行为，也说明正式运行前必须先确认每个策略自己的必需数据，
不能只看全局行情是否已更新。上述回归均在 `/tmp` 隔离目录完成，不改变
固定基线和历史 `forward_paper_daily_v7_standalone_v1` 账本。

新的操作入口：

```bash
# 只读检查当前数据
.venv/bin/short-alpha-admission data-refresh verify --trade-date YYYY-MM-DD

# 首个交易日前或每日收盘后检查冻结账本
.venv/bin/python -m ops.forward_paper_check \
  --book var/short_alpha_review/paper/forward_paper_daily_v9_standalone_v1

# 需要 TUSHARE_TOKEN；刷新 core 数据并发布不可变 release
.venv/bin/short-alpha-admission data-refresh refresh --trade-date YYYY-MM-DD

# 市场数据出现前冻结一本 forward book
.venv/bin/short-alpha-admission paper --paper-init --book-kind FORWARD \
  --output-root var/short_alpha_review/paper \
  --run-id forward_paper_daily_v9_standalone_v1 --first-eligible-trade-date 2026-08-17

# 只有 DATA_READY 后才允许写 forward session
.venv/bin/short-alpha-admission paper --book-kind FORWARD --trade-date YYYY-MM-DD \
  --output-root var/short_alpha_review/paper \
  --history-start YYYY-MM-DD --run-id forward_paper_daily_v9_standalone_v1
```

每日 forward session 只结算前一 session 保存的 `planned_orders.parquet`；不会在 T+1 重算昨日信号。每个 session 保存 profile、Card、代码、release 和前序 session 的关联证据。

## 已完成工程收口

- `allocation.py`：统一基础权重、Card 上限、现金保留与 `allocation_ledger.csv`。
- `regime.py`：point-in-time 与日级 activation 共用 fail-closed 规则。
- `paths.py`：相对输出路径固定相对 workspace，不再依赖 shell cwd。
- `.gitignore`：output、nested output、`.staging` 和 paper sessions 不再进入版本管理。
- `short-alpha-admission data-refresh`：供应商刷新、profile-aware verify 与不可变 release manifest 的唯一入口。
- `paper_book.py`：冻结 profile、策略 roster、每张 Strategy Card 与运行源码哈希；forward book 只接受同一套运行代码和 data release。
- `paper_book.py` / `ops/paper_book_cutover.py`：切版时追加带 state 与订单文件哈希的关闭凭据；关闭后的旧账本拒绝继续运行，待处理订单显式记为 `CANCELLED_AT_CUTOVER`。
- `paper_evidence.py` / `ops/paper_evidence_audit.py`：按上海时区区分 `same_day_forward` 与 `historical_catchup`，分类 sidecar 绑定原 session manifest 哈希；60 日门槛只计同日完整 session。
- `forward_paper_check.py`：readiness 检查同时校验运行源码 hash、activation policy hash 和每日 session 完整性；policy 漂移会报告 `INVALID_POLICY`，缺少核心产物的 session 不计入 60 天样本。
- 明文 Tushare token 已从 forward 入口及已定位的旧脚本删除。已泄露的 token 必须在 Tushare 控制台轮换后再配置环境变量。
- `baseline.py`：基线登记包含 manifest、源码、配置、Card 和本地数据快照 hash；当前四策略研究 run 已登记为 `unified_four_strategy_long_v1_20260718c`。
- `longitudinal.py`：可在不重算信号的情况下合并历史 run、paper、冲突、健康检查、LHB 诊断和 gate 审计，并生成只读 HTML。
- 纵向报告增强视图会从去重后的 primary stream 重建分段、分年和单策略表；固定 `...20260718c` HTML 不原地改写，增强视图单独保存在 `...20260718c_enhanced/`。
- `review_health.py`：信号数量、可交易率、成交率和开盘跳空按执行日期切分到年份/period/regime，不再把全周期统计复制到每个分段。
- `review_gate.py`：gate 结果区分 `same_days_neutral_vs_policy`、`observational_on_off` 和 `not_applicable`；纵向 review 可从固定历史 regime 生成标记为 `research_counterfactual` 的 policy plan，不会改写准入回测。
- `regime_history()`：股票日线和涨跌停数据按历史批量读取，避免逐交易日重复扫描本地文件。
- `data_catalog`：`industry_pit` 与 `industry_pit.sw2021_membership_daily` 统一指向同一 PIT 数据源，修复 E5c 被错误 `DATA_BLOCKED` 的目录别名问题。
- `data_catalog` / `LocalTushareProvider`：支持 provider-specific partition coverage；可执行 E5c
  的 PIT ST 历史按实际 warm-up universe 逐股票 fail-closed，避免“目录存在但局部缺文件”
  被预检误判 READY。
- `research_completion_audit.py`：所有研究完成证据统一进入 blocker 判定；数据或方法变化的
  baseline 不允许作为直接策略比较。
- `pull_namechange_data.py`：API 异常、空响应、无效历史和写入错误均返回非零，采用原子写入，
  调度器不会再把不完整 namechange 修复误判成功；默认节流为 450 次/分钟，避免 Tushare
  500 次/分钟限频。
- 历史补跑固定读取账本初始化时冻结的 `history_start`；候选分片不再随重试日期漂移。交易日历刷新会保留并验证未来开市日，GDHS 重建增加磁盘门禁、原子输出和“已覆盖则复用”的幂等恢复。
- `candidate_schedule.py` 与 `run_candidate_main.sh`：兼容 macOS Bash 3.2 空数组行为；调度器必须看到匹配日期、账本前缀且 `failure_count=0` 的候选总清单才允许报告成功。分片已完成但汇总缺失时会自动幂等重跑汇总。
- `tools/rebuild_stock_daily_cache.py`：按官方开市日分片下载、可续跑、原子合并并同时生成 aggregate/per-symbol 日线缓存；用于共享股票日线损坏或丢失后的审计式恢复。

## 下一步的唯一顺序

本节以下项目是既有 Forward/研究运维顺序；统一 alpha 主链的工程顺序以 [26项工作盘点](../architecture/STRATEGY_ADMISSION_AND_SIMILARITY.md#6-工作总盘点) 为准，两者并行但不得互相冒充完成。Forward 可继续积累，不阻止技术合格策略进入候选池。

1. 每个新交易日先执行数据 release、`regime_check` 和四策略 paper session；累计至少 60 个同版本、同日生成的 `same_day_forward` 交易日后，再评价回测偏差。
2. 完成当前版本的成本/执行敏感性和容量审计，确认收益是否依赖理想成交。
3. 复盘 LHB 的可成交性、事件类别、缺口风险和持有期，先决定暂停、缩小事件集合还是仅保留诊断。
4. 对 E5c、资金流修复、行业热度形成分年、分 period、分 regime 的单策略健康结论。
5. 对研究 counterfactual gate 做 research/validation/lockbox 审查；只有 OOS 改善且规则未因结果反推时，才创建新的 approved policy。
6. 在上述证据稳定前，不做新策略和实盘参数优化。

执行敏感性补充说明：共同允许的 32 个场景 parquet 已完整生成，轻量
`scripts/summarize_execution_sensitivity.py` 已生成成本表；一次全量 runner
在 trial census 的长字符串逐行物化阶段耗时过长，现已改为列式构建，后续
敏感性发布可再用完整 post-processing 验证。该性能问题不影响固定 15bp
基线的结果和 manifest。

## Batch2 弹药迁入进展（`2026-07-20`）

历史范围文档：`docs/archive/onboarding/STRATEGY_ONBOARDING_PLAN_20260720.md`（迁什么）与
`docs/archive/onboarding/DEVELOPMENT_PLAN_BATCH2_20260720.md`（怎么做）。这里的旧状态曾是“代码和测试
就绪，未跑真实数据”；该状态已被 2026-07-22 的 DATA_READY 真实数据
admission 运行覆盖，最新结果见 `docs/evidence/ADMISSION_20260722.md`。

已完成：

- `cgo_disposition_v1` / `cgo_disposition_v1_d10`：CGO 处置效应反转策略，
  换手加权 100 日参考价，方向已按 jk2bt 摘要修正为 `weight=-1`。D5/D10
  双卡并列注册，供后续持有期敏感性比较。
- `pv_short_cycle_v1`：QuantGPT 三个 OOS 验证因子 + jk2bt TeamCoin 条件动量
  等权融合，复用 `rolling_ic_fusion.py` 的行业中性化实现。
- `micro_cap_core_v1`：约 60 个 JQ 社区微盘变体收敛后的市值因子代表，
  Top 75、周频、CSI1000 域（因当前 `LocalTushareProvider.universe()` 只
  实现 csi1000，暂不能跑全 A 域，已在卡内和迁入包中记录为已知缺口）。
  风控壳（空仓月、联合止损）未写入策略本体，单独登记在
  `extensions/src/short_alpha_admission_extensions/resources/config/regime/micro_cap_overlay_candidates.yaml` 走 gate 研究通道。
- `extensions/src/short_alpha_admission_extensions/resources/profiles/forward_paper_batch2_v1.yaml`：独立账本，
  五个 sleeve 全部 `SHADOW`（含现有 `rolling_ic_fusion_v5_clean`、
  `pure_small_mv`、`moneyflow_repair` 作对照），未与 v6 正式账本或既有
  candidates 账本混合。
- `tools/import_data_release.py`：从外部本地 Tushare 快照按已知子目录
  选择性导入 `data/`，生成 `dependency/data_import_manifest.json`
  （文件数、字节数、sha256），支持 `--dry-run` 和幂等重跑；已用合成目录
  验证导入/去重逻辑，未对接真实数据源。
- Cascade Phase A（`extensions/src/short_alpha_admission_extensions/research/cascade_features.py` +
  `cascade_model.py`）：12 特征管道已实现（相对 analysis_v2 原版有两处
  必要替换——用 CSI1000 代替 CSI300，`atr_ratio` 因 benchmark 无
  OHLC 而用短/长波动率比值代理，均在模块文档中注明）；模型加载器
  fail-closed，要求 `feature_order` 与系数哈希双重校验。**没有真实训练
  系数**：`extensions/src/short_alpha_admission_extensions/resources/config/regime/cascade_lr_v1.json` 是显式 `PLACEHOLDER`
  （全零系数，恒定输出 0.5），`ops/regime_check.py --cascade-config`
  在 `require_frozen=True` 下会拒绝它——这是设计行为，不是 bug。
  真实系数需由能访问 analysis_v2 训练产物的人补齐后替换为
  `status: FROZEN`。

全部新增代码与既有测试一起通过；真实数据 release 和 admission run 已完成，
但 forward paper 仍需独立的 60-session evidence。

### Wave 2（同日追加）：Tier 2/3 剩余候选

补齐弹药盘点里 Tier 2/3 尚未迁入的四个方向；旧记录中的“未跑真实数据”已被
2026-07-22 的 DATA_READY admission 结果覆盖：

- `s5_top2pct_v1`：qsearch 自有 S5 五因子（资金流+52周新高+10日/5日动量+
  20日低波动）composite 的"Top2%+线性加权"配置，来自 qsearch 自身
  `跨分支最优组合_v7_最终推荐.json` 迭代结果。**发现一个未在此前记录的
  域不一致**：来源用 CSI500 回测，本 builder 默认 CSI1000（与本项目其余
  策略一致）——已在卡片和迁入包中补记为已知缺口，不是隐藏问题。
- `limit_up_continuation_v1`：涨停生态延续（1-2板），`NEXT_STAGE_BLUEPRINT.md`
  §2.2 P0 方向的第一次实现。**没有任何来源的先验回测证据**——这是本项目
  内部新组装的信号，admission run 本身就是第一份证据，不是复现已有结论。
  只做延续，不做炸板反转。
- `lhb_cross_sectional_v1`：与既有事件跟随型 `lhb_*` 家族（已 PAUSE_CANDIDATE）
  区分开的滚动截面聪明钱评分，方向参考 analysis_v2 提到的"P3 DT Alpha
  截面"但非其复现。
- `c7_regime_adaptive_v1`：analysis_v2 C7/RAMA 移植，四处必要数据替代
  （CSI1000代替CSI800、20日动量代替跨资产动量、5日反转代替情绪因子、
  close-amount相关性代替未验证的低波稳定公式）。因来源回撤达 -63.5%~-80.1%，
  卡片将 `max_portfolio_weight` 设为 5%，明确定位为小权重 sleeve。

开发过程中发现并修复了两个真实 bug（非本批新增代码本身之外）：
`quality_factors.merge_quality_into_panel` 在 `fina_indicator.pub_date`
与 `panel.trade_date` 的 datetime64 精度不一致时会报 merge 错误——已改为
显式统一两侧精度，`gdhs_quality_fusion.py`（该函数的既有调用方）测试
确认无回归。另有多处 `.groupby().apply()` 返回同形状子集时，当前 pandas
版本会静默丢弃分组列——已在 `s5_top2pct.py` 改为向量化 rank 选择法，
与项目其余代码一致写法。

全部 8 个 batch2 策略（wave1 四个 + wave2 四个）已加入
`forward_paper_batch2_v1.yaml`，全部 `SHADOW`。589 项测试全绿
（5 skipped），含本轮新增约 47 项。

### Wave 3（同日追加）：优先级排序后的剩余项全部补齐

用户明确要求"先完成所有的迁移"，并要求区分清楚"策略优化"和"新策略"。
补齐后按这个区分归类：

**发现并修正一个语义 bug**：`limit_up_continuation_v1` 原实现的选股条件
其实是"昨天在板、今天已不在板"——这是炸板反转的机制，不是延续。已修正：
- `limit_up_continuation_v1`：改为要求"当前仍锁死在涨停板上"（板龄含
  当日在[1,2]），真正的延续语义。
- 历史迁移记录中的共享逻辑现位于 `extensions/src/short_alpha_admission_extensions/strategies/limit_up_ecology.py`：把两个
  策略共用的板龄计算逻辑抽出为共享模块，避免各自维护不一致的定义。
- 新增 `broken_board_reversal_v1`：接手原来（语义错误标注下）已实现、
  已测试的炸板反转逻辑，重新正确命名注册为独立策略。两者在
  `test_limit_up_ecology.py` 里有专门测试证明同一天选股集合互斥。

**新策略**（引入新的独立收益机制）：
- `broken_board_reversal_v1`：如上。
- `cascade_regime_v1`（Cascade Phase B）：把 Phase A 的研究信号升级为
  真正可交易的独立 sleeve——用 P(TD) 门控一个简化的20日动量+20日低波动
  基础因子选股。**该策略无法运行**：`build_cascade_sleeve` 内部调用
  `load_cascade_model(require_frozen=True)`，而目前唯一的系数文件仍是
  全零占位符，任何调用（包括 registry 实际接线路径，已有专门测试验证）
  都会抛出 `CascadeModelError`。这是设计如此，不是遗漏。`forward_paper_batch2_v1.yaml`
  里将其登记为 `run_state: ARCHIVED`（而非 SHADOW），确保其余13个策略的
  admission run 不会被这个必然抛错的策略拖垮。

**策略优化**（同一 alpha 源上的增强，非新机制）：
- `micro_cap_core_v2`：在 v1 市值排序基础上叠加 `roe_waa>0` 且
  `ocf_to_profit>0` 的国九条式筛选，缺失财务数据的股票直接剔除
  （fail-closed，不用代理数据冒充通过）。v1 和 v2 都独立注册，需并排跑
  才能衡量筛选是否真的有改善，不预设结论。

开发中又发现一个真实 index 对齐风险并提前规避：`micro_cap_core_v2` 若
在计算完 eligibility mask 之后才调用 `merge_quality_into_panel`（该函数
内部用 `groupby+concat(ignore_index=True)` 重建索引），会有布尔 Series
静默错位的风险；已改为先做该合并、再统一计算所有 mask，消除这个隐患。

全部 11 个 batch2 策略（8 个 wave1/2 + 3 个 wave3）已加入
`forward_paper_batch2_v1.yaml`：10 个 `SHADOW`（含 `broken_board_reversal_v1`、
`micro_cap_core_v2`）+ 1 个 `ARCHIVED`（`cascade_regime_v1`）。622 项测试
全绿（5 skipped）。

更新（2026-07-22）：已发布 `DATA_READY` release，并完成真实数据的
observation-mode admission 验证；详见 `docs/evidence/ADMISSION_20260722.md`。
Cascade 真实训练系数仍未接入，因此它继续 ARCHIVED。收益正负门禁在
Batch2/3 onboarding 中暂时 defer 为 Watch，不能据此直接 ACTIVE。

## Batch3 弹药迁入进展（`2026-07-21`）

历史范围文档：`docs/archive/onboarding/STRATEGY_ONBOARDING_PLAN_BATCH3_20260721.md`（迁什么、为什么、
与终审表的偏差）与 `docs/archive/onboarding/BATCH3_PARKED_ITEMS.md`（明确未迁入项及恢复条件）。
原先“未跑真实数据”的描述已过时：2026-07-22 已使用本地 Tushare 快照完成
DATA_READY 检查并启动真实数据 admission；完整运行结果以 `var/` 下的
run manifest 和 `docs/evidence/ADMISSION_20260722.md` 为准。

本批目标是填补 batch1/2 之后仍然存在的机制空白：趋势/突破（T簇，此前只
有 e5c 且历史 -8.4%）、事件日历（E簇，此前完全空白）、打板生态里的"龙头
跟随"和"当日炸板"（此前只有"1-2板延续"和"多日破板"两种）。源码核实过程
中发现终审表对 3 个候选的描述与 `jk2bt-main/strategies/` 实际源码不符
（E-01 其实不需要公告 PIT、X-09 标题与实现不符、F-06 引用的源文件公式
缺失），已按源码为准调整范围，详见范围文档 §1。

已完成（9 个新策略 + 1 个过滤器模块 + 1 个 regime 信号）：

- `panic_rebound_v1`（R-01，`30 错杀反弹`）：源码用已持仓5只股票构成的
  自建指数判定恐慌（有状态、路径依赖），与本项目 builder 的无状态截面
  协议不兼容，已改写为池级判定（csi1000 底部市值25%分位、85%同跌判定
  恐慌日、22%回撤阈值不变），改写点在模块 docstring 和策略卡里显式声明，
  不是原样复现。
- `oversold_rebound_v1`（R-02，`93 超跌反弹v1.0`）：MA55 右侧上穿确认
  （40日内1-3次上穿、10日低=60日低），与 panic_rebound_v1 分工左右侧。
- `ma_consolidation_breakout_v1`（T-01，`41 均线黏合+突破30日新高`）：
  本项目第一个与 e5c 机制不同的趋势/突破代表，源码存在窗口标注歧义
  （标题与一处代码摘录不一致），已在卡内和迁入包中记录为已知歧义，未
  强行消歧。
- `linear_trend_momentum_v1`（T-02，`15 苦咖啡上涨趋势`）：120日滚动OLS
  趋势质量排序，周频Top2，与 ma_consolidation_breakout_v1（离散突破事件）
  机制刻意不同，用于验证"趋势簇空白"是 e5c 特有弱点还是这批数据本身
  没有趋势 alpha。滚动 OLS 用逐股 Python 循环实现（同 cgo_disposition.py
  的参考价手法），未向量化，大规模数据下可能偏慢，已记为已知缺陷而非
  正确性问题。
- `first_board_low_open_v1`（D-01，`78 首板低开策略-终极版`）：双池次日
  跳空入场，与 limit_up_ecology 家族（交易连板streak本身）机制不同。
  源策略是同日进出（09:30决策、14:30前离场），本项目只有 T+1 entry，
  这个执行时点错位是本策略最大的未验证假设，已在迁入包里标为"最优先
  核实项"，不是一个和其他阈值同等重要的小缺陷。
- `limit_up_leader_v1` / `limit_up_leader_gated_v1`（D-05/D-06，`02 连板
  龙头策略` + `20 冲天炮最高板策略`）：复用已有 `limit_up_ecology.py` 的
  连板计算，选市场当日最大连板数的龙头（而非 continuation 用的[1,2]低位
  区间）。两张卡共享一个 builder（`require_market_gate` 参数区分），同
  `cgo_disposition_v1`/`_v1_d10` 的模式。D-06 门控里源码要求的"市场涨停
  家数>3"用本项目已有数据只能近似为"市场最大连板数>2"，已在卡内和模块
  docstring 声明是近似不是原始指标。
- `board_reject_rebound_v1`（D-13，`50 昨日炸板股策略`）：昨日盘中触及
  涨停但收盘未封住（"当日破板未遂"），与已有 `broken_board_reversal_v1`
  （"昨日已封板、今日不再封"，多日破板）机制不同。**明确不声称与
  broken_board_reversal_v1 严格互斥**——同一天同一只股票理论上可能同时
  满足两者条件，这一点在模块 docstring、策略卡和迁入包里如实记录，不像
  limit_up_continuation_v1 vs broken_board_reversal_v1 那样有构造上的严格
  互斥保证。市场门控用单一 CSI1000 指数（close+daily_return）近似源码要求
  的"沪深+中小板多指数广度确认"。
- `pead_profit_gap_v1`（E-01，`73 实现净利润跳空策略`）：终审表此前判定
  该策略需要公告真实发布时间 PIT 管线而暂缓，**源码核实后发现只需要
  `fina_indicator`（`micro_cap_core_v2` 已在用的同一契约）+ 净利润同比 +
  2根K线跳空**，不必等公告时间管线，现在就迁入，标 PIT 政策假设
  （`assumption_pending_source_timestamp`，同 LHB 口径）。这是本项目第一
  个事件日历（E簇）代表，也是本批最需要优先做相关性核实的策略——终审表
  的核心论点是 E簇应与市场情绪最不相关，如果真实数据显示它和 D/R簇同亏
  日高度重叠，这个论点本身需要被推翻，不能假设它成立。
- `max_lottery_demand_v1`（F-06）：终审表原判定该因子藏于 `78 国盛59因子`
  文件，**源码核实后发现该文件里公式本身缺失**（只有列名引用，实际值
  来自外部未提供的预计算CSV），且文件实际启用的是低波动因子而非MAX。
  已改为独立实现标准学术定义（Bali-Cakici-Whitelaw trailing 20日最大单日
  收益），在迁入包里明确标注"非源文件复现"，不冒充是移植。方向（高MAX
  还是低MAX占优）不预设结论，留给 admission run 自己回答。
- `st_risk_filter.py`（X-01，`86 预判ST并过滤避雷`）：X簇过滤器模块，不
  建独立 sleeve、不注册 StrategySpec、不占权重。连续3财年慢性亏损判定
  用 `roe_waa<0` 代理源码要求的净利润+调整后利润双负判定（本地数据只有
  比率字段，没有利润绝对值字段）。源码的预告转正移除逻辑因缺少盈利预告
  数据集未实现，因此本过滤器比源码更保守（转正后解除标记更慢）。X-03
  （`06 国九小市值·空仓月份`）已被现有 `extensions/src/short_alpha_admission_extensions/resources/config/regime/micro_cap_overlay_candidates.yaml`
  的 `quarter_end_cash_months` 候选覆盖，不重复登记。
- `style_rotation_features.py`（I-03，`39 大小盘反复横跳V2.0`）：仅
  Phase A（信号计算+单测，仿 cascade Phase A 的分阶段模式），未接入
  `ops/regime_check.py`、不新增 `run_state`、不接任何 PnL。用 csi1000 域内
  市值分位数近似源码的 399905/399303 指数成分对比。

**明确不迁入**（登记在 `docs/archive/onboarding/BATCH3_PARKED_ITEMS.md`，不写占位代码）：
- A-01 基金溢价：本地数据目录完全没有基金净值/IOPV类数据集，登记所需
  数据契约规格，等数据链到位后代码和数据目录条目一起加。
- I-04 大小外择时扩展：需要海外/黄金ETF价格+多指数成分支持，
  `LocalTushareProvider.universe()` 当前只有 csi1000 一个域；且本批连
  I-04 的前提 I-03 本身都只做了 Phase A，I-04 排得更后。
- X-09 节前躲一躲：源码核实后发现标题与实现不符（无日历门控，实际是
  月频蓝筹质量轮动，机制与 I-03 的 BIG 篮子高度重叠），不是数据缺口
  问题，不迁入。

开发中未发现新的运行时 bug（batch2 wave1-3 已修复的 `merge_asof` dtype
精度问题、`groupby().apply()` 丢列问题在本批复用的既有工具函数中未再
触发）；但发现并修复了两处本批新代码自身的问题，均属于同一类 pandas
陷阱：对布尔 Series 做 `.shift(n)` 后，因 NaN 需要 float 槽位而隐式升级
为 float64，此时若直接对 `.fillna(False)` 后的结果取 `~`（按位取反），
非空值仍是 1.0/0.0 而非 True/False，`~` 的语义会被破坏而不报错——已在
`oversold_rebound.py` 的 MA55 上穿检测和 `first_board_low_open.py` 的
"前2日未涨停"检测中改为显式 `.astype(bool)` 后再取反，并在代码注释里
记录了这个陷阱，供后续复用同类模式时参考。

全部 10 个 batch3 strategy_id（9 个策略 × 1 张卡 + `limit_up_leader` 的
2 张卡）已加入 `forward_paper_batch3_v1.yaml`，全部 `SHADOW`。`registry.py`
的 `resolve_registry()` 对全部 10 个 batch3 strategy_id 做过 dry-run 加载
校验（card/registry 字段一致性），全部通过。全量 `pytest` 694 项测试
全绿（5 skipped，较 batch2 末尾的 622 项净增 72 项，全部为本批新增），
运行时间 302.04s，与新增测试量成比例，无异常放缓。

真实数据 admission 已完成；仍待完成的是 forward sessions、实组合 style
attribution 和独立 capacity/组合边际的 production evidence。
## Batch3 正交前沿（`2026-07-21`）：行业/事件/择时，5 策略 + 2 helper

batch1/2 的 10 条全是个股量价/市值/事件。两个独立来源——analysis_v2 深挖
（industry_rotation_outcome / industry_reversal_ic / factors/events.py）和
webcli 系统审计（`jqtest/.api-harvest/merged_master_table.md`，2026-07-21，
用 OOS 反复证明个股截面在 A 股基本枯竭）——都指向同一条未开采的**正交前沿**：
行业级轮动/反转 + 基本面事件 + 市场择时。batch3 把它实现成可跑代码：

**共享 helper（新）**：`industry_signals.py`（SW L2 行业收益/反转/动量/拥挤/景气/
宽度/NHNL/GSISI，全 T-1-known）、`market_regime_signals.py`（牛熊指标/拥挤择时/
市场宽度/PCR 分位，市场级标量）。

**5 个可跑策略**（全 SHADOW 进 `forward_paper_batch3_v1.yaml`）：
- **Group A（行业，旗舰组）**：`industry_reversal_v1`（-行业N日收益，CSI1000 OOS IC
  +0.132/IR 1.05@60d，与 industry_heat 动量相反正交）；`industry_composite_rotation_v1`
  （=H_eps_reversal，两层：行业 composite_3f 选弱行业 + 个股 EPS+反转；来源
  +15.64%/Sharpe 0.691，OOS 1.539>IS 0.495，消融验证——全批证据最强）。
- **Group B（基本面事件）**：`sue_pead_v1`（PEAD/盈余惊喜；真 SUE 需季度 EPS 历史，
  本项目无，用 netprofit_yoy 代理，卡片明确标注）。
- **Group C（市场择时）**：`regime_timing_sleeve_v1`（牛熊指标门控动量/低波基础选股；
  **能真跑**，是 cascade_regime_v1 的可运行对照——后者因缺冻结模型 fail-closed）。
- **Group D（行业宽度）**：`industry_breadth_rotation_v1`（轮进宽度改善的行业，与 A 的
  反转互补/相反）。

**两个已确认的数据替代**（写进卡片 defect_tags）：(1) industry_pit 只有 SW L2（无 L1），
行业聚合在 L2、"bottom-3"改 bottom-20%；(2) fina_indicator 无原始季度 EPS，EPS 增长与
SUE 均用 netprofit_yoy 代理。**明确砍掉**（数据不足）：C-VIX（需全 50ETF 期权链，
option_pcr 不够）、精确 ST 预测过滤（需季度净利润/扣非水平）。

本正交前沿 tranche 与同日的 batch3 机制补齐 tranche（panic/oversold 反弹、
趋势突破、涨停生态 leader/gap/reject、PEAD、lottery demand）合并进同一本
`forward_paper_batch3_v1.yaml`（共 16 条，含 industry_heat 正交基准）。合并后
全量 **767 passed**，静态检查 **0 项**；注册表 **104 个策略**。Batch3
已完成真实数据 admission（16/16 engineering PASS，16/16 Watch）；探索性策略
（C/D 及机制补齐 tranche 多数）trial_census=missing。
