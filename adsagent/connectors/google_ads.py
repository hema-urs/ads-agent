"""Google Ads API (read-only). One MCC (manager) login covers every linked client account.

One GAQL query per account returns every campaign x day, streamed.
"""
from __future__ import annotations

import os
from datetime import date

from . import AdIssueRow, DailyRow

_client = None

DAILY_QUERY = """
SELECT segments.date, campaign.id, campaign.name, campaign.status,
       campaign_budget.amount_micros, metrics.cost_micros, metrics.impressions,
       metrics.clicks, metrics.conversions, metrics.conversions_value
FROM campaign
WHERE segments.date BETWEEN '{start}' AND '{end}'
  AND campaign.status != 'REMOVED'
"""

ISSUES_QUERY = """
SELECT ad_group_ad.ad.id, ad_group_ad.ad.name, campaign.name,
       ad_group_ad.policy_summary.approval_status
FROM ad_group_ad
WHERE ad_group_ad.status = 'ENABLED'
  AND campaign.status = 'ENABLED'
  AND ad_group_ad.policy_summary.approval_status IN ('DISAPPROVED', 'APPROVED_LIMITED', 'AREA_OF_INTEREST_ONLY')
"""


def _service():
    global _client
    if _client is None:
        from google.ads.googleads.client import GoogleAdsClient
        _client = GoogleAdsClient.load_from_dict({
            "developer_token": os.environ["GOOGLE_ADS_DEVELOPER_TOKEN"],
            "client_id": os.environ["GOOGLE_ADS_CLIENT_ID"],
            "client_secret": os.environ["GOOGLE_ADS_CLIENT_SECRET"],
            "refresh_token": os.environ["GOOGLE_ADS_REFRESH_TOKEN"],
            "login_customer_id": os.environ["GOOGLE_ADS_LOGIN_CUSTOMER_ID"],
            "use_proto_plus": True,
        })
    return _client.get_service("GoogleAdsService")


def _stream(customer_id: str, query: str):
    for batch in _service().search_stream(customer_id=customer_id.replace("-", ""), query=query):
        yield from batch.results


def fetch_daily(account, start: date, end: date) -> list[DailyRow]:
    q = DAILY_QUERY.format(start=start.isoformat(), end=end.isoformat())
    out = []
    for r in _stream(account.account_id, q):
        out.append(DailyRow(
            platform="google",
            entity_id=str(r.campaign.id),
            entity_name=r.campaign.name,
            date=date.fromisoformat(r.segments.date),
            status=r.campaign.status.name,
            daily_budget=r.campaign_budget.amount_micros / 1e6 if r.campaign_budget.amount_micros else None,
            spend=r.metrics.cost_micros / 1e6,
            impressions=int(r.metrics.impressions),
            clicks=int(r.metrics.clicks),
            conversions=float(r.metrics.conversions),
            conv_value=float(r.metrics.conversions_value),
        ))
    return out


def fetch_ad_issues(account) -> list[AdIssueRow]:
    return [AdIssueRow("google", str(r.ad_group_ad.ad.id), r.ad_group_ad.ad.name or f"Ad {r.ad_group_ad.ad.id}",
                       r.campaign.name, r.ad_group_ad.policy_summary.approval_status.name)
            for r in _stream(account.account_id, ISSUES_QUERY)]


# ---------------- Phase 2: entity-level pulls (one GAQL query per level) ----------------

_METRICS = ("metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions, "
            "metrics.conversions_value")

