from datetime import date, timedelta
from types import SimpleNamespace

from adsagent.config import DEFAULT_THRESHOLDS
from adsagent.rules import evaluate

DAY = date(2026, 12, 8)
TH = dict(DEFAULT_THRESHOLDS)


def row(d, spend=1000.0, impressions=10000, clicks=200, conversions=10.0, budget=1000.0, eid="c1"):
    return SimpleNamespace(platform="google", entity_id=eid, entity_name="Search", date=d, status="ENABLED",
                           daily_budget=budget, spend=spend, impressions=impressions, clicks=clicks,
                           conversions=conversions, conv_value=0.0)


def history(**today_overrides):
    rows = [row(DAY - timedelta(days=i)) for i in range(1, 8)]
    return rows + [row(DAY, **today_overrides)]


def rules_fired(rows, **kw):
    return {a.rule for a in evaluate(rows, DAY, TH, "INR", **kw)}


def test_normal_day_raises_nothing():
    assert rules_fired(history()) == set()


def test_cpl_spike():
    assert "cpl_spike" in rules_fired(history(conversions=5))       # CPL 200 vs 100


def test_cpl_spike_needs_volume():
    assert "cpl_spike" not in rules_fired(history(conversions=2))   # too few conversions to judge


def test_tracking_stopped():
    assert "tracking" in rules_fired(history(conversions=0))


def test_tracking_not_flagged_early_in_day():
    # 10% of the day: ~1 conversion expected, zero is not suspicious yet
    assert "tracking" not in rules_fired(history(conversions=0, spend=100), day_frac=0.1)


def test_ctr_drop():
    assert "ctr_drop" in rules_fired(history(clicks=100))           # 1% vs 2%


def test_pacing_high_and_low():
    assert "pacing_high" in rules_fired(history(spend=800), day_frac=0.5)   # 1.6x
    assert "pacing_low" in rules_fired(history(spend=200), day_frac=0.5)    # 0.4x
    assert not {"pacing_high", "pacing_low"} & rules_fired(history(spend=500), day_frac=0.5)


def test_no_pacing_on_full_days():
    assert not {"pacing_high", "pacing_low"} & rules_fired(history(spend=3000))


def test_paused_campaign_ignored():
    rows = history(conversions=0)
    rows[-1].status = "PAUSED"
    assert rules_fired(rows) == set()


def test_ad_issue():
    issue = SimpleNamespace(platform="meta", ad_id="1", ad_name="Video 3", campaign_name="Leads",
                            review_status="DISAPPROVED")
    alerts = evaluate(history(), DAY, TH, "INR", ad_issues=[issue])
    assert alerts[0].rule == "ad_issue" and alerts[0].severity == "high"


def test_per_client_threshold():
    th = {**TH, "cpl_spike_pct": 150}
    assert not {a.rule for a in evaluate(history(conversions=5), DAY, th, "INR")}
