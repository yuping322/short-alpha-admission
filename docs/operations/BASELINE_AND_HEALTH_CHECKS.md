# Baseline and Health Checks

## Fixed baseline

`var/short_alpha_review/baseline_registry.json` records the immutable identity of a run without copying or modifying the run itself. The identity includes:

- run and manifest hash;
- git commit and dirty-state marker;
- source-tree hash;
- resolved configuration hash;
- market-data snapshot hash;
- primary execution scenario and research/validation/lockbox periods;
- strategy version and card hashes.

Register and compare with:

```bash
.venv/bin/short-alpha-admission review baseline register \
  --run-dir var/short_alpha_review/runs/<run_id> \
  --registry var/short_alpha_review/baseline_registry.json \
  --name <baseline_name>

.venv/bin/short-alpha-admission review baseline compare \
  --run-dir var/short_alpha_review/runs/<run_id> \
  --registry var/short_alpha_review/baseline_registry.json \
  --name <baseline_name>
```

`UNCHANGED` means the recorded identity is unchanged. `CHANGED` means the run may be a strategy improvement, but it must first be classified as a code, config, data, or strategy-card change.
The completion audit emits `baseline_change_classification` for this purpose:
`STRATEGY_CHANGE_ONLY` is the only category treated as a direct strategy
comparison; data, methodology, execution, or runtime changes are explicitly
marked as non-comparable until reviewed.

## Health check board

Every new admission run writes `review_health_check_board.csv`. The HTML renderer can also derive the board from existing run artifacts, so older runs can be reviewed without recomputing signals.

Each strategy is split into:

- calendar year;
- configured `research`, `validation`, and `lockbox` period;
- market regime from `regime_history.parquet`.

Each slice reports return, Sharpe, drawdown, win rate, active-day rate, capital usage, active positions, signal count, tradable rate, fill ratio, and opening gap. This is a diagnostic board, not an automatic admission score: small regime samples must remain visibly small.

Execution fields are assigned to the order entry date, not copied from the
whole run. A 2025 row and a 2026 row can therefore have different signal
counts, fill ratios, or opening gaps. A missing value means that the source run
did not contain an execution artifact for that slice; it must not be read as
zero signals.

## Current evidence boundary

The current research baseline is
`unified_four_strategy_long_v1_20260718c` and its fixed HTML is:

```text
var/short_alpha_review/longitudinal/unified_four_strategy_long_v1_20260718c/longitudinal_report.html
```

The fixed HTML above is not rewritten when the renderer gains new sections. A
derived inspection view built from the same immutable run is kept separately at
`var/short_alpha_review/longitudinal/unified_four_strategy_long_v1_20260718c_enhanced/`;
it additionally shows the period, yearly, and single-strategy boards. The
derived view is useful for review, but it is not a new backtest baseline.

Longitudinal reports are write-once by default. Rebuilding an existing output
directory requires the explicit `short-alpha-admission review longitudinal --overwrite` flag;
the fixed baseline directory should remain untouched.

The completion audit reads the fixed review by default. After a new versioned
rolling review is generated, audit that directory explicitly with
`ops/research_completion_audit.py --review-dir <rolling_review_dir>`; this keeps
the baseline comparison and forward evidence review separate.

The same audit validates the source run before trusting the review: the
manifest must carry the runtime hash, resolved configuration hash, market-data
snapshot hash, strategy versions/card hashes, and every listed artifact must
still match its recorded SHA-256. A green HTML hash alone is therefore not
enough to claim that two runs use the same research contract.

It covers 2021-2026 with the current versions of E5c, industry heat, moneyflow
repair, and LHB. The run proves that the shared data, signal, execution,
review, and manifest chain works. It does **not** promote the four strategies:
the standalone results, costs, sparse signals, LHB losses, and market-state
gate still require research judgement and longer forward paper evidence.

The paired paper replay is
`paper_four_strategy_current_v1_20260718c`. Its manifest carries the same
strategy versions, card hashes, profile hash, runtime hash, and execution
assumptions. A paper comparison is only considered comparable when
`version_match=True`; older paper books remain historical references.

Execution sensitivity is kept separately under
`var/short_alpha_review/sensitivity/`; it must not replace the fixed
15bp/VWAP baseline. The current board covers the common card-supported
`VWAP/Close × 0/10/15/30bp` scenarios and records whether the lightweight
scenario-only summarizer bypassed the full runner post-processing.

Legacy 2021-2026 artifacts are retained as `legacy_reference`; they are useful
for locating regime and execution issues but are not interchangeable with the
current runner's OOS evidence.

## LHB diagnosis

New runs also write `review_lhb_diagnosis.csv` and
`review_lhb_horizon_diagnosis.csv`. They are contextual diagnostics, not false
per-order attribution: overlapping positions share daily PnL. The first board
breaks losses down by grade, institutional hint, limit-up signal, gap risk,
rejection reason and event text; the second compares the first one, two and
three held days on filled tranches. A negative D1 result means shortening the
holding period alone cannot rescue the event definition.

