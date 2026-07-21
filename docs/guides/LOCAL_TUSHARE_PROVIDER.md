# Local Tushare Provider

`LocalTushareProvider` is the first formal data boundary for admission runs. It reads an explicitly configured market-data release; it does not download, mutate, merge, or silently fall back to another project.

## Scope

The implemented datasets are `stock_daily`, `daily_basic`, `moneyflow`, `stk_limit`, `stock_basic`, `trade_calendar`, `benchmark_csi1000`, `industry_pit`, `option_pcr`, `lhb_detail_summary`, `e5c_factor_cache`, and the CSI1000 universe snapshot. Canonical aliases such as `equity.daily_price` are accepted, but strategy cards continue to use their existing logical names during migration.

| Dataset | Canonical units | PIT quality | Current caveat |
|---|---|---|---|
| `stock_daily` | CNY/share, shares, CNY | PASS | source amount/VWAP scale is normalized and audited |
| `daily_basic` | CNY market cap, turnover percentage points | PASS | T+after-close policy timestamp |
| `moneyflow` | CNY, shares | PASS | T+after-close policy timestamp and incomplete local coverage |
| `stk_limit` | CNY/share | PASS | historical row coverage is checked per request |
| `stock_basic` | static metadata | WARN | not historical PIT ST status |
| `universe_csi1000` | constituent snapshot | WARN | month-level snapshot is an approximation |

## Contract rules

- Every stock-day dataset has primary key `stock_code, trade_date`; duplicates fail the read.
- Missing source files above 5% of requested symbols fail a strict run. Smaller gaps remain an explicit warning and are recorded in the run data audit.
- `amount_cny`, `volume_shares`, `circ_mv_cny`, and `net_mf_amount_cny` are the only fields used by migrated code. Raw ambiguous source fields are not exposed to strategies.
- Signal `known_at` is derived from the maximum required source policy. After-close sources are not admitted on a date-only assumption: the provider must find an explicit `data/source_publish_times.json` receipt mapping canonical dataset IDs to ISO-8601 publication timestamps, for example `{"moneyflow": "2026-07-17T20:05:00+08:00"}`. The local process read time is never accepted as publication evidence.
- A run records every physically read source file and its SHA256 in `data_snapshot.json`. `data_read_audit.csv` records individual reads; `data_coverage_board.csv` records key coverage against the corresponding price request.

## Configuration

```yaml
data:
  provider: local_tushare
  root: ../
  strict: true
```

`root` is resolved relative to the admission project root. Set `SAA_DATA_ROOT` to an absolute immutable data release in production; the provider remains read-only.

## First migrated strategy

All registered strategies now use this provider: E5c reads a configured local factor-cache artifact, Industry Heat reads PIT industry/PCR inputs, LHB reads only the requested yearly event files, and Moneyflow uses the canonical daily panels. `moneyflow_repair/v2_local_tushare` is the first version with a factor-implementation correction; its prior `v1` output remains a frozen legacy reference rather than a parity target.

## analysis_v2 boundary

`analysis_v2` is not a runtime Python dependency for this path. E5c's existing cache is an explicitly configured local artifact (`factor_cache_root`) and is hashed into the run audit. When its pinned metrics wheel is unavailable, runs complete and manifest `analysis_v2.status` is `UNAVAILABLE`. A later `AnalysisV2Provider` must implement the same project-owned contract and cannot bypass these PIT, unit, or audit rules.
