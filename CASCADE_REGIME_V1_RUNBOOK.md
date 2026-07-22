# Runbook — 把 `cascade_regime_v1` 在有数据的环境跑通

> 分支：`claude/strategy-onboarding-plan`　仓库：`yuping322/short-alpha-admission`
> 配套脚本：`scripts/extract_cascade_frozen_artifact.py`
> 面向：拿到 **有 analysis_v2 数据缓存** 的环境的人（本 CI 环境没有数据，也没装 sklearn，所以只能在这里写清楚流程，真正的运行在你那边）。

---

## 0. 一句话：这个策略缺的是什么

`cascade_regime_v1` **不是代码没写完**。代码（特征、模型加载器、择时 sleeve、卡片、测试）全部就位。
它缺的是 **一份真实的、冻结的逻辑回归系数**。当前仓库里的
`config/regime/cascade_lr_v1.json` 是一个 **占位文件**：

```json
"status": "PLACEHOLDER_NOT_FOR_ADMISSION_USE",
"targets": { "TD": {"intercept":0.0,"coef":[0.0×12]}, "TU": {...全 0...} }
```

全 0 系数 → sigmoid 恒等于 0.5 → 永远不触发择时 override。加载器
`cascade_model.load_cascade_model(..., require_frozen=True)` 会 **主动拒绝** 任何
`status != "FROZEN"` 的文件（fail-closed），所以 `cascade_sleeve.py` 现在一跑就抛
`CascadeModelError`。**这是刻意设计，不是 bug** —— 与其偷偷用一个恒 0.5 的假模型产出
"看起来像信号"的数字，不如明确失败。

为什么别的"缺数据"策略能降级成代理版、唯独它不行？因为它的 alpha **本身就是一个训练出来的统计模型**
（12 特征 → P(regime 转换) 的 LogisticRegression，源 AUC 0.82 / OOS Sharpe 2.66），
不是一个确定性公式。公式可以换个近似字段代理；一个 **拟合出来的系数向量没有公式代理**。
而 analysis_v2 里这个模型是 **在回测循环里即时训练的，系数从没被保存过**
（`prc_predictive_cascade.py` 第 139–140 行 `LogisticRegression(...).fit(...)`，全库
grep 不到任何 `joblib.dump` / `pickle` / coef 落盘）。所以要跑通，必须 **重新训练一次并冻结**。

---

## 1. 目标产物

一份 `config/regime/cascade_lr_v1.json`，满足 `cascade_model.load_cascade_model` 的全部校验：

| 字段 | 约束（加载器会校验） |
|---|---|
| `status` | 必须是 `"FROZEN"`（否则 `require_frozen=True` 拒绝） |
| `feature_order` | 必须逐元素等于 `cascade_features.FEATURE_COLUMNS`（12 个，见下） |
| `targets.TD.{intercept,coef}` | P(TRENDING_DOWN) 头，`coef` 长度 12 |
| `targets.TU.{intercept,coef}` | 见 **决策 3**（源模型第二个头是 HIGH_VOL，不是 trending-up） |
| `coef_block_sha256` | `{feature_order, targets}` 的 sha256，改系数后必须重算 |
| `training_window` / `source_commit` / `trained_at` | provenance，供审计 |

12 个特征（顺序冻结，源脚本与本仓库一致）：
```
ret_5d ret_10d ret_20d ret_60d  vol_5d vol_10d vol_20d vol_60d  skew_20d kurt_20d atr_ratio price_position
```

---

## 2. 三个必须先拍板的决策（跑之前想清楚，否则冻出来的模型是无效的）

脚本能替你训练+落盘+算哈希，但下面三件事是 **判断题**，脚本替不了你。

### 决策 1 —— 指数域（CSI300 vs CSI1000）★最关键

- 训练标签只有 **CSI300** 的：`csi300_with_transitions.csv`（regime 转换是按 CSI300 打的）。
- 但本仓库 `cascade_features.compute_cascade_features` 打分时用的是 **CSI1000**
  （`MarketDataProvider` 契约里只有 `benchmark_csi1000`，没有 CSI300 数据集）。
