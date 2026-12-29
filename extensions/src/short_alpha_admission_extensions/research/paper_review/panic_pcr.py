"""Read-only signal comparison of the provider PCR and the 510050-only series."""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.infrastructure.files import (
    atomic_write_csv,
    atomic_write_json,
    sha256_file,
)

from ...data_sources.local_tushare import LocalTushareProvider
from ...strategies import sniper_panic_pcr_breadth as panic


class _PCR510050:
    """Keep the underlying explicit in an isolated, non-registered evaluation."""

    def __init__(self, provider, raw: pd.DataFrame):
        self.provider = provider
        if not {"option_symbol", "trade_date", "pcr_volume"}.issubset(raw):
            raise ValueError("raw option_symbol, trade_date and pcr_volume required")
        self.series = raw.loc[
            raw.option_symbol.astype(str).eq("510050"), ["trade_date", "pcr_volume"]
        ].copy()
        self.series["trade_date"] = pd.to_datetime(self.series.trade_date, errors="raise")
        if self.series.empty or self.series.trade_date.isna().any():
            raise ValueError("missing 510050 PCR series or session")
        if self.series.trade_date.duplicated().any():
            raise ValueError("duplicate 510050 PCR session")

    def read(self, dataset_id, request):
        if dataset_id != "option_pcr":
            return self.provider.read(dataset_id, request)
        return self.series.loc[
            self.series.trade_date.between(request.start, request.end)
        ].copy()

    def known_at(self, dataset_ids, dates):
        return self.provider.known_at(dataset_ids, dates)


def compare(provider, raw: pd.DataFrame, start: str, end: str):
    """Rebuild both arms with the same inputs apart from the PCR series."""
    if pd.Timestamp(start) > pd.Timestamp(end):
        raise ValueError("start after end")
    daily, signal_sets = [], []
    for arm, source in (("provider", provider), ("510050", _PCR510050(provider, raw))):
        signals, detail = panic.build_sniper_panic_pcr_breadth(
            Path.cwd(), start, end, data_provider=source,
        )
        if detail.empty or not {"trigger", "pcr_fallback", "breadth_count"}.issubset(detail):
            raise ValueError("requires a daily panic diagnosis for the requested period")
        if detail.pcr_fallback.all():
            raise ValueError(f"no usable {arm} PCR in evaluation window")
        if source is not provider:
            detail = detail.assign(pcr_source="option_symbol_510050")
        elif "pcr_source" not in detail:
            detail = detail.assign(pcr_source="option_pcr_underlying_unverified")
        daily.append(detail.set_index("trade_date", verify_integrity=True))
        signal_sets.append(signals.reindex(columns=[
            "signal_date", "stock_code", "target_weight", "score"
        ]).rename(columns={"target_weight": f"weight_{arm}", "score": f"score_{arm}"}))

    common = ["ret5", "breadth_count", "breadth20", "breadth_only"]
    pd.testing.assert_frame_equal(daily[0][common], daily[1][common], check_exact=True)
    paired = daily[0][common].copy()
    fields = [
        "pcr_source", "pcr_volume", "pcr_q90_lag60", "pcr_z60_lag",
        "pcr_reason", "pcr_weak", "trigger", "n_names",
    ]
    for suffix, frame in zip(("provider", "510050"), daily, strict=True):
        paired = paired.join(frame[fields].add_suffix("_" + suffix))
    paired["both_available"] = ~(daily[0].pcr_fallback | daily[1].pcr_fallback)
    paired["different_trigger"] = paired.trigger_provider.ne(paired.trigger_510050)
    if not paired.both_available.any():
        raise ValueError("no comparable PCR sessions")
    raw_counts = raw.option_symbol.groupby(pd.to_datetime(raw.trade_date)).nunique()
    paired["raw_symbol_count"] = raw_counts.reindex(paired.index, fill_value=0)
    keys = ["signal_date", "stock_code"]
    changes = signal_sets[0].merge(
        signal_sets[1], on=keys, how="outer", validate="1:1", indicator="membership",
    )
    changes["membership"] = changes.membership.cat.rename_categories(
        {"left_only": "provider_only", "right_only": "510050_only"}
    )
    overlap = changes.membership.eq("both")
    unpaired = changes.loc[~overlap, "signal_date"]
    if not unpaired.isin(paired.index[paired.different_trigger]).all():
        raise ValueError("selection changed without a change in PCR trigger")
    for field in ("weight", "score"):
        np.testing.assert_allclose(
            changes.loc[overlap, f"{field}_provider"].astype(float),
            changes.loc[overlap, f"{field}_510050"].astype(float),
            atol=1e-12, rtol=0, equal_nan=False,
        )
    return paired.reset_index(), changes.sort_values(keys, ignore_index=True)


def run(root: Path, start: str, end: str, output: Path) -> None:
    if output.exists():
        raise FileExistsError(output)
    provider = LocalTushareProvider(root)
    source = provider.data_root / "cross_asset" / "option_pcr.parquet"
    digest = sha256_file(source)
    raw = pd.read_parquet(source)
    daily, signals = compare(provider, raw, start, end)
    if sha256_file(source) != digest:
        raise ValueError("PCR input changed during comparison")
    output.mkdir(parents=True, exist_ok=False)
    atomic_write_csv(daily, output / "panic_sessions.csv")
    atomic_write_csv(signals, output / "panic_signals.csv")
    atomic_write_json(output / "summary.json", {
        "scope": "signal_diagnostic_only",
        "start": start, "end": end,
        "pcr_sha256": digest,
        "builder_sha256": sha256_file(Path(panic.__file__)),
        "session_count": len(daily),
        "multi_symbol_sessions": int(daily.raw_symbol_count.gt(1).sum()),
        "comparable_sessions": int(daily.both_available.sum()),
        "comparable_trigger_changes": int((daily.different_trigger & daily.both_available).sum()),
        "provider_signals": int(daily.n_names_provider.sum()),
        "510050_signals": int(daily.n_names_510050.sum()),
        "session_sha256": sha256_file(output / "panic_sessions.csv"),
        "signal_sha256": sha256_file(output / "panic_signals.csv"),
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    run(args.root, args.start, args.end, args.output)
