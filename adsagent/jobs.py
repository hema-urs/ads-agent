"""The scheduled jobs: hourly check, daily report, and a backtest over history."""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from . import clock, collect, db, metrics, notify, rules
from .config import Client

ICON = {"high": "🔴", "medium": "🟠"}


def _rows_for(client: Client, day: date):
    n = client.thresholds["baseline_days"]
    with db.SessionLocal() as s:
        return db.metrics_between(s, client.id, day - timedelta(days=n), day)


def _ad_issues(client: Client):
    with db.SessionLocal() as s:
        return list(s.scalars(select(db.AdIssue).where(db.AdIssue.client_id == client.id)))


def save_new_alerts(client: Client, candidates) -> list:
    """Insert alerts; the unique key (client, rule, entity, day) drops repeats from earlier runs."""
    new = []
    for c in candidates:
        try:
            with db.SessionLocal.begin() as s:
                s.add(db.Alert(client_id=client.id, rule=c.rule, entity_id=c.entity_id, period=c.period,
                               severity=c.severity, message=c.message))
            new.append(c)
        except IntegrityError:
            pass
    for c in new:
        db.audit(client.id, "system", "alert", rule=c.rule, entity=c.entity_id, message=c.message)
    return new


def post_alerts(client: Client, alerts) -> None:
    if alerts:
        notify.slack(client, "\n".join(f"{ICON[a.severity]} {a.message}" for a in alerts))


def hourly(client: Client) -> list:
    errors = collect.intraday(client)
    today = clock.today(client.timezone)
    cands = rules.evaluate(_rows_for(client, today), today, client.thresholds, client.currency,
                           day_frac=clock.day_fraction(client.timezone), ad_issues=_ad_issues(client))
    new = save_new_alerts(client, cands)
    post_alerts(client, new)
    if errors:
        notify.slack(client, "⚠️ Data pull failed for: " + "; ".join(errors))
    return new


def daily(client: Client, write_summary: bool = True) -> str | None:
    errors = collect.nightly(client)
    day = clock.today(client.timezone) - timedelta(days=1)
    rows = _rows_for(client, day)
    cands = rules.evaluate(rows, day, client.thresholds, client.currency)
    post_alerts(client, save_new_alerts(client, cands))

    summary = None
    if write_summary:
        from .agent import daily_summary   # Claude only needed here
        summary = daily_summary(client, day, cands)
        notify.slack(client, summary)
    day_totals = metrics.totals([r for r in rows if r.date == day])
    notify.sheet_row(client, day, day_totals, (summary or "").split("\n", 1)[0])
    if errors:
        notify.slack(client, "⚠️ Data pull failed for: " + "; ".join(errors))
    return summary


def backtest(client: Client, days: int = 30) -> list:
    """Replay the daily rules over the stored history: 'what would we have caught, and when?'"""
    today = clock.today(client.timezone)
    n = client.thresholds["baseline_days"]
    with db.SessionLocal() as s:
        rows = db.metrics_between(s, client.id, today - timedelta(days=days + n), today - timedelta(days=1))
    found = []
    for i in range(days, 0, -1):
        day = today - timedelta(days=i)
        window = [r for r in rows if day - timedelta(days=n) <= r.date <= day]
        found += rules.evaluate(window, day, client.thresholds, client.currency)
    return found


def weekly(client: Client, use_llm: bool = True) -> list:
    """Monday: pull entity data, run the detectors, write and post suggestions."""
    from . import suggest
    sugs = suggest.run(client, use_llm=use_llm)
    notify.post_suggestions(client, sugs)
    return sugs


def accuracy(client_id: str | None = None) -> dict:
    """Share of reviewed suggestions marked useful (the brief's 'checked against manual review')."""
    with db.SessionLocal() as s:
        q = select(db.Suggestion).where(db.Suggestion.status.in_(("useful", "wrong")))
        if client_id:
            q = q.where(db.Suggestion.client_id == client_id)
        rows = list(s.scalars(q))
    useful = sum(r.status == "useful" for r in rows)
    by_kind: dict[str, list[int]] = {}
    for r in rows:
        for k in r.kinds.split(","):
            by_kind.setdefault(k, [0, 0])[0 if r.status == "useful" else 1] += 1
    return {"reviewed": len(rows), "useful": useful, "accuracy": useful / len(rows) if rows else None,
            "by_kind": by_kind}
