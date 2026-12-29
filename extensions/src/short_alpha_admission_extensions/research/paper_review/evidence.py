"""Read-only ingestion of a paper book or its release tarball."""

from __future__ import annotations

import hashlib
import io
import json
import re
import tarfile
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from short_alpha_admission.infrastructure.dates import SHANGHAI_TZ as TZ

TREND = "right_trend_quality_mom_20d_v1"
REPAIR = "structure_repair_buf_v1"
PANIC = "sniper_panic_pcr_breadth_v1"
FILES = (
    "planned_orders",
    "netted_orders",
    "fills",
    "holdings",
    "portfolio_daily_pnl",
    "daily_pnl",
)
PATTERN = re.compile(r"(?:^|/)sessions/trade_date=(\d{4}-\d{2}-\d{2})/([^/]+)$")

# Order-model pre-open cutoffs in Asia/Shanghai local time (per SSE/SZSE rules & B04):
# - next_open: opening call auction ends at 09:25:00; 09:25:00..09:29:59 is late.
# - next_vwap: full-day VWAP requires an executable instruction strictly before 09:30:00.
# - intraday / c2: requires pre-close (< 15:00:00) and post-ready minute-bar verification.
ORDER_MODEL_PREOPEN_CUTOFFS = {
    "next_open": pd.Timedelta(hours=9, minutes=25),
    "next_vwap": pd.Timedelta(hours=9, minutes=30),
    "intraday": pd.Timedelta(hours=9, minutes=30),
    "c2": pd.Timedelta(hours=9, minutes=30),
}


def local(value):
    ts = pd.Timestamp(value)
    if pd.isna(ts) or ts.tzinfo is None:
        raise ValueError(f"explicit timezone required: {value}")
    return ts.tz_convert(TZ)


def phase_for_order_model(value, entry, entry_model: str = "next_vwap"):
    """Classify timestamp relative to the planned execution session and order model."""
    if value is None or pd.isna(value) or pd.isna(entry):
        return "unknown"
    model = str(entry_model or "next_vwap").strip().lower()
    if model not in ORDER_MODEL_PREOPEN_CUTOFFS:
        raise ValueError(f"unsupported order model for timing check: {entry_model}")
    start = pd.Timestamp(entry).normalize().tz_localize(TZ)
    ts = local(value)
    cutoff = ORDER_MODEL_PREOPEN_CUTOFFS[model]
    if ts < start + cutoff:
        return "before_open"
    if model == "next_open" and ts < start + pd.Timedelta(hours=9, minutes=30):
        return "after_open_auction_cutoff"
    if ts < start + pd.Timedelta(hours=15):
        return "intraday"
    return "after_close"


def is_preopen_eligible(value, entry, entry_model: str = "next_vwap") -> bool:
    return phase_for_order_model(value, entry, entry_model) == "before_open"


def phase(value, entry):
    return phase_for_order_model(value, entry, "next_vwap")


@dataclass
class Session:
    meta: dict
    digest: str
    orders: pd.DataFrame
    net: pd.DataFrame
    fills: pd.DataFrame
    holdings: pd.DataFrame
    nav: pd.DataFrame
    attribution: pd.DataFrame
    visible: pd.Timestamp | None = None
    source: str = ""
    scope: str = ""
    artifact_sha256: str = ""

    @property
    def timing_gate(self):
        """Necessary timing conditions only. No strategy approval is inferred."""
        if (
            self.meta.get("book_kind") == "REHEARSAL"
            or self.meta.get("evidence_class") == "rehearsal"
        ):
            return "rehearsal"
        if (
            self.created.date() != self.day.date()
            or self.meta.get("evidence_class") == "historical_catchup"
        ):
            return "catchup"
        if (
            self.meta.get("book_kind") != "FORWARD"
            or self.meta.get("evidence_class") != "same_day_forward"
        ):
            return "unclassified"
        if (
            not self.artifact_sha256
            or self.scope != "full"
            or self.ready is None
            or pd.isna(self.planned)
        ):
            return "unverified"
        if phase(self.ready, self.planned) != "before_open":
            return "late"
        return "timing_only"

    @property
    def day(self):
        return pd.Timestamp(self.meta["trade_date"])

    @property
    def book(self):
        return self.meta["run_id"]

    @property
    def netted(self):
        return self.meta.get("account_execution") == "netted_shares_v1"

    @property
    def entry_model(self):
        cfg = self.meta.get("resolved_config") or {}
        primary = cfg.get("primary_scenario")
        for sc in cfg.get("scenarios") or []:
            if sc.get("scenario_id") == primary and sc.get("entry_model"):
                return str(sc["entry_model"])
        if not self.orders.empty and "entry_model" in self.orders.columns:
            vals = self.orders["entry_model"].dropna().astype(str).unique().tolist()
            if len(vals) == 1:
                return vals[0]
        return "next_vwap"

    @property
    def created(self):
        return local(self.meta["created_at"])

    @property
    def planned(self):
        frames = [f for f in (self.net, self.orders) if not f.empty]
        dates = {pd.Timestamp(t) for f in frames for t in f["planned_entry_date"]}
        if not dates:
            return pd.NaT
        if len(dates) != 1 or not next(iter(dates)) > self.day:
            raise ValueError("ambiguous planned entry")
        return next(iter(dates))

    def latest(self, column):
        if self.orders.empty:
            return None
        if column not in self.orders or self.orders[column].isna().any():
            return None
        return max(map(local, self.orders[column]))

    @property
    def ready(self):
        # A later observation is a conservative bound, never backdate to creation.
        if self.visible is None:
            return None
        times = [self.latest(k) for k in ("known_at", "decision_at")]
        if not self.orders.empty and None in times:
            return None
        return max(t for t in (self.visible, self.created, *times) if t is not None)

    def identity(self):
        return dict(
            book=self.book, signal_date=self.meta["trade_date"], plan_sha256=self.digest
        )

    def evidence(self):
        model = self.entry_model
        return dict(
            **self.identity(),
            netted=self.netted,
            entry_model=model,
            created_at=self.created,
            known_at=self.latest("known_at"),
            decision_at=self.latest("decision_at"),
            visible_at=self.visible,
            source=self.source,
            timing_gate=self.timing_gate,
            artifact_sha256=self.artifact_sha256,
            book_kind=self.meta.get("book_kind"),
            scope=self.scope,
            ready_at=self.ready,
            planned_entry=self.planned,
            created_phase=phase(self.created, self.planned),
            verified_phase=phase(self.ready, self.planned),
            created_order_phase=phase_for_order_model(self.created, self.planned, model),
            verified_order_phase=phase_for_order_model(self.ready, self.planned, model),
            intent_count=len(self.orders),
            **{
                k: self.meta.get(k)
                for k in (
                    "code_revision",
                    "config_sha256",
                    "data_release_id",
                    "evidence_class",
                )
            },
        )


