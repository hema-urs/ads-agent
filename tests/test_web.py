import json

from adsagent import config
from adsagent.web import Demo


def test_dashboard_flow(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    d = Demo()
    assert "alerts" in d.run("hourly")["message"]
    d.run("weekly")
    st = d.state()
    json.dumps(st, default=str)
    assert st["alerts"] and st["suggestions"] and any(a["status"] == "pending" for a in st["changes"])
    assert any("Slack" in f["label"] or f["text"] for f in st["feed"])
    camp = next(c for c in st["account"] if c["budget"])
    assert d.budget(camp["id"], camp["platform"], 50)["status"] == "blocked"
    assert d.budget(camp["id"], camp["platform"], 10)["status"] == "pending"
    try:
        d.writes(True)
        bundle = next(a["bundle"] for a in d.state()["changes"] if a["status"] == "pending")
        d.decide(bundle, True, "")
        assert any(a["status"] == "executed" for a in d.state()["changes"])
    finally:
        config.WRITE_ENABLED = False
    out = d.draft({"objective": "leads", "daily_budget": 1500, "locations": "Kolkata",
                   "landing_page": "https://example.com/implants", "offer": "Free consultation"})
    assert out["status"] == "pending" and d.state()["drafts"]
