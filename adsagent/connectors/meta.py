"""Meta Marketing API (read-only). Uses a System User token from your agency Business Manager.

One Insights request per account covers every campaign and every day in the range
(level=campaign, time_increment=1), so a client costs ~3 API calls per run, not one per campaign.
"""
from __future__ import annotations

import os
from datetime import date, datetime

from . import AdIssueRow, DailyRow

INSIGHT_FIELDS = ["campaign_id", "campaign_name", "spend", "impressions", "clicks",
                  "actions", "action_values", "date_start"]
ISSUE_STATUSES = ["DISAPPROVED", "WITH_ISSUES", "PENDING_BILLING_INFO"]


def _account(account_id: str):
    from facebook_business.api import FacebookAdsApi
    from facebook_business.adobjects.adaccount import AdAccount

    token = os.environ["META_ACCESS_TOKEN"]
    FacebookAdsApi.init(access_token=token)
    return AdAccount(f"act_{account_id}")


def _sum_actions(items, wanted: list[str]) -> float:
    return sum(float(a.get("value", 0)) for a in (items or []) if a.get("action_type") in wanted)


def _budgets(acct) -> dict[str, tuple[str, float | None]]:
    """campaign_id -> (status, daily budget in major units). CBO budget, else sum of active ad set budgets."""
    from facebook_business.adobjects.adset import AdSet
    from facebook_business.adobjects.campaign import Campaign

    # Budgets come in the currency's minor unit (paise/cents). Zero-decimal currencies (JPY etc.) differ.
    status: dict[str, str] = {}
    cbo: dict[str, float] = {}
    for c in acct.get_campaigns(fields=[Campaign.Field.id, Campaign.Field.effective_status,
                                        Campaign.Field.daily_budget], params={"limit": 500}):
        status[c["id"]] = c.get("effective_status", "")
        if c.get("daily_budget"):
            cbo[c["id"]] = float(c["daily_budget"]) / 100
    abo: dict[str, float] = {}   # campaigns without a campaign budget: sum their active ad set budgets
    for a in acct.get_ad_sets(fields=[AdSet.Field.campaign_id, AdSet.Field.daily_budget],
                              params={"limit": 500, "effective_status": ["ACTIVE"]}):
        cid = a.get("campaign_id")
        if cid not in cbo and a.get("daily_budget"):
            abo[cid] = abo.get(cid, 0.0) + float(a["daily_budget"]) / 100
    return {cid: (st, cbo.get(cid, abo.get(cid))) for cid, st in status.items()}


def fetch_daily(account, start: date, end: date) -> list[DailyRow]:
    acct = _account(account.account_id)
    budgets = _budgets(acct)
    rows = acct.get_insights(fields=INSIGHT_FIELDS, params={
        "level": "campaign",
        "time_range": {"since": start.isoformat(), "until": end.isoformat()},
        "time_increment": 1,
        "limit": 500,
    })
    out = []
    for r in rows:
        status, budget = budgets.get(r["campaign_id"], ("", None))
        out.append(DailyRow(
            platform="meta",
            entity_id=r["campaign_id"],
            entity_name=r.get("campaign_name", ""),
            date=datetime.strptime(r["date_start"], "%Y-%m-%d").date(),
            status=status,
            daily_budget=budget,
            spend=float(r.get("spend", 0)),
            impressions=int(r.get("impressions", 0)),
            clicks=int(r.get("clicks", 0)),
            conversions=_sum_actions(r.get("actions"), account.conversion_actions),
            conv_value=_sum_actions(r.get("action_values"), account.conversion_actions),
        ))
    return out


def fetch_ad_issues(account) -> list[AdIssueRow]:
    from facebook_business.adobjects.ad import Ad

    acct = _account(account.account_id)
    ads = acct.get_ads(fields=[Ad.Field.id, Ad.Field.name, Ad.Field.effective_status, "campaign{name}"],
                       params={"limit": 500, "effective_status": ISSUE_STATUSES})
    return [AdIssueRow("meta", a["id"], a.get("name", ""),
                       (a.get("campaign") or {}).get("name", ""), a.get("effective_status", ""))
            for a in ads]


