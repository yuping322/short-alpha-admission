# 当前程序进展与可信边界

盘点日期：`2026-07-30`。

这是 short-alpha admission 的权威状态文档。运行完成、回测有收益、允许 paper、允许 production 是四个不同的结论；本文只报告有代码或产物证据支持的事实。

## 一句话状态

统一 admission 框架、配置权重、执行会计、review、数据 release 和 forward paper book 已具备。当前四策略研究基线是 `unified_four_strategy_long_v1_20260718c`，配套当前源码版本 paper replay 是 `paper_four_strategy_current_v1_20260718c`。两者均保留 manifest、策略版本、Card hash、profile/runtime hash、成本和数据快照信息。它们用于建立可比较的长期证据，不代表已经允许实盘。

发布链路：正式盘由 v0.1.30 控制器调度 v0.1.23 计算层，当前账本为 `forward_paper_daily_v7_0_1_23`；候选盘由 v0.1.30 控制器/报告层调度冻结在 v0.1.24（commit `ac8fd0e`）的计算层，当前账本前缀为 `forward_paper_candidates_v2_0_1_24`。控制器会在结算前按账本中的待处理订单补齐缺失的 Tushare namechange PIT 历史，但不改写冻结策略、执行参数或旧 session。B 股订单在执行会计中必然拒绝，不进入 namechange 结算预检；候选盘的 `first_board_low_open_v1` 默认以 `ERROR_BLOCKED` 显示，避免冻结计算层在全执行拒绝时因空 PnL 帧中断整批任务；其他代码缺少权威历史仍保持 fail-closed。候选研究策略的连续无信号是诊断信息，不作为整批 cron 失败条件。控制层和计算层在 manifest 中分别留痕，控制层升级不得把新计算源码直接套到旧账本。发布 runtime 必须通过 `tools/create_runtime_release.sh` 的包版本、pipeline hash 和 CLI shebang 校验。

## 正式运行边界

| 边界 | 当前规则 |
|---|---|
| 基础权重 | 只来自冻结 profile YAML；registry default 只作发现元数据 |
| 生效权重 | `base_weight * activation_multiplier`，暂停资金保留为现金，不再重新分配 |
| Admission 回测 | `regime=observe`；不允许开发态 activation 改写策略准入收益 |
| Activation | 统一检查 admission、`current_production_eligible`、数据健康、market regime、kill switch |
| 运行产物 | 唯一根目录 `var/short_alpha_review/` |
| Paper | 默认 `REHEARSAL`；`FORWARD` 必须预先 `paper-init` 并引用 `DATA_READY` release |
| 实盘 | 没有 broker routing；所有订单和成交均为模拟 |

## 当前策略与证据状态

Registry 中存在大量策略和变体，它们是研究候选，不等于正式策略货架。新的正式四策略 forward roster 使用 `config/strategy_profiles/forward_paper_daily_v7.yaml`，四个策略均为 paper `ACTIVE`。新的全量候选 profile 使用 `config/strategy_profiles/forward_paper_candidates_v2.yaml`，收录104个唯一注册项：5个候选 `ACTIVE`、97个 `SHADOW`、1个 `ERROR_BLOCKED`、1个 `REJECTED`。GDHS日度PIT面板现由候选cron在运行前延展到当日，`universe_csi1000_pit` 按最新有效快照检查；旧 v1/v6 账本仍只读保留。

| 策略 | 代码接入 | 当前结论 | 启用状态 |
|---|---|---|---|
| E5c Top 30 | 已接入统一 runner / paper | `Watch`，固定 Top 30 解决整手成交粒度；长期成本后表现仍弱 | Formal Active 35% / 不可 production |
| Industry Heat | 已接入统一 runner / paper | 窗口型、稀疏 alpha；保持小权重 paper 观测 | Formal Active 15% / 不可 production |
| LHB overlay | 已接入统一 runner / paper | `PAUSE_CANDIDATE`，真实发布时间和长期收益均未通过 | Formal Active 5% / 不可 production |
| Moneyflow repair | 已接入统一 runner / paper | legacy 对照；当前 paper NAV 20%，不属于已获准策略 | Formal Active 20% / NOT_APPROVED |

`current_production_eligible` 在 live policy 中仍全部为 `false`；这是预期的 fail-closed 状态，不应人工绕过。

## 数据与 Forward Paper

本地读取已验证至 `2026-07-29`。共享股票日线缓存曾异常变空，已从 Tushare 按官方交易日历恢复为 2023-01-03 至 2026-07-29、4,618,770 行、5,681 只股票，并同时发布 aggregate 与 per-symbol parquet；GDHS PIT 面板在 2026-07-29 有 5,520 只股票，交易日历还包含至 2026-08-19 的 15 个未来开市日。

