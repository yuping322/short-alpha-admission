# SAA-Attack 全量审计与工程修复总结（2026-12-29，v4 终审版）

- **汇总范围**：Google Drive `saa-attack/results/` 全部 **22/22** 个任务目录（`00`–`21` 最新有效版本：`05`、`06 v3`、`09 v2`、`11 v3`、`12 v2`、`13 v2`、`14 9Y v2`、`15 v3_final`、`16 v2`、`17`、`18 v2_3y`、`19`、`20 v3`、`21`）
- **数据截止日**：
  - GitHub Releases / Actions 模拟演练账本：`2026-12-28`（7 本核心 `REHEARSAL` 账本，SHA256 与 `129/129` `published/*.sha256` 全通过）
  - Google Drive `Shared_Quant_Market_Data_FullA`（`snap_20261228215238_c5b6bd6b6e`，manifest `v2.4.0` / schema `2.3.1`）：核心日频截至 `2026-12-18`，季报 PIT 至 `2026Q3`
- **代码基线与修复提交**：上游 `main@3974257`（含 `b9fd1c4..3974257` 前序加固）+ 本次 P0/P1 审计修复提交（见 Git 历史）
- **口径声明**：严格区分「策略卡参考」「历史回测」「模拟演练账本（`book_kind=REHEARSAL`）」与「真实账户（0 个）」。`2018–2026` 均属已观测历史区间，不标为 `True OOS`；零权重 `OBSERVATION_ONLY` / `SHADOW` 信号均不计入交易。

---

## 一、五大核心问题最终答案

1. **目前哪些策略实际交易？**
   - 真实券商账户：**0 个**。
   - 7 本核心模拟演练账本中，仅 **3 本账本（4 条 ACTIVE 策略）**发生过 `FILLED` 成交（截至 `2026-12-28`）：`atk_v0100`（`-0.7569%`，仓位 `51.14%`，37 笔成交 / 20 笔拒单）、`atk_v0201`（`+0.2562%`，仓位 `27.25%`，24 笔成交）、`spear_v0100`（`+2.1510%`，仓位 `77.96%`，21 笔成交）。
   - 其余 4 本核心账本（`spear_v0200`、`spear_v0300`、`v0142`、`v0143`）均为 `0.00%` 仓位、`+0.0000%` 收益。
2. **低收益与低仓位有多少证据？**
   - `spear_v0200` / `spear_v0300` 空仓由 `02` / `03 v3` 闭环证实（`HOLD_DAYS=20` 周期未到期 + CI 420 天滑窗左端漂移 + 缺数据恢复日丢发射 + `daily` 状态误标 + `v0300` 早期 CI 失败）。按未修代码 `2025-10-21` 左端与真实 2027 交易日历核验，下次理论调仓日为 `2027-01-12`（T+1 `2027-01-13`）。
   - `16 v2` 实证 `v0100_dynamic` 动态现金扫入虽提仓位至 `82.0%`，但换手飙升至 `20.98x`，2 年净年化 `-5.89%`（双倍成本 `-11.98%`），且与 `v0142` 纸盘信号重叠达 `5/6 (83.3%)`。
   - 全部 6 只已审长矛在 `2026` 年均转负或大幅回撤（MDD `-24.68%` 至 `-85.48%`）。
3. **哪些结果能复现？哪些不能？**
   - **已复现**：7 本 `2026-12-28` 模拟账本逐日净值（`max_gap=0.000000`）；`03 v3` 9/9 必测场景与 `45 passed`；`04` 10/10 PIT 测试与换手消融（`8/10 -> 10/10`）；`05` 9 号零权重 A/B 隔离（**51/51 PASS**，误差 `0.00e+00`）；`08/run.py` 13/13 账务/PIT 不变量。
   - **未独立复现（6/6 策略卡参考收益均未复现）**：长矛 1 号（`+28.35%` vs `38.5%`，修北交 `920*.BJ` 后 `+24.80%`）、长矛 4 号（`+27.24%` vs `45.6%`）、长矛 5 号（9Y `-16.61%` vs `38.3%`）、长矛 6 号（5Y `+7.54%` vs `21.8%`）、长矛 7 号（5Y `+16.13%` vs `28.3%`）、长矛 9 号（9Y S2 `+0.85%` / NW `t=-0.30` vs `16.80%` / `t=2.19`）。
