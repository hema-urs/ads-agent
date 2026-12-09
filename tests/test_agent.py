"""The agent loop with a stubbed Claude API: tool dispatch, client isolation, audit logging."""
import json
from types import SimpleNamespace

from sqlalchemy import select

from adsagent import collect, config, db
from adsagent.agent import ClientAgent


def _client(cid="acme"):
    return config.Client(id=cid, name=cid.title(), timezone="Asia/Kolkata", currency="INR",
                         slack_channel="", sheet_id="",
                         accounts=[config.Account("demo", f"{cid}-meta", timezone="Asia/Kolkata")],
                         thresholds=dict(config.DEFAULT_THRESHOLDS))


def _resp(stop, content):
    usage = SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=0)
    return SimpleNamespace(stop_reason=stop, content=content, model="stub", usage=usage)


class StubAPI:
    """First call asks for a tool, second call answers using the tool result."""
    def __init__(self):
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        if len(self.calls) == 1:
            return _resp("tool_use", [SimpleNamespace(type="tool_use", id="t1", name="get_daily_series",
                                                      input={"date_from": "2000-01-01", "date_to": "2100-01-01",
                                                             "campaign_id": ""})])
        result = kw["messages"][-1]["content"][0]["content"]
        days = len(json.loads(result)["series"])
        return _resp("end_turn", [SimpleNamespace(type="text", text=f"{days} days of data")])


def test_tool_loop_and_isolation():
    db.init_db()
    collect.backfill(_client("acme"), days=10)
    collect.backfill(_client("other"), days=20)

    agent = ClientAgent(_client("acme"))
    agent.api = StubAPI()
    answer = agent.ask("How are we doing?")

    assert answer == "11 days of data"          # only acme's 11 days, never the other client's 21
    first = agent.api.calls[0]
    assert first["fallbacks"] == "default" and first["tools"][0]["strict"] is True
    assert "Acme" in first["messages"][0]["content"]

    with db.SessionLocal() as s:
        events = [a.event for a in s.scalars(select(db.AuditLog).where(db.AuditLog.client_id == "acme"))]
    assert {"agent_request", "tool_call", "agent_answer"} <= set(events)


def test_tool_error_goes_back_to_model():
    agent = ClientAgent(_client("acme"))
    out = agent.get_period_report("2020-01-01", "2026-01-01")
    assert "error" in out
