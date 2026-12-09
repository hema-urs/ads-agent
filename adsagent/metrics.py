"""Pure number crunching. Everything the alerts and the agent see is computed here, never by the LLM."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

BASE = ("spend", "impressions", "clicks", "conversions", "conv_value")
SYMBOLS = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£", "AED": "AED "}


def money(v: float | None, currency: str) -> str:
    if v is None:
        return "n/a"
    return f"{SYMBOLS.get(currency, currency + ' ')}{v:,.0f}" if v >= 100 else f"{SYMBOLS.get(currency, currency + ' ')}{v:,.2f}"


def _div(a: float, b: float) -> float | None:
    return a / b if b else None


def derive(t: dict) -> dict:
    """Add CTR, CPC, CPM, CPL/CPA and ROAS to a dict of summed base metrics."""
    out = dict(t)
    out["ctr"] = _div(t["clicks"], t["impressions"])
    out["cpc"] = _div(t["spend"], t["clicks"])
    out["cpm"] = (_div(t["spend"], t["impressions"]) or 0) * 1000 if t["impressions"] else None
    out["cpl"] = _div(t["spend"], t["conversions"])
    out["roas"] = _div(t["conv_value"], t["spend"]) if t["conv_value"] else None
    return out


def totals(rows) -> dict:
    t = {k: 0.0 for k in BASE}
    for r in rows:
        for k in BASE:
            t[k] += getattr(r, k)
    return derive(t)


def per_day_average(rows, days: int) -> dict:
    t = totals(rows)
    avg = {k: t[k] / days for k in BASE} if days else {k: 0.0 for k in BASE}
    return derive(avg)


def group(rows) -> dict[tuple[str, str], list]:
    g: dict[tuple[str, str], list] = defaultdict(list)
    for r in rows:
        g[(r.platform, r.entity_id)].append(r)
    return g


def pct_change(cur: float | None, base: float | None) -> float | None:
    if cur is None or not base:
        return None
    return (cur - base) / base * 100


def _round(d: dict) -> dict:
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in d.items()}


def period_report(rows, start: date, end: date, compare_days: int = 7, limit: int = 15) -> dict:
    """Compact JSON for the LLM: period totals, change vs the previous period, top campaigns.

    `rows` must cover [start - compare_days, end].
    """
    cur = [r for r in rows if start <= r.date <= end]
    n = (end - start).days + 1
    prev_start = start - timedelta(days=compare_days)
    prev = [r for r in rows if prev_start <= r.date < start]
    cur_t = totals(cur)
    prev_avg = per_day_average(prev, compare_days)
    cur_avg = per_day_average(cur, n)

    by_platform = {}
    for p in sorted({r.platform for r in cur}):
        by_platform[p] = _round(totals([r for r in cur if r.platform == p]))

    campaigns = []
    for (platform, eid), rs in group(cur).items():
        t = totals(rs)
        prev_rs = [r for r in prev if r.platform == platform and r.entity_id == eid]
        p = per_day_average(prev_rs, compare_days)
        c = per_day_average(rs, n)
        campaigns.append(_round({
            "platform": platform, "campaign": rs[-1].entity_name, "id": eid,
            "spend": t["spend"], "conversions": t["conversions"], "cpl": t["cpl"], "ctr": t["ctr"],
            "roas": t["roas"],
            "cpl_vs_prev_pct": pct_change(c["cpl"], p["cpl"]),
            "ctr_vs_prev_pct": pct_change(c["ctr"], p["ctr"]),
        }))
    campaigns.sort(key=lambda x: x["spend"], reverse=True)

    return {
        "period": {"from": start.isoformat(), "to": end.isoformat(), "days": n},
        "totals": _round(cur_t),
        "vs_previous_7d_daily_avg": {
            k: (round(v, 1) if v is not None else None)
            for k in ("spend", "conversions", "cpl", "ctr", "cpc", "cpm", "roas")
            for v in [pct_change(cur_avg[k], prev_avg[k])]
        },
        "by_platform": by_platform,
        "campaigns": campaigns[:limit],
    }
