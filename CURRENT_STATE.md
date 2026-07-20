# 当前程序进展与可信边界

盘点日期：`2026-07-19`。

这是 short-alpha admission 的权威状态文档。运行完成、回测有收益、允许 paper、允许 production 是四个不同的结论；本文只报告有代码或产物证据支持的事实。

## 一句话状态

统一 admission 框架、配置权重、执行会计、review、数据 release 和 forward paper book 已具备。当前四策略研究基线是 `unified_four_strategy_long_v1_20260718c`，配套当前源码版本 paper replay 是 `paper_four_strategy_current_v1_20260718c`。两者均保留 manifest、策略版本、Card hash、profile/runtime hash、成本和数据快照信息。它们用于建立可比较的长期证据，不代表已经允许实盘。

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

Registry 中存在大量策略和变体，它们是研究候选，不等于正式策略货架。正式四策略 forward roster 固定在 `config/strategy_profiles/forward_paper_daily_v6.yaml`。扩展 profile 保留 17 条定义，其中 11 条当前例行、6 条因 GDHS/财务/PIT 数据未自动化而 `ARCHIVED`；两本账本不能混合解释。

| 策略 | 代码接入 | 当前结论 | 启用状态 |
|---|---|---|---|
| E5c Top 30 | 已接入统一 runner / paper | `Watch`，固定 Top 30 解决整手成交粒度；长期成本后表现仍弱 | Formal Shadow / 不可 production |
| Industry Heat | 已接入统一 runner / paper | 窗口型、稀疏 alpha；保持小权重 paper 观测 | Formal 5% / 不可 production |
| LHB overlay | 已接入统一 runner / paper | `PAUSE_CANDIDATE`，真实发布时间和长期收益均未通过 | Formal Shadow / 不可 production |
| Moneyflow repair | 已接入统一 runner / paper | legacy 对照；当前 paper NAV 20%，不属于已获准策略 | Paper only / NOT_APPROVED |

`current_production_eligible` 在 live policy 中仍全部为 `false`；这是预期的 fail-closed 状态，不应人工绕过。

## 数据与 Forward Paper

本地读取验证至 `2026-07-17`：股票日线、涨跌停、资金流、CSI1000 benchmark、PCR 与 PIT 行业归属均可读。profile 预检全部通过；LHB 当日没有事件为预期的 `WARN`，不是数据阻断。

正式 forward book 为 `var/short_alpha_review/paper/forward_paper_daily_v6/`，扩展证据 book 为 `var/short_alpha_review/paper/forward_paper_candidates_v1/`，首个可记录交易日均为 `2026-07-20`。v5、v18 和更早账本保留为只读证据，不再追加。截至本盘点日还没有可写入的 forward session，这是因为本地数据只到 `2026-07-17`，不能提前伪造未来交易日。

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
  --book var/short_alpha_review/paper/forward_paper_daily_v6

# 需要 TUSHARE_TOKEN；刷新 core 数据并发布不可变 release
.venv/bin/python ops/daily_refresh.py refresh --trade-date YYYY-MM-DD

# 市场数据出现前冻结一本 forward book
.venv/bin/python run_paper.py --paper-init --book-kind FORWARD \
  --profile config/strategy_profiles/forward_paper_daily_v6.yaml \
  --output-root var/short_alpha_review/paper \
  --run-id forward_paper_daily_v6 --first-eligible-trade-date 2026-07-20

# 只有 DATA_READY 后才允许写 forward session
.venv/bin/python run_paper.py --book-kind FORWARD --trade-date YYYY-MM-DD \
  --profile config/strategy_profiles/forward_paper_daily_v6.yaml \
  --output-root var/short_alpha_review/paper \
  --run-id forward_paper_daily_v6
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
- `forward_paper_check.py`：readiness 检查同时校验运行源码 hash、activation policy hash 和每日 session 完整性；policy 漂移会报告 `INVALID_POLICY`，缺少核心产物的 session 不计入 60 天样本。
- 明文 Tushare token 已从 forward 入口及已定位的旧脚本删除。已泄露的 token 必须在 Tushare 控制台轮换后再配置环境变量。
- `baseline.py`：基线登记包含 manifest、源码、配置、Card 和本地数据快照 hash；当前四策略研究 run 已登记为 `unified_four_strategy_long_v1_20260718c`。
- `longitudinal.py`：可在不重算信号的情况下合并历史 run、paper、冲突、健康检查、LHB 诊断和 gate 审计，并生成只读 HTML。
- 纵向报告增强视图会从去重后的 primary stream 重建分段、分年和单策略表；固定 `...20260718c` HTML 不原地改写，增强视图单独保存在 `...20260718c_enhanced/`。
- `review_health.py`：信号数量、可交易率、成交率和开盘跳空按执行日期切分到年份/period/regime，不再把全周期统计复制到每个分段。
- `review_gate.py`：gate 结果区分 `same_days_neutral_vs_policy`、`observational_on_off` 和 `not_applicable`；纵向 review 可从固定历史 regime 生成标记为 `research_counterfactual` 的 policy plan，不会改写准入回测。
- `regime_history()`：股票日线和涨跌停数据按历史批量读取，避免逐交易日重复扫描本地文件。
- `data_catalog`：`industry_pit` 与 `industry_pit.sw2021_membership_daily` 统一指向同一 PIT 数据源，修复 E5c 被错误 `DATA_BLOCKED` 的目录别名问题。

## 下一步的唯一顺序

1. 每个新交易日先执行数据 release、`regime_check` 和四策略 paper session；累计至少 60 个同版本交易日后，再评价回测偏差。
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
`DEVELOPMENT_PLAN_BATCH2_20260720.md`（怎么做）。当前完成度是**代码和测试
就绪，未跑真实数据**——本沙盒环境没有真实本地 Tushare 数据快照，所有断言
均来自合成 fixture 单测，不代表已有统一口径回测结果。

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

全部新增代码与既有 542 项测试（含本批新增约 60 项）一起通过；未做的是
真实数据的 admission run——这需要在有本地 Tushare 数据的环境里先跑
`tools/import_data_release.py`，再走 `ops/daily_refresh.py verify`。

### Wave 2（同日追加）：Tier 2/3 剩余候选

补齐弹药盘点里 Tier 2/3 尚未迁入的四个方向，同样只到"代码就绪、测试通过"，
未跑真实数据：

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

尚未开始：Cascade 真实训练系数接入（唯一能让 `cascade_regime_v1` 真正
跑起来的前提）、任何策略的真实数据 admission run。
