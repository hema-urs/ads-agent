"""Generated data with realistic noise and planted problems, so the whole system runs (and can be
demoed to a client) before any API access is approved.

Planted problems, relative to the client's today:
  yesterday : CPL spike on "Leads - Lookalike", CTR drop on "Retargeting 30d",
              tracking stops on "Search - Brand" (also today)
  today     : "Search - Generic" spends 1.8x faster than its budget
  12-11 days ago: tracking break on "Search - Generic" (found by `backtest`)
  now       : one disapproved Meta ad
"""
from __future__ import annotations

import random
import zlib
from datetime import date, timedelta

from .. import clock
from . import AdIssueRow, DailyRow

# name, daily budget, CTR, CPC, conversion rate
CAMPAIGNS = {
    "meta": [("Leads - Lookalike", 3000, 0.012, 14, 0.09),
             ("Leads - Interests", 2000, 0.010, 16, 0.07),
             ("Retargeting 30d", 1000, 0.021, 9, 0.12)],
    "google": [("Search - Brand", 1500, 0.085, 12, 0.16),
               ("Search - Generic", 4000, 0.041, 38, 0.06)],
}


def _kind(account) -> str:
    return "google" if "google" in account.account_id else "meta"


def _day(account, name, budget, ctr, cpc, cvr, d: date, today: date, frac: float) -> DailyRow:
    rng = random.Random(zlib.crc32(f"{account.account_id}|{name}|{d}".encode()))
    age = (today - d).days
    spend = budget * rng.uniform(0.88, 1.02)
    ctr_d = ctr * rng.uniform(0.9, 1.1)
    cvr_d = cvr * rng.uniform(0.85, 1.15)

    if name == "Leads - Lookalike" and age == 1:
        cvr_d *= 0.45                                  # CPL spike
    if name == "Retargeting 30d" and age == 1:
        ctr_d *= 0.5                                   # CTR drop
    if name == "Search - Brand" and age in (0, 1):
        cvr_d = 0                                      # tracking stopped
    if name == "Search - Generic" and age in (11, 12):
        cvr_d = 0                                      # historical tracking break
    if name == "Search - Generic" and age == 0:
        spend = budget * 1.8                           # pacing 1.8x (scaled to the hour below)
    if age == 0:
        spend *= frac                                  # only part of today has happened

    clicks = int(spend / (cpc * rng.uniform(0.92, 1.08)))
    impressions = int(clicks / ctr_d) if ctr_d else 0
    conversions = round(clicks * cvr_d)
    eid = f"{account.account_id}-{zlib.crc32(name.encode()) % 100000}"
    return DailyRow(_kind(account), eid, name, d, "ACTIVE", float(budget), round(spend, 2),
                    impressions, clicks, float(conversions), 0.0)


def fetch_daily(account, start: date, end: date) -> list[DailyRow]:
    today = clock.today(account.timezone)
    frac = clock.day_fraction(account.timezone)
    rows = []
    d = start
    while d <= min(end, today):
        for c in CAMPAIGNS[_kind(account)]:
            rows.append(_day(account, *c, d=d, today=today, frac=frac))
        d += timedelta(days=1)
    return rows


def fetch_ad_issues(account) -> list[AdIssueRow]:
    if _kind(account) != "meta":
        return []
    return [AdIssueRow("meta", f"{account.account_id}-ad-77", "Summer offer - video 3",
                       "Leads - Interests", "DISAPPROVED")]


# ---------------- Phase 2: entity-level demo data ----------------
# Planted: creative fatigue (video 3), winner/loser creatives, overlapping interest ad sets,
# a bad placement, wasted + winning search terms, a low-QS broad keyword, a POOR ad-strength RSA,
# and a budget shift from Leads - Interests to Retargeting 30d.

def _cid(account, name: str) -> str:
    return f"{account.account_id}-{zlib.crc32(name.encode()) % 100000}"


# (level, name, campaign, parent, spend, impressions, clicks, conversions, frequency, extra)
META = [
    ("adset", "LAL 1% - leads", "Leads - Lookalike", "", 39900, 240000, 2860, 258, 2.6,
     {"audiences": ["ca:lal1"], "geo": ["IN"], "age": [25, 55]}),
    ("adset", "Interests - Dental care", "Leads - Interests", "", 15200, 130000, 950, 66, 2.1,
     {"audiences": ["int:1", "int:2", "int:3"], "geo": ["IN"], "age": [25, 60]}),
    ("adset", "Interests - Health & beauty", "Leads - Interests", "", 11400, 100000, 710, 50, 2.0,
     {"audiences": ["int:2", "int:3", "int:4"], "geo": ["IN"], "age": [25, 60]}),
    ("adset", "Site visitors 30d", "Retargeting 30d", "", 13300, 52000, 1480, 178, 3.9,
     {"audiences": ["ca:web30"], "geo": ["IN"], "age": [18, 65]}),
    ("ad", "Summer - video 3", "Leads - Lookalike", "LAL 1% - leads", 14000, 98000, 590, 45, 4.6, {}),
    ("ad", "Summer - static 1", "Leads - Lookalike", "LAL 1% - leads", 16900, 90000, 1500, 150, 2.4, {}),
    ("ad", "Summer - carousel 2", "Leads - Lookalike", "LAL 1% - leads", 9000, 52000, 770, 45, 2.2, {}),
    ("ad", "Smile offer - static", "Leads - Interests", "Interests - Dental care", 15200, 130000, 950, 66, 2.1, {}),
    ("ad", "Testimonial video", "Retargeting 30d", "Site visitors 30d", 13300, 52000, 1480, 178, 3.9, {}),
    ("placement", "facebook feed", "Leads - Interests", "", 14100, 110000, 980, 82, None, {}),
    ("placement", "instagram stream", "Leads - Interests", "", 8300, 80000, 560, 30, None, {}),
    ("placement", "audience_network classic", "Leads - Interests", "", 4200, 40000, 120, 4, None, {}),
]
# prior 14 days for ads: video 3 was healthy before
META_PRIOR = {"Summer - video 3": (15000, 70000, 960, 98, 2.2)}

