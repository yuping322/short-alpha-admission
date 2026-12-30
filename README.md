# 短周期进攻策略准入系统

本项目负责把外部已经冻结的研究策略转换成可审计、可执行的系统输入：统一 Strategy Card、PIT 数据约束、信号契约、可成交模拟、账户证据和 forward paper 生命周期。这里的“准入”首先表示策略在技术上能够接入系统，不表示系统重新证明策略优秀，也不等于它已经被正式组合选中。

组合 allocation 由独立的 Factor Portfolio Engine 发布。SAA 消费经批准的 Portfolio Release，把各策略目标缩放后按股票合并，并在下单前执行账户级单票、行业和总仓位风险投影。现行边界见 [当前状态](docs/operations/CURRENT_STATE.md)，优化器归属见 [组合决策边界](docs/decisions/PORTFOLIO_DECISION_BOUNDARY.md)。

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
# 执行统一组合盘的完整日流程
.venv/bin/short-alpha-admission daily --help

# 初始化或追加 paper book
.venv/bin/short-alpha-admission paper --help

# 刷新并验证日常数据
.venv/bin/short-alpha-admission data-refresh --help

# 导入 ETF 证据或运行跨资产防御研究
.venv/bin/short-alpha-admission etf --help
```

等价的模块入口同样只使用已安装的核心包和扩展包：

```bash
.venv/bin/python -m short_alpha_admission \
  admission --help
```

根目录不保留 `run_*.py` 兼容脚本。CLI 直接分发到核心包和扩展包的 `commands/` 模块。

ETF 研究命令的参数见 [命令参考](docs/operations/COMMAND_REFERENCE.md)。2026-12-07 的研究数字在归档备忘 [ETF 防御研究](docs/archive/guides/ETF_DEFENSE_RESEARCH.md)。

## 日常 Forward Paper

稳定调度只调用包内统一组合命令：

```bash
export SAA_PORTFOLIO_RELEASE_ROOT=/absolute/path/to/fpe/releases
.venv/bin/short-alpha-admission daily --date YYYY-MM-DD \
  --portfolio-release "$SAA_PORTFOLIO_RELEASE_ROOT" \
  --portfolio-approval "$SAA_PORTFOLIO_RELEASE_ROOT"
```

它读取 FPE 的 `portfolio_release.json` 和与文件哈希精确绑定的
`portfolio_approval.json`，依次执行统一 profile 数据刷新、regime observation、
组合 paper、账户级风险投影和账本检查。任一 gate 失败时采用 fail-closed，
不生成伪成功 session。旧 formal/candidate 账本只读保留，不再提供独立运行脚本。

首次切换统一账本时显式执行：

```bash
.venv/bin/short-alpha-admission paper --date YYYY-MM-DD \
  --set paper.action=cutover \
  --portfolio-release /absolute/path/portfolio_release.json \
  --portfolio-approval /absolute/path/portfolio_approval.json
```

GDHS PIT 面板的操作入口为：

```bash
.venv/bin/short-alpha-admission data-refresh --help
```

完整命令、参数组合和其他数据维护入口见
[命令大全](docs/operations/COMMAND_REFERENCE.md)。供应商刷新与数据修复能力由扩展包
`data_sources` 服务实现，并统一经 `data-refresh` 调用。

## 代码与资源边界

```text
src/short_alpha_admission/
  artifacts/        hash、manifest、发布
  commands/         核心 CLI 命令
  config/           AppConfig 与运行配置
  contracts/        状态、策略、信号、portfolio release
  control/          sleeve allocation
  data/             数据健康与 release
  etf/              ETF 研究
  execution/        可成交模拟、会计、风险投影
  infrastructure/   路径与文件
  market_data/      provider 协议
  paper/            paper book、session、账户净额
  plugins/          扩展发现与命令注册
  refresh/          刷新编排
  reporting/        只读报告
  review/           复核与 decision
  workflows/        admission、daily、paper、refresh、review
  cli.py
  runtime.py

extensions/src/short_alpha_admission_extensions/
  strategies/       策略实现
  data_sources/     具体数据源与刷新实现
  policies/         regime 与 activation
  integrations/     可选外部集成
  resources/        策略卡与研究资源
  config.py         Python preset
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

## 策略准入边界

离线回测审计、多档位准入与组合净额优化统一由 `strategy-evaluation` 负责；SAA 作为 L4 线上模拟盘与实盘前准备验证运行时，仅提供 `daily`、`paper`、`data-refresh` 三个线上命令，并支持通过 `--passport` / `SAA_ADMISSION_PASSPORT` 进行 fail-closed 护照校验。

## 文档入口

| 文档 | 用途 |
|---|---|
| [文档索引](docs/index.md) | 权威顺序 |
| [当前状态](docs/operations/CURRENT_STATE.md) | 现在能跑什么 |
| [架构](docs/ARCHITECTURE.md) | 包、运行链、明确没有的能力 |
| [命令参考](docs/operations/COMMAND_REFERENCE.md) | 参数与默认值 |
| [Forward Paper](docs/operations/FORWARD_PAPER_TRADING.md) | 日流程与切版 |
| [组合决策边界](docs/decisions/PORTFOLIO_DECISION_BOUNDARY.md) | FPE 拥有优化器 |
| [策略迁入](docs/guides/STRATEGY_IMPORT_GUIDE.md) | 外部候选进入扩展包 |
| [Schema](schema/) | 字段合同 |
| [历史文档](docs/archive/) | 已归档原文，不作为现行规范 |

权威顺序：当前能力看 `CURRENT_STATE.md`，优化器归属看 `PORTFOLIO_DECISION_BOUNDARY.md`，字段看 `schema/`，包和运行链看 `ARCHITECTURE.md`。`docs/archive/` 不覆盖这四项。

## 开发验证

```bash
.venv/bin/python -m ruff check .
.venv/bin/python -m pytest -q
.venv/bin/python -m build --wheel .
.venv/bin/python -m build --wheel extensions
```

开发和提交规则见 [AGENTS.md](AGENTS.md)。

## qdata v2

在项目环境执行 `python -m pip install -r requirements-qdata.txt`，安装与 `routine-lake-v2-r6` 一致的固定版本。该版本保留资金流量的净股数列 `net_mf_volume_shares`。
将 `QDATA_ROOT` 指向包含 `snapshots/CURRENT` 和 `canonical/` 的库根目录。可用 `QDATA_SNAPSHOT_ID` 固定具体快照，跨进程复现时请显式指定。发布指针或清单损坏时停止读取。
使用 qdata 提供器时，snapshot() 记录 qdata_snapshot_id 和 fallback_datasets。缺少自由流通换手率等字段仍按原策略回退到 LocalTushare。核对纯快照时设 fallback_to_local_tushare=False。仅有旧 Parquet 目录时保留原入口。

### 独立 SE 验证包

在 SAA 环境执行 `python scripts/export_se_reference.py --live engines.parquet --factors pit5.parquet --benchmark csi800.parquet --market validation.parquet --feed stock_daily --feed industry --feed FACTOR_ID --version VERSION --snapshot SNAPSHOT --output NEW_DIR`。使用真实数据源目录，按实际可用性逐项传入 --feed。缺少策略依赖时不能声明可用。前三个文件按相同交易日升序逐日一行，依次为 date 加各存量引擎扣费收益、date 加五个时点可见的因子收益、date 加 benchmark（CSI800）和 net_return。收益用小数。行情按日期和证券展开，须为独立验证段。审核来源和时点后，将 validation.json 的文件摘要独立传递给评估负责人。该脚本仅打包已有材料，不产生授权。