# ---------------- Phase 2: entity-level pulls ----------------

ENTITY_FIELDS = ["campaign_id", "campaign_name", "spend", "impressions", "clicks", "reach", "frequency",
                 "actions", "action_values"]
LEVEL_FIELDS = {"adset": ["adset_id", "adset_name"],
                "ad": ["adset_id", "adset_name", "ad_id", "ad_name"],
                "placement": []}


def _targeting_keys(t: dict) -> dict:
    """Reduce a Meta targeting spec to comparable sets (used for the audience-overlap check)."""
    t = t or {}
    aud = {f"ca:{a['id']}" for a in t.get("custom_audiences", [])}
    for spec in t.get("flexible_spec", []) + [t]:
        for kind in ("interests", "behaviors", "life_events", "work_positions"):
            aud |= {f"{kind[:3]}:{x['id']}" for x in spec.get(kind, [])}
    geo = t.get("geo_locations", {}) or {}
    places = set(geo.get("countries", [])) | {f"r:{x['key']}" for x in geo.get("regions", [])} \
        | {f"c:{x['key']}" for x in geo.get("cities", [])}
    return {"audiences": sorted(aud), "geo": sorted(places),
            "age": [t.get("age_min", 18), t.get("age_max", 65)],
            "broad": not aud}


def fetch_entities(account, level: str, start: date, end: date) -> list:
    from facebook_business.adobjects.ad import Ad
    from facebook_business.adobjects.adset import AdSet

    from . import EntityRow

    acct = _account(account.account_id)
    params = {"time_range": {"since": start.isoformat(), "until": end.isoformat()}, "limit": 500}
    if level == "placement":
        params |= {"level": "campaign", "breakdowns": ["publisher_platform", "platform_position"]}
    else:
        params["level"] = level
    statuses, extras = {}, {}
    if level == "ad":
        for a in acct.get_ads(fields=[Ad.Field.id, Ad.Field.effective_status], params={"limit": 500}):
            statuses[a["id"]] = a.get("effective_status", "")
    if level == "adset":
        for a in acct.get_ad_sets(fields=[AdSet.Field.id, AdSet.Field.effective_status, AdSet.Field.targeting,
                                          AdSet.Field.daily_budget], params={"limit": 500}):
            statuses[a["id"]] = a.get("effective_status", "")
            extras[a["id"]] = _targeting_keys(a.get("targeting"))

    out = []
    for r in acct.get_insights(fields=ENTITY_FIELDS + LEVEL_FIELDS[level], params=params):
        if level == "placement":
            eid = f"{r['campaign_id']}:{r['publisher_platform']}:{r['platform_position']}"
            name, parent, pname = f"{r['publisher_platform']} {r['platform_position']}", "", ""
        elif level == "adset":
            eid, name, parent, pname = r["adset_id"], r.get("adset_name", ""), "", ""
        else:
            eid, name, parent, pname = r["ad_id"], r.get("ad_name", ""), r["adset_id"], r.get("adset_name", "")
        out.append(EntityRow(
            platform="meta", level=level, entity_id=eid, name=name,
            campaign_id=r["campaign_id"], campaign_name=r.get("campaign_name", ""),
            parent_id=parent, parent_name=pname, status=statuses.get(eid, "ACTIVE"),
            spend=float(r.get("spend", 0)), impressions=int(r.get("impressions", 0)),
            clicks=int(r.get("clicks", 0)),
            conversions=_sum_actions(r.get("actions"), account.conversion_actions),
            conv_value=_sum_actions(r.get("action_values"), account.conversion_actions),
            reach=int(r["reach"]) if r.get("reach") else None,
            frequency=float(r["frequency"]) if r.get("frequency") else None,
            extra=extras.get(eid, {}),
        ))
    return out
