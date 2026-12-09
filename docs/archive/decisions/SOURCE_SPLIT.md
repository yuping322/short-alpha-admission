> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# Source split record

> Document status: historical extraction record. It records repository provenance and is not a runtime dependency declaration.

This repository was extracted from `yuping322/qsearch`.

- Source path: `short_alpha_admission_system/`
- Source baseline tag: `short-alpha-admission-split-base-20260720`
- Source commit: `7539855`
- Extraction method: `git subtree split --prefix=short_alpha_admission_system`
- Initial branch: `main`

The source repository is intentionally no longer a runtime dependency. Shared
market data and factor outputs are consumed through configured, immutable data
releases rather than sibling repository paths.