4. **长矛 9 号（`spear_inv_ar_inflect_v1`）是否可进入观察？**
   - **当前结论：NO-GO**。尽管 `05` 证实零权重观察完全隔离（`0.00e+00`），但仍受阻于：线上 Actions 缺少 `financial_balance` / `financial_income` 刷新（B1）、原账本配置指纹冻结不兼容（B3，未来只可走独立观察账本 `live_spear_v0300_s9_obs`）及 9 年全量显著性不足（`14 9Y v2` 原版 S1 `+3.35%`、S2 `+0.85%`、去最佳年 `-0.43%`、9 年中 7 年跑输全 A 等权；补回 `inv_rev_yoy > 0` 后诊断 `D2` 仍仅 `+10.65%` / NW `t=+0.82`）。
5. **哪条新方向有独立增量？**
   - 第六批 **4/4 主公式全部淘汰**（`17` 突破回踩缩量 `-10.98%`、`18` 业绩加速+温和跳空 `-0.17%`、`19` 实际回购+供给收缩 `+5.85%` / 2x `+0.64%`、`20` 中小盘质量动量 `+3.05%` / Alpha `-3.98%`）。
   - 唯一值得单独 9 年立项验证的副产品线索（**不等于获得 `StrategyPassport`**）：`18 v2_3y` 去跳空后的**纯业绩双加速 `BASE_PURE_EARNINGS`**（2024–2026 连续三年全正：`+2.09% / +9.06% / +15.47%`，T+2 年化 `+14.96%`，Sortino `0.784`，防御相关 `0.239`），以及 `19` 缺 `purpose='注销'` 字段尚未检验的纯注销回购。

---

## 二、22/22 任务终审矩阵（`00`–`21` 最新有效版）

| 编号 | 主题 | 最新版 | 状态 | 核心结论 |
| :---: | :--- | :---: | :---: | :--- |
| `00` | 环境与仓库锁定 | `v1` | 部分完成 | 锁定 `Shared_Quant_Market_Data_FullA`（`snap_20261228215238_c5b6bd6b6e`）与各仓 SHA |
| `01` | 最新模拟账本核对 | `12-28` | 完成 | 7 本核心 `REHEARSAL` 账本 `129/129` 哈希全通过 |
| `02` | 长矛空仓原因调查 | `v2` | 完成 | 真实全 A 复现 5 大根因，2027 日历锁定下次调仓日 `2027-01-12` |
| `03` | 空仓修复与方案对比 | `v3` | 完成 | 9/9 必测场景 PASS，`45 passed`，零缺口；推荐方案 A + 固定锚点 |
| `04` | 9 号因子三方口径核对 | `v1` | 完成 | 10/10 PIT 测试通过；定位 `keep="last"` 覆写缺陷与换手口径差（消融 `8/10->10/10`） |
| `05` | 9 号零权重 A/B 隔离 | `v1` | 完成 | **51/51 PASS**（影响 `0.00e+00`），列出 B1–B4 上线阻断与 `live_spear_v0300_s9_obs` 方案 |
| `06` | 9 号模拟发布包准备 | `v3` | 完成 (NO-GO) | 4/4 上游闭环，候选补丁 `16/16` PASS，最终结论 **NO-GO** |
| `07` | 统一回测合同与覆盖 | `v1.2` | 完成 | 冻结 `contract.json v1.2`；2018–2026 逐年行级实测，缺 `industry_pit`/`stock_suspend` |
| `08` | 统一可复用回测入口 | `v1` | 完成 | `run.py` + `verify_engine.py` **13/13** 不变量 PASS |
| `09` | 复核长矛 1 号 | `v2` | 完成 | 未复现（Track A `+28.35%`、Track B `08/run.py` 4 票退化 `+27.04%`、Track C 修 `920*.BJ` `+24.80%`） |
| `10` | 复核长矛 4 号 | `v1` | 完成 | 未复现（2Y `+27.24%`，30bp 口径未补跑 `08/run.py`，单票 `002969.SZ` 高度集中） |
| `11` | 复核长矛 5 号 | `v3` | 完成 | 9Y Top10 `-16.61%`（A5 全修仍 `-5.45%`），3 天相位差 20–40pp，**建议淘汰** |
| `12` | 复核长矛 6 号 | `v2` | 完成 | 5Y `+7.54%`（2x `+4.15%`），捕获 F7（`_prune_year_files` 与同日多回购崩溃） |
| `13` | 复核长矛 7 号 | `v2` | 完成 | 5Y `+16.13%`（2x `+11.84%`，T+2 `+22.94%`），捕获 `08/run.py` 4 股 25% 塌缩 |
| `14` | 复核长矛 9 号 | `9Y v2` | 完成 | 9Y S1 `+3.35%` / S2 `+0.85%` / NW `t=-0.30`；补 `inv_rev_yoy>0` 消融 `D2` 为 `+10.65%` |
| `15` | 六策略可比横评汇总 | `v3_final` | 完成 | 6/6 部分可用；仅 `13` 长矛 7 号可进下一步研究级组合实验（非正式准入） |
| `16` | 防御底仓 + 进攻组合 | `v2` | 完成 | 补齐完整 `v0300 (50/50)`（2Y `+21.66%` / MDD `-28.37%`）；`v0142 + v0300` **10%–20%** 最优 |
| `17` | 第六批·突破回踩缩量 | `v1` | 完成 (淘汰) | 5Y Top10 `-10.98%`，双消融均优于主公式 → **ELIMINATE** |
| `18` | 第六批·业绩加速+跳空 | `v2_3y` | 完成 (淘汰) | 3Y Top10 `-0.17%`（空仓 `50.45%`）；纯业绩双加速基线 3 年全正 `+9.25%` / T+2 `+14.96%` |
| `19` | 第六批·实际回购+解禁 | `v1` | 完成 (淘汰) | 2Y Top10 `+5.85%` / 2x `+0.64%`；累计回购虚增 `3.84x` → **ELIMINATE** |
| `20` | 第六批·中小盘质量动量 | `v3` | 完成 (淘汰) | 3Y Top10 `+3.05%` / Alpha `-3.98%` → **ELIMINATED** |
| `21` | 独立复审与交接包 | `v4` | 完成 | 本报告及 Drive `saa-attack/results/21/*_v4.*` 对齐全部 22/22 最新产物 |

