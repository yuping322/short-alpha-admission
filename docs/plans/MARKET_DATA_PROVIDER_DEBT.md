# Market Data Provider Debt — audit status

> **Audit date: 2026-12-21** (`main` @ `c452420`). Full 2026-07-24 narrative and paths live in
> [`docs/archive/plans/MARKET_DATA_PROVIDER_DEBT.md`](../archive/plans/MARKET_DATA_PROVIDER_DEBT.md)
> (archived 2026-12-09). Current runtime boundary: `docs/operations/CURRENT_STATE.md`.

## Numbered items (2026-07-24 inventory)

| # | Summary | Status |
|---|---------|--------|
| 1 | `rolling_ic_fusion` direct `benchmark_zz500` parquet | **Closed** — uses `data_provider.read("benchmark_zz500")` in extensions |
| 2 | `industry_heat.py` / `run_admission` / `focused_d3_v2` bypass | **Closed** — legacy paths removed; registry uses provider-backed builders |
| 3 | Core `data.py` parquet accessor layer | **Closed** — file removed; provider + extensions data_sources only |
| 4 | `st_flags_pit` source mtime not in snapshot | **Closed** — `_record_source_file_mtimes` after `build_pit_st_flags` |
| 5 | `_per_stock` daily_refresh overlay mtime | **Closed** — `_record_source_file_mtimes` on overlay paths |
| 6 | Protocol `hasattr` / `getattr` defensive branches | **Open** — see Project issue register MKT-006 |

**Closed: 5 / Open: 1**

Re-verify with:

```bash
python3 -m ruff check .
python3 -m pytest -q tests/ extensions/tests/
```