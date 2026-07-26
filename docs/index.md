# 文档索引

本目录收纳项目文档；根目录只保留 [README.md](../README.md) 作为入口。文档之间存在目标状态、当前状态和历史记录的区别，阅读时以状态标记为准。

## 权威顺序

1. [当前状态](operations/CURRENT_STATE.md)：程序当前真实完成度和可信边界。
2. [Schema 契约](../schema/)：字段、主键、时间规则和输出格式。
3. [架构与技术设计](architecture/ARCHITECTURE.md)：目标模块边界和数据流。
4. [详细技术设计](architecture/TECHNICAL_DESIGN.md)：目标接口、配置和运行约束。
5. [实施计划](plans/CORE_FRAMEWORK_IMPLEMENTATION_PLAN.md)：当前阶段的施工顺序。
6. `archive/`：只保留历史依据，不覆盖当前实现判断。

## 目录

### 架构

- [系统架构](architecture/ARCHITECTURE.md)
- [项目结构](architecture/PROJECT_STRUCTURE.md)
- [详细技术设计](architecture/TECHNICAL_DESIGN.md)
- [每日刷新设计](architecture/DAILY_REFRESH_TECHNICAL_DESIGN.md)
- [市场状态与启停](architecture/MARKET_REGIME_AND_ACTIVATION.md)
- [Python 代码分层整理建议](architecture/PYTHON_LAYERING.md)

### 指南

- [大白话概览](guides/PLAIN_LANGUAGE_OVERVIEW.md)
- [策略迁入规范](guides/STRATEGY_IMPORT_GUIDE.md)
- [本地 Tushare Provider](guides/LOCAL_TUSHARE_PROVIDER.md)

### 运维

- [当前状态](operations/CURRENT_STATE.md)
- [Forward Paper Trading](operations/FORWARD_PAPER_TRADING.md)
- [基线与健康检查](operations/BASELINE_AND_HEALTH_CHECKS.md)
- [版本与规范不一致盘点](operations/VERSION_INCONSISTENCY_AUDIT.md)

### 决策与研究

- [analysis_v2 复用边界](decisions/ANALYSIS_V2_REUSE_MAP.md)
- [拆仓记录](decisions/SOURCE_SPLIT.md)
- [研究完成矩阵](research/RESEARCH_COMPLETION_MATRIX.md)
- [研究证据备忘录](research/RESEARCH_EVIDENCE_MEMO_20260718.md)

### 计划与历史

- [通用框架实施计划](plans/CORE_FRAMEWORK_IMPLEMENTATION_PLAN.md)
- [下一阶段蓝图](plans/NEXT_STAGE_BLUEPRINT.md)
- [迁移计划（历史）](archive/MIGRATION_PLAN.md)
- [旧基线（历史）](archive/LEGACY_BASELINE.md)
- [V6 冻结检查（历史）](archive/V6_FREEZE_CHECK.md)

