# Unified Forward Paper Trading

## 当前边界

系统只有一个可写组合盘：Python preset 与 Book ID 均为 `unified_portfolio_v1`。FPE 负责输出策略预算层的 `portfolio_release/1.0`，外部人工审批流程输出与其文件 hash 绑定的 `portfolio_release_approval/1.0`。SAA 只消费已批准合同，不生成审批、不改变 release 权重，也不路由真实券商订单。

旧 Formal/Candidate Python Book 和 standalone Book 在 cutover 时关闭，未成交订单记为取消；旧持仓、NAV 和 pending order 不迁入新 Book。历史 Session 与 Review 只读保留，复核页必须显示 cutover 边界，禁止把新旧净值拼接成连续曲线。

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

## GitHub 候选模拟盘

`Daily Paper Candidate` 在 `main` 使用独立的 `live_low_turnover_v1_candidate` 账本、行情缓存和产物。现行 `daily_paper.yml` 和 `v0.1.38.1` 继续运行稳定账本。

首次启动用手动入口勾选 `initialize`，并配置专用 `PAPER_CANDIDATE_TUSHARE_TOKEN`。如供应商限制出口 IP，可将 `PAPER_CANDIDATE_RUNNER` 指向具备获准固定出口的 Linux runner。手动连续验证后，可设置 `PAPER_CANDIDATE_SCHEDULE=true` 启用候选任务的北京时间工作日 20:26 和 21:20 两轮调度。

补跑依据已上传且通过散列校验的报表发布凭证跳过。账本与发布凭证通过候选 checkpoint artifact 恢复，保留期为 90 天。行情缓存丢失后可从数据种子补齐当前输入。历史补跑还需要对应交易日的同日 `DATA_READY` 发布凭证和与锁定散列匹配的源文件，缺失时任务会阻断。缺失 checkpoint 时需要恢复备份或显式初始化候选账本。

候选账本按 T 日冻结的账户股数在 T+1 模拟成交。未到期的持仓占用风险预算，同一股票到期持仓和新目标的重叠部分可内部划转。只有外部成交计入交易费用和实际换手。科创板外部买单最低 200 股，之后以 1 股为单位。ETF 月度目标仅用于观察，ETF 报警时保留已核验的旧快照并把本次任务标记为降级。

切换稳定版本前，使用同一冻结数据和策略配置逐日验证订单、成交、费用、现金和基准对齐。候选账本以独立净值序列验收，再结合实际定时运行结果决定是否切版。
