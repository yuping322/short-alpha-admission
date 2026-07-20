# v6 Freeze Check

> Document status: archived verification record. Use it as historical evidence only; it is not a current readiness decision.

Date: 2026-07-19

The formal v6 profile was replayed through the generic execution runner for
2021-01-01 through 2026-07-10 using the production paper execution contract:
T+1 VWAP, 15bp one-way cost, 2% participation and CNY 10,000,000 capital.

| Portfolio metric | Result |
|---|---:|
| Annualized return | 1.51% |
| Sharpe | 0.788 |
| Maximum drawdown | -5.72% |
| Total return | 8.12% |

The run used E5c Top 30 at 0%, Industry Heat at 5%, Moneyflow repair at 20%
and LHB at 0%; shadow sleeves were still rebuilt for standalone evidence. The
result clears the v6 freeze gate (positive annualized return, Sharpe >= 0.5,
maximum drawdown better than -10%). Moneyflow remains a legacy,
`NOT_APPROVED` paper comparison and this result is not production admission.

The full replay output was written to an isolated temporary directory and is
not used as a forward session. Forward evidence begins only with the frozen
books on 2026-07-20.
