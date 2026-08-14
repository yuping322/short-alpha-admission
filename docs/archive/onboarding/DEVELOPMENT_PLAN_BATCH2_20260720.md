# Batch2 开发实施方案（历史记录）

日期：`2026-07-20`。配套范围文档：`STRATEGY_ONBOARDING_PLAN_20260720.md`（定义"迁什么、为什么"）。本文定义"怎么做"：逐阶段的文件清单、接口约定、测试与验收、分支与提交规则。所有开发在本仓库 `yuping322/short-alpha-admission` 进行。

## 0. 开发约定

| 项 | 规则 |
|---|---|
| 分支 | 每阶段一条 feature 分支：`feat/p0-data-release`、`feat/cgo-disposition`、`feat/pv-short-cycle`、`feat/micro-cap-core`、`feat/cascade-phase-a`；完成后合入 `main`，由仓库所有者合并 |
| 提交粒度 | 一个策略的信号代码、卡、测试同一 PR；不与框架改动混合；不修改既有四策略与 v6 账本 |
| 代码位置 | 严格遵守既有布局：`src/short_alpha_admission/strategies/{id}.py` + `strategy_cards/{id}.yaml` + `config/strategy_profiles/` + `tests/strategies/test_{id}.py` |
| 注册方式 | 沿用 `strategies/__init__.py` 现有 registry 模式，每策略实现既有 builder 协议（参照 `pure_small_mv.py` / `rolling_ic_fusion.py` 的签名） |
| 数据访问 | 只经 `market_data/local_tushare.py` 适配器与 data catalog；任何新数据集先登记 catalog 条目（uri/producer/commit/schema_version）再使用 |
| 失败策略 | 每阶段验收不过即停在该阶段修复，不并行堆积未验收工作 |

## Phase 0 — 仓库基建（第 1 周，约 2-3 人日）

### P0.1 数据 release 落位

- 新增 `tools/import_data_release.py`：从 qsearch 数据快照目录导入 `data/`，生成 release manifest（文件清单、sha256、覆盖日期区间、producer=qsearch、来源 commit）。
- 运行 `ops/daily_refresh.py verify --trade-date <latest>`，对 batch2 profile 声明的全部数据集通过。
- 验收：verify 全绿；manifest 入库（manifest 进 git，数据本体按现有 `.gitignore` 规则不进）。

### P0.2 batch2 profile 与账本

- 新增 `config/strategy_profiles/forward_paper_batch2_v1.yaml`：五 sleeve（cgo D5/D10 两卡、pv_short_cycle、micro_cap_core、moneyflow_repair 对照），research/validation/lockbox 三段沿用 candidates_v1 的日期切分；执行参数沿用 `next_vwap_15bp_2pct` 主场景。
- 验收：`run_multi_admission.py` 以该 profile 做 dry-run（仅加载校验，不出信号）通过。

### P0.3 CI

- GitHub Actions：`pytest`（现有 4500 用例中挑 strategies/schema/accounting 子集做必跑），策略卡 schema 校验脚本。
- 验收：main 与 feature 分支 push 触发，绿灯。

## Phase 1 — `cgo_disposition_v1`（第 1-2 周，约 3 人日）

### 文件

```text
src/short_alpha_admission/strategies/cgo_disposition.py
strategy_cards/cgo_disposition_v1.yaml            # D5 版
strategy_cards/cgo_disposition_v1_d10.yaml        # D10 版
strategy_cards/cgo_disposition_v1_import_package/ # 迁入包（manifest/参考PnL/trial census）
tests/strategies/test_cgo_disposition.py
```

### 信号定义（冻结，迁入后不再调参）

```text
RP_t = Σ_{k=1..100} w_k * close_{t-k}，w_k 为 turnover_ratio 归一化权重（近期成交优先）
CGO_t = (close_t - RP_t) / RP_t
选股：CSI1000 域，剔除 ST/停牌/涨停锁死/次新，CGO 升序取 Top 30，等权
持有：D5（v1 卡）与 D10（d10 卡），T+1 VWAP 入场
```

### 测试与验收

- 单元：5 股 × 120 日合成面板，手算 RP/CGO 对照到 1e-10；换手缺失日的降级行为（跳过该股并记 reason）。
- PIT：信号只用 T-1 及更早数据（复用现有 look-ahead 检查夹具）。
- 对照：analysis_v2 参考 PnL 与本库 admission run 的 migration_diff 表，差异逐项归因（执行/成本/域）。
- 阶段验收：admission run（regime=observe）完成，分年/分 regime 健康表产出；2026H1 段结论明确记入 evidence_summary。

## Phase 2 — `pv_short_cycle_v1`（第 2 周，约 3 人日）

### 文件

```text
src/short_alpha_admission/strategies/pv_short_cycle.py
strategy_cards/pv_short_cycle_v1.yaml
strategy_cards/pv_short_cycle_v1_import_package/
tests/strategies/test_pv_short_cycle.py
```

### 信号定义（冻结）

```text
F1 = rank(-1 * ts_corr(close, volume, 5))
F2 = rank(-1 * ts_delta(close, 5))
F3 = rank(-1 * ts_delta(volume, 5) / ts_mean(volume, 20))
F4 = TeamCoin：mean(close/open-1, 20) 去均值 × sign(个股20日日内波动 - 市场均值)
合成：各因子截面 z-score → SW L2 行业去均值 → 等权求和
选股：CSI1000，Top 50 等权；持有 D5；T+1 VWAP
```

