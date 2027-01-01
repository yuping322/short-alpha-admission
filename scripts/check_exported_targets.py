"""Cross-check installed, reviewed builder code against a pinned native SE export."""

import argparse
import hashlib
import json
from pathlib import Path

import pandas as pd

from short_alpha_admission_extensions.admitted_panel import EvaluationPanel
from short_alpha_admission_extensions.builder_handover import exported_specs


def compare(folder, market, weights, pin, sources=None):
    raw = (folder / "factor_provenance.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != pin:
        raise ValueError("Untrusted handover")
    record = json.loads(raw)
    provider = EvaluationPanel(
        market, pin=record["validation_market_sha256"], factor_id=record["factor_id"]
    )
    if record.get("production_checks") is True and sources is None:
        raise ValueError("Original approved feeds required for a production comparison")
    if sources is not None:
        provider.use_verified_feeds(sources, record["source_approval_sha256"])
    sid = "rsi_top8_" + record["factor_id"][4:20]
    card_path = folder / "docs/evidence/admissions" / f"{sid}.json"
    card = json.loads(card_path.read_bytes())
    if (
        card["logic_sha256"] != record["logic_sha256"]
        or card["strategy_card"]["benchmark"] != "CSI800"
        or card["strategy_card"]["factor_deps"][0]["factor_id"] != record["factor_id"]
    ):
        raise ValueError("Strategy identity mismatch")
    (spec,) = (s for s in exported_specs(folder) if s.strategy_id == sid)
    expected = pd.read_parquet(weights)[["date", "symbol", "weight"]]
    expected["date"] = pd.to_datetime(expected.date)
    expected = expected.sort_values(["date", "symbol"]).reset_index(drop=True)
    h = hashlib.sha256()
    for day, symbol, weight in expected.itertuples(index=False, name=None):
        h.update(f"{day:%Y-%m-%d}|{symbol}|{weight:.8f}\n".encode())
    if (
        h.hexdigest() != card["weights_sha256"]
        or expected.empty
        or spec.default_weight != 0
    ):
        raise ValueError("Wrong target file or nonzero deployment weight")
    anchor = card["upstream_passport"]["history_start"]
    signals, daily = spec.builder(folder, anchor, None, data_provider=provider)

    def targets(frame):
        code = frame.stock_code
        return (
            pd.DataFrame(
                {
                    "date": pd.to_datetime(frame.signal_date),
                    "symbol": code.str[3:] + "." + code.str[:2].str.upper(),
                    "weight": frame.target_weight,
                }
            )
            .sort_values(["date", "symbol"])
            .reset_index(drop=True)
        )

    actual = targets(signals)
    pd.testing.assert_frame_equal(expected, actual, check_dtype=False, check_exact=True)
    restart = daily.trade_date.iloc[len(daily) // 2]
    later, _ = spec.builder(folder, restart, None, data_provider=provider)
    pd.testing.assert_frame_equal(
        expected[expected.date >= restart].reset_index(drop=True),
        targets(later),
        check_dtype=False,
        check_exact=True,
    )
    return {
        "strategy_id": sid,
        "market_sha256": record["validation_market_sha256"],
        "weights_sha256": h.hexdigest(),
        "source_approval_sha256": provider.snapshot()["source_approval_sha256"],
        "matched_rows": len(expected),
        "restart": str(restart.date()),
        "daily": [
            {
                "date": str(row.trade_date.date()),
                "targets": int(row.n_names),
                "gross": float(row.gross_weight),
                "differences": 0,
            }
            for row in daily.itertuples()
        ],
        "eligible_for_promotion": False,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("folder", "market", "weights"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--pin", required=True)
    parser.add_argument("--sources", type=Path)
    print(json.dumps(compare(**vars(parser.parse_args())), indent=2))
