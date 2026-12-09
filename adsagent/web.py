"""Local demo dashboard: `python -m adsagent web` then open http://localhost:8000

Runs on the demo accounts of "Acme Dental" with its own database (demo/web.db), so it never touches a
real account or your real data. Every button calls the same code the scheduler and Slack bot use:
alerts, the daily report, weekly suggestions, approvals with the hard limits, drafts, chat, audit log.

Only listens on 127.0.0.1 and has no login: it is a demo, not the production dashboard.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import traceback
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from .config import ROOT

HTML = Path(__file__).with_name("webui.html")


def launch(argv: list[str]) -> None:
    """Start the dashboard in a child process with demo-only settings."""
    db_file = ROOT / "demo" / "web.db"
    db_file.unlink(missing_ok=True)
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db_file}", "CLIENTS_FILE": str(ROOT / "demo" / "clients.yaml"),
           "SLACK_BOT_TOKEN": "", "WRITE_ENABLED": "false", "PYTHONIOENCODING": "utf-8"}
    try:
        code = subprocess.call([sys.executable, "-m", "adsagent", "_web", *argv], env=env, cwd=ROOT)
    except KeyboardInterrupt:
        code = 0
    raise SystemExit(code)


class Demo:
    """All dashboard state and actions. One instance, one client."""

    def __init__(self):
        from . import config, db, jobs
        db.init_db()
        self.c = config.get_client("acme")
        self.has_claude = bool(os.getenv("ANTHROPIC_API_KEY"))
        self.feed: list[dict] = []        # what would have been posted to Slack
        self.summary: str | None = None
        self.answers: list[dict] = []
        self.steps_done: set[str] = set()
        with self._capture("Data loaded"):
            jobs.collect.backfill(self.c)

    # ---------- helpers ----------
    @contextlib.contextmanager
    def _capture(self, label: str):
        """Slack posts print to stdout when there's no Slack token: collect them for the Slack panel."""
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            yield
        for chunk in buf.getvalue().split("\n--- Slack ")[1:]:
            channel, _, text = chunk.partition(" ---\n")
            if text.strip():
                self.feed.append({"label": label, "channel": channel, "text": text.strip()})

    def _yesterday(self):
        from . import clock
        return clock.today(self.c.timezone) - timedelta(days=1)

    # ---------- reads ----------
    def state(self) -> dict:
        from sqlalchemy import select

        from . import actions, clock, config, db, jobs, metrics
        c = self.c
        y = self._yesterday()
        today = clock.today(c.timezone)
        with db.SessionLocal() as s:
            rows = db.metrics_between(s, c.id, today - timedelta(days=30), today)
            alerts = list(s.scalars(select(db.Alert).where(db.Alert.client_id == c.id).order_by(db.Alert.id.desc())))
            sugs = list(s.scalars(select(db.Suggestion).where(db.Suggestion.client_id == c.id)
                                  .order_by(db.Suggestion.value.desc())))
            acts = list(s.scalars(select(db.Action).where(db.Action.client_id == c.id).order_by(db.Action.id.desc())))
            drafts = list(s.scalars(select(db.Draft).where(db.Draft.client_id == c.id).order_by(db.Draft.id.desc())))
            audit = list(s.scalars(select(db.AuditLog).where(db.AuditLog.client_id == c.id)
                                   .order_by(db.AuditLog.id.desc()).limit(60)))

        report = metrics.period_report(jobs._rows_for(c, y), y, y)
        series = []
        for i in range(30, -1, -1):
            d = today - timedelta(days=i)
            day = [r for r in rows if r.date == d]
            t = metrics.totals(day)
            series.append({"date": d.isoformat(), "partial": d == today,
                           "meta": round(sum(r.spend for r in day if r.platform == "meta"), 2),
                           "google": round(sum(r.spend for r in day if r.platform == "google"), 2),
                           "conversions": t["conversions"], "cpl": t["cpl"]})

        def act(a):
            p, b = a.payload, a.before
            return {"id": a.id, "bundle": a.bundle, "status": a.status, "type": a.type, "platform": a.platform,
                    "level": a.level, "target": a.target_name, "target_id": a.target_id,
                    "before": b.get("daily_budget"), "after": p.get("daily_budget"),
                    "before_status": b.get("status"), "terms": [t.get("text") for t in p.get("terms", [])],
                    "text": actions.describe(a, c.currency), "result": a.result, "reason": a.reason,
                    "by": a.proposed_by, "decided_by": a.decided_by,
                    "created": a.created_at.strftime("%d %b %H:%M") if a.created_at else ""}

        return {
            "client": {"name": c.name, "currency": c.currency, "channel": c.slack_channel,
                       "approvers": c.approvers, "limits": {k: c.thresholds[k] for k in (
                           "max_budget_change_pct", "max_actions_per_day", "approval_valid_hours")}},
            "has_claude": self.has_claude, "write_enabled": config.WRITE_ENABLED,
            "yesterday": y.isoformat(), "today": today.isoformat(), "steps": sorted(self.steps_done),
            "report": report, "series": series, "summary": self.summary,
            "alerts": [{"id": a.id, "severity": a.severity, "rule": a.rule, "period": a.period,
                        "message": a.message} for a in alerts],
            "suggestions": [{"id": s.id, "title": s.title, "issue": s.issue, "data": s.data, "action": s.action,
                             "impact": s.impact, "priority": s.priority, "value": s.value, "source": s.source,
                             "status": s.status, "kinds": s.kinds,
                             "changes": [act(a) for a in acts if a.bundle == f"s{s.id}"]} for s in sugs],
            "changes": [act(a) for a in acts],
            "drafts": [{"id": d.id, "platform": d.platform, "plan": d.plan, "status": d.status,
                        "changes": [act(a) for a in acts if a.type == "create_draft"
                                    and a.payload.get("draft_id") == d.id]} for d in drafts],
            "account": self._account(),
            "feed": self.feed[-40:][::-1], "answers": self.answers,
            "audit": [{"ts": a.ts.strftime("%H:%M:%S"), "actor": a.actor, "event": a.event,
                       "detail": a.detail[:300]} for a in audit],
        }

    def _account(self) -> list[dict]:
        """Live state of the demo ad account, so approved changes are visible."""
        from sqlalchemy import select

        from . import db
        from .connectors import demo
        from .writers import demo_write
        out = []
        for acct in self.c.accounts:
            kind = demo._kind(acct)
            for name, *_ in demo.CAMPAIGNS[kind]:
                cid = demo._cid(acct, name)
                st = demo_write.get_state(acct, "campaign", cid)
                out.append({"platform": kind, "id": cid, "name": name, "status": st["status"],
                            "budget": st["daily_budget"], "negatives": st.get("negatives", []), "draft": False})
            with db.SessionLocal() as s:
                for row in s.scalars(select(db.DemoState).where(db.DemoState.client_id == acct.account_id)):
                    st = json.loads(row.data_json)
                    if "-draft-" in row.entity_id:
                        out.append({"platform": kind, "id": row.entity_id, "name": st["name"], "status": st["status"],
                                    "budget": st["daily_budget"], "negatives": [], "draft": True})
                    elif ":ad:" in row.entity_id or ":adset:" in row.entity_id:
                        out.append({"platform": kind, "id": row.entity_id, "name": st["name"], "status": st["status"],
                                    "budget": None, "negatives": [], "draft": False, "level": "ad"})
        return out

    # ---------- actions ----------
    def run(self, step: str) -> dict:
        from . import analyze, jobs
        if step == "hourly":
            with self._capture("Hourly check"):
                new = jobs.hourly(self.c)
            self.steps_done.add("hourly")
            return {"message": f"{len(new)} new alerts" if new else "No new alerts (each alert is sent once)"}
        if step == "daily":
            with self._capture("Daily report"):
                self.summary = jobs.daily(self.c, write_summary=self.has_claude)
            self.steps_done.add("daily")
            return {"message": "Daily report done" + ("" if self.has_claude else
                                                       " (Claude is off: no written summary)")}
        if step == "weekly":
            with self._capture("Weekly suggestions"):
                analyze.pull(self.c)
                sugs = jobs.weekly(self.c, use_llm=self.has_claude)
            self.steps_done.add("weekly")
            return {"message": f"{len(sugs)} suggestions"}
        if step == "backtest":
            found = jobs.backtest(self.c, 30)
            return {"message": f"{len(found)} alerts in the last 30 days",
                    "items": [{"period": a.period, "severity": a.severity, "message": a.message}
                              for a in sorted(found, key=lambda a: a.period)]}
        raise ValueError(f"Unknown step {step}")

    def decide(self, bundle: str, approve: bool, by: str) -> dict:
        from . import actions
        if by == "intruder":
            actions.decide(bundle, approve, "U_NOT_LISTED", self.c, via="slack")
        acts = actions.decide(bundle, approve, by or "demo-approver", self.c)
        return {"message": "; ".join(f"#{a.id} {a.status.replace('_', ' ')}" for a in acts)}

    def writes(self, on: bool) -> dict:
        from . import config
        config.WRITE_ENABLED = bool(on)
        return {"message": "Writes ON: approved changes are sent to the (demo) ad account" if on
                else "Writes OFF: approved changes are a dry run"}

    def budget(self, campaign_id: str, platform: str, pct: float) -> dict:
        from . import actions
        acct = next(a for a in self.c.accounts if platform in a.account_id)
        from .writers import demo_write
        st = demo_write.get_state(acct, "campaign", campaign_id)
        new = round(st["daily_budget"] * (1 + pct / 100))
        a = actions.propose(self.c, platform, "set_budget", "campaign", campaign_id, {"daily_budget": new},
                            reason=f"Requested from the dashboard: {pct:+g}%", proposed_by="user:dashboard",
                            target_name=st["name"])
        return {"message": f"{a.status.upper()}: {actions.describe(a, self.c.currency)}"
                           + (f" — {a.result}" if a.result else ""), "status": a.status}

    def pause(self, campaign_id: str, platform: str) -> dict:
        from . import actions
        a = actions.propose(self.c, platform, "pause", "campaign", campaign_id, {},
                            reason="Requested from the dashboard", proposed_by="user:dashboard")
        return {"message": f"{a.status.upper()}: {actions.describe(a, self.c.currency)}", "status": a.status}

    def undo(self, action_id: int) -> dict:
        from . import actions
        a = actions.undo(self.c, int(action_id), "demo-approver")
        return {"message": f"Undo proposed as #{a.id}: {actions.describe(a, self.c.currency)}"}

    def feedback(self, sid: int, useful: bool) -> dict:
        from . import db
        with db.SessionLocal.begin() as s:
            row = s.get(db.Suggestion, int(sid))
            row.status, row.reviewed_by = ("useful" if useful else "wrong"), "demo-reviewer"
        db.audit(self.c.id, "user", "suggestion_feedback", suggestion=sid, useful=useful)
        from . import jobs
        return {"message": "Thanks, recorded", "accuracy": jobs.accuracy(self.c.id)}

    def draft(self, brief: dict) -> dict:
        from . import drafting
        from .demo import _StubClaude
        brief = {k: v for k, v in brief.items() if v not in ("", None, [])}
        for k in ("locations", "keywords_hint"):
            if isinstance(brief.get(k), str):
                brief[k] = [x.strip() for x in brief[k].split(",") if x.strip()]
        brief["platform"] = "google"
        d, a, warnings = drafting.create(self.c, brief, api=None if self.has_claude else _StubClaude(),
                                         proposed_by="user:dashboard")
        return {"message": f"Draft #{d.id} ready, waiting for approval", "warnings": warnings,
                "status": a.status, "result": a.result}

    def ask(self, q: str) -> dict:
        if not self.has_claude:
            raise ValueError("Chat needs ANTHROPIC_API_KEY in .env")
        from .agent import ClientAgent
        with self._capture("Chat"):
            answer = ClientAgent(self.c).ask(q)
        self.answers.append({"q": q, "a": answer})
        return {"message": "Answered"}