- 直接拿 CSI300 训的系数去打 CSI1000 特征 = **跨域迁移**，不保证有效。

三条路，按推荐度排序：

| 选项 | 做法 | 代价 / 风险 |
|---|---|---|
| **D2（推荐）** | 给本仓库 provider 加一个 `benchmark_csi300` 数据集，让 `cascade_features` 在 **CSI300** 上打分，与训练域一致 | 要改数据契约（加一个 benchmark 数据源），但彻底消除跨域问题 |
| **D3（最忠实）** | 在数据环境里 **用 CSI1000 重新打 regime 标签**（复现 phase0 的 regime 打标逻辑），全程 CSI1000 训练 | 工作量最大，需要复现 CSI1000 的 transitions 打标；但产物与打分域完全一致 |
| **D1（临时）** | 直接用 CSI300 系数打 CSI1000，**靠第 4 节 OOS 复验硬卡**，过了才接受 | 最快；但必须把域迁移风险写进卡片 defect_tags，且 OOS 不过就作废 |

> 我的建议：能加 CSI300 benchmark 就走 **D2**；不能就走 **D3**；**D1 只作为过渡**，且必须
> 用第 4 节的 OOS 门槛硬约束，不达标不许 FROZEN。

### 决策 2 —— `atr_ratio` 的定义要对齐

- 源 `factor_panel.parquet` 里的 `atr_ratio` 是 **真 ATR**（需要日内 high/low）。
- 本仓库 `cascade_features.py` 用的是 **代理**：`atr_ratio = vol_5d / vol_20d`
  （`benchmark_csi1000` 只有 close/daily_return，没有指数 OHLC）。
- 即使域一致，第 11 个特征的 **构造方式不同**，系数含义就对不上。

处理：训练时 **也把 `atr_ratio` 重定义成 `vol_5d/vol_20d`** 再拟合（与打分端一致），
而不是用 panel 里的真 ATR。→ 在你的数据环境里，训练前把 `atr_ratio` 列覆盖为
`vol_5d/vol_20d`（脚本里已按 FEATURE_COLS 读取，你只需保证喂进去的那列是代理版）。
若坚持用真 ATR 训练，则必须在本仓库补上真 ATR 的数据源（回到决策 1 的 D2 精神）。

### 决策 3 —— TD/HV 两个头 → artifact 的 TD/TU 两个槽

- 源模型训 **两个头**：`td_m`=P(TRENDING_DOWN)、`hv_m`=P(HIGH_VOL)。**没有 trending-up 头。**
- artifact 的第二个槽叫 `TU`。而 `cascade_sleeve.py` 的择时规则 **只读 `p_td`**
  （`p_td > 0.75 → 空仓`），根本不消费 `p_tu`。
- 结论：把 **HV 头放进 TU 槽**（脚本已这么做），并在 notes 里写明 "TU 槽装的是 HIGH_VOL，不是 trending-up"。
  这样 artifact 携带完整模型；`p_tu` 目前是信息性字段。若以后想让 sleeve 用 HIGH_VOL 头做半仓
  （源脚本 `P_HV>hv_th → 0.5 仓`），语义已经对好，不用改数据。

---

## 3. 提取步骤（在 analysis_v2 数据环境执行）

前置：该环境有 `data_cache/temp/research/...`，装了 `scikit-learn` / `pandas` / `numpy`。

```bash
# 0) 记下 analysis_v2 当前 commit（写进 artifact 的 source_commit）
cd /path/to/analysis_v2 && git rev-parse HEAD

# 1) 确认数据在位（prc_predictive_cascade.PATHS）
ls data_cache/temp/research/phase0_q3/csi300_with_transitions.csv
ls data_cache/temp/research/phase1_e1/factor_panel.parquet     # 提供其余 10 个特征
```

`csi300_with_transitions.csv` 只带 `ret_20d`/`price_position`；其余 10 个特征在
`factor_panel.parquet`。**先把两者按日期 merge 成一张带全 12 特征 + `regime` 列的表**
（复用 `prc_predictive_cascade.load_data()` 的合并逻辑；它已经做了 regime 与 panel 的 merge），
落成一个 CSV，再喂给提取脚本。最省事的做法是在 `load_data()` 后加一行：

