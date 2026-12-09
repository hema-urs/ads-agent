"""Phase 2 data pull: entity-level snapshots for the analysis windows.

recent = last 14 days, prior = the 14 days before (for trends), long = last 30 days (search terms,
keywords and ads need more volume to judge). About 8 API calls per client per week.
"""
from __future__ import annotations

import json
from datetime import date, timedelta

from sqlalchemy import delete, select

from . import clock, db
from .config import Client
from .connectors import LEVELS, get_connector

LEVEL_WINDOWS = {
    ("meta", "adset"): ("recent",), ("meta", "ad"): ("recent", "prior"), ("meta", "placement"): ("recent",),
    ("google", "campaign"): ("recent",), ("google", "ad_group"): ("recent",),
    ("google", "keyword"): ("long",), ("google", "search_term"): ("long",), ("google", "ad"): ("long",),
}


def windows(client: Client) -> dict[str, tuple[date, date]]:
    y = clock.today(client.timezone) - timedelta(days=1)
    return {"recent": (y - timedelta(days=13), y),
            "prior": (y - timedelta(days=27), y - timedelta(days=14)),
            "long": (y - timedelta(days=29), y)}


def _platform_of(acct) -> str:
    if acct.platform == "demo":
        return "google" if "google" in acct.account_id else "meta"
    return acct.platform


def pull(client: Client) -> list[str]:
    errors, wins = [], windows(client)
    for acct in client.accounts:
        conn, platform = get_connector(acct.platform), _platform_of(acct)
        for level in LEVELS[platform]:
            for w in LEVEL_WINDOWS[(platform, level)]:
                start, end = wins[w]
                try:
                    rows = conn.fetch_entities(acct, level, start, end)
                except Exception as e:  # noqa: BLE001
                    msg = f"{platform}:{acct.account_id}:{level}: {type(e).__name__}: {e}"
                    errors.append(msg)
                    db.audit(client.id, "system", "analysis_pull_error", error=msg)
                    continue
                with db.SessionLocal.begin() as s:
                    s.execute(delete(db.EntityPeriod).where(
                        db.EntityPeriod.client_id == client.id, db.EntityPeriod.platform == platform,
                        db.EntityPeriod.level == level, db.EntityPeriod.window == w))
                    for r in rows:
                        d = vars(r).copy()
                        d.pop("platform"), d.pop("level")
                        extra = d.pop("extra")
                        s.add(db.EntityPeriod(client_id=client.id, platform=platform, level=level, window=w,
                                              start=start, end=end, extra_json=json.dumps(extra), **d))
                db.audit(client.id, "system", "analysis_pull", platform=platform, level=level, window=w,
                         rows=len(rows))
    return errors


def load(client: Client) -> dict[tuple[str, str, str], list[db.EntityPeriod]]:
    """{(platform, level, window): rows} from the last pull."""
    out: dict = {}
    with db.SessionLocal() as s:
        for r in s.scalars(select(db.EntityPeriod).where(db.EntityPeriod.client_id == client.id)):
            out.setdefault((r.platform, r.level, r.window), []).append(r)
    return out
