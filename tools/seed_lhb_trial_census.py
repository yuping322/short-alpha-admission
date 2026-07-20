"""
Seed trial census for all LHB strategy cards.

This script:
1. Loads all LHB strategies from the registry
2. Runs each builder over 2024-01-01 to 2026-07-14
3. Generates trial census from the signal frames
4. Outputs census CSVs to output/trial_census/
5. Updates strategy card YAML files: trial_census_status: missing → populated
"""

import argparse
import sys
from pathlib import Path

import pandas as pd
import yaml

# ── Path setup ──────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parents[1]
ROOT = PROJECT_ROOT
SRC = PROJECT_ROOT / "src"
sys.path.insert(0, str(SRC))

from short_alpha_admission.cards import load_card
from short_alpha_admission.market_data.local_tushare import LocalTushareProvider
from short_alpha_admission.registry import resolve_registry
from short_alpha_admission.trial_census import produce_trial_census_report

START = "2024-01-01"
END = "2026-07-14"

# All LHB strategy IDs (excluding lhb_research which has reference_only status)
LHB_IDS = [
    "lhb_overlay", "lhb_enhancement", "lhb_overlay_variants",
    "lhb_inst_buy_top30", "lhb_inst_buy_neglect_hi",
    "lhb_inst_buy_neglect_hi_variants", "lhb_best_reasons_neglect_hi",
    "lhb_union", "lhb_net_buy_pos_neglect_hi", "lhb_gap_controlled_5pct",
    "lhb_inst_buy_pos", "lhb_net_buy_ratio_10", "lhb_enhancement_variants",
    "lhb_s_grade_neglect_hi", "lhb_s_grade",
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write-cards",
        action="store_true",
        help="persist newly calculated trial-census status back to strategy cards",
    )
    args = parser.parse_args(argv)
    print("=" * 60)
    print("LHB Trial Census Seeder")
    print("=" * 60)

    # ── 1. Resolve registry ──
    print(f"\nResolver registry for {len(LHB_IDS)} LHB strategies ...")
    specs = resolve_registry(PROJECT_ROOT, LHB_IDS)
    print(f"  → {len(specs)} specs resolved")

    # ── 2. Load cards ──
    cards = [load_card(spec.card_path) for spec in specs]
    print(f"  → {len(cards)} cards loaded")

    # ── 3. Create data provider ──
    provider = LocalTushareProvider(ROOT)
    # Quick sanity check
    lhb_dir = ROOT / "data" / "tushare" / "lhb_detail"
    parquet_files = sorted(lhb_dir.glob("*.parquet")) if lhb_dir.exists() else []
    print(f"  → LHB parquet files: {len(parquet_files)} ({parquet_files[0].name if parquet_files else 'NONE'})")

    # ── 4. Build signals for each strategy ──
    print(f"\n{'─' * 60}")
    print("Building signals ...")
    signal_frames: dict[str, pd.DataFrame] = {}
    success_count = 0
    empty_count = 0
    fail_count = 0

    for spec in specs:
        sid = spec.strategy_id
        try:
            signals, _ = spec.builder(ROOT, START, END, data_provider=provider)
            if signals is not None and not signals.empty:
                signal_frames[sid] = signals
                n_sigs = len(signals)
                n_dates = signals["signal_date"].nunique() if "signal_date" in signals.columns else 0
                n_stocks = signals["stock_code"].nunique() if "stock_code" in signals.columns else 0
                print(f"  ✅ {sid:35s}  {n_sigs:5d} signals  {n_dates:3d} dates  {n_stocks:3d} stocks")
                success_count += 1
            else:
                print(f"  ⚠️  {sid:35s}  empty signals")
                empty_count += 1
        except Exception as exc:
            print(f"  ❌ {sid:35s}  {type(exc).__name__}: {exc}")
            fail_count += 1

    print(f"\n  Summary: {success_count} success, {empty_count} empty, {fail_count} failed")

    # ── 5. Produce trial census ──
    print(f"\n{'─' * 60}")
    print("Producing trial census report ...")
    trial_report = produce_trial_census_report(cards, signal_frames=signal_frames)

    census = trial_report["census"]
    signal_detail = trial_report["signal_detail"]
    outcomes = trial_report["outcomes"]

    print(f"  → census: {len(census)} rows")
    print(f"  → signal_detail: {len(signal_detail)} rows")
    print(f"  → outcomes: {len(outcomes)} rows")
    if not census.empty:
        print("\n  Census summary:")
        print(f"  {'strategy_id':35s} {'status':12s} {'selection_count':s}")
        print(f"  {'─' * 60}")
        for _, row in census.iterrows():
            print(f"  {row['strategy_id']:35s} {str(row.get('trial_census_status', '???')):12s} {str(row.get('selection_count', '?')):s}")

    # ── 6. Output CSVs ──
    output_dir = PROJECT_ROOT / "var" / "trial_census"
    output_dir.mkdir(parents=True, exist_ok=True)

    census.to_csv(output_dir / "trial_census_board.csv", index=False)
    if not signal_detail.empty:
        signal_detail.to_csv(output_dir / "trial_census_signal_detail.csv", index=False)
    if not outcomes.empty:
        outcomes.to_csv(output_dir / "trial_census_signal_outcomes.csv", index=False)

    print(f"\n  CSV files saved to {output_dir}")

    # ── 7. Update YAML card files ──
    print(f"\n{'─' * 60}")
    print("Updating strategy card YAML files ...")
    updated_count = 0
    for _, row in census.iterrows():
        sid = row["strategy_id"]
        status = row.get("trial_census_status", "")
        if status != "populated":
            continue
        # Find the card path
        matching_specs = [s for s in specs if s.strategy_id == sid]
        if not matching_specs:
            print(f"  ⚠️  no spec for {sid}")
            continue
        card_path = matching_specs[0].card_path
        # Read current YAML
        raw = yaml.safe_load(card_path.read_text(encoding="utf-8"))
        if raw and "evidence" in raw:
            old_status = raw["evidence"].get("trial_census_status", "?")
            if old_status == "populated":
                print(f"  ✓ {sid:35s}  already populated")
                continue
            if not args.write_cards:
                print(f"  · {sid:35s}  {old_status} → populated (dry run; pass --write-cards to persist)")
                continue
            raw["evidence"]["trial_census_status"] = "populated"
            card_path.write_text(
                yaml.dump(raw, default_flow_style=False, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
            print(f"  📝 {sid:35s}  {old_status} → populated")
            updated_count += 1

    print(f"\n  Updated {updated_count} card files")

    # ── 8. Summary ──
    print(f"\n{'=' * 60}")
    print(f"Done. {success_count} strategies seeded, {updated_count} cards updated.")
    print(f"{'=' * 60}")


if __name__ == "__main__":
    raise SystemExit(main())