---

## 三、三类行动清单（继续 / 补证 / 停止）

- **继续（Continue）**
  - 维持 7 本核心模拟演练账本每日运行与 SHA 校验；追踪 `v0142`（6 笔）/`v0143`（3 笔）挂单转化。
  - 以 `v0142 + v0300 (50/50)` **10%–20%** 进攻占比作为下一阶段研究级组合验证基线（10% 唯一双年正收益、20% 2x `+5.59%`、持股重叠 `0.05%`、50 万整手友好）。
  - 仅将 `13` 长矛 7 号纳入研究级组合实验（带着 `-42.99%` MDD、高小盘相关与多相位平摊约束）。
- **补证（Supplement）**
  - 数据湖补采 `industry_pit`（消除全线静态行业前视）、`stock_suspend`（独立停复牌表）、`event/repurchase.purpose`（区分注销与股权激励）。
  - 若需重启 9 号观察，须先补齐 Actions `financial_balance` / `financial_income` 刷新并新建隔离账本 `live_spear_v0300_s9_obs`。
  - 长矛 4 号（`10`）补跑 `08/run.py` 并对齐 `35bp/70bp` 口径；`13` 补导 S2/S3 逐日净值；`12` 截齐至 `2026-12-18`。
  - 单独 9 年立项验证 `BASE_PURE_EARNINGS`（无跳空纯业绩双加速）。
- **停止（Stop / Eliminate）**
  - 停止推进长矛 5 号（`spear_unclosed_gap_v1`）与原版长矛 9 号（`spear_inv_ar_inflect_v1`）实盘化。
  - 停止将 `v0100_dynamic` 接入 `v0142` 防御底仓。
  - 停止第六批全部 4 条主公式研发，禁止写入 SAA 策略注册表。
  - 禁止用策略卡历史参考值替代独立复现结论，禁止将 `2018–2026` 已暴露窗口标为 `True OOS`。

---

## 四、已合入 `main` 的 P0/P1 工程修复矩阵

### A. 上游 `b9fd1c4..3974257` 已合入
- `spear_history.py`：因果 `industry_asof`、`FinancialHistoryRequest` + `merge_statements`（保留多期 PIT 财报修订）、`attach_repurchase`（非交易日顺延）、`confirmed_gap`（因果缺口确认）。
- `review_calendar.py` & `high_attack_spear.py`：`ReviewCalendar` 显式调仓锚点，移除 `q_sales_yoy=20.0` / `d_np_yoy=5.0` 静默默认正值。
- `paper/main.py`：`_zero_signal_diagnostic` 支持 `rebalance_due` 精确诊断，并新增 `pre_sizing_signals.parquet`。

