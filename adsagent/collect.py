"""Pull data from every account of a client into the database.

Nightly: re-pull the last 7 days (both platforms keep updating conversions after the fact).
Hourly: pull today only + current disapproved/limited ads.
One failing account never stops the others; the failure is logged and reported.
"""
from __future__ import annotations

from datetime import date, timedelta

from . import clock, db
from .config import Client
from .connectors import get_connector


def collect(client: Client, start: date, end: date, with_issues: bool = False) -> list[str]:
    errors = []
    for acct in client.accounts:
        conn = get_connector(acct.platform)
        try:
            rows = conn.fetch_daily(acct, start, end)
            issues = conn.fetch_ad_issues(acct) if with_issues else None
        except Exception as e:  # noqa: BLE001 - keep going for other accounts
            msg = f"{acct.platform}:{acct.account_id}: {type(e).__name__}: {e}"
            errors.append(msg)
            db.audit(client.id, "system", "collect_error", error=msg)
            continue

        with db.SessionLocal.begin() as s:
            db.upsert_metrics(s, [db.Metric(client_id=client.id, **vars(r)) for r in rows])
            if issues is not None:
                platform = rows[0].platform if rows else acct.platform
                db.replace_ad_issues(s, client.id, platform,
                                     [db.AdIssue(client_id=client.id, **vars(i)) for i in issues])
        db.audit(client.id, "system", "collect", account=acct.account_id, platform=acct.platform,
                 start=start, end=end, rows=len(rows), issues=None if issues is None else len(issues))
    return errors


def nightly(client: Client, days: int = 7) -> list[str]:
    today = clock.today(client.timezone)
    return collect(client, today - timedelta(days=days), today - timedelta(days=1))


def intraday(client: Client) -> list[str]:
    today = clock.today(client.timezone)
    return collect(client, today, today, with_issues=True)


def backfill(client: Client, days: int = 30) -> list[str]:
    today = clock.today(client.timezone)
    return collect(client, today - timedelta(days=days), today, with_issues=True)
