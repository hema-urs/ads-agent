"""Alert rules: plain, deterministic, unit-tested. The LLM never decides whether an alert fires.

The same rules run hourly (today so far, day_frac < 1) and daily (yesterday, day_frac = 1):
baselines are scaled by the fraction of the day that has passed.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from .metrics import group, money, per_day_average, totals

PLATFORM = {"meta": "Meta", "google": "Google", "demo": "Demo"}


@dataclass
class AlertCandidate:
    rule: str
    entity_id: str
    period: str
    severity: str          # high | medium
    message: str


def _label(r) -> str:
    return f"{PLATFORM.get(r.platform, r.platform)} · {r.entity_name}"


def evaluate(rows, day: date, th: dict, currency: str, day_frac: float = 1.0,
             ad_issues=()) -> list[AlertCandidate]:
    """rows: metrics covering [day - baseline_days, day]. day_frac: share of `day` that has passed."""
    n = th["baseline_days"]
    when = "today so far" if day_frac < 1 else f"on {day:%d %b}"
    out: list[AlertCandidate] = []

    for (_platform, eid), rs in group(rows).items():
        cur_rows = [r for r in rs if r.date == day]
        base_rows = [r for r in rs if day - timedelta(days=n) <= r.date < day]
        if not cur_rows or not base_rows:
            continue
        last = cur_rows[-1]
        if last.status not in ("ACTIVE", "ENABLED", ""):
            continue
        cur, base = totals(cur_rows), per_day_average(base_rows, n)
        label, period = _label(last), day.isoformat()

        # 1. CPL / CPA spike
        if (cur["conversions"] >= th["cpl_min_conversions"] and base["cpl"]
                and cur["cpl"] > base["cpl"] * (1 + th["cpl_spike_pct"] / 100)):
            up = (cur["cpl"] / base["cpl"] - 1) * 100
            out.append(AlertCandidate("cpl_spike", eid, period, "medium",
                f"CPL {money(cur['cpl'], currency)} {when} vs 7-day avg {money(base['cpl'], currency)} "
                f"(+{up:.0f}%) on {label} ({cur['conversions']:.0f} conversions)"))

        # 2. Conversion tracking stopped
        expected = base["conversions"] * day_frac
        if cur["conversions"] == 0 and cur["spend"] > 0 and expected >= th["tracking_min_expected_conversions"]:
            out.append(AlertCandidate("tracking", eid, period, "high",
                f"Zero conversions {when} on {label} with {money(cur['spend'], currency)} spent; "
                f"about {expected:.0f} expected. Check pixel / conversion tag."))

        # 3. CTR drop
        if (cur["impressions"] >= th["ctr_min_impressions"] and base["ctr"]
                and cur["ctr"] < base["ctr"] * (1 - th["ctr_drop_pct"] / 100)):
            down = (1 - cur["ctr"] / base["ctr"]) * 100
            out.append(AlertCandidate("ctr_drop", eid, period, "medium",
                f"CTR {cur['ctr']:.2%} {when} vs 7-day avg {base['ctr']:.2%} (-{down:.0f}%) on {label}"))

        # 4. Pacing (intraday only)
        budget = last.daily_budget
        if day_frac < 1 and budget and day_frac >= th["pacing_min_day_fraction"]:
            ratio = cur["spend"] / (budget * day_frac)
            if ratio > th["pacing_high"]:
                out.append(AlertCandidate("pacing_high", eid, period, "high",
                    f"Overspending on {label}: {money(cur['spend'], currency)} spent, "
                    f"{ratio:.1f}x the expected pace for a {money(budget, currency)} daily budget"))
            elif ratio < th["pacing_low"]:
                out.append(AlertCandidate("pacing_low", eid, period, "medium",
                    f"Underspending on {label}: {money(cur['spend'], currency)} spent, "
                    f"{ratio:.0%} of the expected pace for a {money(budget, currency)} daily budget"))

    # 5. Disapproved / limited ads (one reminder per ad per day)
    for a in ad_issues:
        sev = "high" if a.review_status == "DISAPPROVED" else "medium"
        out.append(AlertCandidate("ad_issue", f"{a.platform}:{a.ad_id}", day.isoformat(), sev,
            f"{PLATFORM.get(a.platform, a.platform)} ad \"{a.ad_name}\" in {a.campaign_name} is "
            f"{a.review_status.replace('_', ' ').lower()}"))

    return sorted(out, key=lambda a: (a.severity != "high", a.rule))
