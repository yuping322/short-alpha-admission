#!/usr/bin/env python3
"""Extract a FROZEN Cascade coefficient artifact from analysis_v2 data.

RUN THIS IN THE analysis_v2 DATA ENVIRONMENT (the machine that has
``data_cache/temp/research/...`` populated), NOT in this repo's CI box.
It is a self-contained companion to CASCADE_REGIME_V1_RUNBOOK.md.

What it does
------------
analysis_v2's ``scripts/prc_predictive_cascade.py`` trains the regime
model *inline, in an expanding window* (retrains every 20 days) and
never saves the weights. A single FROZEN artifact needs ONE fitted set
of coefficients. This script reproduces that model's data loading and
feature definitions, fits exactly ONE ``LogisticRegression`` on a single
declared in-sample window, and writes a ``cascade_lr_v1.json`` in the
exact schema ``src/short_alpha_admission/cascade_model.py`` validates
(feature_order, targets.TD/TU, recomputed coef_block_sha256).

It fits two heads, identical to the source script:
    TD head  ->  P(regime == TRENDING_DOWN)   -> artifact targets.TD
    HV head  ->  P(regime == HIGH_VOL)         -> artifact targets.TU

NOTE on the TU slot: the source model has TD and HV heads; there is no
"trending up" head. The admission artifact schema names its second slot
"TU". cascade_sleeve.py only ever reads ``p_td`` (its cash override is
``p_td > 0.75``), so the second head is currently informational. We park
the HV head in the TU slot rather than shipping zeros, and document it,
so the artifact carries the full model. Do not read artifact ``p_tu`` as
"trending up" -- it is HIGH_VOL.

Before you trust the output, read CASCADE_REGIME_V1_RUNBOOK.md sections
"Decision 1 (index domain)" and "Decision 2 (atr_ratio)" -- this script
trains on whatever the factor panel / regime CSV actually contain
(CSI300 in the source), which is NOT the same domain cascade_features.py
scores against in this repo (CSI1000, atr_ratio proxy). The artifact this
script emits is a *candidate*; it only becomes admissible after the
runbook's PIT/OOS re-validation gate passes in this repo's harness.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression

# Must match src/short_alpha_admission/cascade_features.FEATURE_COLUMNS
# AND analysis_v2/scripts/prc_predictive_cascade.FEATURE_COLS (they agree).
FEATURE_COLS = [
    "ret_5d", "ret_10d", "ret_20d", "ret_60d",
    "vol_5d", "vol_10d", "vol_20d", "vol_60d",
    "skew_20d", "kurt_20d", "atr_ratio", "price_position",
]

# Default paths mirror prc_predictive_cascade.PATHS (relative to the
# analysis_v2 repo root). Override on the command line if yours differ.
DEFAULT_REGIME_CSV = "data_cache/temp/research/phase0_q3/csi300_with_transitions.csv"

# The source script's in-sample / out-of-sample split date. Train the
# frozen model on the in-sample side only so the runbook's OOS window
# stays a genuine hold-out.
DEFAULT_SPLIT = "2025-07-01"


def _coef_block_sha256(feature_order, targets) -> str:
    """Byte-for-byte identical to cascade_model._coef_block_sha256."""
    block = {"feature_order": feature_order, "targets": targets}
    payload = json.dumps(block, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


def _git_commit(repo_root: Path) -> str | None:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=repo_root, text=True
        )
        return out.strip()
    except Exception:
        return None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--regime-csv", default=DEFAULT_REGIME_CSV,
        help="Regime-with-transitions CSV: needs a date column, a 'regime' "
             "column, and the 12 FEATURE_COLS. Default: %(default)s",
    )
    ap.add_argument(
        "--split", default=DEFAULT_SPLIT,
        help="In-sample end (exclusive). Train on rows with date < split. "
             "Default: %(default)s",
    )
    ap.add_argument(
        "--analysis-v2-root", default=".",
        help="analysis_v2 repo root, used to stamp source_commit. Default: cwd",
    )
    ap.add_argument(
        "--out", default="cascade_lr_v1.json",
        help="Output artifact path. Copy it to this repo's "
             "config/regime/cascade_lr_v1.json only after validation. "
             "Default: %(default)s",
    )
    ap.add_argument(
        "--status", default="CANDIDATE_UNVALIDATED",
        choices=["CANDIDATE_UNVALIDATED", "FROZEN"],
        help="Write FROZEN ONLY after the runbook's PIT/OOS gate passes. "
             "Default: %(default)s (loader with require_frozen=True will "
             "still refuse this until you flip it deliberately).",
    )
    args = ap.parse_args()

    reg = pd.read_csv(args.regime_csv)
    # Locate the date column (source uses 'date').
    date_col = "date" if "date" in reg.columns else reg.columns[0]
    reg[date_col] = pd.to_datetime(reg[date_col])
    reg["regime"] = reg["regime"].fillna("QUIET")

    missing = [c for c in FEATURE_COLS if c not in reg.columns]
    if missing:
        raise SystemExit(
            f"regime CSV is missing feature columns {missing}. The source "
            f"csi300_with_transitions.csv carries ret_20d/price_position; the "
            f"other 10 features live in factor_panel.parquet. If your CSV "
            f"lacks them, merge the factor panel in first (see runbook step 2), "
            f"or point --regime-csv at a file that already has all 12."
        )

    df = reg.sort_values(date_col).dropna(subset=FEATURE_COLS + ["regime"]).reset_index(drop=True)
    split = pd.Timestamp(args.split)
    train = df[df[date_col] < split]
    n_oos = int((df[date_col] >= split).sum())
    if len(train) < 100:
        raise SystemExit(f"only {len(train)} in-sample rows (<100); widen --split or check data")

    X = train[FEATURE_COLS].to_numpy(dtype=float)
    y_td = (train["regime"].to_numpy() == "TRENDING_DOWN").astype(int)
    y_hv = (train["regime"].to_numpy() == "HIGH_VOL").astype(int)

    # Identical estimator config to prc_predictive_cascade.py lines 139-140.
    # No feature scaling there, and cascade_model.score() applies coefs to raw
    # features -- so DO NOT insert a StandardScaler here.
    td_m = LogisticRegression(max_iter=2000, class_weight="balanced").fit(X, y_td)
    hv_m = LogisticRegression(max_iter=2000, class_weight="balanced").fit(X, y_hv)

    targets = {
        "TD": {
            "intercept": float(td_m.intercept_[0]),
            "coef": [float(v) for v in td_m.coef_[0]],
        },
        "TU": {  # HIGH_VOL head parked here -- see module docstring.
            "intercept": float(hv_m.intercept_[0]),
            "coef": [float(v) for v in hv_m.coef_[0]],
        },
    }

    training_window = [
        train[date_col].min().strftime("%Y-%m-%d"),
        train[date_col].max().strftime("%Y-%m-%d"),
    ]
    artifact = {
        "schema_version": "cascade_lr_artifact/1.0",
        "status": args.status,
        "notes": (
            "Single-fit frozen candidate extracted from analysis_v2 via "
            "scripts/extract_cascade_frozen_artifact.py. TD slot = P(TRENDING_DOWN); "
            "TU slot carries the HIGH_VOL head (NOT trending-up) -- see runbook. "
            "Trained on raw features (no scaler), matching prc_predictive_cascade.py. "
            "Domain/atr_ratio reconciliation vs cascade_features.py is NOT verified by "
            "this script; do not set status=FROZEN until the runbook PIT/OOS gate passes."
        ),
        "trained_at": pd.Timestamp.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "training_window": training_window,
        "source_commit": _git_commit(Path(args.analysis_v2_root).resolve()),
        "source_script": "analysis_v2/scripts/prc_predictive_cascade.py",
        "regime_label_source": args.regime_csv,
        "oos_rows_held_out": n_oos,
        "feature_order": list(FEATURE_COLS),
        "targets": targets,
    }
    artifact["coef_block_sha256"] = _coef_block_sha256(
        artifact["feature_order"], artifact["targets"]
    )

    Path(args.out).write_text(json.dumps(artifact, indent=2), encoding="utf-8")

    print(f"[ok] wrote {args.out}")
    print(f"     status           = {artifact['status']}")
    print(f"     training_window  = {training_window[0]} .. {training_window[1]} ({len(train)} rows)")
    print(f"     oos held out     = {n_oos} rows (>= {args.split})")
    print(f"     source_commit    = {artifact['source_commit']}")
    print(f"     coef_block_sha256= {artifact['coef_block_sha256']}")
    print(f"     TD |coef| max    = {max(abs(v) for v in targets['TD']['coef']):.4f}")
    print(f"     TU(HV) |coef| max= {max(abs(v) for v in targets['TU']['coef']):.4f}")
    if args.status != "FROZEN":
        print("\n[next] This is a CANDIDATE. Run the runbook PIT/OOS gate in "
              "short-alpha-admission BEFORE re-running with --status FROZEN.")


if __name__ == "__main__":
    main()
