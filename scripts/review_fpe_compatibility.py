"""Exercise the SAA consumer on a real, version-pinned FPE demo run.

    python -m scripts.review_fpe_compatibility RUN_DIR [--timed-bundle OTHER_RUN_DIR]

RUN_DIR contains output/{portfolio_release,optimizer_receipt}.json and
request/resolved_run_spec.yaml. The default decision is the recorded FPE 9967837
budget demo. Use --expected-decision only with an independently recorded digest
for another build of that demo. No optimizer code, account or approval is needed.
A successful regression is never permission to run the demo strategies.
"""

from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from short_alpha_admission.contracts.portfolio_release import (
    apply_strategy_budget_release,
    load_portfolio_approval,
    load_portfolio_release,
)
from short_alpha_admission.infrastructure.files import atomic_write_text, sha256_file
from short_alpha_admission.plugins.configs import run_config

ROOT = Path(__file__).resolve().parents[1]
DEMO_DECISION = "c8f7596b079d644efa65bb28b6235a88c20d2e2ec360638c68c826f6a080f2ce"
RELEASE = "output/portfolio_release.json"
RECEIPT = "output/optimizer_receipt.json"
SPEC = "request/resolved_run_spec.yaml"


def _reject(checks, name, expected, operation):
    try:
        operation()
    except ValueError as exc:
        if expected not in str(exc):
            raise RuntimeError(f"{name}: unexpected reason: {exc}") from exc
        checks[name] = expected
        return
    raise RuntimeError(f"{name}: invalid input was accepted")


def review(bundle: Path, *, expected_decision=DEMO_DECISION, timed_bundle: Path | None = None):
    original = {name: (bundle / name).read_bytes() for name in (RELEASE, RECEIPT, SPEC)}
    baseline = load_portfolio_release(bundle / RELEASE, verify_decision_sha=True)
    if baseline.decision_sha256 != expected_decision:
        raise ValueError("demo decision differs from independent pin")
    if "optimizer_receipt_sha256" not in baseline.raw:
        raise ValueError("expected an FPE release with a receipt")
    prior = (date.fromisoformat(baseline.valid_from) - timedelta(days=1)).isoformat()
    checks = {}
    roster = run_config("unified_portfolio_v1", project_root=ROOT)
    _reject(checks, "demo_names", "outside the SAA roster",
            lambda: apply_strategy_budget_release(roster, baseline))
    _reject(checks, "too_early", "not valid on",
            lambda: load_portfolio_release(bundle / RELEASE, as_of=prior, verify_decision_sha=True))

    # Change one variable per copy. Write only regular files under our temporary
    # directory, even if a published source file was a symlink.
    with TemporaryDirectory(prefix="saa-fpe-review-") as temp:
        staging = Path(temp)

        def trial(name, reason, target, replacement):
            root = staging / name
            for filename, blob in original.items():
                if filename == target:
                    if replacement is None:
                        continue
                    blob = json.dumps(replacement, allow_nan=False).encode()
                dest = root / filename
                dest.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_text(dest, blob.decode("utf-8"))
            _reject(checks, name, reason,
                    lambda: load_portfolio_release(root / RELEASE, verify_decision_sha=True))

        changed = json.loads(original[RELEASE])
        selected = [r for r in changed["allocations"] if r["selected"]]
        if len(selected) < 2 or selected[0]["allocation"] <= 0.01:
            raise ValueError("expected two funded demo strategies for a 1% transfer")
        selected[0]["allocation"] -= 0.01
        selected[1]["allocation"] += 0.01
        trial("weight_swap", "canonical payload", RELEASE, changed)
        changed = json.loads(original[RELEASE])
        changed["allocations"][0]["version"] += ".changed"
        trial("version", "canonical payload", RELEASE, changed)
        trial("decision_level", "requires a STRATEGY_BUDGET", RELEASE,
              dict(baseline.raw, decision_level="STOCK_TARGET"))
        receipt = json.loads(original[RECEIPT])
        trial("receipt", "receipt does not match", RECEIPT, dict(receipt, seed=receipt["seed"] + 1))
        trial("missing_receipt", "requires the optimizer receipt", RECEIPT, None)
        trial("missing_spec", "requires the optimizer receipt", SPEC, None)
        spec = yaml.safe_load(original[SPEC])
        trial("spec_seed", "resolved run spec does not match", SPEC, dict(spec, seed=spec["seed"] + 1))
        for suffix, time in (("local", "14:25:00+08:00"), ("utc", "06:25:00Z"),
                             ("plus_second", "14:25:01+08:00")):
            trial(f"unbound_until_{suffix}", "does not bind valid_until", RELEASE,
                  dict(baseline.raw, valid_until=f"{baseline.valid_from}T{time}"))
        _reject(checks, "missing_approval", "cannot read Portfolio Release approval",
                lambda: load_portfolio_approval(staging / "absent.json", baseline))

    if timed_bundle is not None:
        _reject(checks, "native_timed_release", "does not bind valid_until",
                lambda: load_portfolio_release(timed_bundle / RELEASE, verify_decision_sha=True))
    if any((bundle / name).read_bytes() != blob for name, blob in original.items()):
        raise RuntimeError("source bundle changed during review")
    return {
        "scope": "demo_consumer_regression_only",
        "decision_sha256": baseline.decision_sha256,
        "files_sha256": {name: sha256_file(bundle / name) for name in original},
        "native_timed_release_sha256": sha256_file(timed_bundle / RELEASE) if timed_bundle else None,
        "rejections": checks,
        "approved_for_execution": False,
        "not_verified": ["approver_identity", "approval_expiry", "revocation_registry",
                         "strategy_passports", "strategy_card_binding"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--timed-bundle", type=Path)
    parser.add_argument("--expected-decision", default=DEMO_DECISION)
    args = parser.parse_args()
    print(json.dumps(review(args.bundle, expected_decision=args.expected_decision,
                            timed_bundle=args.timed_bundle), indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
