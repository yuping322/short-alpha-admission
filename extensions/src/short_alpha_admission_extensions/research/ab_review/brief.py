"""Public, aggregate-only A/B reports. There is no path from here to an order or an approval."""

from __future__ import annotations

from datetime import date, timedelta
import json
import math
from pathlib import Path
import re

import pandas as pd

from short_alpha_admission.infrastructure.files import (
    atomic_write_json,
    atomic_write_text,
)
from ..paper_review.evidence import TREND, PANIC
from .gates import digest, fingerprint

METHOD = "ab-1"
CLOCKS = {
    "no_buy": "无买入计划",
    "timing_only": "及时",
    "late": "迟到",
    "unverified": "时间缺失",
    "incomplete_identity": "版本不全",
    "missing_full_artifact": "凭证不全",
}
NAMES = {
    "live_pure_equity_v0140": "40",
    "live_pure_equity_v0142": "42",
    "live_ortho_hybrid_v0141": "41-B",
    "live_ortho_hybrid_v0143": "43-B",
    "live_attack_v0100": "ATK 1",
    "live_attack_v0201": "ATK 2.01",
    "live_low_turnover_50w_v0139": "39",
    "live_low_turnover_v1_rehearsal": "38",
    **{f"live_spear_v0{i}00": f"Spear {i}" for i in (1, 2, 3)},
}


def label(value):
    if not re.fullmatch("[a-zA-Z0-9_.-]{1,100}", value):
        raise ValueError("unexpected identifier")
    return NAMES.get(value, value)


def daily(base, result):
    books = result["books"]
    rows = [v for v in books.values() if v["netted"]]
    if not rows:
        raise ValueError("no netted ledgers")
    for book, row in books.items():
        label(book)
        if not re.fullmatch("[a-f0-9]{40}", row["revision"]):
            raise ValueError("invalid revision")
    metrics = {
        k: sum(r[k] for r in rows)
        for k in ("buys", "sells", "rejected", "pending", "errors")
    }
    metrics.update(
        blocked=sum(r["clock"] not in ("no_buy", "timing_only") for r in rows),
        restricted=sum(b["restricted"] for b in books.values()),
        trace=result["trace"],
    )
    return dict(
        base,
        **result,
        metrics=metrics,
        status="partial"
        if result["collection_issues"] or metrics["errors"]
        else "complete",
    )


def _read(out, name):
    path = out / (name + ".csv")
    return pd.read_csv(path) if path.exists() else pd.DataFrame()


def _pp(n):
    if not math.isfinite(n):
        raise ValueError("non-finite return")
    return round(100 * n, 5)


def paired_followup(frame, book, prior_book, prior_effect, cut):
    """Freeze prior paired history before examining any subsequent sessions."""
    g = frame.sort_values("trade_date")
    if (
        g.empty
        or not g.trade_date.is_unique
        or g[["net", "control_net"]].isna().any().any()
    ):
        raise ValueError("incomplete paired observations")

    def signature(t):
        return fingerprint(
            [
                [r.trade_date, round(r.net, 12), round(r.control_net, 12)]
                for r in t.itertuples()
            ]
        )

    result = {"path": signature(g)}
    if not prior_effect or not prior_book:
        return result
    if any(book[k] != prior_book[k] for k in ("revision", "policy")):
        return dict(result, stop="version")
    if signature(g[g.trade_date <= cut]) != prior_effect.get("path"):
        return dict(result, stop="history")
    new = g[g.trade_date > cut]
    if new.empty:
        return result
    return dict(
        result,
        new_days=len(new),
        new_delta=_pp((1 + new.net).prod() - (1 + new.control_net).prod()),
    )