ENTITY_QUERIES = {
    "campaign": f"""SELECT campaign.id, campaign.name, campaign.status, campaign_budget.amount_micros,
        metrics.search_budget_lost_impression_share, metrics.search_impression_share, {_METRICS}
        FROM campaign WHERE segments.date BETWEEN '{{start}}' AND '{{end}}' AND campaign.status = 'ENABLED'""",
    "ad_group": f"""SELECT ad_group.id, ad_group.name, ad_group.status, campaign.id, campaign.name, {_METRICS}
        FROM ad_group WHERE segments.date BETWEEN '{{start}}' AND '{{end}}'
        AND ad_group.status = 'ENABLED' AND campaign.status = 'ENABLED'""",
    "keyword": f"""SELECT ad_group_criterion.criterion_id, ad_group_criterion.keyword.text,
        ad_group_criterion.keyword.match_type, ad_group_criterion.quality_info.quality_score,
        ad_group_criterion.quality_info.creative_quality_score,
        ad_group_criterion.quality_info.post_click_quality_score,
        ad_group_criterion.quality_info.search_predicted_ctr,
        ad_group.id, ad_group.name, campaign.id, campaign.name, {_METRICS}
        FROM keyword_view WHERE segments.date BETWEEN '{{start}}' AND '{{end}}'
        AND ad_group_criterion.status = 'ENABLED' AND ad_group.status = 'ENABLED' AND campaign.status = 'ENABLED'""",
    "search_term": f"""SELECT search_term_view.search_term, search_term_view.status,
        ad_group.id, ad_group.name, campaign.id, campaign.name, {_METRICS}
        FROM search_term_view WHERE segments.date BETWEEN '{{start}}' AND '{{end}}'""",
    "ad": f"""SELECT ad_group_ad.ad.id, ad_group_ad.ad_strength, ad_group_ad.ad.responsive_search_ad.headlines,
        ad_group.id, ad_group.name, campaign.id, campaign.name, {_METRICS}
        FROM ad_group_ad WHERE segments.date BETWEEN '{{start}}' AND '{{end}}'
        AND ad_group_ad.status = 'ENABLED' AND ad_group_ad.ad.type = 'RESPONSIVE_SEARCH_AD'
        AND campaign.status = 'ENABLED'""",
}


def _base(r, level, eid, name, parent=("", "")) -> dict:
    return dict(platform="google", level=level, entity_id=eid, name=name,
                campaign_id=str(r.campaign.id), campaign_name=r.campaign.name,
                parent_id=parent[0], parent_name=parent[1], status="ENABLED",
                spend=r.metrics.cost_micros / 1e6, impressions=int(r.metrics.impressions),
                clicks=int(r.metrics.clicks), conversions=float(r.metrics.conversions),
                conv_value=float(r.metrics.conversions_value))


def fetch_entities(account, level: str, start: date, end: date) -> list:
    from . import EntityRow

    q = ENTITY_QUERIES[level].format(start=start.isoformat(), end=end.isoformat())
    merged: dict[str, EntityRow] = {}
    for r in _stream(account.account_id, q):
        ag = (str(r.ad_group.id), r.ad_group.name) if level != "campaign" else ("", "")
        if level == "campaign":
            row = EntityRow(**_base(r, level, str(r.campaign.id), r.campaign.name), extra={
                "daily_budget": r.campaign_budget.amount_micros / 1e6,
                "budget_lost_is": r.metrics.search_budget_lost_impression_share or None,
                "impression_share": r.metrics.search_impression_share or None})
        elif level == "ad_group":
            row = EntityRow(**_base(r, level, ag[0], ag[1]))
        elif level == "keyword":
            c = r.ad_group_criterion
            qi = c.quality_info
            row = EntityRow(**_base(r, level, f"{ag[0]}~{c.criterion_id}", c.keyword.text, ag), extra={
                "match_type": c.keyword.match_type.name,
                "quality_score": qi.quality_score or None,
                "ad_relevance": qi.creative_quality_score.name,
                "landing_page": qi.post_click_quality_score.name,
                "expected_ctr": qi.search_predicted_ctr.name})
        elif level == "search_term":
            t = r.search_term_view
            row = EntityRow(**_base(r, level, f"{ag[0]}~{t.search_term}", t.search_term, ag),
                            extra={"term_status": t.status.name})
        else:  # ad
            a = r.ad_group_ad
            heads = [h.text for h in a.ad.responsive_search_ad.headlines][:3]
            row = EntityRow(**_base(r, level, f"{ag[0]}~{a.ad.id}", " | ".join(heads) or f"RSA {a.ad.id}", ag),
                            extra={"ad_strength": a.ad_strength.name, "headlines": len(a.ad.responsive_search_ad.headlines)})
        if row.entity_id in merged:      # same term reported twice (e.g. two keywords): add up
            m = merged[row.entity_id]
            for k in ("spend", "impressions", "clicks", "conversions", "conv_value"):
                setattr(m, k, getattr(m, k) + getattr(row, k))
        else:
            merged[row.entity_id] = row
    return list(merged.values())
