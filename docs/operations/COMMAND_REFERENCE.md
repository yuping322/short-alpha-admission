# 命令与参数参考

公开命令以 `plugins/commands.py` 为准。五个生产命令没有子命令：

```text
short-alpha-admission daily
short-alpha-admission admission
short-alpha-admission data-refresh
short-alpha-admission paper
short-alpha-admission review
```

`etf` 是研究命令，不进入生产调度。子命令是 `fetch`、`backtest`、`import-runs`、`compare-book`。`run` 与 `ops/tools` 不是公开接口。全局只接受 `--help` 和 `--version`。项目、数据与状态目录由安装位置和 `SAA_PROJECT_ROOT`、`SAA_DATA_ROOT`、`SAA_STATE_ROOT` 解析。

## 命令矩阵

| 命令 | 业务职责 | 常用参数 | 默认行为 | 何时覆盖 |
|---|---|---|---|---|
| `daily` | 交易日判断、组合合同校验、数据、regime、统一组合 Paper、检查、复核与告警 | `--date`、`--portfolio-release`、`--portfolio-approval`、`--set`、`--plan` | 最近应完成交易日；唯一组合 `unified_portfolio_v1` | 人工补跑指定日，或显式提供外部 FPE 审批产物 |
| `admission` | 生成策略准入的 preflight、信号、执行模拟与证据 | `--profile`、`--run-id`、`--start`、`--end`、`--set`、`--plan` | `paper_roster_v1`；run ID 由日期与 config hash 生成 | 复现实验窗口或使用已登记 Python preset |
| `data-refresh` | 按组合依赖补漏，刷新慢速 PIT，发布并验证不可变 release | `--date`、`--profile`、`--set`、`--plan` | `unified_portfolio_v1`；resume、skip、publish、verify 开启 | 单独验证/重建数据，或为指定 preset 预热 |
| `paper` | 初始化、切版、校验冻结 Book，或补齐应运行 Session | `--date`、`--book`、`--portfolio-release`、`--portfolio-approval`、`--set`、`--plan` | Book/profile 均为 `unified_portfolio_v1`；action=`run_due` | 新 Book 切版、只做检查、或补跑指定日 |
| `review` | 生成统一的只读复核入口 | `--run-id`、`--book`、`--open`、`--set`、`--plan` | 最近 Daily Manifest 与统一组合 Book；action=`daily` | 指定准入 Run/Book，或生成 packet/baseline 对比 |
| `etf` | 冻结 ETF 行情、跑防御研究回测、导入既有 ETF run、用统一盘账本对照现金腿 | `fetch --start --end --output`；`backtest --source --end --output`；`import-runs <runs...> --output`；`compare-book --source --start --end --output` | `backtest` 的 `--start` 默认为 `2020-01-01`，`compare-book` 的 `--reserve-weight` 默认为 `0.10` | 研究与只读验证 |

`--plan` 只输出 resolved config、配置来源、目标产物与阶段列表，不创建状态目录或写业务数据。`--set path=value` 使用 JSON 标量解析并按强类型校验；未知字段、错误类型和非法 action 会在运行前失败。

## 完整配置矩阵

优先级固定为：Python defaults → Python preset → 路径/凭证环境变量 → CLI 字段 → `--set`。

