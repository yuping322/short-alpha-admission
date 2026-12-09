# 当前运行状态

> 更新于 2026-12-09。本文只描述现行可执行边界；历史方案位于 `docs/archive/`。

## 入口

公开 CLI 提供生产命令及独立的 ETF 研究命令。

```text
daily
admission
data-refresh
paper
review
etf
```

生产调度只调用 `short-alpha-admission daily`。仓库不再提供 `ops/tools` 可执行入口、二级命令或 `run` 别名。`.github/workflows/daily_paper.yml` 与 `daily_paper_candidate.yml` 是独立模拟调度，不是这个生产入口。目录通过安装位置和 `SAA_PROJECT_ROOT/SAA_DATA_ROOT/SAA_STATE_ROOT` 解析，不作为普通业务参数。

ETF 子命令是 `fetch`、`backtest`、`import-runs`，不进入生产调度。参数见 [命令参考](COMMAND_REFERENCE.md)。2026-12-07 的研究数字在 [归档备忘](../archive/guides/ETF_DEFENSE_RESEARCH.md)。

## 配置

运行参数的唯一来源是强类型 `AppConfig` 和扩展包 `ConfigCatalog`。日常入口使用：

- `paper_roster_v1`：`admission` 默认 preset；
- `unified_portfolio_v1`：唯一可写组合盘 preset 与 Book ID；
- `forward_holdout_v1`：`daily` 默认 activation policy。

`ConfigCatalog.profile_ids()` 还包含 `forward_paper_daily_v9`、`live_low_turnover_v1`、`v3_plus_csi300_research` 以及研究 preset。`research_four_strategy_v1` 是另一条 activation policy。`formal_promotion_v1` 是历史审批解释，不是可写 Book。完整 ID 以 `extensions/src/short_alpha_admission_extensions/config.py` 的 `ConfigCatalog` 为准。

运行 Profile、roster、activation policy 和 promotion decision YAML 已删除。Strategy Card、研究证据、import package 和模型 artifact 仍保留原格式。

配置身份对 canonical JSON 计算 SHA256。Run、Release、Book 和 Daily 保存 config ID、schema、hash、resolved config 与来源。`--set` 只接受已知强类型字段；Book 冻结后不得覆盖策略、权重、执行、资金、风险或 policy。

## 统一组合盘

唯一可写 Book 是 `unified_portfolio_v1`。它消费 FPE 的策略预算 release 和外部人工 approval；两者的 ID、decision/policy hash、有效期和文件 hash 必须一致。SAA 不生成生产审批，也不产生 broker-live 权限。

旧 Formal/Candidate Book 只在 cutover 时读取最后完整 Session、关闭账本并取消 pending order。持仓、NAV 与订单不迁移；Review 明示边界，不拼接新旧净值。

## 数据发布

新 release 目录为：

```text
trade_date=<date>/config=<config_sha256>/
```

数据刷新按 `unified_portfolio_v1` 的依赖自动补漏并按需刷新 GDHS/财务慢速 PIT。发布默认 resume、skip-if-current、publish、verify；数据合同失败必须 fail-closed。旧 `profile=<yaml_sha256>` release 仅供只读历史解释。

## Daily 状态

Daily 顺序：交易日/补漏 → portfolio release/approval → 数据 → regime → 单组合 Paper（含账户风险投影与成交检查）→ Review（`reviews/daily/trade_date=<date>/index.html`）→ 告警。`daily.generate_index` 不参与这个顺序。

| 状态 | 退出码 | 含义 |
|---|---:|---|
| `COMPLETE` | 0 | 必需阶段全部完成 |
| `SKIPPED` | 0 | 休市或无需补跑 |
| `BLOCKED` | 2 | 数据、组合合同或正式检查 fail-closed |
| `DEGRADED` | 3 | 核心完成，纯展示阶段失败 |
| `FAILED` | 1 | 非预期执行失败 |

重复调用通过日期、AppConfig hash、portfolio release hash 和 approval hash 判断幂等；任一外部合同字节变化都不会复用旧 COMPLETE manifest。

## 验证状态

当前重构回归：`ruff check` 通过；核心与扩展全量 pytest 为 923 passed、2 skipped；两个 wheel 可构建，wheel 中不包含运行 Profile YAML，扩展包不注册额外 CLI 命令。详细参数见 [COMMAND_REFERENCE.md](COMMAND_REFERENCE.md)，组合操作见 [FORWARD_PAPER_TRADING.md](FORWARD_PAPER_TRADING.md)。