```python
# 在 analysis_v2 里，load_data() 返回 fp 之后：
fp[["date_str"] + FEATURE_COLS + ["regime"]].rename(columns={"date_str":"date"}) \
  .to_csv("cascade_train_table.csv", index=False)
```

> **别忘了决策 2**：落表前把 `atr_ratio` 覆盖成 `vol_5d/vol_20d`（代理版），与本仓库打分端一致。

```bash
# 2) 把本仓库的提取脚本拷到 analysis_v2 环境，训练单一冻结模型
python extract_cascade_frozen_artifact.py \
  --regime-csv cascade_train_table.csv \
  --split 2025-07-01 \
  --analysis-v2-root /path/to/analysis_v2 \
  --status CANDIDATE_UNVALIDATED \
  --out cascade_lr_v1.json
```

脚本做的事：单窗口（`date < --split` 的全部在样本）拟合 **一次** LR（`max_iter=2000,
class_weight="balanced"`，**不加 scaler**，与源脚本逐字一致）；TD 头→`targets.TD`，HV 头→`targets.TU`；
写 `training_window`/`source_commit`/`trained_at`；**重算 `coef_block_sha256`**。
输出 `status=CANDIDATE_UNVALIDATED`（故意先不给 FROZEN）。

把生成的 `cascade_lr_v1.json` 带回本仓库，**先别覆盖占位文件**，放个临时路径做第 4 节复验。

---

## 4. 强制验收门槛（在本仓库 short-alpha-admission 执行）——不过就不许 FROZEN

装依赖：本仓库 `.venv` **默认没装 sklearn**，但 **运行期不需要 sklearn**
（`cascade_model.score` 只是 `sigmoid(intercept + x·coef)`，纯 numpy）。所以复验只需现有 `.venv`。

```bash
cd short-alpha-admission

# 4.1 结构自检：加载器能接受候选文件（先临时把 status 手动改成 FROZEN 做一次加载冒烟，
#     或用 require_frozen=False 加载），feature_order/hash 全过
.venv/bin/python -c "
from pathlib import Path
from short_alpha_admission.cascade_model import load_cascade_model
m = load_cascade_model(Path('cascade_lr_v1.json'), require_frozen=False)
print('status', m.status)
print('TD |coef|max', max(abs(v) for v in m.td_coef))
print('TU |coef|max', max(abs(v) for v in m.tu_coef))
assert any(abs(v)>1e-6 for v in m.td_coef), '系数还是全 0 —— 提取失败'
print('OK: 非零系数、feature_order 与 hash 校验通过')
"

# 4.2 单元测试仍然全绿（特征/模型/sleeve）
.venv/bin/python -m pytest tests/test_cascade_features.py tests/test_cascade_model.py tests/test_cascade_sleeve.py -q

# 4.3 regime 研究快照能算出真实、随时间变化的 p_td（不再恒 0.5）
.venv/bin/python -m ops.regime_check --cascade-config cascade_lr_v1.json  # 具体参数见 ops/regime_check.py --help

# 4.4 ★ PIT/OOS 择时复验：把候选文件当正式 config 跑一次 admission，
#     切三段（research 2021-2022 / validation 2023-2024H1 / lockbox 2024H2-2026）
.venv/bin/python run_admission.py \
  --strategies cascade_regime_v1 \
  --start 2021-01-01 --end 2026-06-30 \
  --pool csi1000 --cost 0.0015 \
  --run-id cascade_frozen_candidate_check
#   （sleeve 会通过 DEFAULT_CASCADE_CONFIG 读 config/regime/cascade_lr_v1.json；
#     复验阶段可临时把候选文件拷过去，或给 build_cascade_sleeve 传 cascade_config=候选路径）
```

