"""ST-risk eligibility filter (X-01), reusable helper -- not an independent sleeve.

Ported from `jk2bt-main/strategies/86 预判st并过滤避雷代码 740（50只）.txt`.
This is an X-cluster module per the terminal strategy audit's role
taxonomy (`S4` 过滤器/开关 -- filters and switches don't hold their own
positions or get a ``StrategySpec``/weight; they are imported by other
strategies that want the screen). Cross-checked against
`jk2bt-main/strategies/42 国九条：三年分红5千万以下且占净利润30%以下将被ST.txt`
for the dividend-based red line (see "Not implemented" below).

=== Formula (frozen, adapted to the available data contract) ===

The source flags a stock if, for **each of the last 3 fiscal years**
(annual report rows), ``min(net_profit, adjusted_profit) < 0``
(chronic dual-negative-profit -- a 国九条-style ST risk precursor).

This project's ``fina_indicator`` contract (see ``quality_factors.py``)
only exposes ratio/growth fields (``roe_waa``, ``netprofit_yoy``,
``ocf_to_profit``, ``grossprofit_margin``) -- there is no raw net-profit
or adjusted-profit *level* field in the local data catalog to test the
sign of directly. This module substitutes ``roe_waa < 0`` for 3
consecutive fiscal years as a disclosed proxy: for a company with
positive shareholder equity, ROE's sign tracks net income's sign, so a
chronic negative ROE is a reasonable (not exact) stand-in for the
source's dual net-profit test. This is a proxy, not the source formula
verbatim.

=== Direction of the fail-safe (important, opposite of most filters
    in this registry) ===

Most eligibility filters in this project (e.g. ``micro_cap_core_v2``'s
fundamental screen) are fail-closed: missing data excludes a stock,
because those filters exist to *positively confirm* a stock is safe to
buy. This filter's job is the opposite -- it exists to *positively
identify* risk so a caller can exclude a name. A stock with fewer than
3 annual fina_indicator rows in the read window has **insufficient
evidence of chronic loss** and is therefore NOT flagged (i.e. treated
as not-at-risk by this filter alone), not because it is confirmed
healthy, but because this filter cannot make either claim from
insufficient history. Callers combining this with other screens should
not treat "not flagged by this filter" as "confirmed ST-safe".

=== Not implemented ===

- The source's daily refinement step (remove a flag once a profit
  forecast or actual annual report turns positive, via
  `finance.STK_FIN_FORCAST`) is not implemented -- there is no
  earnings-forecast dataset in this project's local data catalog. This
  filter is therefore more conservative (slower to un-flag a recovered
  name) than the source.
- The dividend-based red line from `42 国九条：三年分红...ST.txt`
  (three-year cumulative dividend < 50,000,000 CNY AND < 30% of net
  profit) is not implemented -- no dividend/payout dataset is
  currently in the local data catalog. Documented here so a future
  contributor with that data does not have to re-discover the source.
"""

from __future__ import annotations

import pandas as pd

from short_alpha_admission.market_data.provider import MarketDataProvider


MIN_CONSECUTIVE_LOSS_YEARS = 3


def chronic_loss_risk_mask(
    panel: pd.DataFrame,
    data_provider: MarketDataProvider,
    request: object,
) -> pd.Series:
    """True where a stock-day is flagged as chronic-loss ST risk.

    Parameters
    ----------
    panel : pd.DataFrame
        Daily panel with ``stock_code`` and ``trade_date`` columns,
        aligned to the caller's own index (the returned Series shares
        ``panel``'s index).
    data_provider, request
        Passed through to read ``fina_indicator`` directly (this
        function does not reuse ``merge_quality_into_panel`` because it
        needs annual-only rows and a 3-year consecutive-loss rollup,
        not a simple forward-fill of the latest quarter).
    """
    fina = data_provider.read("fina_indicator", request)
    if fina.empty:
        return pd.Series(False, index=panel.index)

    fina = fina.dropna(subset=["pub_date", "stat_date"]).copy()
    fina["stat_date"] = pd.to_datetime(fina["stat_date"])
    fina["pub_date"] = pd.to_datetime(fina["pub_date"])
    annual = fina[fina["stat_date"].dt.month == 12].sort_values(["stock_code", "stat_date"]).copy()
    if annual.empty:
        return pd.Series(False, index=panel.index)

    annual["roe_negative"] = pd.to_numeric(annual["roe_waa"], errors="coerce") < 0.0
    annual["consecutive_loss_years"] = (
        annual.groupby("stock_code")["roe_negative"]
        .transform(lambda s: s.rolling(MIN_CONSECUTIVE_LOSS_YEARS, min_periods=MIN_CONSECUTIVE_LOSS_YEARS).apply(
            lambda x: 1.0 if bool(x.all()) else 0.0, raw=False,
        ))
    )
    annual["flag_effective_from"] = annual["pub_date"]
    flagged = annual[annual["consecutive_loss_years"] == 1.0][["stock_code", "flag_effective_from"]]
    if flagged.empty:
        return pd.Series(False, index=panel.index)

    panel = panel.copy()
    panel["_trade_dt"] = pd.to_datetime(panel["trade_date"]).astype("datetime64[ns]")
    flagged = flagged.sort_values(["stock_code", "flag_effective_from"])
    flagged["flag_effective_from"] = flagged["flag_effective_from"].astype("datetime64[ns]")

    result = pd.Series(False, index=panel.index)
    for stock_code, group in panel.groupby("stock_code", sort=False):
        sub = flagged[flagged["stock_code"] == stock_code]
        if sub.empty:
            continue
        earliest_flag = sub["flag_effective_from"].min()
        result.loc[group.index] = group["_trade_dt"] >= earliest_flag
    return result