def weekly(base, a, out, pilots, history):
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    if summary["authorization"] or any(
        digest(out / k) != v for k, v in summary["results"].items()
    ):
        raise ValueError("changed diagnostic results")

    def table(name):
        return _read(out, name)

    checks, balances = table("reproduction"), table("settlement")
    expected = sum(v["sessions"] - 1 for v in a["books"].values() if v["netted"])
    if (
        not expected
        or len(checks) != expected
        or len(balances) != expected
        or not checks.passed.all()
        or not balances.balanced.all()
    ):
        raise ValueError("incomplete or unbalanced paired paths")
    marg = table("marginal")
    all_books = marg[marg.comparison.eq("all")].set_index("book", verify_integrity=True)
    pilot = _read(pilots, "sensitivity")
    pilot = pilot[pilot.omit.eq("none") & pilot.cost.eq("baseline")]
    if len(pilot) != 2 or any(
        abs(r.net_return - all_books.loc[r.book, "net"]) > 1e-9
        for r in pilot.itertuples()
    ):
        raise ValueError("pilot divergence")
    books = {}
    paths = table("paths")
    trades = table("trades")
    for book, g in paths.groupby("book"):
        g = g.sort_values("trade_date")
        b = all_books.loc[book]

        def window(n):
            if (
                len(g) < n
                or not g.tail(n).buy_notional_cny.sum()
                and not g.tail(n).post_fill_total_weight.sum()
                and not g.tail(n).sell_notional_cny.sum()
            ):
                return None
            return _pp((1 + g.tail(n).net_return).prod() - 1)

        t = trades[trades.book == book] if not trades.empty else trades

        def count(side):
            return (
                int((t.action.eq(side) & t.filled_shares.gt(0)).sum()) if len(t) else 0
            )

        books[book] = dict(
            days=int(b.days),
            buys=count("BUY"),
            sells=count("SELL"),
            rejected=int(b.rejected),
            net=_pp(b.net) if b.buy else None,
            week=window(5),
            month=window(20),
            policy=a["books"][book]["policy"],
            revision=a["books"][book]["revision"],
        )
    limits = "supplied" if summary["market"] == "supplied" else "estimated"
    last = (
        prior(history, dict(base, limits=limits), 1)
        if a["status"] == "complete"
        else None
    )
    previous = last or {"books": {}, "effects": [], "as_of": None}
    earlier = {(r["book"], r["strategy"]): r for r in previous["effects"]}
    daily_pairs = table("marginal_daily")
    effects = []
    for r in marg[
        marg.has_timed_intent
        & ~marg.comparison.isin(["all", "restricted", "double_cost"])
    ].itertuples():
        if not books[r.book]["buys"]:
            continue
        label(r.comparison)
        effects.append(
            dict(
                book=r.book,
                strategy=r.comparison,
                **paired_followup(
                    daily_pairs[
                        (daily_pairs.book == r.book)
                        & (daily_pairs.comparison == r.comparison)
                    ],
                    books[r.book],
                    previous["books"].get(r.book),
                    earlier.get((r.book, r.comparison)),
                    previous["as_of"],
                ),
                delta=_pp(r.delta_net),
                cash=_pp(r.delta_cash),
                rejects=int(r.delta_rejected),
            )
        )
    screens = []
    for r in table("repair_frozen").itertuples():
        if r.scenario == "timed" and r.omitted:
            screens.append(
                dict(
                    book=r.book,
                    delta=_pp(r.delta_net),
                    cash=_pp(r.delta_cash),
                    rejects=int(r.delta_rejected),
                )
            )
    overlap = table("timed_overlap")
    pair = None
    if not overlap.empty:
        sample = overlap[
            overlap.strategy_id.eq("__book__") & overlap.trade_date.eq(base["as_of"])
        ]
        if not sample.empty:
            r = sample.sort_values(["normalized_overlap", "left", "right"]).iloc[-1]
            pair = [r.left, r.right, _pp(r.normalized_overlap)]
    batches = table("batches")

    def completed(sid):
        return (
            int(batches.loc[batches.strategy_id.eq(sid), "verified_nonoverlap"].sum())
            if len(batches)
            else 0
        )

    gaps = [
        str(r.trade_date)
        for r in table("empty_reasons").itertuples()
        if r.book == "live_pure_equity_v0142"
        and r.strategy_id == "l3a_div_roe_trend_buf_v1"
        and r.diagnosis == "unexplained"
        and pd.notna(r.due)
        and bool(r.due)
    ]
    metrics = dict(
        buys=sum(b["buys"] for b in books.values()),
        sells=sum(b["sells"] for b in books.values()),
        rejected=sum(b["rejected"] for b in books.values()),
        trend=completed(TREND),
        panic=completed(PANIC),
        panels=int(table("experiments").status.eq("missing_panel").sum()),
        missing42=len(gaps),
        blocked=a["metrics"]["blocked"],
        trace=a["trace"],
    )
    return dict(
        base,
        status=a["status"],
        books=books,
        metrics=metrics,
        effects=effects,
        screens=screens,
        overlap=pair,
        last_gap=max(gaps, default=None),
        checked=int(expected),
        seats=a["seats"],
        limits=limits,
        previous=previous["as_of"],
        ledger_hash=a["ledger_hash"],
        results=fingerprint(summary["results"]),
    )


