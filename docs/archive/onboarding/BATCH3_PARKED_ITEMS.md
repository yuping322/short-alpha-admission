# Batch3 已登记未迁入项（历史记录）

日期：`2026-07-21`。配套文档：`STRATEGY_ONBOARDING_PLAN_BATCH3_20260721.md`。

这份文档登记本批源码核实后**明确不写策略代码**的候选，以及原因和恢复
迁入所需的前提。不把"没有真实契约可测的代码"算作"尽量做完"——那只是
空转；数据链补齐后，代码和数据目录条目应该一起加，不是先加代码占位。

## A-01 基金溢价（`62 基金溢价（模拟效果好！）.txt`，大山深处/发锅）

### 缺什么

ETF/封闭式基金的官方 IOPV（盘中参考净值）或每日单位净值（`unit_net_value`）。
`LOCAL_TUSHARE_PROVIDER.md` 当前实现的数据集清单（`stock_daily`,
`daily_basic`, `moneyflow`, `stk_limit`, `stock_basic`, `trade_calendar`,
`benchmark_csi1000`, `industry_pit`, `option_pcr`, `lhb_detail_summary`,
`e5c_factor_cache`, `fina_indicator`, `st_flags_pit`, `universe_csi1000`）里
完全没有基金净值类数据。

### 源码机制（供恢复迁入时参考，未验证）

```text
premium_t = (day_open / unit_net_value - 1) * 100
买入：premium_t < -least_premium（起始2.5%，无候选时衰减到1.5%地板）
持仓上限：2只
过滤：dividend factor != 1 的除权失真日跳过；|premium|>=20% 视为坏数据剔除
```

### 需要补的数据目录条目

新建 `fund_nav`（或类似命名）逻辑数据集：`stock_code, trade_date,
unit_net_value, iopv(可选), div_factor`。若走官方 PIT 净值，需要确认
tushare 是否有对应接口（`fund_nav`/`fund_share`类）；若只能走抓取（源码里
提到 eastmoney.com 抓取作为 IOPV 不可得时的补充），需要先在
`LOCAL_TUSHARE_PROVIDER.md` 里补一条数据源契约说明，明确 PIT 状态标注为
"抓取，非官方净值时间戳"。

### 恢复迁入的顺序

1. 数据目录新增 `fund_nav` 契约条目（uri/producer/schema_version）。
2. `src/short_alpha_admission/strategies/fund_premium_arb.py` 与代码一起
   加，不要先加代码占位。
3. 走完整 `STRATEGY_IMPORT_GUIDE.md` 迁入流程（策略卡 + 迁入包 + 单测）。

## I-04 大小外择时扩展（`64 大小外择时小市值3.0.txt`，kautz）

### 缺什么

两类数据：
1. 海外/黄金 ETF 价格（`518880.XSHG` 黄金ETF、`513030.XSHG` 德国、
   `513100.XSHG` 纳指、`164824.XSHE`、`159866.XSHE` 日经）——这些是 ETF 代码，
   `stock_daily` 数据集的覆盖范围未确认包含 ETF。
2. HS300、399101（中小板）等指数成分——`LocalTushareProvider.universe()`
   当前只实现了 `csi1000` 一个域。

### 源码机制（供恢复迁入时参考，未验证）

```text
月频信号：HS300前20大市值(Blst) vs 399101后20小市值(Slst) 10日收益比较
B_mean>S_mean and B_mean>0: B_mean>5 -> small regime, else -> big regime
S_mean>B_mean and S_mean>0: -> small regime
else: -> etf regime（海外+黄金篮子，>=20日上市门槛）
big regime 内再按 220日"市场温度"(cold/warm/hot)分三档 PB/ROA/利润增速阈值
含"补跌"机制：止损触发日把释放的现金重新配置到当前持仓中最差的3只
```

### 本批做了什么、没做什么

本批**没有**迁入 I-03（`39 大小盘反复横跳V2.0`）本身的核心信号计算到可
运行状态——只在 `src/short_alpha_admission/style_rotation_features.py` 里
做了 Phase A（信号函数 + 单测），用 csi1000 域内市值分位数近似源码的
399905/399303 对比。这个近似**没有**扩展到 I-04 的三态（大/小/外盘）判定，
也没有接入海外/黄金篮子、没有接入 220 日市场温度分档、没有接入补跌机制。
I-04 本质是 I-03 的父集扩展，既然 I-03 本身都只做了 Phase A，I-04 排在
更后面。

### 恢复迁入的顺序

1. 确认 ETF 价格是否已在 `stock_daily`/独立 ETF 数据集覆盖范围内；若否，
   数据目录新增契约条目。
2. `LocalTushareProvider.universe()` 扩展支持额外指数域（HS300、399101
   等），或明确记录继续用 csi1000 近似的验证结果（需要独立证据证明近似
   有效才能这么做，不能默认假设）。
3. 先把 I-03 完整信号（含大小盘两态）验证清楚，再讨论 I-04 的三态扩展和
   补跌机制是否值得同样迁入。

## X-09 节前躲一躲（`36 快过年了。不想呆在小市值的，可以拿这个策略躲一躲.txt`，MarioC）

**不是数据缺口，是源码与标题不符**：直接源码核实发现该文件没有任何
日历/节假日门控，实际是月频（每月第1个交易日）质量因子轮动到沪深300蓝筹
（4个季度 revenue_growth/roe/ocf_to_revenue 连续为正且加速）。这个机制和
`I-03`（大小盘轮动）的 BIG 篮子筛选条件高度重叠（PE/PS/ROE/利润增速门槛
风格接近）。**不迁入**，不是因为缺数据，是因为它不是终审表描述的那个
策略，而且即使按真实源码迁入也大概率与 I-03 同质重复。若未来需要"节前
避险"这个真实机制，需要另找一个真正带日历门控的源文件，而不是这个。
