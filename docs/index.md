# 文档索引

根目录 [README.md](../README.md) 是安装和日常命令入口。本仓库文档按下面的顺序阅读；后面的文档不覆盖前面的结论。`docs/archive/` 只保留历史原文，不作为命令、目录或状态的依据。

## 权威顺序

1. [当前状态](operations/CURRENT_STATE.md)：现在能跑什么。
2. [组合决策边界](decisions/PORTFOLIO_DECISION_BOUNDARY.md)：优化器归 FPE，SAA 只做可行性投影。
3. [Schema](../schema/)：字段、主键和时间规则。
4. [架构](ARCHITECTURE.md)：包、运行链，以及本仓库明确没有的能力。

## 现行文档

- [A 运行日报与 B 组合周报](ab/README.md)（最新报告、历史对照、下轮验证）

- [架构](ARCHITECTURE.md)
- [当前状态](operations/CURRENT_STATE.md)
- [命令与参数](operations/COMMAND_REFERENCE.md)
- [Forward Paper](operations/FORWARD_PAPER_TRADING.md)
- [策略迁入](guides/STRATEGY_IMPORT_GUIDE.md)
- [组合决策边界](decisions/PORTFOLIO_DECISION_BOUNDARY.md)
- [SAA-Attack 审计与修复总表（2026-12-29）](evidence/saa_attack_audit_summary_20261229.md)

## 升级计划

- [可信运行与组合增量复核](operations/AB_REVIEW.md)（离线 A/B 验收、候选输入与结果口径）
- [SAA 三条工作线计划](plans/SAA_ABC_ROADMAP_20261229.md)（可信运行、组合增量、新策略探索，含首周任务与交接条件）
- [SAA 从模拟演练到实盘评审的升级计划](plans/SAA_LIVE_READINESS_UPGRADE_20261229.md)（建议稿，未改变现行准入或调度）

## 上游

本项目在平台分层里消费外部准入和资本授权。平台文档在 `yuping322/investment-platform`，不在本仓库：

- `docs/profit_objectives/00_common_framework.md`
- `docs/architecture/portfolio-coordination.md`
- `docs/architecture/strategy-admission-framework.md`
- `docs/architecture/strategy-project-template-system.md`

本仓库尚未对接平台 `AdmissionDecision`。与本仓库代码冲突时，以本页的权威顺序为准描述本仓库行为。
