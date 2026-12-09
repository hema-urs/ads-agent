"""Platform connectors. Each returns the same shapes, so everything downstream is platform-agnostic.

fetch_daily(account, start, end) -> list[DailyRow]   campaign-level, one row per campaign per day
fetch_ad_issues(account)         -> list[AdIssueRow] disapproved / limited ads right now
fetch_entities(account, level, start, end) -> list[EntityRow]  Phase 2: totals per entity for a window

Levels: meta: adset, ad, placement   google: campaign, ad_group, keyword, search_term, ad
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

LEVELS = {"meta": ("adset", "ad", "placement"),
          "google": ("campaign", "ad_group", "keyword", "search_term", "ad")}


@dataclass
class DailyRow:
    platform: str
    entity_id: str
    entity_name: str
    date: date
    status: str
    daily_budget: float | None
    spend: float
    impressions: int
    clicks: int
    conversions: float
    conv_value: float


@dataclass
class AdIssueRow:
    platform: str
    ad_id: str
    ad_name: str
    campaign_name: str
    review_status: str


@dataclass
class EntityRow:
    """Totals for one ad set / ad / keyword / search term / placement over a date window."""
    platform: str
    level: str
    entity_id: str
    name: str
    campaign_id: str
    campaign_name: str
    parent_id: str = ""          # ad set / ad group
    parent_name: str = ""
    status: str = ""
    spend: float = 0.0
    impressions: int = 0
    clicks: int = 0
    conversions: float = 0.0
    conv_value: float = 0.0
    reach: int | None = None
    frequency: float | None = None
    extra: dict = field(default_factory=dict)  # quality score, match type, ad strength, targeting, ...


def get_connector(platform: str):
    if platform == "meta":
        from . import meta
        return meta
    if platform == "google":
        from . import google_ads
        return google_ads
    if platform == "demo":
        from . import demo
        return demo
    raise ValueError(f"Unknown platform: {platform}")
