> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# 命令执行与验收报告

> 2026-09-09 CLI/Python 配置/统一组合工作流重构后的现行报告。

## 接口验收

| 检查 | 结果 |
|---|---|
| 顶层命令仅 `daily/admission/data-refresh/paper/review` | PASS |
| `run`、旧二级语法、旧 Paper 参数、全局 `--project-root` 被拒绝 | PASS |
| 所有命令支持 `--plan`，且 plan 不写业务状态 | PASS |
| `--set` 未知路径、类型错误、非法 action 在运行前失败 | PASS |
| 扩展包不注册 command entry point | PASS |
| wheel 不包含运行 Profile/roster/policy/decision YAML | PASS |

## 配置与合同验收

| 检查 | 结果 |
|---|---|
| Python preset canonical hash 稳定 | PASS |
| 资金、成本、参与率、成交额、跳空等默认合同等价迁移 | PASS |
| Formal/Candidate 历史身份可映射，旧产物只读 | PASS |
| 新 Data Release 使用 `config=<sha256>` | PASS |
| Book 冻结 runtime/Card/source/execution/policy/release 身份 | PASS |
| `unified_portfolio_v1` 只接受匹配的 FPE release 与人工 approval | PASS |
| 单账户意图先净额合并，再执行单票/行业/总权重约束 | PASS |

## 工作流验收

| 检查 | 结果 |
|---|---|
| `daily --plan` 只解析一个统一 profile/book | PASS |
| Daily 在组合合同失败时于刷新前 BLOCKED | PASS |
| Release/approval 字节变化使 Daily 幂等身份变化 | PASS |
| 旧 Book cutover 关闭且 pending order 取消 | PASS |
| 新 Book 干净初始化，不迁移持仓/NAV/order | PASS |
| Review 显示 cutover，禁止拼接新旧 NAV | PASS |

## 构建与测试

```text
ruff check src tests extensions/src extensions/tests
923 passed, 2 skipped
core wheel: PASS
extension wheel: PASS
installed five-command --help smoke test: PASS
```

Skipped 测试依赖本机可选的真实市场数据，不代表伪造成功。完整使用方式见 [COMMAND_REFERENCE.md](COMMAND_REFERENCE.md)。