def _parts(path):
    wanted = {"manifest.json", *(f"{name}.parquet" for name in FILES)}
    if path.is_dir():
        for p in sorted(path.glob("sessions/trade_date=*/*")):
            if p.name in wanted:
                yield p.as_posix(), p.read_bytes()
    else:
        # No filesystem extraction from a release.
        with tarfile.open(path, "r:*") as archive:
            for item in archive:
                if (
                    item.isfile()
                    and Path(item.name).name in wanted
                    and PATTERN.search(item.name)
                ):
                    yield item.name, archive.extractfile(item).read()


def read_book(path: Path, receipts=(), *, artifact_only=False):
    groups = {}
    for name, blob in _parts(path):
        match = PATTERN.search(name)
        if not match:
            continue
        day, key = match.groups()
        files = groups.setdefault(day, {})
        if key in files:
            raise ValueError(f"duplicate {name}")
        files[key] = blob
    sessions = []
    for day, files in sorted(groups.items()):
        raw = files["manifest.json"]
        m = json.loads(raw)
        if m["trade_date"] != day or m["status"] != "COMPLETE":
            raise ValueError(f"incomplete session {day}")
        frames = []
        for key in FILES:
            filename = key + ".parquet"
            blob = files[filename]
            if hashlib.sha256(blob).hexdigest() != m["artifacts"][filename]:
                raise ValueError(f"artifact digest mismatch {filename} {day}")
            frames.append(pd.read_parquet(io.BytesIO(blob)))
        # The manifest binds the exact bytes of both plans and all runtime versions.
        s = Session(m, hashlib.sha256(raw).hexdigest(), *frames)
        for row in receipts:
            if any(row.get(k) != v for k, v in s.identity().items()):
                continue
            # Consume the receipts exported by github.verify, which checks archive bytes.
            artifact = (
                re.fullmatch(
                    r"https://github[.]com/yuping322/short-alpha-admission/actions/runs/[0-9]+/artifacts/[0-9]+",
                    str(row.get("source")),
                )
                and re.fullmatch(
                    r"sha256:[0-9a-f]{64}", str(row.get("artifact_sha256"))
                )
                and (
                    row.get("scope") == "full"
                    or (
                        row.get("scope") == "net_with_allocation_digest"
                        and s.book == "live_low_turnover_50w_v0139"
                    )
                )
            )
            if artifact_only and not artifact:
                continue
            seen = local(row["visible_at"])
            if seen < s.created or not str(row.get("source") or "").strip():
                raise ValueError(f"invalid receipt {day}")
            if s.visible is None or seen < s.visible:
                s.visible, s.source = seen, row["source"]
                s.artifact_sha256 = row["artifact_sha256"] if artifact else ""
                s.scope = row.get("scope", "observation")
        sessions.append(s)
    if len({(s.book, s.netted) for s in sessions}) != 1:
        raise ValueError(f"empty or mixed paper book {path}")
    return sessions


def reconcile(s, previous):
    if not s.netted:
        return
    if len(s.nav) != 1 or pd.Timestamp(s.nav.iloc[0].trade_date) != s.day:
        raise ValueError("missing account snapshot")
    x = s.nav.iloc[0]
    market = (
        0
        if s.holdings.empty
        else (s.holdings.shares * s.holdings.mark_price).sum(skipna=False)
    )

    def check(a, b):
        if not abs(a - b) <= 0.01:
            raise ValueError(f"ledger mismatch {s.book} {s.day}: {a} vs {b}")

    check(x.cash_cny + market, x.equity_cny)
    check(x.opening_equity_cny * (1 + x.net_return), x.equity_cny)
    if previous:
        check(previous.nav.iloc[0].equity_cny, x.opening_equity_cny)
    for action, notional in [
        ("BUY", x.buy_notional_cny),
        ("SELL", x.sell_notional_cny),
    ]:
        check(
            0
            if s.fills.empty
            else s.fills.loc[s.fills.action == action, "filled_notional"].sum(
                skipna=False
            ),
            notional,
        )
    check(0 if s.fills.empty else s.fills.fee_cny.sum(skipna=False), x.fees_cny)
