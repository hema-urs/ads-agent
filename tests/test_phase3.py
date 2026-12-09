"""Phase 3: approvals, hard limits, dry run vs write, bundles, undo, drafting."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from adsagent import actions, collect, config, db, drafting
from adsagent.connectors import demo


def _client(cid="p3"):
    tz = "Asia/Kolkata"
    return config.Client(id=cid, name="Acme Dental", timezone=tz, currency="INR", slack_channel="", sheet_id="",
                         accounts=[config.Account("demo", f"{cid}-meta", timezone=tz),
                                   config.Account("demo", f"{cid}-google", timezone=tz)],
                         thresholds=dict(config.DEFAULT_THRESHOLDS), approvers=["U_BOSS"],
                         brand={"avoid": ["cheap"]})


@pytest.fixture
def c(request):
    db.init_db()
    cl = _client(f"p3{request.node.name[-12:]}")     # fresh accounts per test
    collect.backfill(cl, days=10)
    return cl


@pytest.fixture
def writes_on(monkeypatch):
    monkeypatch.setattr(config, "WRITE_ENABLED", True)


def camp(c, platform, name):
    return demo._cid(c.account(platform), name)


def state(c, platform, target):
    from adsagent.writers import demo_write
    return demo_write.get_state(c.account(platform), None, target)


def budget(c, name, new, bundle=""):
    return actions.propose(c, "meta", "set_budget", "campaign", camp(c, "meta", name), {"daily_budget": new},
                           "test", bundle=bundle)


def test_dry_run_by_default_changes_nothing(c):
    a = budget(c, "Retargeting 30d", 1100)
    assert a.status == "pending"
    done = actions.decide(a.bundle, True, "me", c)
    assert done[0].status == "dry_run"
    assert state(c, "meta", a.target_id)["daily_budget"] == 1000


def test_approved_change_is_written(c, writes_on):
    a = budget(c, "Retargeting 30d", 1150)
    assert actions.decide(a.bundle, True, "me", c)[0].status == "executed"
    assert state(c, "meta", a.target_id)["daily_budget"] == 1150


def test_over_20_percent_blocked_at_proposal(c):
    a = budget(c, "Retargeting 30d", 1250)
    assert a.status == "blocked" and "20%/day" in a.result


def test_20_percent_is_cumulative_per_day(c, writes_on):
    first = budget(c, "Retargeting 30d", 1150)
    actions.decide(first.bundle, True, "me", c)
    second = budget(c, "Retargeting 30d", 1250)          # +8.7% on top, but +25% vs the day's start
    assert second.status == "blocked" and "₹1,000" in second.result


def test_rejected_change_never_runs(c, writes_on):
    a = budget(c, "Retargeting 30d", 1100)
    assert actions.decide(a.bundle, False, "me", c)[0].status == "rejected"
    assert state(c, "meta", a.target_id)["daily_budget"] == 1000


def test_slack_approval_needs_listed_approver(c):
    a = budget(c, "Retargeting 30d", 1100)
    with pytest.raises(actions.ActionError):
        actions.decide(a.bundle, True, "U_RANDOM", c, via="slack")
    assert actions.decide(a.bundle, True, "U_BOSS", c, via="slack")[0].status == "dry_run"


def test_stale_state_blocks_execution(c, writes_on):
    from adsagent.writers import demo_write
    a = budget(c, "Retargeting 30d", 1100)
    demo_write.set_budget(c.account("meta"), "campaign", a.target_id, 900)   # someone changed it in Ads Manager
    done = actions.decide(a.bundle, True, "me", c)
    assert done[0].status == "blocked" and "changed since proposal" in done[0].result


def test_bundle_is_all_or_nothing(c, writes_on):
    ok = budget(c, "Leads - Interests", 1800, bundle="bx")
    bad = actions.propose(c, "meta", "set_budget", "campaign", camp(c, "meta", "Retargeting 30d"),
                          {"daily_budget": 1200}, "t", bundle="bx")
    from adsagent.writers import demo_write
    demo_write.set_budget(c.account("meta"), "campaign", bad.target_id, 950)   # makes the 2nd one stale
    done = actions.decide("bx", True, "me", c)
    assert all(a.status == "blocked" for a in done)
    assert state(c, "meta", ok.target_id)["daily_budget"] == 2000              # first one not applied either


def test_old_approval_expires(c):
    a = budget(c, "Retargeting 30d", 1100)
    with db.SessionLocal.begin() as s:
        s.get(db.Action, a.id).created_at = datetime.now(timezone.utc) - timedelta(hours=72)
    assert actions.decide(a.bundle, True, "me", c)[0].status == "expired"


def test_daily_action_limit(c):
    c.thresholds["max_actions_per_day"] = 1
    actions.decide(budget(c, "Retargeting 30d", 1100).bundle, True, "me", c)
    assert budget(c, "Leads - Interests", 1900).status == "blocked"


def test_pause_and_undo(c, writes_on):
    ad = f"{c.account('meta').account_id}:ad:{__import__('zlib').crc32(b'Summer - video 3')}"
    a = actions.propose(c, "meta", "pause", "ad", ad, {}, "fatigue")
    actions.decide(a.bundle, True, "me", c)
    assert state(c, "meta", ad)["status"] == "PAUSED"
    u = actions.undo(c, a.id, "me")
    assert u.type == "enable" and u.status == "pending"          # undo also needs approval
    actions.decide(u.bundle, True, "me", c)
    assert state(c, "meta", ad)["status"] == "ACTIVE"


def test_unknown_target_blocked(c):
    a = actions.propose(c, "google", "pause", "campaign", "not-a-campaign", {}, "x")
    assert a.status == "blocked" and "not found" in a.result


def test_negative_keyword_rules(c):
    t = camp(c, "google", "Search - Generic")
    bad = actions.propose(c, "google", "add_negatives", "campaign", t, {"terms": [{"text": "x", "match_type": "BROAD"}]}, "")
    assert bad.status == "blocked"


# ---------------- drafting ----------------
class StubAPI:
    def __init__(self, *outs):
        self.outs, self.calls = list(outs), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(stop_reason="end_turn", model="stub",
                               usage=SimpleNamespace(input_tokens=1, output_tokens=1),
                               content=[SimpleNamespace(type="text", text=json.dumps(self.outs.pop(0)))])


def google_copy(headlines):
    return {"campaign_name": "Implants - Kolkata - Search", "negative_keywords": ["jobs", "free course"],
            "ad_groups": [{"name": "Implants", "keywords": [{"text": "Dental Implants Kolkata", "match_type": "PHRASE"}],
                           "headlines": headlines,
                           "descriptions": ["Book a free implant consultation and 3D scan this month.",
                                            "Experienced implant dentists. EMI options available."]}]}


GOOD = ["Dental Implants in Kolkata", "Free Implant Consultation", "Book Your 3D Scan Today"]
BRIEF = {"platform": "google", "objective": "leads", "daily_budget": 1500, "locations": ["Kolkata"],
         "landing_page": "https://example.com/implants", "offer": "Free consultation"}


def test_copy_rules_drop_bad_lines(c):
    bad = ["This headline is far too long for Google Ads", "Huge offer!", "Cheap implants", "FREE CONSULTATION"]
    d, a, warnings = drafting.create(c, BRIEF, api=StubAPI(google_copy(GOOD + bad)))
    heads = d.plan["ad_groups"][0]["headlines"]
    assert heads == GOOD and len(warnings) == 4
    assert d.plan["daily_budget"] == 1500 and d.plan["final_url"] == BRIEF["landing_page"]   # from brief, not LLM
    assert d.plan["ad_groups"][0]["keywords"][0]["text"] == "dental implants kolkata"
    assert a.type == "create_draft" and a.status == "pending"


def test_copy_retry_when_too_little_survives(c):
    api = StubAPI(google_copy(["Way too long headline number one here", "Nope!"]), google_copy(GOOD))
    d, _, _ = drafting.create(c, BRIEF, api=api)
    assert len(api.calls) == 2 and "broke the rules" in api.calls[1]["messages"][-1]["content"]
    assert d.plan["ad_groups"][0]["headlines"] == GOOD


def test_brief_validation(c):
    with pytest.raises(ValueError):
        drafting.create(c, {**BRIEF, "landing_page": "http://insecure.example"}, api=StubAPI())
    with pytest.raises(ValueError):
        drafting.create(c, {k: v for k, v in BRIEF.items() if k != "offer"}, api=StubAPI())


def test_draft_budget_cap_and_creation(c, writes_on):
    big = drafting.create(c, {**BRIEF, "daily_budget": 9000}, api=StubAPI(google_copy(GOOD)))[1]
    assert big.status == "blocked" and "50%" in big.result          # Google budgets total 5,500 today
    d, a, _ = drafting.create(c, BRIEF, api=StubAPI(google_copy(GOOD)))
    done = actions.decide(a.bundle, True, "me", c)
    assert done[0].status == "executed"
    with db.SessionLocal() as s:
        assert s.get(db.Draft, d.id).status == "created"
    assert "PAUSED" in done[0].result


def test_meta_copy_validation():
    plan = {"campaign_name": "x", "adset_name": "y", "interests": ["Dentistry"], "variations": [
        {"angle": "offer", "primary_text": "Free consult this month.", "headline": "Smile again", "description": "Book now", "cta": "BOOK_NOW"},
        {"angle": "proof", "primary_text": "15 years of implants.", "headline": "A" * 41, "description": "x", "cta": "LEARN_MORE"},
        {"angle": "pain", "primary_text": "Missing teeth?", "headline": "Fix it", "description": "Talk to us", "cta": "CONTACT_US"}]}
    clean, problems = drafting.validate_meta(plan, [])
    assert [v["angle"] for v in clean["variations"]] == ["offer", "pain"] and "headline over 40" in problems[0]