def prior(history, report, days):
    """Most recent usable observation no later than the target, with a holiday tolerance."""
    target = date.fromisoformat(report["as_of"]) - timedelta(days=days)
    for p in sorted(history.glob("????-??-??.json"), reverse=True):
        day = date.fromisoformat(p.stem)
        if day > target:
            continue
        if (target - day).days > 7:
            break
        data = json.loads(p.read_text(encoding="utf-8"))
        if data["as_of"] != p.stem:
            raise ValueError("history date mismatch")
        if data.get("status") != "complete":
            continue
        if data.get("method") != report["method"] or data.get("limits") != report.get(
            "limits"
        ):
            return None
        return data
    return None


def compare(report, history, weekly):
    labels = {
        "buys": "买入笔数",
        "sells": "卖出笔数",
        "rejected": "拒单笔数",
        "blocked": "当日未过时点或凭证检查的账户",
        "trace": "有筛选前记录的席位",
    }
    if weekly:
        labels.update(
            trend="及时完整趋势批次",
            panic="及时完整恐慌批次",
            panels="缺面板的实验版本",
            missing42="42 未解释的 L3a 到期日",
        )
    else:
        labels.update(
            restricted="受限席位",
            errors="活跃策略构建或数据异常",
            pending="当日计划意图",
        )
    past = [prior(history, report, n) for n in (7, 30)]

    def stamp(old):
        return old["as_of"] if old else "暂无可比记录"

    lines = [
        "## 上周与上月对照",
        "",
        f"| 指标 | 本次 | 上周 · {stamp(past[0])} | 上月 · {stamp(past[1])} |",
        "|---|---:|---:|---:|",
    ]
    for key, text in labels.items():
        values = [str(x["metrics"][key]) if x else "—" for x in [report, *past]]
        lines.append("| " + text + " | " + " | ".join(values) + " |")
    lines.extend(
        [
            "",
            "按报告日前 7 天和 30 天向前取最近同口径完整记录，最多回看额外 7 天。缺失留空。",
        ]
    )
    return lines


def open_items(w):
    m = w["metrics"]
    return {
        "proof": (m["blocked"], 0, "补齐受阻账户的独立凭证或提前发布，核对下一次计划"),
        "trace": (
            w["seats"] - m["trace"],
            0,
            "补存资金筛选前信号，逐席核验原始顺序和剔除原因",
        ),
        "calendar": (
            m["missing42"],
            0,
            "重建 42 的 L3a 调仓日历，核对成分、预热和初始缓冲",
        ),
        "exit": (m["sells"], 1, "核验首次模拟卖出、费用和剩余持仓"),
        "trend": (m["trend"], 3, "等三批及时且完整退出的独立趋势样本再复盘"),
        "panel": (m["panels"], 0, "按预登记顺序补齐完整候选面板，再做递补对照"),
    }


def followup(w, a, history):
    watches = open_items(w)
    old = prior(history, w, 1) if w["status"] == "complete" else None
    lines = ["## 上次建议有没有改善", ""]
    if w["status"] != "complete":
        lines.append("本次证据有缺口，暂停检验上期建议。")
    elif old is None:
        lines.append("尚无可比的上期周报。本期建立基线。")
    else:
        lines.append(
            f"对照 [{old['as_of']}]({old['as_of']}.md) 的待办，指标变化只用于复核。"
        )
        changed = sorted(
            k
            for k in set(w["books"]) | set(old["books"])
            if any(
                w["books"].get(k, {}).get(f) != old["books"].get(k, {}).get(f)
                for f in ("policy", "revision")
            )
        )
        if changed:
            lines.append(
                "\n以下账户的版本、策略配置或范围有变化，请单独配对复核，不直接归因给改动。\n\n"
                + "、".join(map(label, changed))
            )
        for key in old.get("watch", []):
            if key not in watches:
                continue
            now, target, text = watches[key]
            before = old["watch"][key]
            status = (
                "达到复核条件"
                if (now >= target if target else now == 0)
                else "有进展"
                if (now > before if target else now < before)
                else "未改善"
            )
            if changed or (key == "trace" and w["seats"] != old["seats"]):
                status = "口径变化，需复查"
            lines.append(f"\n- {text}。{before} → {now}，{status}。")
    watch = {k: n for k, (n, t, _) in watches.items() if (n < t if t else n > 0)}
    w["watch"] = dict(list(watch.items())[:3])
    lines.extend(["", "## 下轮优先事项", ""])
    if a["status"] != "complete":
        lines.append("先查 A 的证据缺口。本期不建议据此选取策略。")
    for key, n in list(watch.items())[:3]:
        _, target, text = watches[key]
        lines.append(f"- {text}。当前 {n}，复核目标 {target}。")
    if not watch:
        lines.append("提交独立复核，检查样本外表现和风险约束。没有自动准入或调仓。")
    return lines