### 测试与验收

- 单元：每个表达式独立夹具手算对照；行业去均值以 3 行业小面板验证。
- 诊断产物：admission run 附带四因子单独 sleeve 的 SHADOW 变体（同 run 内），输出边际贡献表。
- 相关性检查：与 `rolling_ic_fusion_v5_clean` 的日 PnL 相关系数入 review packet；>0.7 触发二选一决策项。
- trial census：QuantGPT 挖矿规模如实填报（评级降档预期写入卡）。

## Phase 3 — `micro_cap_core_v1`（第 3 周，约 3 人日）

### 文件

```text
src/short_alpha_admission/strategies/micro_cap_core.py   # 基于 pure_small_mv 扩展，不改动原文件
strategy_cards/micro_cap_core_v1.yaml
tests/strategies/test_micro_cap_core.py
```

### 信号定义（冻结）

```text
域：全 A 剔除 ST/风险警示、上市<365日、停牌、开盘涨停、单价>50、20日均成交额<2000万
排序：流通市值升序 Top 75（50-100 区间中值），等权
调仓：周频（周二），D5 滚动会计
pending（标注于卡，等财务管道）：国九条净利润/审计意见/分红筛选 → v2
```

- 风控壳（1/4 月空仓、联合止损）不入策略本体；相关规则整理为 `config/regime/micro_cap_overlay_candidates.yaml` 研究登记，走 gate research 通道。

### 测试与验收

- 单元：筛选器逐条夹具（每条过滤规则一个正反例）；市值排序稳定性（并列市值的确定性 tie-break）。
- 阶段验收：分年表必须完整暴露 2017、2024.1 微盘灾难段回撤；容量诊断（participation 2% 下的可成交率）出表。

## Phase 4 — Cascade Phase A（第 3-6 周，约 6-8 人日）

### 文件

```text
src/short_alpha_admission/regime/cascade_features.py   # 12 个 CSI300 滚动特征
src/short_alpha_admission/regime/cascade_model.py      # 冻结系数装载与打分
config/regime/cascade_lr_v1.json                       # 冻结 LR 系数 + 训练窗口 + 数据指纹
tests/regime/test_cascade_features.py
tests/regime/test_cascade_model.py
```

### 实施要点

1. 特征管道：`ret_5/10/20/60d、vol_5/10/20/60d、skew_20、kurt_20、atr_ratio、price_position`，全部从本库 CSI300 日线计算，禁止读 analysis_v2 中间 csv。
2. 模型冻结：系数快照在 analysis_v2 侧离线生成（不属本仓库代码），以 json artifact + sha256 迁入；`cascade_model.py` 只做装载与推断，仓库内不含训练代码。
3. 接入：`ops/regime_check.py` 增加 research 通道输出 `P(TD)`、`P(TU)` 与 override 建议；写入每日 regime 快照，`OBSERVE_ONLY`，不改任何 PnL。
4. 溢价率数据（P2/P6 增强）：本阶段仅登记 data catalog 条目与指纹，接入推迟到 Phase B。

### 测试与验收

- 单元：12 特征逐一手算对照；模型装载的 hash 校验失败必须 fail-closed。
- 复算验证：在本库数据上重放 2024-2026 预测，AUC 与来源自报 0.82 的偏差 <0.05 或差异可归因（数据切段/复权口径）。
- 阶段验收：连续 10 个交易日的每日快照产出稳定；与现行 activation policy 的并行对照表进 review packet。

## Phase 5 — 收口（第 6 周，约 2 人日）

1. `run_paper.py --paper-init --book-kind FORWARD` 冻结 batch2 账本（引用 DATA_READY release）。
2. `ops/bin/daily_paper_pipeline.sh` 扩展 batch2 book（v6 账本流程不动）。
3. 汰弱评审：按 onboarding plan 第 3 节规则出首份 batch2 review packet 与去留建议表。
4. 文档同步：`CURRENT_STATE.md` 增补 batch2 状态段。

## 里程碑与总量

| 里程碑 | 时点 | 交付 |
|---|---|---|
| M0 | 第 1 周末 | data release + profile + CI 绿 |
| M1 | 第 2 周末 | CGO、pv_short_cycle 两个 admission run + 健康表 |
| M2 | 第 3 周末 | micro_cap run；三策略进 batch2 paper book |
| M3 | 第 6 周末 | Cascade Phase A 并行观察上线；首份汰弱评审 |

总工作量约 **19-22 人日**。关键路径：P0.1 数据 release（阻塞一切）→ Phase 1/2/3 可部分并行 → Phase 4 独立线。

## 风险清单

| 风险 | 缓解 |
|---|---|
| qsearch 快照体积大、传输/校验慢 | release 只含 batch2 profile 声明的数据集，不全量搬运 |
| 行业 PIT 覆盖不足影响 pv_short_cycle 去均值 | 缺失日降级为全市场去均值并记 WARN，不静默 |
| LR 复算 AUC 偏差超限 | 停在 Phase 4 验收，回 analysis_v2 排查训练切段，不带病接入 |
| trial census 不完整导致证据虚高 | schema 强制；缺失即降级，卡内预先写明降档预期 |
| 2025 后资金流口径突变波及 moneyflow 对照 | 对照 sleeve 分段解读，2025+ 单列 |
