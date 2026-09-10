# 文档索引

本目录收纳项目文档；根目录的 [README.md](../README.md) 是入口。文档之间存在当前实现、稳定架构和历史记录的区别，阅读时以权威顺序为准。

## 权威顺序

1. [当前状态](operations/CURRENT_STATE.md)：程序当前真实完成度和可信边界。
2. [组合决策边界](decisions/PORTFOLIO_DECISION_BOUNDARY.md)：FPE 与 SAA 的唯一优化器所有权和消费约束。
3. [统一组合盘技术改造方案](plans/UNIFIED_PORTFOLIO_TECHNICAL_PLAN.md)：正式/候选合并、状态化简、账户风险投影和切换步骤。
4. [Schema 契约](../schema/)：字段、主键、时间规则和输出格式。
5. [三阶段稳定架构](architecture/THREE_STAGE_ARCHITECTURE.md)：事前、事中、事后的稳定边界和状态契约。
6. [策略接入、相似性治理与统一 Alpha](architecture/STRATEGY_ADMISSION_AND_SIMILARITY.md)：Card 定位、相似策略治理和当前工作总盘点；其中 SAA 本地优化器方案已被组合决策边界取代。
7. [架构与技术设计](architecture/ARCHITECTURE.md)：模块边界和数据流。
8. [详细技术设计](architecture/TECHNICAL_DESIGN.md)：接口、配置和运行约束。
9. [实施计划（历史）](plans/CORE_FRAMEWORK_IMPLEMENTATION_PLAN.md)：早期施工记录，不覆盖当前实现。
10. `archive/`：只保留历史依据，不覆盖当前实现判断。

## 目录

### 架构

- [系统架构](architecture/ARCHITECTURE.md)
- [项目结构](architecture/PROJECT_STRUCTURE.md)
- [详细技术设计](architecture/TECHNICAL_DESIGN.md)
- [每日刷新设计](architecture/DAILY_REFRESH_TECHNICAL_DESIGN.md)
- [市场状态与启停](architecture/MARKET_REGIME_AND_ACTIVATION.md)
- [Python 代码分层整理建议](architecture/PYTHON_LAYERING.md)
- [三阶段稳定架构](architecture/THREE_STAGE_ARCHITECTURE.md)
- [策略接入、相似性治理与统一 Alpha](architecture/STRATEGY_ADMISSION_AND_SIMILARITY.md)
- [项目术语表](architecture/GLOSSARY.md)

### 指南

- [大白话概览](guides/PLAIN_LANGUAGE_OVERVIEW.md)
- [策略迁入规范](guides/STRATEGY_IMPORT_GUIDE.md)
- [本地 Tushare Provider](guides/LOCAL_TUSHARE_PROVIDER.md)

### 运维

- [当前状态](operations/CURRENT_STATE.md)
- [Forward Paper Trading](operations/FORWARD_PAPER_TRADING.md)
- [基线与健康检查](operations/BASELINE_AND_HEALTH_CHECKS.md)
- [命令大全](operations/COMMAND_REFERENCE.md)
- [命令执行报告](operations/COMMAND_EXECUTION_REPORT.md)

### 决策与研究

- [组合决策边界](decisions/PORTFOLIO_DECISION_BOUNDARY.md)
- [analysis_v2 复用边界](decisions/ANALYSIS_V2_REUSE_MAP.md)
- [拆仓记录](decisions/SOURCE_SPLIT.md)
- [研究完成矩阵](research/RESEARCH_COMPLETION_MATRIX.md)
- [研究证据备忘录](research/RESEARCH_EVIDENCE_MEMO_20260718.md)

### 计划与历史

- [通用框架实施计划（历史）](plans/CORE_FRAMEWORK_IMPLEMENTATION_PLAN.md)
- [下一阶段蓝图（历史）](plans/NEXT_STAGE_BLUEPRINT.md)
- [Registry Builder 统一接口方案（历史）](plans/REGISTRY_BUILDER_UNIFICATION.md)
- [Market Data Provider 债务盘点（历史）](plans/MARKET_DATA_PROVIDER_DEBT.md)
- [迁移计划（历史）](archive/MIGRATION_PLAN.md)
- [旧基线（历史）](archive/LEGACY_BASELINE.md)
- [V6 冻结检查（历史）](archive/V6_FREEZE_CHECK.md)
- [版本与规范不一致盘点（历史）](archive/VERSION_INCONSISTENCY_AUDIT.md)
- [Batch2/3 迁入记录](archive/onboarding/)
- [来源收口记录](archive/research/SOURCING_CLOSURE_20260720.md)

历史计划和债务盘点统一在文档开头标注“历史”；已经结束、只作证据留存的记录放在
`archive/`。如果任何历史文档与上述权威文档冲突，以当前状态、Schema 和三阶段架构为准。