**验收判据（全部满足才可 FROZEN）：**
1. `p_td` 随时间真实波动，且 override 天数落在合理区间（不是 0 天、也不是几乎天天空仓）；
2. lockbox（样本外）段净收益/Sharpe 不显著劣于 validation 段，衰减 **> −30%**
   （沿用 webcli OOS 口径：`decay = TestSharpe/TrainSharpe − 1`）；
3. `validate_known_at` 无 PIT 违规（sleeve 已是 T-1 特征 + next_vwap，理应干净）；
4. 与已有 regime/低波策略 PnL 相关性可接受（不是换皮重复）。

任一不过 → 停。回到 **决策 1/2** 重挑域或重定义特征，再训一次。不许手改 JSON 硬凑。

---

## 5. 冻结与落地

复验全过后：

```bash
# 5.1 重新生成，这次直接写 FROZEN（脚本会重算 hash）
python extract_cascade_frozen_artifact.py --regime-csv cascade_train_table.csv \
  --split 2025-07-01 --analysis-v2-root /path/to/analysis_v2 \
  --status FROZEN --out config/regime/cascade_lr_v1.json   # 覆盖占位文件

# 5.2 覆盖后再跑一遍加载器（这次 require_frozen=True 必须通过）
.venv/bin/python -c "
from pathlib import Path
from short_alpha_admission.cascade_model import load_cascade_model
load_cascade_model(Path('config/regime/cascade_lr_v1.json'), require_frozen=True)
print('FROZEN artifact 被接受')
"

# 5.3 全量回归 + cascade sleeve 现在能真跑
.venv/bin/python -m pytest tests/ -q
```

然后在 profile 里把 `cascade_regime_v1` 从 `ARCHIVED` 改回 `SHADOW`
（当前它在 `config/strategy_profiles/forward_paper_batch2_v1.yaml` 里被标 ARCHIVED，
就是为了让它这个"保证抛异常"的占位不阻塞别的策略）。改回 SHADOW 后，它会和别的策略一样
以 allocation 0.0 进 forward-paper 账本，等你确认再逐步放量。

提交：`config/regime/cascade_lr_v1.json`（真 FROZEN）+ 可选把
`cascade_train_table.csv` 的生成方式记进 provenance（不要提交原始数据）。commit 到
`claude/strategy-onboarding-plan`。

---

## 6. 记住哪些坑（避免白跑一趟）

- **不要只把占位文件的 `status` 手改成 `FROZEN`**：系数还是全 0，模型恒 0.5，且 hash 也对不上——加载器会因 hash 不匹配报错。
- **不要在训练里加 StandardScaler**：源脚本对原始特征拟合，`cascade_model.score` 也对原始特征算，加了 scaler 系数就废了。
- **改任何系数/feature_order 后必须重算 `coef_block_sha256`**（脚本自动做；手改 JSON 就得自己用第 1 节的公式重算）。
- **域和 atr_ratio 是两个独立的坑**：即使都用 CSI300，atr_ratio 定义不一致照样让模型失真；即使 atr_ratio 对齐，CSID300→CSI1000 照样是跨域。两个都要过决策 1/2。
- **`p_tu` 现在没人用**：TU 槽装 HV 头是为了携带完整模型，不是给 sleeve 用的；别把它当 trending-up 读。

---

## 附：本仓库相关文件索引

| 文件 | 作用 |
|---|---|
| `config/regime/cascade_lr_v1.json` | 要替换的占位系数文件 |
| `src/short_alpha_admission/cascade_model.py` | fail-closed 加载器 + `CascadeModel.score` |
| `src/short_alpha_admission/cascade_features.py` | 12 特征管线（CSI1000 + atr_ratio 代理，见决策 1/2） |
| `src/short_alpha_admission/strategies/cascade_sleeve.py` | 择时 sleeve（`build_cascade_sleeve`，注册为 `cascade_regime_v1`） |
| `scripts/extract_cascade_frozen_artifact.py` | 本 runbook 的配套提取脚本 |
| `ops/regime_check.py` | regime 研究快照通道（`--cascade-config`） |
| `analysis_v2/scripts/prc_predictive_cascade.py` | 源：即时训练两个头、从不落盘系数（第 139–140 行） |
