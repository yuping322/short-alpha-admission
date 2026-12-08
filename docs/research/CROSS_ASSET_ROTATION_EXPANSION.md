# 跨资产轮动与折价/贴水狙击

上一版用腾讯不复权收盘对比东财单位净值，并填了全 1 的复权因子。513100、513500、513520 的中位绝对溢价被算成 12.23%、8.64%、4.39%。成交额用手数 × 100 × 不复权价，上交所债券 ETF 1 手 10 份时会放大约 10 倍。那一版的收益表已经作废，不能用来过 Gate 1。

当前口径：

- `fund_daily` 的开收盘价乘 `fund_adj`，缺复权因子直接失败。
- 溢价用 `etf.defense._premium`：不复权收盘对已公告单位净值，复权因子必须和净值日一致。
- 成交额是 `fund_daily.amount` 从千元换成元，不再用手数值。
- 调仓日没有开盘价的目标权重回到现金，不放大到其他 ETF。
- 缓冲带合并旧仓后重新套用单一商品 15% 和跨境 25% 上限，挤出的权重进现金或短债。
- 贴水腿只有逐月合约覆盖 2020–2022 才计分。

重跑需要 `TUSHARE_TOKEN`：

```bash
TUSHARE_TOKEN=... PYTHONPATH=src:extensions/src python3 scripts/research_cross_asset_candidates.py --fetch
```

Gate 3 仍要 `live_low_turnover_v1` 十个股票引擎的日收益，Gate 4 仍要 MKT/SMB/HML/MOM/LOWVOL。这两块没接上之前，没有策略登记为 SHADOW。

还没有 PIT 回测的候选：两融强制出清反抽、阴跌缩量放量首阳、注销式回购、困境反转首份盈利、中大盘股东户数、可转债双低、分析师上调加速度、低位增持集群。公式在 `extensions/.../research/event_formulas.py`，缺对应公告日字段时不会出信号。
