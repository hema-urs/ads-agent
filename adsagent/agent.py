"""The Claude part: daily summaries and answers to questions, using read-only tools.

Design choices:
- Tools are bound to ONE client when the session is created; they take no client parameter at all,
  so the model cannot reach another client's data.
- Tools return numbers computed in metrics.py. The model explains, it does not calculate.
- System prompt and tool list never change between calls, so they are prompt-cached.
- Every request, tool call and answer goes to the audit log.
"""
from __future__ import annotations

import json
from datetime import date, timedelta

import anthropic
from sqlalchemy import select

from . import clock, config, db, metrics
from .config import Client

MAX_TURNS = 8

SYSTEM = """You are a senior performance-marketing analyst for an agency, working on one client's \
Meta Ads and Google Ads accounts. You have read-only tools that return figures already computed from the \
ad platforms.

Rules:
- Use only numbers returned by tools or given in the message. Never estimate or invent a figure. If data \
is missing, say so.
- Name campaigns exactly as the data does.
- Be concise and concrete: what changed, why it likely changed, what to do next.
- You cannot change campaigns yourself. With propose_change and draft_campaign you can prepare a change or a \
PAUSED draft campaign; it is posted for approval and runs only if an approver clicks Approve, after hard \
limits (max 20% budget change per day) are checked. Never say a change has been made. Get ids from \
get_period_report or get_breakdown; don't guess them. Only propose a change when the user asks for one.
- Write for Slack: short paragraphs, *bold* with single asterisks, bullets with "•". No tables, no headings \
with #."""


def _schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


DATE = {"type": "string", "description": "YYYY-MM-DD"}
TOOLS = [
    {"name": "get_period_report",
     "description": "Totals, change vs the previous 7-day daily average, per-platform totals and the top "
                    "campaigns by spend (with CPL/CTR change) for a date range. Use for most questions.",
     "input_schema": _schema({"date_from": DATE, "date_to": DATE}, ["date_from", "date_to"]),
     "strict": True},
    {"name": "get_daily_series",
     "description": "Day-by-day spend, conversions, CPL and CTR for the whole account or one campaign. "
                    "Use to see trends. campaign_id may be empty for the whole account.",
     "input_schema": _schema({"date_from": DATE, "date_to": DATE, "campaign_id": {"type": "string"}},
                             ["date_from", "date_to", "campaign_id"]),
     "strict": True},
    {"name": "get_alerts",
     "description": "Alerts raised by the monitoring rules in the last N days.",
     "input_schema": _schema({"days": {"type": "integer"}}, ["days"]),
     "strict": True},
    {"name": "get_ad_issues",
     "description": "Ads that are currently disapproved or limited.",
     "input_schema": _schema({}, []),
     "strict": True},
    {"name": "get_breakdown",
     "description": "Detail below campaign level from the last weekly analysis: Meta ad sets, ads (with "
                    "frequency) and placements (last 14 days); Google ad groups (14 days), keywords (with "
                    "Quality Score, match type), search terms and RSAs (with ad strength) (30 days).",
     "input_schema": _schema({
         "level": {"type": "string", "enum": ["adset", "ad", "placement", "ad_group", "keyword", "search_term"]},
         "sort_by": {"type": "string", "enum": ["spend", "conversions", "cpl", "ctr"]},
         "limit": {"type": "integer"}}, ["level", "sort_by", "limit"]),
     "strict": True},
    {"name": "propose_change",
     "description": "Prepare a pause / enable / daily-budget change for approval. Posts an approval card; "
                    "nothing changes until an approver approves. new_daily_budget is used only for set_budget "
                    "(send 0 otherwise). Budgets: Google on campaigns, Meta on campaigns or ad sets.",
     "input_schema": _schema({
         "platform": {"type": "string", "enum": ["meta", "google"]},
         "level": {"type": "string", "enum": ["campaign", "adset", "ad_group", "ad", "keyword"]},
         "action": {"type": "string", "enum": ["pause", "enable", "set_budget"]},
         "target_id": {"type": "string"},
         "new_daily_budget": {"type": "number"},
         "reason": {"type": "string"}},
         ["platform", "level", "action", "target_id", "new_daily_budget", "reason"]),
     "strict": True},
    {"name": "draft_campaign",
     "description": "Draft a new campaign with ad copy from a brief. It is created PAUSED in the ad account "
                    "only after approval. Ask the user for missing essentials (budget, landing page, offer, "
                    "location) before calling. Use empty lists / 0 for fields that don't apply.",
     "input_schema": _schema({
         "platform": {"type": "string", "enum": ["meta", "google"]},
         "objective": {"type": "string", "enum": ["leads", "sales", "traffic"]},
         "daily_budget": {"type": "number"},
         "locations": {"type": "array", "items": {"type": "string"}},
         "countries": {"type": "array", "items": {"type": "string"}},
         "age_min": {"type": "integer"}, "age_max": {"type": "integer"},
         "audience": {"type": "string"},
         "interests": {"type": "array", "items": {"type": "string"}},
         "landing_page": {"type": "string"},
         "offer": {"type": "string"},
         "product": {"type": "string"},
         "keywords_hint": {"type": "array", "items": {"type": "string"}},
         "image_hash": {"type": "string"}},
         ["platform", "objective", "daily_budget", "locations", "countries", "age_min", "age_max", "audience",
          "interests", "landing_page", "offer", "product", "keywords_hint", "image_hash"]),
     "strict": True},
    {"name": "get_suggestions",
     "description": "This week's optimisation suggestions (issue, data, action, impact) and reviewer feedback.",
     "input_schema": _schema({}, []),
     "strict": True},
]


