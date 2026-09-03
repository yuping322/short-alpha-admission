# 短周期进攻策略准入系统

本项目负责把外部已经冻结的研究策略转换成可审计、可执行的系统输入：统一 Strategy Card、PIT 数据约束、信号契约、可成交模拟、账户证据和 forward paper 生命周期。这里的“准入”首先表示策略在技术上能够接入系统，不表示系统重新证明策略优秀，也不等于它已经被正式组合选中。

当前组合能力仍以固定 sleeve 权重、重叠分析和边际诊断为主；尚未实现“多策略生成统一 alpha → 相似性治理 → 股票层约束优化 → 共用账户合并订单”的完整优化链路。目标边界和工作盘点见 [策略接入、相似性治理与统一 Alpha 工作盘点](docs/architecture/STRATEGY_ADMISSION_AND_SIMILARITY.md)。

它不是因子挖掘器、通用回测框架或实盘交易系统。项目没有 broker routing；所有订单和成交均为模拟。

## 快速开始

```bash
cd /path/to/short-alpha-admission
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pip install -e './extensions[dev,ops]'

export SAA_PROJECT_ROOT="$PWD"
export SAA_DATA_ROOT="$PWD/data"
export SAA_STATE_ROOT="$PWD/var"
```

本机可以把 `data/` 挂载到独立数据盘或只读市场数据目录；该挂载被 Git 忽略，不属于代码依赖。每日数据刷新还需要设置 `TUSHARE_TOKEN`。

## 统一命令入口

安装后只使用 `short-alpha-admission`：

```bash
# 构建 admission/review 证据 run
.venv/bin/short-alpha-admission run --run-id <run_id>

# 初始化或追加 paper book
.venv/bin/short-alpha-admission paper --help

# 构建或服务人类 review packet
.venv/bin/short-alpha-admission review --help

# 刷新并验证日常数据
.venv/bin/short-alpha-admission data-refresh --help
```

等价的模块入口同样只使用已安装的核心包和扩展包：

```bash
.venv/bin/python -m short_alpha_admission \
  --project-root "$PWD" run --help
```

根目录不保留 `run_*.py` 兼容脚本。CLI 直接分发到核心包和扩展包的 `commands/` 模块。

## 日常 Forward Paper

稳定调度入口：

```bash
tools/run_formal_cron.sh YYYY-MM-DD
tools/run_candidate_cron.sh YYYY-MM-DD
```

单日正式流水线位于：

```text
ops/bin/daily_paper_pipeline.sh
```

它依次执行数据刷新、profile-aware release、regime observation、forward paper、账本检查和 rolling review。任一正式 gate 失败时采用 fail-closed，不生成伪成功 session。

GDHS PIT 面板的操作入口为：

```bash
.venv/bin/short-alpha-admission data-refresh --help
```

完整命令、参数组合和其他数据维护入口见
[命令大全](docs/operations/COMMAND_REFERENCE.md)。一次性数据维护工具位于
`tools/data/`。

## 代码与资源边界

```text
src/short_alpha_admission/
  commands/        核心 CLI 命令
  contracts/       稳定契约
  config/          配置解析
  data/             数据健康与 release
  execution/        可成交模拟、会计、风险
  review/           终审与纵向证据
  paper/            paper book/session
  plugins/          扩展发现
  workflows/        admission/preflight 编排

extensions/src/short_alpha_admission_extensions/
  commands/         扩展拥有的 CLI 命令
  strategies/       策略实现
  data_sources/     具体数据源与刷新实现
  policies/         regime/activation/rotation policy
  integrations/     可选外部集成
  resources/        唯一的配置、profile、策略卡和迁入证据来源
```

核心包不直接拥有具体策略或供应商数据源。新增策略应进入扩展包，并通过 entry point catalog 接入。

Strategy Card 随扩展包发布，源码位置为：

```text
extensions/src/short_alpha_admission_extensions/resources/strategy_cards/
```

它是策略的接入说明书和版本合同，描述身份、公式/参数版本、数据可知时间、信号语义、执行假设、风险限制和 family/lineage；它不是策略代码，也不是策略有效性证明书。

## 运行状态与产物

运行状态使用三个独立阶段：

- Preflight：`READY` / `BLOCKED`
- Run：`SUCCEEDED` / `FAILED`
- Review：`OK` / `REJECT` / `NO_DECISION`

默认产物根目录为：

```text
var/short_alpha_review/
```

生产环境应通过 `SAA_STATE_ROOT` 指向独立存储。不得提交本地数据、运行状态、凭证、缓存或构建产物。

## Review Packet

```bash
.venv/bin/short-alpha-admission review build \
  --run-dir var/short_alpha_review/runs/<run_id> \
  --paper-dir var/short_alpha_review/paper/<paper_run_id> \
  --output-dir var/short_alpha_review/reviews/<packet_id>

.venv/bin/short-alpha-admission review serve \
  --packet var/short_alpha_review/reviews/<packet_id>
```

报告不会修改源 run。缺少关键 artifact 时必须明确显示数据阻断或无结论。

## 文档入口

| 文档 | 用途 |
|---|---|
| [文档索引](docs/index.md) | 文档分类、权威顺序和状态 |
| [当前状态](docs/operations/CURRENT_STATE.md) | 当前真实能力、可信边界和已知问题 |
| [Forward Paper 操作](docs/operations/FORWARD_PAPER_TRADING.md) | 正式 paper 日常运行规则 |
| [项目结构](docs/architecture/PROJECT_STRUCTURE.md) | 目录和产物职责 |
| [三阶段架构](docs/architecture/THREE_STAGE_ARCHITECTURE.md) | 核心/扩展边界与运行阶段 |
| [策略接入与相似性治理](docs/architecture/STRATEGY_ADMISSION_AND_SIMILARITY.md) | Card 定位、重复策略处理、统一 Alpha 目标架构和26项工作盘点 |
| [Python 分层](docs/architecture/PYTHON_LAYERING.md) | 依赖方向和模块规则 |
| [术语表](docs/architecture/GLOSSARY.md) | 项目术语与禁止混用概念 |
| [策略迁入指南](docs/guides/STRATEGY_IMPORT_GUIDE.md) | 外部候选进入扩展项目的标准流程 |
| [本地数据契约](docs/guides/LOCAL_TUSHARE_PROVIDER.md) | PIT、单位、主键和数据源规则 |
| [Schema](schema/) | Strategy Card、signal、PnL、review 和 import package 契约 |
| [历史文档](docs/archive/) | 已结束的迁移、批次计划和审计记录 |

权威顺序：当前能力看 `CURRENT_STATE.md`，字段语义看 `schema/`，运行阶段看 `THREE_STAGE_ARCHITECTURE.md`，策略接入/相似性/统一优化目标看 `STRATEGY_ADMISSION_AND_SIMILARITY.md`。`docs/archive/` 只作历史证据，不可作为现行命令或目录规范。

## 开发验证

```bash
.venv/bin/python -m ruff check .
.venv/bin/python -m pytest -q
.venv/bin/python -m build --wheel .
.venv/bin/python -m build --wheel extensions
python dependency/verify_analysis_v2.py --hash-only
```

开发和提交规则见 [AGENTS.md](AGENTS.md)。
