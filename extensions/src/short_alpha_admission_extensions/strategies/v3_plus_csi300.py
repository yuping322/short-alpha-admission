"""Read the frozen V3-Plus CSI 300 score publication for SAA research."""
from __future__ import annotations

import hashlib
from io import BytesIO
import json
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.contracts.signals import normalise_signals
from short_alpha_admission.data import is_a_share_stock_code, normalize_stock_code
from short_alpha_admission.infrastructure.paths import resolve_output_root

STRATEGY_ID = "v3_plus_csi300_v1"
VERSION = "v1"
HORIZON = 20
MODEL_WEIGHT = 0.50
INDUSTRY_SELECTION_SHARE = 0.20
INDUSTRY_WEIGHT_LIMIT = 0.15
NAME_WEIGHT_LIMIT = 0.05
UPSTREAM_REVISION = "1ff583f04f4a7be48c31469b97c4034e68e69a98"
SCORE_COLUMNS = (
    "signal_date", "stock_code", "industry", "score", "score_raw",
    "trained_at", "training_label_max_date",
)


def blend_score(baseline: pd.Series, prediction: pd.Series, groups) -> pd.Series:
    """Blend comparable industry ranks. Names without a prediction keep their baseline rank."""
    base_rank = baseline.groupby(groups).rank(pct=True)
    model_rank = prediction.groupby(groups).rank(pct=True)
    return (1 - MODEL_WEIGHT) * base_rank + MODEL_WEIGHT * model_rank.fillna(base_rank)


def build_v3_plus_csi300(
    root: Path,
    start: str,
    end: str | None,
    *,
    data_provider=None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Load published ranks and emit targets for a standalone shadow sleeve."""
    base = resolve_output_root(root, None, kind="strategy_artifacts") / STRATEGY_ID
    manifest_path = base / "manifest.json"
    path = base / "scores.parquet"
    if not manifest_path.is_file() or not path.is_file():
        raise ValueError(f"Frozen V3-Plus score publication is required at {base}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected = {
        "schema_version": "v3_plus_scores/1", "strategy_id": STRATEGY_ID,
        "strategy_version": VERSION, "upstream_revision": UPSTREAM_REVISION,
        "horizon": HORIZON, "blend_weight": MODEL_WEIGHT, "universe": "000300.SH",
        "signal_semantics": "factor_research",
    }
    if any(manifest.get(field) != value for field, value in expected.items()):
        raise ValueError("V3-Plus score publication does not match the frozen strategy")
    payload = path.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    if digest != manifest.get("score_sha256"):
        raise ValueError("V3-Plus score publication hash mismatch")
    frame = pd.read_parquet(BytesIO(payload), columns=list(SCORE_COLUMNS))
    frame["signal_date"] = pd.to_datetime(frame["signal_date"], errors="raise")
    frame["stock_code"] = frame.stock_code.map(normalize_stock_code)
    # The research panel uses one stable key across the issuer's code change.
    before_rename = frame.stock_code.eq("sz.302132") & frame.signal_date.lt(pd.Timestamp("2025-02-17"))
    frame.loc[before_rename, "stock_code"] = "sz.300114"
    first = pd.Timestamp(manifest["first_signal_date"])
    last = pd.Timestamp(manifest["last_signal_date"])
    stop = pd.Timestamp(end) if end is not None else last
    if frame.empty or frame.signal_date.min() != first or frame.signal_date.max() != last:
        raise ValueError("V3-Plus score publication date coverage mismatch")
    if stop > last:
        raise ValueError(f"V3-Plus score publication ends at {last.date()}, before requested {stop.date()}")
    if (frame.signal_date.isna().any() or frame.duplicated(["signal_date", "stock_code"]).any()
            or frame.industry.isna().any()
            or not frame.stock_code.map(is_a_share_stock_code).all()
            or not np.isfinite(frame.score).all()
            or not frame.score.between(0, 1).all()):
        raise ValueError("Invalid V3-Plus score rows")

    model_rows = frame.loc[frame.score_raw.notna()]
    fit = pd.to_datetime(model_rows.trained_at, errors="raise")
    last_label = pd.to_datetime(model_rows.training_label_max_date, errors="raise")
    if (not np.isfinite(model_rows.score_raw).all() or not fit.le(model_rows.signal_date).all()
            or not last_label.lt(fit).all()):
        raise ValueError("Invalid V3-Plus training label availability")

    observations = frame.loc[frame.signal_date.between(pd.Timestamp(start), stop)].rename(
        columns={"signal_date": "trade_date"},
    ).copy()
    observations["source_fingerprint"] = digest
    frame = observations.rename(columns={"trade_date": "signal_date"}).sort_values(
        ["signal_date", "score", "stock_code"], ascending=[True, False, True],
    )
    industries = frame.groupby(["signal_date", "industry"])
    sizes = industries.stock_code.transform("size")
    seats = np.ceil(INDUSTRY_SELECTION_SHARE * sizes)
    exposure = sizes.div(frame.groupby("signal_date").stock_code.transform("size"))
    frame["score_raw"] = frame.score_raw.fillna(0.0)
    frame["rank_pct"] = industries.score.rank(pct=True)
    frame["target_weight"] = exposure.clip(upper=INDUSTRY_WEIGHT_LIMIT).div(seats).clip(upper=NAME_WEIGHT_LIMIT)
    frame["beta_tag"] = "csi300_equity"
    frame["alpha_tag"] = "v3_plus_clean28_20d_blend"
    selected = frame.loc[industries.cumcount().lt(seats)]
    return normalise_signals(
        selected, STRATEGY_ID, VERSION, HORIZON, "ml_rank",
        "local_artifact", path.name, entry_model="next_open",
    ), observations