GOOGLE = [
    ("campaign", "Search - Brand", "Search - Brand", "", 19900, 19500, 1660, 266, None,
     {"daily_budget": 1500, "budget_lost_is": 0.02, "impression_share": 0.91}),
    ("campaign", "Search - Generic", "Search - Generic", "", 53200, 33000, 1400, 84, None,
     {"daily_budget": 4000, "budget_lost_is": 0.31, "impression_share": 0.38}),
    ("ad_group", "Implants", "Search - Generic", "", 83000, 52000, 2200, 128, None, {}),
    ("ad_group", "Braces", "Search - Generic", "", 31000, 19000, 800, 42, None, {}),
    ("keyword", "dental implants", "Search - Generic", "Implants", 40000, 21000, 1050, 70, None,
     {"match_type": "PHRASE", "quality_score": 7, "ad_relevance": "AVERAGE", "landing_page": "ABOVE_AVERAGE",
      "expected_ctr": "AVERAGE"}),
    ("keyword", "dental implants cost", "Search - Generic", "Implants", 28000, 24000, 720, 18, None,
     {"match_type": "BROAD", "quality_score": 3, "ad_relevance": "BELOW_AVERAGE", "landing_page": "AVERAGE",
      "expected_ctr": "BELOW_AVERAGE"}),
    ("keyword", "tooth implant clinic", "Search - Generic", "Implants", 15000, 7000, 430, 40, None,
     {"match_type": "EXACT", "quality_score": 8, "ad_relevance": "ABOVE_AVERAGE", "landing_page": "ABOVE_AVERAGE",
      "expected_ctr": "AVERAGE"}),
    ("keyword", "teeth braces price", "Search - Generic", "Braces", 31000, 19000, 800, 42, None,
     {"match_type": "PHRASE", "quality_score": 6, "ad_relevance": "AVERAGE", "landing_page": "AVERAGE",
      "expected_ctr": "AVERAGE"}),
    ("keyword", "acme dental", "Search - Brand", "Brand", 40000, 39000, 3300, 520, None,
     {"match_type": "EXACT", "quality_score": 10, "ad_relevance": "ABOVE_AVERAGE",
      "landing_page": "ABOVE_AVERAGE", "expected_ctr": "ABOVE_AVERAGE"}),
    ("search_term", "free dental checkup camp", "Search - Generic", "Implants", 6200, 5100, 160, 0, None,
     {"term_status": "NONE"}),
    ("search_term", "dental college admission", "Search - Generic", "Braces", 3900, 3300, 110, 0, None,
     {"term_status": "NONE"}),
    ("search_term", "how to clean teeth at home", "Search - Generic", "Braces", 1100, 2600, 40, 0, None,
     {"term_status": "NONE"}),
    ("search_term", "emergency dentist near me", "Search - Generic", "Implants", 5200, 2100, 140, 14, None,
     {"term_status": "NONE"}),
    ("search_term", "implant dentist kolkata", "Search - Generic", "Implants", 2100, 900, 55, 6, None,
     {"term_status": "NONE"}),
    ("search_term", "dental implants cost", "Search - Generic", "Implants", 9000, 7400, 230, 5, None,
     {"term_status": "ADDED"}),
    ("ad", "Implants from ₹19,999 | Book a consult", "Search - Generic", "Implants", 52000, 40000, 1600, 90, None,
     {"ad_strength": "POOR", "headlines": 5}),
    ("ad", "Acme Dental | Official site", "Search - Brand", "Brand", 40000, 39000, 3300, 520, None,
     {"ad_strength": "EXCELLENT", "headlines": 15}),
]


def fetch_entities(account, level: str, start: date, end: date) -> list:
    from . import EntityRow

    kind = _kind(account)
    prior = end < clock.today(account.timezone) - timedelta(days=7)
    out = []
    for lv, name, camp, parent, spend, impr, clicks, conv, freq, extra in (META if kind == "meta" else GOOGLE):
        if lv != level:
            continue
        if prior and level == "ad" and name in META_PRIOR:
            spend, impr, clicks, conv, freq = META_PRIOR[name]
        out.append(EntityRow(
            platform=kind, level=level, entity_id=f"{account.account_id}:{level}:{zlib.crc32(name.encode())}",
            name=name, campaign_id=_cid(account, camp), campaign_name=camp,
            parent_id=f"p{zlib.crc32(parent.encode())}" if parent else "", parent_name=parent,
            status="ACTIVE" if kind == "meta" else "ENABLED", spend=float(spend), impressions=impr,
            clicks=clicks, conversions=float(conv), conv_value=0.0,
            reach=int(impr / freq) if freq else None, frequency=freq, extra=dict(extra)))
    return out