def health(a, history):
    m = a["metrics"]
    bad = [
        label(b)
        for b, r in a["books"].items()
        if r.get("clock", "no_buy") not in ("no_buy", "timing_only") or r["errors"]
    ]
    active = [b for b in a["books"].values() if b["netted"]]
    lines = [
        f"# A · 运行健康日报　{a['as_of']}",
        "",
        f"核对 {len(a['books'])} 本账。{len(active)} 本净额账的 {sum(x['sessions'] for x in active)} 份日快照通过账务核对，旧模型仅盘点。",
        "",
        f"**原账当日**　买入 {m['buys']} 笔，卖出 {m['sells']} 笔，拒单 {m['rejected']} 笔。当日另有 {m['pending']} 条意图，未计为成交。",
        "",
    ]
    if a["collection_issues"]:
        lines.append(
            f"**采集不全**　{a['collection_issues']} 项异常。检查本次 Actions 的凭证核验，缺证不参与严格重放。\n"
        )
    if bad:
        lines.append(
            f"**优先查 {'、'.join(bad)}**　核对完整分腿凭证、生成时间和策略数据。\n"
        )
    else:
        lines.append(
            "当日有买入意图的账户均通过时点检查，未发现活跃策略构建或数据错误。\n"
        )
    lines.extend(
        [
            "| 账本 | 当日计划 | 待执行意图 | 买入 | 卖出 | 拒单 | 受限席位 | 活跃异常 |",
            "|---|---|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for b, r in a["books"].items():
        fields = [
            r.get(k, "—")
            for k in ("pending", "buys", "sells", "rejected", "restricted", "errors")
        ]
        lines.append(
            f"| {label(b)} | {CLOCKS[r['clock']] if r['netted'] else '仅盘点'} | "
            + " | ".join(map(str, fields))
            + " |"
        )
    lines.extend(
        [
            "",
            f"共 {a['strategies']} 个策略、{a['seats']} 个正预算席位。其中 {m['restricted']} 个席位受当前名单限制。仅研究和正式资格分开处理。",
            "",
            "**历史计划日**　"
            + "，".join(f"{v} {a['plans'].get(k, 0)}" for k, v in CLOCKS.items())
            + "。",
            "",
            "时点检查取数据可见、决策、生成、归档四者最晚值再加 60 秒。开盘和全天 VWAP 分别须早于上海时间 09:25 和 09:30。通过时点检查不代表实际成交或取得前瞻资格。",
            "",
        ]
    )
    return lines + compare(a, history, False)


def show(v):
    return "—" if v is None else f"{v:+.3f}%"


def decision(w, a, history):
    lines = [
        f"# B · 组合复盘与迭代建议　{w['as_of']}",
        "",
        f"[同日运行审计](../daily/{w['as_of']}.md) · [历史周报](./)",
        "",
    ]
    if w.get("blocked"):
        reason = {
            "market": "未取得完整行情、限价或历史交易状态",
            "replay": "原账复现或配对重放未完成",
            "comparison": "对账或汇总未通过",
        }[w["blocked"]]
        return lines + [
            f"**组合分析暂停。** {reason}。本期没有可用的配对结论。",
            "",
            "先检查本次工作流，再用同一批输入重跑。保留上一期建议，不把缺失值计作零收益。",
        ]
    metrics = w["metrics"]
    if w["status"] == "partial":
        lines.append(
            "**证据不完整。** 先处理日报列出的异常。以下为受限诊断，不据此改变策略。\n"
        )
    lines.extend(
        [
            f"**维持观察。** 原账复现和严格情景账务核对均通过 {w['checked']} 个账日。严格情景累计买入 {metrics['buys']} 笔、卖出 {metrics['sells']} 笔、拒单 {metrics['rejected']} 笔。",
            "",
            (
                "尚无卖出，不能判断完整持有周期的策略价值。"
                if not metrics["sells"]
                else "卖出笔数包含分批退出。完整退出与独立事件分开核验。"
            ),
            "",
        ]
    )
    lines.extend(followup(w, a, history))
    lines.extend(
        [
            "",
            "## 组合里发生了什么",
            "",
            "收益按各账自空仓起点的模拟扣费路径统计。5 日和 20 日按交易日滚动。样本不足或全程无仓用横线表示。",
            "",
            "| 账户 | 账日 | 买 / 卖 / 拒 | 近 5 日 | 近 20 日 | 累计 |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for k, r in sorted(w["books"].items()):
        lines.append(
            f"| {label(k)} | {r['days']} | {r['buys']} / {r['sells']} / {r['rejected']} | {show(r['week'])} | {show(r['month'])} | {show(r['net'])} |"
        )
    if w["overlap"]:
        left, right, overlap = w["overlap"]
        lines.append(
            f"\n期末股票仓分别归一后，同股权重重合最高的是 {label(left)} 和 {label(right)}，为 {overlap:.1f}%。同股重合不衡量全部风格风险。"
        )
    if w["last_gap"]:
        lines.append(
            f"\n42 按 2026-12-07 锚点、三批每 10 个交易日轮换的候选口径，最近一个无法解释的 L3a 到期日是 {w['last_gap']}。候选日历仅用于排查。"
        )
    if w["effects"]:
        lines.extend(
            [
                "",
                "## 保留策略带来多少变化",
                "",
                "下表为完整组合减删除该策略留现金的对照。收益和现金差的单位为百分点。负收益差可能来自仓位增加。仅列有及时意图且账户有成交的策略。",
                "",
                "| 账户 | 策略 | 扣费收益差 | 平均现金差 | 拒单差 |",
                "|---|---|---:|---:|---:|",
            ]
        )
        for v in w["effects"]:
            lines.append(
                f"| {label(v['book'])} | `{v['strategy']}` | {v['delta']:+.3f} | {v['cash']:+.2f} | {v['rejects']:+d} |"
            )
    if w.get("previous") and w["effects"]:
        lines.extend(
            [
                "",
                "### 只看上期之后的新交易日",
                "",
                f"沿用 {w['previous']} 当时的两条路径。只比较此前已有对照的策略。新增区间分别复利，再用完整组合减删项组合，保留期初持仓影响。",
                "",
            ]
        )
        for v in w["effects"]:
            if v.get("stop"):
                note = (
                    "策略、预算或运行版本变化"
                    if v["stop"] == "version"
                    else "旧区间收益路径有修订"
                )
                desc = f"{note}，本期暂停对比"
            elif "new_days" in v:
                desc = f"新增 {v['new_days']} 日，扣费差 {v['new_delta']:+.3f} 个百分点"
            else:
                desc = "尚无可比的新增区间"
            lines.append(f"- {label(v['book'])} · `{v['strategy']}`　{desc}。")
    if w["screens"]:
        lines.extend(
            [
                "",
                "### 结构修复的流动性预筛",
                "",
                "以下比较筛查后减原路径。若只减少拒单，先按执行改进处理。",
                "",
            ]
        )
        for v in w["screens"]:
            lines.append(
                f"- {label(v['book'])} 的拒单变化 {v['rejects']:+d} 笔，扣费收益变化 {v['delta']:+.3f} 个百分点，平均现金变化 {v['cash']:+.2f} 个百分点。"
            )
    lines += [
        "",
        *compare(w, history, True),
        "",
        "买卖和拒单为各期累计值。独立批次按原账事件去重并检查时点和退出。缺面板的实验未做完整重选。",
    ]
    if w["limits"] == "estimated":
        lines.append("\n**历史演练使用估算限价。** 与后续提供真实限价的报告分开比较。")
    return lines


def export(reports, history, output):
    if output.exists():
        raise FileExistsError(output)
    for kind, r in reports.items():
        day = r["as_of"]
        old = Path(history) / kind
        lines = (
            health(r, old) if kind == "daily" else decision(r, reports["daily"], old)
        )
        footer = f"口径 {r['method']} · 代码 `{r['revision'][:10]}` · [汇总数据]({day}.json) · [阅读说明](../README.md)"
        if r["run"]:
            footer += f" · [运行记录](https://github.com/yuping322/short-alpha-admission/actions/runs/{r['run']})"
        md = "\n".join(lines + ["", "---", "", footer, ""])
        atomic_write_json(output / kind / (day + ".json"), r)
        for name in (day, "latest"):
            atomic_write_text(output / kind / (name + ".md"), md)