## Gate evidence boundary

`review_activation_gate_board.csv` has two evidence modes:

- `same_days_neutral_vs_policy`: the standalone strategy return is compared
  with the same-day return multiplied by the recorded activation weight. This
  is the required counterfactual for an activation policy.
- `observational_on_off`: only actual enabled and disabled days are compared.
  This is descriptive and is not sufficient to approve a gate.

For a legacy run with no activation plan, the report writes explicit
`not_applicable` rows. It does not infer that the gate was effective.

The report also writes `review_gate_evidence_status.csv`. This is a governance
status board, separate from performance: a historical paper replay has
`forward_paper_days=0`, and a `research_counterfactual` policy is explicitly
`NOT_INDEPENDENT` until a policy freeze date, an untouched lockbox, and actual
forward-paper sessions are all present. The word `ok` in the performance gate
board only means that the slice has enough rows for a descriptive calculation;
it does not mean the gate passed admission.

When a current run has regime history but no recorded activation plan, the
longitudinal review can create an explicit
`research_counterfactual` plan with:

```bash
.venv/bin/short-alpha-admission review longitudinal \
  --run-dir var/short_alpha_review/runs/<run_id> \
  --output-dir var/short_alpha_review/longitudinal/<name> \
  --activation-policy extensions/src/short_alpha_admission_extensions/resources/config/regime/activation_policy.research_four_strategy_v1.yaml
```

This applies fixed regime multipliers to the exact same daily returns and
reports neutral versus policy. It is a gate audit, not a live activation plan;
the `gate_mode` and `counterfactual_status` fields must remain visible.

## Longitudinal aggregation

When a completed run already exists, extend the evidence without regenerating signals:

```bash
.venv/bin/short-alpha-admission review longitudinal \
  --run-dir var/short_alpha_review/runs/<run_id> \
  --output-dir var/short_alpha_review/longitudinal/<name> \
  --paper-dir var/short_alpha_review/paper/<paper_book> \
  --activation-policy extensions/src/short_alpha_admission_extensions/resources/config/regime/activation_policy.research_four_strategy_v1.yaml
```

The command checks overlapping daily and execution keys, writes a conflict board, produces health/OOS/regime/gate/LHB tables, and emits a read-only `longitudinal_report.html`. It never changes the source run.

## Daily market-state observation

The current four-strategy roster has a separate, read-only T-day check:

```bash
.venv/bin/python -m ops.regime_check --trade-date YYYY-MM-DD
```

It reads the local CSI1000 stock and limit data available through the requested
date, checks stock and limit coverage against the CSI1000 universe, records the
data/profile/policy/source hashes, and writes:

- `regime_snapshot.json`: the observed market state and input features;
- `activation_candidate_plan.csv`: research-only candidate multipliers and
  human-readable actions such as `PAUSE`, `CANDIDATE`, or `WATCH`;
- `manifest.json`: the reproducibility identity for that observation.

The regime manifest now carries `status` and `source_coverage`. A severely
incomplete stock snapshot exits with `BLOCK`; a thin stock or limit snapshot is
recorded as `WARN`. A regime label without a passing data-health status must
not be treated as a valid activation decision.

The stable policy status remains machine-oriented (`RISK_ON_DIFFUSION`,
`REPAIR_WINDOW`, `STRESS`, etc.). The snapshot also exposes
`market_phase`/`market_phase_label` for human review: emotion diffusion,
emotion concentration, choppy rotation, retreat repair, or risk contraction
(`情绪扩散`、`情绪集中`、`震荡轮动`、`退潮修复`、`风险收缩`). Policy files continue
to use the stable status key, so display wording cannot silently change a gate.

This check is deliberately not an admission decision and cannot enable live
trading. A `STRESS` result means “pause as a research candidate and inspect
paper behavior”, not “erase the baseline” or “send orders”. The first current
snapshot is under
`var/short_alpha_review/regime_checks/trade_date=2026-07-17/` and is
`STRESS`.

The daily paper wrapper attaches the same three regime artifacts to the
immutable session and records `activation_application=OBSERVE_ONLY`. This
keeps the neutral paper curve comparable while preserving the candidate
enable/downweight/pause decision for later holdout review.

The future paper gate is frozen separately in
`extensions/src/short_alpha_admission_extensions/resources/config/regime/activation_policy.forward_holdout_v1.yaml`. Its freeze date is
before the first eligible forward session, but it remains a candidate until
the forward evidence board passes; changing it in place would invalidate the
holdout and requires a new policy version.

The longitudinal review also writes `review_strategy_disposition.csv`. It
combines standalone health and leave-one-out marginal evidence into a research
disposition such as `PAUSE_CANDIDATE`, `REDUCE_CANDIDATE`,
`RETAIN_PAPER`, or `WATCH_THIN_ALPHA`. Every row is explicitly
`HUMAN_REVIEW_ONLY_NOT_APPLIED`; it is evidence for the next paper/profile
decision, never an automatic allocation change.