def serve(argv: list[str]) -> None:
    port = 8000
    for a in argv:
        if a.startswith("--port="):
            port = int(a.split("=", 1)[1])
    print("Loading demo data…")
    demo = Demo()
    page = HTML.read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code: int, body: bytes, ctype: str = "application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                return self._send(200, page, "text/html; charset=utf-8")
            if self.path == "/api/state":
                return self._send(200, json.dumps(demo.state(), default=str).encode())
            self._send(404, b'{"error":"not found"}')

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            route = self.path.removeprefix("/api/")
            try:
                if route.startswith("run/"):
                    out = demo.run(route[4:])
                elif route == "decide":
                    out = demo.decide(body["bundle"], body["approve"], body.get("by", ""))
                elif route == "writes":
                    out = demo.writes(body["on"])
                elif route == "budget":
                    out = demo.budget(body["campaign_id"], body["platform"], float(body["pct"]))
                elif route == "pause":
                    out = demo.pause(body["campaign_id"], body["platform"])
                elif route == "undo":
                    out = demo.undo(body["id"])
                elif route == "feedback":
                    out = demo.feedback(body["id"], body["useful"])
                elif route == "draft":
                    out = demo.draft(body)
                elif route == "ask":
                    out = demo.ask(body["q"])
                else:
                    return self._send(404, b'{"error":"not found"}')
                self._send(200, json.dumps(out, default=str).encode())
            except Exception as e:   # shown in the page as a red toast
                from .actions import ActionError
                if not isinstance(e, (ActionError, ValueError)):
                    traceback.print_exc()
                self._send(400, json.dumps({"error": str(e)}).encode())

    srv = HTTPServer(("127.0.0.1", port), Handler)
    url = f"http://localhost:{port}"
    print(f"\nAds Agent demo dashboard: {url}\nClaude: {'ON' if demo.has_claude else 'OFF (no ANTHROPIC_API_KEY)'}"
          f"\nCtrl+C to stop.\n")
    if "--no-browser" not in argv:
        import webbrowser
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