7 月 29 日正式盘补跑结果为 scheduler/session 双 `COMPLETE`，4 个正式策略共产生 78 条信号和 78 笔 T+1 计划单，首日 fill 为 0。候选盘在 v0.1.26 控制器下补跑并完成 102/102 个 runnable session：45 个 `READY`、17 个 `NO_SIGNAL`、40 个 `RESEARCH_ONLY`，合计 2,165 条信号、965 笔 T+1 计划单，`error_count=0`、`failed=0`、`data_blocked=0`。另有 2 个 inventory-only 注册项不创建 session。两盘本次均明确保留为 `historical_catchup` 运维证据，不计入 60 个同日 forward session；PIT receipt 记录真实观察时间 `2026-07-30T10:49:20+08:00`，未回填伪造为 7 月 29 日。

7 月 30 日正式盘于 18:03 完成，候选盘首次运行因 15 只待结算股票缺少本地 namechange 历史而有 8 个分片 fail-closed。根因是 PIT ST 静态回退把 canonical data root 重复拼接为 `data/data`，且混合覆盖会把没有历史文件的代码静默当成非 ST。补齐权威 Tushare 历史后，原冻结 v0.1.24 账本在 21:58 幂等恢复为 scheduler `COMPLETE`、102/102 runnable session `COMPLETE`、`failure_count=0`，原告警转为 `RECOVERED`；所有 102 个 session 均分类为 `same_day_forward`。v0.1.30 控制器增加待结算 namechange 预检，B 股订单在执行前置规则中排除，并将已知冻结运行时无法归档空 PnL 的候选定义以 `ERROR_BLOCKED` 纳入索引，连续无信号不再误报为整批失败；源码回退同时修正 canonical data root 和混合覆盖语义，缺少静态证明的其他代码仍保持 fail-closed。

日期边界已统一：当前各 admission profile 的 Lockbox 截止日均为 `2026-07-10`；`2026-07-11` 起的观测数据不再计入 Lockbox，而作为 OOS/forward 前置观察，不能回写或用于调参。

旧 forward books 不再继续运行，历史 session 和 state 均不重写；版本切换时只追加 `book_closure.json` 与 `cancelled_at_cutover.csv`，明确记录未进入后继账本的 T+1 待处理订单。v0.1.23 的 102 个候选旧账本均已有关闭凭证，当前正式盘使用 v0.1.23 账本，候选盘使用冻结 v0.1.24 账本，首个 eligible trade date 均为 2026-07-29。

每日收盘后的市场状态检查已经可以用真实本地数据运行：

```bash
.venv/bin/python ops/regime_check.py --trade-date 2026-07-17
```

从首个 forward 日期开始，daily pipeline 使用冻结的
`config/regime/activation_policy.forward_holdout_v1.yaml`。它的
`policy_frozen_before=2026-07-18`，仍然是 holdout candidate，不是 approved
或 production policy；首个 forward session 之后禁止原地修改。

产物在 `var/short_alpha_review/regime_checks/trade_date=2026-07-17/`。本次结果为 `STRESS`，候选动作是四个策略均 `PAUSE`；这是研究观察和 paper 记录的输入，不是生产启停命令，manifest 中 `live_activation_allowed=false`。

纵向 HTML 另有 `review_gate_evidence_status.csv`：当前 policy 明确为
`NOT_INDEPENDENT`，历史 paper replay 的日期不计入 forward paper。只有新的
`FORWARD` book 产生真实连续 session 后，才会增加 forward 天数。

每日 forward session 会把当日 regime 快照、候选启停计划和 regime
manifest hash 一并保存；当前应用模式固定为 `OBSERVE_ONLY`，因此研究中的
`PAUSE` 不会偷偷改变 neutral paper PnL。只有新的 approved policy 经过独立
holdout 后，才允许另行开启 policy PnL 对照。

当前研究证据可以用一条命令审计：

```bash
.venv/bin/python ops/research_completion_audit.py
```

本次审计结果为 `INCOMPLETE_RESEARCH`，`forward_gate_policy` 已显示为
`FROZEN_CANDIDATE`，真正阻塞项只有历史 gate 的独立证据和
`forward_paper_sessions`；它不会因为工程链路通过而
返回“终审完成”。结果保存在
`var/short_alpha_review/audits/research_completion_audit.json`。

在正式 forward 开始前做过两次临时真实数据回归：2026-07-17 单日回归
验证了四策略信号、计划订单、regime 快照和 manifest 链路；2026-06-22
到 2026-06-23 的连续回归进一步触发了 T+1 结算，生成了 fills 和 PnL。
其中 2026-06-23 的 `option_pcr` 缺失，`industry_heat` 被标记为
`DATA_BLOCKED`，该 session 为 `PARTIAL`，没有被计入 forward 证据。这是
预期的数据门行为，也说明正式运行前必须先确认每个策略自己的必需数据，
不能只看全局行情是否已更新。上述回归均在 `/tmp` 隔离目录完成，不改变
固定基线和 v17 forward 账本。

新的操作入口：

