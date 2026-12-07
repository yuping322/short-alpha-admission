# 当前运行状态

> 更新于 2026-12-07。本文只描述现行可执行边界；历史方案位于 `docs/archive/`。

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

生产调度只调用 `short-alpha-admission daily`。仓库不再提供 `ops/tools` 可执行入口、Formal/Candidate cron、二级命令或 `run` 别名。目录通过安装位置和 `SAA_PROJECT_ROOT/SAA_DATA_ROOT/SAA_STATE_ROOT` 解析，不作为普通业务参数。

ETF 子命令提供行情快照、目标权重回测和既有 ETF 证据导入。回测工件用于研究和 FPE 证据读取。详见 [ETF 防御研究](../guides/ETF_DEFENSE_RESEARCH.md)。

## 配置

运行参数的唯一来源是强类型 `AppConfig` 和扩展包 Python presets。当前 catalog 提供：

- `paper_roster_v1`：准入默认集合；
- `unified_portfolio_v1`：唯一组合盘运行集合（原候选盘策略已全部并入，不再单独维护候选盘）；
- `forward_paper_daily_v9`：历史正式盘只读映射；
- `forward_holdout_v1`、`research_four_strategy_v1`：Python policy；
- `formal_promotion_v1`：历史审批解释 preset。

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

Daily 顺序：交易日/补漏 → portfolio release/approval → 数据 → regime → 单组合 Paper → 账户风险/成交检查 → Review/Index/告警。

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
