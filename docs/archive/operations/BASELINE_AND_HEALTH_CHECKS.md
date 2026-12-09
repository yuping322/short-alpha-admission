> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# Baseline 与健康检查

## 准入 baseline

准入 Run 的 immutable identity 包括 runtime config、源码、数据快照、策略/Card、执行场景和产物 hash。通过统一 `review` 命令注册或比较：

```bash
short-alpha-admission review --run-id <run_id> \
  --set review.action=baseline_register \
  --set review.baseline_name=<name>

short-alpha-admission review --run-id <run_id> \
  --set review.action=baseline_compare \
  --set review.baseline_name=<name>
```

`UNCHANGED` 只表示已登记身份未变；`CHANGED` 必须继续区分策略、代码、配置、数据或执行合同变化，不能直接声称策略改进。

## 统一组合健康检查

`daily` 和 `paper` 对统一 Book 依次验证：

- FPE portfolio release 与外部 approval 的精确绑定；
- Python runtime config、Card/source、执行与 policy hash；
- 必需数据集健康、PIT/known-at 与不可变 release；
- 账户合并后的总权重、单票和行业风险；
- Session 完整性、成交率和 `LOT_TOO_SMALL` 比例；
- Review 读取的 manifest 与所有声明产物 hash。

数据、组合合同或 Paper 检查失败为 `BLOCKED`，不生成可用的新 Session。Review/HTML 等纯展示失败可以标为 `DEGRADED`，但必须写入 Daily Manifest 和告警。

## 纵向复核

```bash
short-alpha-admission review --run-id <run_id> --book unified_portfolio_v1
```

复核读取最近 Daily Manifest、准入 Run 和统一 Book，输出策略/组合绩效、执行质量、风险投影和 cutover 边界。旧 Formal/Candidate Book 只读；其 NAV 不与统一 Book 拼接。

要生成便携 packet：

```bash
short-alpha-admission review --run-id <run_id> --book unified_portfolio_v1 \
  --set review.action=packet
```

所有复核默认 `review.verify_hashes=true`。若历史 artifact 无法映射到已知 Python preset，只展示原始 manifest，不推断或补写配置。