class ClientAgent:
    def __init__(self, client: Client):
        self.client = client
        self.api = anthropic.Anthropic()

    # ---- tools (bound to self.client) ----
    def _rows(self, start: date, end: date):
        with db.SessionLocal() as s:
            return db.metrics_between(s, self.client.id, start, end)

    def get_period_report(self, date_from: str, date_to: str) -> dict:
        start, end = date.fromisoformat(date_from), date.fromisoformat(date_to)
        if (end - start).days > 92:
            return {"error": "Range too long; use at most 92 days."}
        return metrics.period_report(self._rows(start - timedelta(days=7), end), start, end)

    def get_daily_series(self, date_from: str, date_to: str, campaign_id: str) -> dict:
        rows = self._rows(date.fromisoformat(date_from), date.fromisoformat(date_to))
        if campaign_id:
            rows = [r for r in rows if r.entity_id == campaign_id]
            if not rows:
                return {"error": f"No data for campaign_id {campaign_id}"}
        by_day: dict[date, list] = {}
        for r in rows:
            by_day.setdefault(r.date, []).append(r)
        series = []
        for d, rs in sorted(by_day.items()):
            t = metrics.totals(rs)
            series.append({"date": d.isoformat(), "spend": round(t["spend"], 2), "conversions": t["conversions"],
                           "cpl": round(t["cpl"], 2) if t["cpl"] else None,
                           "ctr": round(t["ctr"], 4) if t["ctr"] else None})
        return {"campaign_id": campaign_id or "ALL", "series": series}

    def get_alerts(self, days: int) -> dict:
        since = clock.today(self.client.timezone) - timedelta(days=max(1, min(days, 60)))
        with db.SessionLocal() as s:
            q = select(db.Alert).where(db.Alert.client_id == self.client.id, db.Alert.period >= since.isoformat())
            return {"alerts": [{"date": a.period, "rule": a.rule, "severity": a.severity, "message": a.message}
                               for a in s.scalars(q.order_by(db.Alert.period.desc()))]}

    def get_ad_issues(self) -> dict:
        with db.SessionLocal() as s:
            q = select(db.AdIssue).where(db.AdIssue.client_id == self.client.id)
            return {"ads": [{"platform": a.platform, "ad": a.ad_name, "campaign": a.campaign_name,
                             "status": a.review_status} for a in s.scalars(q)]}

    def get_breakdown(self, level: str, sort_by: str, limit: int) -> dict:
        with db.SessionLocal() as s:
            rows = list(s.scalars(select(db.EntityPeriod).where(
                db.EntityPeriod.client_id == self.client.id, db.EntityPeriod.level == level,
                db.EntityPeriod.window != "prior")))
        if not rows:
            return {"error": f"No {level} data yet; it is pulled by the weekly analysis."}
        out = []
        for r in rows:
            cpl = r.spend / r.conversions if r.conversions else None
            ctr = r.clicks / r.impressions if r.impressions else None
            out.append({"id": r.entity_id, "name": r.name, "campaign": r.campaign_name, "campaign_id": r.campaign_id, "parent": r.parent_name,
                        "platform": r.platform, "from": r.start.isoformat(), "to": r.end.isoformat(),
                        "spend": round(r.spend, 2), "conversions": r.conversions,
                        "cpl": round(cpl, 2) if cpl else None, "ctr": round(ctr, 4) if ctr else None,
                        "frequency": r.frequency, **r.extra})
        key = {"spend": lambda x: -x["spend"], "conversions": lambda x: -x["conversions"],
               "cpl": lambda x: -(x["cpl"] or 1e12), "ctr": lambda x: -(x["ctr"] or 0)}[sort_by]
        return {"level": level, "rows": sorted(out, key=key)[:max(1, min(limit, 50))]}

    def get_suggestions(self) -> dict:
        with db.SessionLocal() as s:
            q = select(db.Suggestion).where(db.Suggestion.client_id == self.client.id) \
                .order_by(db.Suggestion.period.desc(), db.Suggestion.value.desc()).limit(15)
            return {"suggestions": [{"week_ending": x.period, "title": x.title, "priority": x.priority,
                                     "issue": x.issue, "data": x.data, "action": x.action, "impact": x.impact,
                                     "review": x.status} for x in s.scalars(q)]}

    def _owns(self, platform: str, target_id: str) -> bool:
        """The id must already appear in THIS client's data (no reaching into other accounts)."""
        with db.SessionLocal() as s:
            for model in (db.Metric, db.EntityPeriod):
                q = select(model).where(model.client_id == self.client.id, model.platform == platform,
                                        model.entity_id == target_id).limit(1)
                if s.scalars(q).first() is not None:
                    return True
        return False

    def propose_change(self, platform, level, action, target_id, new_daily_budget, reason) -> dict:
        from . import actions, notify
        if not self._owns(platform, target_id):
            return {"error": f"{target_id} is not one of {self.client.name}'s {platform} items. Look up the id first."}
        payload = {"daily_budget": round(new_daily_budget, 2)} if action == "set_budget" else {}
        a = actions.propose(self.client, platform, action, level, target_id, payload, reason, proposed_by="agent")
        notify.post_bundle(self.client, a.bundle, intro="Change requested in chat")
        return {"action_id": a.id, "status": a.status, "change": actions.describe(a, self.client.currency),
                "blocked_because": a.result or None,
                "note": "Posted for approval. Nothing has changed yet." if a.status == "pending" else
                        "Blocked by a hard limit; it was not sent for approval."}

    def draft_campaign(self, **brief) -> dict:
        from . import drafting, notify
        brief = {k: v for k, v in brief.items() if v not in ("", 0, [], None)}
        try:
            d, a, warnings = drafting.create(self.client, brief, api=self.api, proposed_by="agent")
        except (ValueError, RuntimeError) as e:
            return {"error": str(e)}
        notify.post_bundle(self.client, a.bundle, intro=drafting.preview(d, self.client.currency))
        return {"draft_id": d.id, "action_id": a.id, "status": a.status, "campaign_name": d.plan["campaign_name"],
                "dropped_copy": warnings, "note": "Preview posted for approval. It will be created PAUSED."}

    def _run_tool(self, name: str, args: dict) -> str:
        fn = {t["name"]: getattr(self, t["name"]) for t in TOOLS}.get(name)
        if fn is None:
            raise ValueError(f"Unknown tool {name}")
        return json.dumps(fn(**args), default=str)

    # ---- the loop ----
    def ask(self, question: str) -> str:
        today = clock.today(self.client.timezone)
        context = (f"Client: {self.client.name}. Currency: {self.client.currency}. "
                   f"Today is {today:%A %d %b %Y} in the client's timezone; today's data is partial.")
        messages = [{"role": "user", "content": f"{context}\n\n{question}"}]
        db.audit(self.client.id, "user", "agent_request", question=question)

        for _ in range(MAX_TURNS):
            resp = self.api.beta.messages.create(
                model=config.MODEL,
                max_tokens=16000,
                system=SYSTEM,
                tools=TOOLS,
                messages=messages,
                output_config={"effort": "medium"},
                cache_control={"type": "ephemeral"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",   # if the model declines, the API retries on a fallback model
            )
            db.audit(self.client.id, "agent", "llm_response", stop=resp.stop_reason, model=resp.model,
                     in_tokens=resp.usage.input_tokens, out_tokens=resp.usage.output_tokens,
                     cache_read=resp.usage.cache_read_input_tokens)

            if resp.stop_reason == "refusal":
                return "I couldn't produce an answer for that request."
            messages.append({"role": "assistant", "content": resp.content})
            if resp.stop_reason == "pause_turn":
                continue
            if resp.stop_reason != "tool_use":
                text = "\n".join(b.text for b in resp.content if b.type == "text").strip()
                db.audit(self.client.id, "agent", "agent_answer", text=text)
                return text or "No answer was produced."

            results = []
            for b in resp.content:
                if b.type != "tool_use":
                    continue
                try:
                    out, err = self._run_tool(b.name, b.input), False
                except Exception as e:  # noqa: BLE001 - give the error back to the model
                    out, err = f"Error: {e}", True
                db.audit(self.client.id, "agent", "tool_call", tool=b.name, args=b.input, error=err)
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": out, "is_error": err})
            messages.append({"role": "user", "content": results})

        return "I hit the step limit before finishing. Try a narrower question."


def daily_summary(client: Client, day: date, alerts: list) -> str:
    """Client-ready summary for `day`. The figures are given up front so it usually takes one call."""
    agent = ClientAgent(client)
    report = agent.get_period_report(day.isoformat(), day.isoformat())
    alert_lines = "\n".join(f"- [{a.severity}] {a.message}" for a in alerts) or "- none"
    prompt = f"""Write the daily performance summary for {day:%A %d %b %Y}.

Figures for the day (vs the previous 7-day daily average):
{json.dumps(report, default=str)}

Alerts raised by monitoring:
{alert_lines}

Format:
*{client.name} · {day:%d %b}*: one-line headline with spend, conversions and CPL (and ROAS if present).
*What worked*: 1-3 bullets.
*What didn't*: 1-3 bullets.
*Next steps*: 2-4 specific actions, each naming the campaign.
Under 180 words. Use tools only if you need a trend to explain a change."""
    return agent.ask(prompt)