```bash
# 只读检查当前数据
.venv/bin/python ops/daily_refresh.py verify --trade-date YYYY-MM-DD

# 首个交易日前或每日收盘后检查冻结账本
.venv/bin/python ops/forward_paper_check.py \
  --book var/short_alpha_review/paper/forward_paper_daily_v7_0_1_23

# 需要 TUSHARE_TOKEN；刷新 core 数据并发布不可变 release
.venv/bin/python ops/daily_refresh.py refresh --trade-date YYYY-MM-DD

# 市场数据出现前冻结一本 forward book
.venv/bin/python run_paper.py --paper-init --book-kind FORWARD \
  --profile config/strategy_profiles/forward_paper_daily_v7.yaml \
  --output-root var/short_alpha_review/paper \
  --run-id forward_paper_daily_v7_0_1_23 --first-eligible-trade-date 2026-07-29

# 只有 DATA_READY 后才允许写 forward session
.venv/bin/python run_paper.py --book-kind FORWARD --trade-date YYYY-MM-DD \
  --profile config/strategy_profiles/forward_paper_daily_v7.yaml \
  --output-root var/short_alpha_review/paper \
  --history-start YYYY-MM-DD --run-id forward_paper_daily_v7_0_1_23
```

每日 forward session 只结算前一 session 保存的 `planned_orders.parquet`；不会在 T+1 重算昨日信号。每个 session 保存 profile、Card、代码、release 和前序 session 的关联证据。

## 已完成工程收口

- `allocation.py`：统一基础权重、Card 上限、现金保留与 `allocation_ledger.csv`。
- `regime.py`：point-in-time 与日级 activation 共用 fail-closed 规则。
- `paths.py`：相对输出路径固定相对 workspace，不再依赖 shell cwd。
- `tools/migrate_output_roots.py`：已将 project-local 输出迁入 canonical output；旧 staging 进入 quarantine。
- `.gitignore`：output、nested output、`.staging` 和 paper sessions 不再进入版本管理。
- `ops/daily_refresh.py`：核心 Tushare 数据刷新、profile-aware verify、不可变 release manifest。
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
- 历史补跑固定读取账本初始化时冻结的 `history_start`；候选分片不再随重试日期漂移。交易日历刷新会保留并验证未来开市日，GDHS 重建增加磁盘门禁、原子输出和“已覆盖则复用”的幂等恢复。
- `candidate_schedule.py` 与 `run_candidate_main.sh`：兼容 macOS Bash 3.2 空数组行为；调度器必须看到匹配日期、账本前缀且 `failure_count=0` 的候选总清单才允许报告成功。分片已完成但汇总缺失时会自动幂等重跑汇总。
- `tools/rebuild_stock_daily_cache.py`：按官方开市日分片下载、可续跑、原子合并并同时生成 aggregate/per-symbol 日线缓存；用于共享股票日线损坏或丢失后的审计式恢复。

## 下一步的唯一顺序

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

范围文档：`STRATEGY_ONBOARDING_PLAN_20260720.md`（迁什么）与
`DEVELOPMENT_PLAN_BATCH2_20260720.md`（怎么做）。这里的旧状态曾是“代码和测试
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
  `config/regime/micro_cap_overlay_candidates.yaml` 走 gate 研究通道。
- `config/strategy_profiles/forward_paper_batch2_v1.yaml`：独立账本，
  五个 sleeve 全部 `SHADOW`（含现有 `rolling_ic_fusion_v5_clean`、
  `pure_small_mv`、`moneyflow_repair` 作对照），未与 v6 正式账本或既有
  candidates 账本混合。
- `tools/import_data_release.py`：从外部本地 Tushare 快照按已知子目录
  选择性导入 `data/`，生成 `dependency/data_import_manifest.json`
  （文件数、字节数、sha256），支持 `--dry-run` 和幂等重跑；已用合成目录
  验证导入/去重逻辑，未对接真实数据源。
- Cascade Phase A（`src/short_alpha_admission/cascade_features.py` +
  `cascade_model.py`）：12 特征管道已实现（相对 analysis_v2 原版有两处
  必要替换——用 CSI1000 代替 CSI300，`atr_ratio` 因 benchmark 无
  OHLC 而用短/长波动率比值代理，均在模块文档中注明）；模型加载器
  fail-closed，要求 `feature_order` 与系数哈希双重校验。**没有真实训练
  系数**：`config/regime/cascade_lr_v1.json` 是显式 `PLACEHOLDER`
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
- 新增 `src/short_alpha_admission/strategies/limit_up_ecology.py`：把两个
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

范围文档：`STRATEGY_ONBOARDING_PLAN_BATCH3_20260721.md`（迁什么、为什么、
与终审表的偏差）与 `BATCH3_PARKED_ITEMS.md`（明确未迁入项及恢复条件）。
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
  （`06 国九小市值·空仓月份`）已被现有 `config/regime/micro_cap_overlay_candidates.yaml`
  的 `quarter_end_cash_months` 候选覆盖，不重复登记。
- `style_rotation_features.py`（I-03，`39 大小盘反复横跳V2.0`）：仅
  Phase A（信号计算+单测，仿 cascade Phase A 的分阶段模式），未接入
  `ops/regime_check.py`、不新增 `run_state`、不接任何 PnL。用 csi1000 域内
  市值分位数近似源码的 399905/399303 指数成分对比。

**明确不迁入**（登记在 `BATCH3_PARKED_ITEMS.md`，不写占位代码）：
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
