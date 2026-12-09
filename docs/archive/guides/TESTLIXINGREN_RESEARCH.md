> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# testlixingren 策略研究

## RFScore7 与 STR

`rfscore7_pb10_research` 通过 SAA admission 并行回放 `rfscore7_pb10_v1` 和 `rfscore7_pb10_str_v1`。两者都生成独立成交、持仓和净值账本，组合预算为零。

```sh
short-alpha-admission admission --profile rfscore7_pb10_research \
  --start YYYY-MM-DD --end YYYY-MM-DD
```

沿用标准 SAA 日线、市净率和市盈率、证券上市日、历史 ST、涨跌停、行业历史、交易日历、中证 1000 历史成分及回放基准。沪深 300 和中证 500 分别使用 `tushare/index_weight/csi300_pit.parquet` 和 `csi500_pit.parquet`，需要各有一份早于信号起点的完整成分历史。需要标准的 `daily_basic` 发布回执。STR 预热需至少 21 个行情交易日。

在 `SAA_DATA_ROOT/research/rfscore7_financials.parquet` 提供归一化财务记录。每个证券、报告期、披露日一行。保留首报和修订记录，优先以真实公告日期定可用性。含三张报表的合并行应采用所用字段中最晚的实际公开日期。

| 字段 | 单位与含义 |
|---|---|
| `stock_code` | SAA 股票代码，例如 `sh.600000` |
| `stat_date`、`pub_date` | 季度期末和本版本披露日，ISO 日期或 Parquet 日期 |
| `roa_pct`、`gross_margin_pct` | ROA、毛利率，百分数 |
| `total_assets_cny`、`non_current_liabilities_cny` | 季末资产和非流动负债，元 |
| `operating_cashflow_cny`、`revenue_cny` | 单季度经营现金流和营收，元。累计表需先还原单季 |

评分需要自最新报告期向前连续六季。七项条件是 ROA 为正、ROA 同比改善、四季经营现金流／平均资产为正、该比率高于 ROA、非流动负债率环比下降、毛利率同比改善及资产周转率同比改善。同比和环比取差值，避免负基数颠倒改善方向。披露日在信号日之后或当天的财务测量不参与当天评分。

选股先排除不满 180 天、科创板、ST、无量、PE 不在 0–100 之间或 ROA 不高于 0.5% 的标的，再取 PB10 主池、PB20 次池内 RFScore 为 7 的标的。最多 15 席，行业最多 4 席，每席 1/15，空席为现金。为接入 SAA 现有成交模型，研究版使用每日生成、持有 20 个交易日的错峰批次及二级行业分类。它验证纯选股增量，原版另有月度整仓、四档广度仓位和一级行业限制。

STR 版以当时成分股的等权日收益为参照，在每只股票最近 20 个交易日内按凸显度衰减加权，并减去等权日收益。同一 PB 桶优先选较低 STR，缺历史的候选排在已有分数的候选之后。日收益用当前缓存收盘价计算，未复权行情的除权日可能产生噪音。

## 市场过滤器与买点对照

四个变体分别注册到 SAA，与 RFScore 基线使用同一股票池、评分和持有期。可通过 `rfscore7_pb10_all_research` 一次运行六版，或用下表中的配置只跑基线及对应变体。所有配置的组合预算为零。

| 研究配置 | 策略 ID | SAA 输入与执行 |
|---|---|---|
| `rfscore7_pb10_pmi_research` | `rfscore7_pb10_pmi_v1` | `research/rfscore7_pmi.parquet`，字段为实际公布日 `pub_date`、制造业 `pmi`。PMI 达到 50 才可开新批次。 |
| `rfscore7_pb10_pe_research` | `rfscore7_pb10_pe_v1` | `research/rfscore7_csi300.parquet`，字段为 `trade_date,pe_ratio`。PE 延迟一个交易日生效，按五档缩放批次仓位。 |
| `rfscore7_pb10_rsrs_research` | `rfscore7_pb10_rsrs_v1` | 同一指数文件需要 `trade_date,high,low`。RSRS 分数非负才可开新批次。 |
| `rfscore7_pb10_entry_research` | `rfscore7_pb10_entry_v1` | `research/rfscore7_minute_bars/<stock_code>.parquet`，使用北京时间 5 分钟 bar 的 `bar_end,high,low,close,amount_cny,volume_shares`。分数触发后取下一根 bar 的 VWAP，未触发取 14:30 结束的 bar。单笔同时受日均成交额和该 bar 参与率约束，缺 bar 的订单拒绝。 |

例如 `short-alpha-admission admission --profile rfscore7_pb10_rsrs_research --start YYYY-MM-DD --end YYYY-MM-DD`。下方脚本仍可独立计算市场信号或多根 bar 的配对执行对照。

```sh
python scripts/research_testlixingren_overlays.py market \
  --index csi300_ohlc_pe.csv --pmi manufacturing_pmi_releases.csv --out market_overlays.csv

python scripts/research_testlixingren_overlays.py entry \
  --orders buy_orders.csv --bars minute_bars --limits price_bands \
  --profile general --mode timing_only --out entry_comparison.csv
```

- `market` 接收按交易日唯一的 `trade_date,high,low,pe_ratio`。可选 PMI 文件按实际公布日提供 `pub_date,pmi`。输出三路独立对照。PMI 以 50 为阈值且最早在公布日之后使用，PE 用前 250 个交易日的均值与标准差给出五档敞口，RSRS 用 18 日回归及前 600 个斜率。缺预热或数据过期时保留缺失。
- `entry` 接收已确定的买入母单 `trade_date,stock_code,shares`。分钟线和限价沿用 [SAA 分钟回放输入](../research/EVENT_SNIPERS_AND_INTRADAY_EXECUTION_20261208.md)，每个股票日使用完整 5 分钟 bar。复用原仓 pandas 版指标和三套权重，每根已结束 bar 的打分仅用自身及更早行情。达到阈值后从下一根 bar 开始模拟成交。到限时仍未触发，`timing_only` 于 14:30 bar 开始执行，`rank_filter` 记为跳过。配对输出立即执行与买点规则的成交率、含残单机会成本的执行损耗，以及基础和压力场景。

端到端样本验证执行 `pytest -q tests/test_testlixingren_research.py`。