### B. 本次审计修复补齐（见本提交 diff 与 `tests/test_saa_attack_audit_fixes.py`）
1. **`src/short_alpha_admission/paper/main.py`**：`_signal_expectation` 识别 `20d` / `20-day` / `20 day`（修复 `periodic_20d` 误标 `daily`）。
2. **`extensions/.../strategies/jq_complement_common.py`**：
   - `excluded_board` 修复北交所 `920*.BJ` / `bj.920*` 漏网（大小写不敏感，覆盖前后缀）。
   - `load_price_panel` 合并 `daily_basic` 时排除 `prices` 已有列，防止 `close_x`/`close_y` 碰撞。
3. **`extensions/.../data_sources/qdata_provider.py`**：
   - `_LAKE_SUBDIRS` 补充 `"financial"` 子目录，避免 `market_data/financial/` 静默空表。
   - `_FINANCIAL_COLUMN_ALIASES["fina_indicator"]` 补齐 `roe_waa <- roe`、`ocf_to_profit <- ocf_to_or`、`netprofit_yoy <- net_profit_yoy/q_profit_yoy`。
   - `_prune_year_files` 改用 `findall` 取多年文件区间 `[min, max]`（修复 `repurchase_2015_2026.parquet` 被误裁）。
   - `_try_read_qdata` 统一 `self._v2` 与 legacy `market_data/` 规范化：`stk_limit` 价格列别名、`trade_calendar` `exchange="SSE"`、`daily_basic`（`pb_ratio`、`turnover_rate_f`、`circulating_market_cap` 量纲自适应缩放、剔除 `close`）、`repurchase`（`announce_date -> trade_date`、过滤 `停止/撤回/撤销/终止`、聚合 `(stock_code, trade_date)` 重复键）、`stock_basic`（按最新 `fetch_date` 去重并从 `name` 推导 `is_st_static`）。
4. **`extensions/.../strategies/high_attack_spear.py`**：
   - 存在 `adj_factor` 且缺 `adj_close` 时自动派生后复权 OHLC。
   - `turnover_rate_f_pct` 全空导致 `turn_spike` 全空时，`crowd_ok` 自动回退至因果 `amount / amount_60d` 尖峰 95% 分位熔断。
   - `spear9_gate` 补齐 `& (inv_rev_yoy > 0.0)` 主动补库硬门控。
   - 回购取消过滤补充 `"停止"` 状态。

### C. 本地验证结果
- `ruff check src extensions/src tests`：`All checks passed!`
- `mypy --ignore-missing-imports src/short_alpha_admission`：本次改动文件 **0 错误**（检出上游既有 `src/short_alpha_admission/paper/account.py:538,541` 2 处类型窄化提示，未做无关改动）。
- `python scripts/check_paper_ledgers.py --runtime-only`：`Checked 12 stable runtimes, 0 errors`。
- `pytest -q`：**`1,561 passed, 0 failed, 7 skipped`**（含新增 `tests/test_saa_attack_audit_fixes.py` 6 项回归测试与补装 `setuptools`/`build` 后复跑通过的 `tests/test_architecture.py` 7 项）。

---

## 五、仍保持 `OPEN` 的外部阻断项（数据湖 / CI 层）

| 编号 | 级别 | 阻断项 | 解除条件 |
| :--- | :---: | :--- | :--- |
| `BLK-DATA-01` | CRITICAL | `Shared_Quant_Market_Data_FullA` 缺失 `industry_pit`（历史 PIT 申万行业）与 `stock_suspend`（独立停复牌表） | 在 `quant-data-platform` (`qdata`) 补采 `index_member_all` 与 `suspend_d` 并发布新快照 |
| `BLK-DATA-02` | MEDIUM | `event/repurchase` 缺少 `purpose` 字段（无法分离注销减资与股权激励） | 补采回购用途字段后方可独立立项验证纯注销回购 |
| `BLK-CI-01` | CRITICAL | 线上 `daily_paper_spear_v0300.yml` 仍未配置 `financial_balance` / `financial_income` 刷新链路 | 若重启 9 号观察，须先补齐刷新链路并采用独立账本 `live_spear_v0300_s9_obs` |
| `BLK-PARITY-01` | HIGH | 长矛 4 号（`10`）未用 `08/run.py` 统一口径重跑（仍用 30bp/60bp）；`13` 缺 S2/S3 逐日 CSV；`12` 截止日错位至 `12-28` | 按 `07/contract.json v1.2` 与 `08/run.py` 对齐补齐 |
| `BLK-TYPING-01` | LOW | `src/short_alpha_admission/paper/account.py:538,541` 上游带入 2 处 mypy 窄化提示 | 后续独立 typing PR 修复 |
