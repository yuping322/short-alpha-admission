"""Read a pinned evaluation panel, independently of the strategy's research environment."""

import json
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import numpy as np
import pandas as pd

from short_alpha_admission.data import normalize_stock_code
from short_alpha_admission.infrastructure.dates import normalize_trade_date_series
from short_alpha_admission.market_data.contracts import contract_for, validate_contract

KEY = ["trade_date", "stock_code"]
LEVEL = "industry_l1_pit"
FACTOR = "admitted_factor_pit"


def _timestamps(frame):
    known = pd.to_datetime(frame.known_at, errors="raise")
    if known.dt.tz is None or known.isna().any():
        raise ValueError("Missing zoned feed time")
    known = known.dt.tz_convert("Asia/Shanghai")
    if (
        known
        > frame.trade_date.dt.tz_localize("Asia/Shanghai") + pd.Timedelta(hours=20)
    ).any():
        raise ValueError("Late PIT feed")
    return known


def assemble(panel, feeds, strategy):
    if len(strategy.factor_deps) != 1 or set(feeds) != {LEVEL, FACTOR}:
        raise ValueError("Expected level one and a single admitted factor")
    fid = strategy.factor_deps[0].factor_id
    base = panel.copy()
    base["trade_date"] = base.date
    base["stock_code"] = base.stock_code.map(normalize_stock_code)
    validate_contract(base, contract_for("stock_daily"), "stock_daily")
    keys = pd.MultiIndex.from_frame(base[KEY])
    for name, src in feeds.items():
        data = src.copy()
        data["stock_code"] = data.stock_code.map(normalize_stock_code)
        data["trade_date"] = normalize_trade_date_series(data.trade_date)
        validate_contract(data, contract_for(name), name)
        _timestamps(data)
        if name == FACTOR and not data.factor_id.eq(fid).fillna(False).all():
            raise ValueError("Wrong factor identity")
        aligned = data.set_index(KEY, verify_integrity=True)
        if len(aligned) != len(keys) or not keys.isin(aligned.index).all():
            raise ValueError("PIT feed does not cover the exact market keys")
        aligned = aligned.reindex(keys)
        if name == LEVEL:
            base["industry"] = aligned.industry_l1.to_numpy()
        else:
            if aligned.eligible.dtype.kind != "b" or aligned.eligible.isna().any():
                raise ValueError("Invalid eligibility")
            base["eligible"] = aligned.eligible.to_numpy()
            base[fid] = pd.to_numeric(aligned.factor_value, errors="raise").to_numpy(
                dtype=float
            )
            base["adj_scale"] = pd.to_numeric(
                aligned.adj_scale, errors="raise"
            ).to_numpy(dtype=float)
    if (
        base.industry.isna().any()
        or base.industry.astype(str).str.strip().eq("").any()
        or not np.isfinite(base[["adj_scale", "close", "amount_cny"]]).all().all()
        or (base[["adj_scale", "close"]] <= 0).any().any()
        or (base.amount_cny < 0).any()
        or np.isinf(base[fid]).any()
    ):
        raise ValueError("Invalid PIT market values")
    base["close"] = base.close * base.adj_scale
    base["amount"] = base.amount_cny
    return base