| 配置路径 | 默认值 | 含义与业务价值 | 建议是否覆盖 |
|---|---:|---|---|
| `daily.action` | `run` | 唯一合法值就是 `run` | 否 |
| `daily.portfolio_profile` | `unified_portfolio_v1` | FPE release 对应的唯一运行配置 | 否；切换需新 Book 和审批 |
| `daily.portfolio_book` | `unified_portfolio_v1` | 统一组合账本 ID | 否；仅 cutover 时改 |
| `daily.activation_policy` | `forward_holdout_v1` | 冻结的 regime/activation 规则 | 否；需新 Book |
| `daily.catch_up` | `true` | 补齐遗漏开市日 | 通常不改 |
| `daily.generate_review` | `true` | Daily 后生成纵向复核 | 可临时关闭；会减少展示产物 |
| `daily.generate_index` | `true` | 字段存在；`workflows/daily.py` 不读取它 | 改它不改变日流程 |
| `admission.profile` | `paper_roster_v1` | 默认准入策略集合 | 可用 `--profile` 选择已登记 preset |
| `admission.all_scenarios` | `false` | 是否运行全部执行敏感性场景 | 研究复核时可开，日常关闭 |
| `refresh.action` | `sync` | `sync/verify/publish/rebuild_gdhs/rebuild_fundamentals` | 低频维护时覆盖 |
| `refresh.resume` | `true` | 从已有 receipt/暂存状态续跑 | 通常不改 |
| `refresh.publish` | `true` | 通过健康门禁后发布 release | 调试可关，生产不关 |
| `refresh.verify` | `true` | 发布后验证不可变合同 | 不应关闭 |
| `refresh.skip_if_current` | `true` | 数据已满足时跳过网络刷新 | 通常不改 |
| `refresh.refresh_slow_sources_if_stale` | `true` | Profile 依赖 GDHS/财务时按需刷新 | 生产不关 |
| `refresh.backfill_start` | `null` | 首次补漏的最早边界 | 仅 bootstrap 时设置 |
| `refresh.sleep_seconds` | `0.13` | 供应商调用节流 | 供应商限流变化时调整 |
| `refresh.max_stocks` | `null` | 调试用股票数量上限 | 生产禁止设置 |
| `refresh.min_free_gib` | `2.0` | 重建前磁盘门禁 | 按部署容量谨慎调整 |
| `paper.action` | `run_due` | `run_due/init/replay/check/cutover` | 低频 Book 操作时覆盖 |
| `paper.generate_html` | `false` | 字段存在；paper 工作流不读取它 | 改它不生成报告 |
| `paper.book_kind` | `FORWARD` | 证据分类与 fail-closed 语义 | 正式统一盘不改 |
| `paper.history_days` | `800` | 信号计算回看天数 | 策略合同变更才调整 |
| `paper.paper_slippage_bps` | `5.0` | Paper 成交价额外滑点 | 冻结后禁止覆盖 |
| `paper.min_active_fill_ratio` | `0.30` | 组合成交质量下限 | 冻结后禁止覆盖 |
| `paper.max_active_lot_too_small_ratio` | `0.05` | 手数过小拒绝占比上限 | 冻结后禁止覆盖 |
| `paper.max_daily_zero_signal_streak` | `0` | 连续无信号诊断阈值 | 研究诊断可调整 |
| `review.action` | `daily` | `daily/packet/baseline_compare/baseline_register` | 低频复核时覆盖 |
| `review.baseline_name` | `current` | baseline 稳定名称 | 注册/对比时覆盖 |
| `review.open_browser` | `false` | 生成后打开入口页 | 本地人工复核可开 |
| `review.verify_hashes` | `true` | 读取产物前校验 hash | 不应关闭 |
| `review.overwrite_generated` | `true` | 重建纯展示产物 | 通常保留 |
| `review.host` | `127.0.0.1` | 本地展示绑定地址 | 一般不改 |
| `review.port` | `8765` | 本地展示端口 | 端口冲突时改 |
| `retry.max_attempts` | `3` | 可恢复阶段最大尝试次数 | 供应商波动时调整 |
| `retry.delay_seconds` | `300` | 重试间隔 | 供应商策略变化时调整 |
| `retry.refresh_timeout_seconds` | `900` | 刷新阶段超时 | 大规模补漏时调整 |
| `retry.portfolio_timeout_seconds` | `21600` | 组合 Paper 阶段超时 | 仅部署容量变化时调整 |
| `alerts.enabled` | `true` | 写入失败/降级告警 | 生产不关 |
| `alerts.recover_on_success` | `true` | 后续成功自动关闭旧告警 | 通常保留 |

资金 1,000 万元、单边成本 15bp、参与率 2%、最低成交额 2,000 万元、最大开盘跳空 7%，以及策略集合、版本、权重和风险规则，属于 Python runtime preset，不是 AppConfig 的日常开关。统一 Book 初始化后，这些参数连同 Card/source/policy/release hash 一并冻结，任何 `--set` 或外部 release 不一致都必须 fail-closed。

## 常用调用

```bash
# 每日唯一调度入口
short-alpha-admission daily

# 只看完整计划，不写业务数据
short-alpha-admission daily --date 2026-09-08 --plan

# 准入区间复现
short-alpha-admission admission --start 2024-01-01 --end 2026-09-08

# 只验证已有数据 release
short-alpha-admission data-refresh --date 2026-09-08 --set refresh.action=verify

# 新统一 Book 切版
short-alpha-admission paper --date 2026-09-08 --set paper.action=cutover \
  --portfolio-release /approved/portfolio_release.json \
  --portfolio-approval /approved/portfolio_approval.json

# 生成并打开复核页
short-alpha-admission review --open
```

`baseline_register` 登记准入 run 的身份，`baseline_compare` 与已登记身份比较。`UNCHANGED` 只表示已登记身份未变；`CHANGED` 还要区分策略、代码、配置、数据或执行合同，不能直接称为策略改进。

```bash
short-alpha-admission review --run-id <run_id> \
  --set review.action=baseline_register \
  --set review.baseline_name=<name>
```

Daily manifest 状态只允许 `COMPLETE/SKIPPED/DEGRADED/BLOCKED/FAILED`，退出码分别为 `0/0/3/2/1`。Admission 使用三阶段状态：`BLOCKED` 退出 2，`FAILED` 退出 3，`NO_DECISION` 退出 4。`data-refresh` 在 `COMPLETE` 或 `SKIPPED` 时退出 0，否则退出 2。
