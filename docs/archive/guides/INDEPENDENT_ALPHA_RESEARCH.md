> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# 三个独立股票策略的研究回放

`independent_alpha_research` 用同一 SAA 执行配置回放三条策略。三条都在统一组合配置中标为 `research_only`，独立回放可生成目标、成交、持仓和净值证据，组合预算为零。每条有独立 Strategy Card。

| 策略 ID | 单独回放的配置 | 排序和持有 |
|---|---|---|
| `fund_disclosure_consensus_csi500_v1` | `fund_disclosure_research` | 中证 500，最近 20 个交易日已披露的净增持基金家数，最多 30 只，持有 20 日 |
| `standalone_salience_str_csi1000_v1` | `standalone_str_research` | 中证 1000，20 日 STR 最低的 30 只，持有 10 日 |
| `idiosyncratic_open_flush_7d_v1` | `open_flush_research` | 按收盘确认的相对承接幅度取前 10 只，持有 7 日 |

```sh
short-alpha-admission admission --profile independent_alpha_research \
  --start YYYY-MM-DD --end YYYY-MM-DD --set admission.all_scenarios=true
```

配置采用次日开盘、单边 15 和 30 bp 费率场景、2% 成交参与率、标准 A 股可交易性和收盘后信号时序。SAA 独立账户按持有期分摊入场金额。事件原回放另有每批 25% 和总敞口 50% 预算、较低的成交参与限制及单独费税规则，历史报告的结果只能作为源证据。三条共用中证 1000 报告基准，衡量基金策略选股增量时还需对照同窗口的中证 500。

## 输入

- 三条线共用 SAA 日线、涨跌停、证券历史 ST、行业和交易日历。日线应覆盖至少 60 个已确认交易日用于预热。基金和 STR 使用相应指数的历史成分快照，带日期但没有公布时钟的快照次日才进入股票池。除行情自身限制，基金和 STR 再要求历史 20 日成交额中位数至少 3,000 万元，漏数据时保留空席。
- 基金输入为 `SAA_DATA_ROOT/research/fund_position_disclosures.parquet`，字段为 `fund_id,stock_code,report_date,pub_date,float_pct`。其中 `fund_id` 对应一个去重后的主动投资组合，`float_pct` 使用百分数。只比较相邻 3 月和 9 月披露中两期都明确出现的持仓，不把未披露当零。首次披露固定保留，使用两条记录较晚的实际公告日，下个交易日才计入最近 20 日的净增持广度。每只股票至少三只基金报告增持且净增持家数为正。流通盘变更仍可能改变披露占比，归因时需核对。
- STR 使用已经在 RFScore 研究版使用的 SAA 公式，在整个历史成分截面排序。优先使用交易所前收参考价，缺值时使用相邻交易日的收盘价。后者在除权日可能产生噪声。
- 错杀承接沿用原事件研究里的低开、下跌、收盘区间、放量和市场广度阈值。参考价使用行情或涨跌停表的 `pre_close`。如参考价大量被填成当日收盘，就将该日视为缺可靠参考价。至少 90% 行情行有可靠参考价的日期才可出信号。

### 标准化原始基金季报

映射 CSV 需要 `report_date,fund_code,fund_id`。每行应来自当时能核实的主动型基金分类及份额关系，每份报告每个基金只选一个份额代码，并保证跨期 `fund_id` 稳定。脚本读取 Tushare 归档的 `date=YYYY-MM-DD/data.parquet`，聚焦首批公告中的前十大股票持仓。

```sh
python scripts/prepare_fund_disclosures.py \
  --source /path/to/fund_portfolio --roster verified_active_fund_roster.csv \
  --out "$SAA_DATA_ROOT/research/fund_position_disclosures.parquet"
```

## 2026-12-09 迁移验证

- 三条策略均通过真实 CLI 和本地 Provider 的样本回放，覆盖两档成本、次日成交和持仓账本。基金样本核对了公布日后生效，STR 样本核对了方向，事件样本核对了冻结触发和次日开盘。
- 本地市场缓存提供 2026-08-03 至 2026-11-26 共 78 个有行情的会话。独立 STR 在当时中证 1000 池生成 58,743 个有效分数。在具有完整次开到十日后开盘观察窗口的 48 个截面，平均秩 IC 为 **+0.0639**。这是单段信号快检，使用原始开盘价格，未计历史 ST、涨跌停成交、费用或收益的复权衔接。
- 用 2026 年基金分类回看 2025Q1、2025Q3、2026Q1 的机械诊断涵盖 186 个候选投资组合。实际披露归一化产生 4,928 条持仓和 604 条可比变动，全 A 共 10 只股票达到广度条件。这只验证字段和信号路径。正式回放需要核实有历史时点的主动基金与份额映射、季度覆盖和中证 500 成分。
- 错杀承接沿用 [原始事件实证](../research/EVENT_EXPANSION_20261208.md) 的规则。完整三策略历史成交对照需要补齐本地历史日历及 ST。真实数据诊断与记账回放的结果分别使用。