class EvaluationPanel:
    """Isolated replay only. The pin and factor identity come from reviewed provenance."""

    provider_id = "pinned_evaluation_panel"
    api_version = "1.0"

    def __init__(self, path: Path, *, pin: str, factor_id: str):
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != pin:
            raise ValueError("Changed evaluation market")
        frame = pd.read_parquet(BytesIO(raw))
        if (
            frame.empty
            or not frame.symbol.str.fullmatch(r"\d{6}\.(SH|SZ|BJ)").fillna(False).all()
        ):
            raise ValueError("Invalid evaluation market")
        frame["trade_date"] = normalize_trade_date_series(frame.date)
        frame["stock_code"] = frame.symbol.map(normalize_stock_code)
        frame["known_at"] = _timestamps(frame)
        if not np.allclose(
            frame.close, frame.raw_close * frame.adj_scale, rtol=1e-12, atol=0
        ):
            raise ValueError("Mixed adjustment bases")
        if len(frame) != frame.trade_date.nunique() * frame.stock_code.nunique():
            raise ValueError("Incomplete evaluation grid")
        shared = frame[[*KEY, "known_at"]]
        self._feeds = {
            "stock_daily": shared.assign(
                open=frame.open / frame.adj_scale,
                high=frame.raw_high,
                low=frame.raw_low,
                close=frame.raw_close,
                volume_shares=frame.volume,
                amount_cny=frame.amount,
                vwap=frame.vwap / frame.adj_scale,
            ),
            LEVEL: shared.assign(industry_l1=frame.industry),
            FACTOR: shared.assign(
                factor_id=factor_id,
                factor_value=frame[factor_id],
                eligible=frame.eligible,
                adj_scale=frame.adj_scale,
            ),
        }
        for name, data in self._feeds.items():
            validate_contract(data, contract_for(name), name)
        self._times = shared.groupby("trade_date").known_at.max()
        self._pin, self._factor = pin, factor_id

    def use_verified_feeds(self, folder: Path, approval_pin: str):
        """Replace derived columns only after independent source and market parity checks."""
        raw = (folder / "approval.json").read_bytes()
        if sha256(raw).hexdigest() != approval_pin:
            raise ValueError("Wrong source approval")
        proof = json.loads(raw)
        if (
            proof.get("schema") != "se-source-approval/v1"
            or proof.get("approved") is not True
            or proof.get("factor_id") != self._factor
            or proof["files"].get("market") != self._pin
            or not self._feeds.keys() <= set(proof["feeds"])
        ):
            raise ValueError("Incomplete approved stock feeds")
        feeds = {}
        stamps = []
        for name, expected in self._feeds.items():
            source = (folder / (name + ".parquet")).read_bytes()
            if sha256(source).hexdigest() != proof["files"][name]:
                raise ValueError("Changed source: " + name)
            data = pd.read_parquet(BytesIO(source))
            validate_contract(data, contract_for(name), name)
            data["stock_code"] = data.stock_code.map(normalize_stock_code)
            data["trade_date"] = normalize_trade_date_series(data.trade_date)
            if "known_at" not in data:
                raise ValueError("Missing source time: " + name)
            data["known_at"] = _timestamps(data)
            actual = data.set_index(KEY, verify_integrity=True).sort_index()
            want = expected.set_index(KEY, verify_integrity=True).sort_index()
            if not actual.index.equals(want.index):
                raise ValueError("Wrong production keys: " + name)
            if name == FACTOR and (
                data.eligible.dtype.kind != "b" or data.eligible.isna().any()
            ):
                raise ValueError("Invalid factor eligibility")
            for col in want.columns.drop("known_at"):
                if col in ("eligible", "industry_l1", "factor_id"):
                    same = actual[col].eq(want[col]).fillna(False).all()
                else:
                    left = actual[col].to_numpy(dtype=float)
                    right = want[col].to_numpy(dtype=float)
                    same = not np.isinf(left).any() and np.allclose(
                        left,
                        right,
                        rtol=1e-12,
                        atol=0,
                        equal_nan=(col == "factor_value"),
                    )
                if not same:
                    raise ValueError(f"Production feed differs from SE: {name}.{col}")
            feeds[name] = data
            stamps.append(data.groupby("trade_date").known_at.max())
        self._feeds = feeds
        self._times = pd.concat(stamps, axis=1).max(axis=1)
        self._source_pin = approval_pin
        return self

    def read(self, dataset_id, request):
        data = self._feeds[dataset_id]
        if request.start is not None:
            data = data[data.trade_date >= pd.Timestamp(request.start)]
        if request.end is not None:
            data = data[data.trade_date <= pd.Timestamp(request.end)]
        if request.stock_codes:
            data = data[data.stock_code.isin(request.stock_codes)]
        return (data[list(request.columns)] if request.columns else data).copy()

    def known_at(self, dataset_ids, dates):
        if not set(dataset_ids) <= self._feeds.keys():
            raise ValueError("Unknown PIT dataset")
        return pd.to_datetime(dates).map(self._times)

    def snapshot(self):
        return {
            "market_sha256": self._pin,
            "factor_id": self._factor,
            "research_only": True,
            "source_approval_sha256": getattr(self, "_source_pin", None),
        }
