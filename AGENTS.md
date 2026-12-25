# 协作与分支规则

## 主干开发

- 所有日常开发、修复、文档和配置变更都直接提交到 `main`。
- 不为普通开发任务创建功能分支（包括 `codex/`、`feature/`、`fix/` 分支）。
- 开始工作前确认当前分支为 `main`，并保持它与 `origin/main` 同步；不要切换或重置他人的改动。

## 稳定版本与例行任务

- 只有为已验证的稳定版本打标签，或执行与该稳定版本绑定的例行任务时，才可以创建临时分支。
- 这类分支应以对应版本标签为起点，名称应清楚说明版本和任务；例：`release/v0.1.5-daily-refresh`。
- 例行任务完成后，成果应回写到 `main`（若有代码或配置改动），临时分支随后删除。

## 提交要求

- 提交前运行与变更相称的验证，并在提交信息中说明目的。
- 不提交本地数据、运行状态、凭证或生成的缓存文件。

## 架构冻结与策略准入边界

- **核心运行时冻结（Bug-only）**：`src/short_alpha_admission/` 核心层进入稳定维护期，原则上仅接受 Bug 修复、安全/一致性加固与契约兼容变更，不再新增策略业务逻辑。
- **持续代码增量范围**：日常新增策略与配置统一落在 `extensions/` 下。
- **多路生成、单口裁判、零外部依赖落地**：
  - 多因子类策略优先经 `strategy-builder` 构造与导出；事件、规则、微结构、择时等非多因子策略可按统一契约直接编写。
  - **所有**进入 `extensions/` 的新策略均须先通过 `strategy-evaluation` 取得有效 `PASS` `StrategyPassport`，且满足 SAA 零外部研究框架依赖约束（不反向导入 `qsearch` / `analysis_v2` / `strategy-builder` / `factor-portfolio-engine`）及 Strategy Card / Profile 契约。
- **默认数据口与 `quant-core` 锁**：默认数据提供方为 `qdata`（`QDATA_ROOT` / `QDATA_MARKET_DATA_DIR`）；`pyproject.toml` 固定钉锁至已打标签的 `quant-core` 发布提交（当前 `v1.0.2`）。

