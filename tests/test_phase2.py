"""Phase 2: detectors on the planted demo data, the number checker, and the LLM fallback path."""
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from adsagent import collect, config, db, jobs, suggest
from adsagent.agent import ClientAgent
from adsagent.detectors import Finding


def _client(cid="p2"):
    tz = "Asia/Kolkata"
    return config.Client(id=cid, name="Acme Dental", timezone=tz, currency="INR", slack_channel="", sheet_id="",
                         accounts=[config.Account("demo", f"{cid}-meta", timezone=tz),
                                   config.Account("demo", f"{cid}-google", timezone=tz)],
                         thresholds=dict(config.DEFAULT_THRESHOLDS))


@pytest.fixture(scope="module")
def findings():
    db.init_db()
    c = _client()
    collect.backfill(c, days=30)
    return suggest.find(c)


def by_kind(findings, kind):
    return [f for f in findings if f.kind == kind]


def test_every_planted_problem_is_found(findings):
    assert {f.kind for f in findings} == {
        "keyword", "creative_fatigue", "negative_keywords", "placement", "budget_shift",
        "audience_overlap", "ad_strength", "add_keywords", "creative_ranking"}


def test_findings_sorted_by_value(findings):
    values = [f.value for f in findings]
    assert values == sorted(values, reverse=True)


def test_negative_keywords_skip_terms_already_added(findings):
    neg = by_kind(findings, "negative_keywords")[0]
    text = " ".join(neg.facts)
    assert "free dental checkup camp" in text and "dental implants cost" not in text


def test_budget_shift_respects_20_percent_and_skips_unlimited_brand(findings):
    shifts = by_kind(findings, "budget_shift")
    assert len(shifts) == 1 and shifts[0].platform == "meta"   # Google Brand isn't budget-limited
    assert "₹200/day" in shifts[0].action                       # 20% of the ₹1,000 receiver budget


def test_fatigued_ad_not_also_ranked_as_loser(findings):
    assert "video 3" in by_kind(findings, "creative_fatigue")[0].entity
    assert all("video 3" not in f.entity for f in by_kind(findings, "creative_ranking"))


# ---------- number checker ----------
F = Finding("keyword", "google", "Search - Generic", 'keyword "x"', "Keyword costs 2.3x the campaign CPL",
            ["Spend (30 days): ₹28,000", "CPL ₹1,556 vs campaign ₹674"], "Switch to phrase match",
            "Up to ₹15,872 a month", 15872.0)


def sug(**text):
    base = {"finding_ids": [1], "title": "Fix keyword", "issue": "", "data": "", "action": "", "impact": ""}
    return {**base, **text}


def test_verify_accepts_numbers_from_the_finding():
    assert suggest.verify(sug(data="CPL ₹1,556 vs ₹674 on ₹28,000 spend", impact="₹15,872 a month"), {1: F})[0]


def test_verify_tolerates_rounding_and_small_counts():
    assert suggest.verify(sug(data="CPL ₹1,555", action="test 2 ads for 7 days"), {1: F})[0]


def test_verify_rejects_invented_numbers():
    ok, bad = suggest.verify(sug(impact="Saves ₹40,000 a month and 25 leads"), {1: F})
    assert not ok and 40000 in bad and 25 in bad


def test_verify_rejects_unknown_finding_id():
    assert not suggest.verify(sug(finding_ids=[9]), {1: F})[0]


# ---------- LLM stage with a stubbed API ----------
class StubAPI:
    def __init__(self, out):
        self.out, self.kw = out, None
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.kw = kw
        return SimpleNamespace(stop_reason="end_turn", model="stub",
                               usage=SimpleNamespace(input_tokens=1, output_tokens=1),
                               content=[SimpleNamespace(type="text", text=json.dumps(self.out))])


def test_llm_output_is_checked_and_falls_back(findings):
    fs = findings[:4]
    good = dict(finding_ids=[1], title="Tighten broad keyword", priority="high",
                issue=fs[0].issue, data="; ".join(fs[0].facts), action=fs[0].action, impact=fs[0].impact)
    invented = dict(finding_ids=[2], title="Refresh video", priority="high", issue="Fatigue",
                    data="CTR fell", action="Replace it", impact="Saves ₹99,999 a month")
    api = StubAPI({"suggestions": [good, invented], "skipped": [{"finding_id": 3, "reason": "minor"}]})
    out = suggest.write_with_llm(_client(), fs, api=api)

    assert api.kw["output_config"]["format"]["type"] == "json_schema"
    assert api.kw["fallbacks"] == "default"
    sources = [(o["title"], o["source"]) for o in out]
    assert ("Tighten broad keyword", "llm") in sources
    assert all("99,999" not in o["impact"] for o in out)              # invented figure never shipped
    assert any(o["source"] == "rule" and o["findings"][0] is fs[1] for o in out)   # fell back
    assert all(o["findings"][0] is not fs[2] for o in out)             # skipped by the model
    assert any(o["findings"][0] is fs[3] and o["priority"] == "low" for o in out)  # forgotten, kept


def test_weekly_stores_suggestions_and_accuracy():
    c = _client()
    sugs = jobs.weekly(c, use_llm=False)
    assert len(sugs) == 9 and sugs[0].priority == "high"
    with db.SessionLocal.begin() as s:
        rows = list(s.scalars(select(db.Suggestion).where(db.Suggestion.client_id == c.id)))
        rows[0].status, rows[1].status, rows[2].status = "useful", "useful", "wrong"
    acc = jobs.accuracy(c.id)
    assert acc["reviewed"] == 3 and acc["accuracy"] == pytest.approx(2 / 3)


def test_agent_breakdown_tool():
    out = ClientAgent(_client()).get_breakdown("search_term", "spend", 3)
    assert len(out["rows"]) == 3 and out["rows"][0]["spend"] >= out["rows"][1]["spend"]


def test_underperforming_ad_group():
    from adsagent.config import DEFAULT_THRESHOLDS
    from adsagent.detectors import Detect

    def ag(name, spend, conv):
        return SimpleNamespace(platform="google", level="ad_group", entity_id=name, name=name, campaign_id="c1",
                               campaign_name="Generic", parent_id="", parent_name="", status="ENABLED",
                               spend=spend, impressions=10000, clicks=300, conversions=conv, extra={})
    data = {("google", "ad_group", "recent"): [ag("Good", 10000, 50), ag("Bad", 4000, 5), ag("Dead", 1000, 0)]}
    camp = {("google", "c1"): {"cpl": 15000 / 55}}
    found = Detect(DEFAULT_THRESHOLDS, "INR", data, camp, camp, {"recent": 14, "prior": 14, "long": 30}) \
        .underperformers()
    names = {f.entity for f in found}
    assert names == {'ad group "Bad"', 'ad group "Dead"'}   # 800 CPL vs 273; 1,000 spent with 0 conversions
