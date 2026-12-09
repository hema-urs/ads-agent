"""Phase 2: turn detector findings into client-ready suggestions (Issue / Data / Action / Impact).

1. detectors.py finds the opportunities and computes every number.
2. Claude ranks them, merges related ones and rewrites them clearly (structured JSON output).
3. verify() rejects any suggestion containing a number that isn't in its findings; that suggestion
   falls back to the detector's own wording. So a figure the client sees always comes from the data.
"""
from __future__ import annotations

import json
import re
from datetime import timedelta

from sqlalchemy import delete, select, update

from . import actions, analyze, clock, config, db
from .config import Client
from .detectors import Detect, Finding, campaign_stats

MAX_TO_LLM = 15

SCHEMA = {
    "type": "object",
    "properties": {
        "suggestions": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "finding_ids": {"type": "array", "items": {"type": "integer"}},
                "title": {"type": "string"},
                "priority": {"type": "string", "enum": ["high", "medium", "low"]},
                "issue": {"type": "string"},
                "data": {"type": "string"},
                "action": {"type": "string"},
                "impact": {"type": "string"},
            },
            "required": ["finding_ids", "title", "priority", "issue", "data", "action", "impact"],
            "additionalProperties": False}},
        "skipped": {"type": "array", "items": {
            "type": "object",
            "properties": {"finding_id": {"type": "integer"}, "reason": {"type": "string"}},
            "required": ["finding_id", "reason"], "additionalProperties": False}},
    },
    "required": ["suggestions", "skipped"],
    "additionalProperties": False,
}

SYSTEM = """You are a senior performance-marketing strategist reviewing optimisation findings for one client's \
Meta Ads and Google Ads accounts. Each finding was computed from the ad platforms by code and includes its \
evidence, a recommended action and an impact estimate.

Your job:
- Order the suggestions by business impact, most valuable first. Set priority high/medium/low.
- Merge findings only when they are about the same thing (e.g. a keyword and its search terms); list all \
their ids in finding_ids. Every finding id must appear exactly once, in a suggestion or in skipped.
- Skip a finding only if it is clearly not worth the client's time, with a one-line reason.
- Rewrite each as: title (under 10 words), issue (one sentence), data (the key evidence), action (specific \
steps naming the exact campaign/ad set/ad/keyword), impact (the estimate, with its assumption).
- Every number you write must appear in the findings exactly as given. Do not calculate, round \
differently, convert or add any new number. If you want a number that isn't there, leave it out.
- Plain, confident language for a client report. No markdown."""

NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def numbers(text: str) -> list[float]:
    out = []
    for n in NUM.findall(text):
        try:
            out.append(float(n.replace(",", "")))
        except ValueError:
            pass
    return out


def verify(sug: dict, findings: dict[int, Finding]) -> tuple[bool, list[float]]:
    """Every number in the suggestion must match a number in its findings (rounding tolerated)."""
    src = [findings[i] for i in sug["finding_ids"] if i in findings]
    if not src or len(src) != len(sug["finding_ids"]):
        return False, []
    allowed = set()
    for f in src:
        allowed |= set(numbers(json.dumps(f.as_dict(0), ensure_ascii=False)))
    bad = []
    for n in numbers(" ".join(sug[k] for k in ("title", "issue", "data", "action", "impact"))):
        if n <= 14 and n == int(n):
            continue                       # small counts: "2 variations", "7 days"
        if not any(abs(n - a) <= max(0.01 * abs(a), 1.0) for a in allowed):
            bad.append(n)
    return not bad, bad


KIND_TITLE = {"negative_keywords": "Add negative keywords", "add_keywords": "Add converting search terms",
              "keyword": "Fix", "ad_strength": "Improve ad strength of", "creative_fatigue": "Refresh",
              "creative_ranking": "Pause losing creative", "placement": "Exclude",
              "audience_overlap": "Merge overlapping ad sets", "underperformer": "Cut back",
              "budget_shift": "Shift budget"}


def rule_text(f: Finding) -> dict:
    tail = f.campaign if f.kind in ("negative_keywords", "add_keywords", "budget_shift", "audience_overlap") \
        else f.entity
    return {"title": f"{KIND_TITLE.get(f.kind, f.kind)}: {tail}"[:120], "issue": f.issue, "data": "; ".join(f.facts), "action": f.action,
            "impact": f.impact}


def find(client: Client, pull: bool = True) -> list[Finding]:
    if pull:
        errors = analyze.pull(client)
        if errors:
            db.audit(client.id, "system", "analysis_errors", errors=errors)
    wins = analyze.windows(client)
    with db.SessionLocal() as s:
        recent = db.metrics_between(s, client.id, *wins["recent"])
        long_ = db.metrics_between(s, client.id, *wins["long"])
    days = {w: (e - st).days + 1 for w, (st, e) in wins.items()}
    found = Detect(client.thresholds, client.currency, analyze.load(client),
                   campaign_stats(recent), campaign_stats(long_), days).run()
    db.audit(client.id, "system", "findings", count=len(found), kinds=[f.kind for f in found])
    return found


def write_with_llm(client: Client, findings: list[Finding], api=None) -> list[dict]:
    """Returns suggestions; each has source 'llm' (verified) or 'rule' (fallback)."""
    import anthropic

    api = api or anthropic.Anthropic()
    top = findings[:MAX_TO_LLM]
    by_id = {i: f for i, f in enumerate(top, 1)}
    payload = [f.as_dict(i) for i, f in by_id.items()]
    msg = (f"Client: {client.name} (currency {client.currency}). {len(payload)} findings, already sorted by "
           f"estimated monthly value:\n{json.dumps(payload, ensure_ascii=False)}")
    resp = api.beta.messages.create(
        model=config.MODEL, max_tokens=16000, system=SYSTEM,
        messages=[{"role": "user", "content": msg}],
        output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
        betas=["server-side-fallback-2026-07-01"], fallbacks="default")
    db.audit(client.id, "agent", "suggestions_llm", stop=resp.stop_reason, model=resp.model,
             in_tokens=resp.usage.input_tokens, out_tokens=resp.usage.output_tokens)
    if resp.stop_reason != "end_turn":
        return rule_only(findings)
    out = json.loads(next(b.text for b in resp.content if b.type == "text"))

    used, result = set(), []
    for s in out["suggestions"]:
        ids = [i for i in s["finding_ids"] if i in by_id and i not in used]
        s["finding_ids"] = ids
        if not ids:
            continue
        ok, bad = verify(s, by_id)
        used |= set(ids)
        if ok:
            result.append({**s, "source": "llm", "findings": [by_id[i] for i in ids]})
        else:
            db.audit(client.id, "system", "suggestion_rejected", title=s["title"], unknown_numbers=bad)
            for i in ids:
                result.append({**rule_text(by_id[i]), "priority": s["priority"], "source": "rule",
                               "findings": [by_id[i]]})
    for sk in out["skipped"]:
        if sk["finding_id"] in by_id and sk["finding_id"] not in used:
            used.add(sk["finding_id"])
            db.audit(client.id, "agent", "finding_skipped", finding=by_id[sk["finding_id"]].issue, reason=sk["reason"])
    for i, f in by_id.items():                      # anything the model forgot stays, in rule wording
        if i not in used:
            result.append({**rule_text(f), "priority": "low", "source": "rule", "findings": [f]})
    return result


def rule_only(findings: list[Finding]) -> list[dict]:
    n = len(findings)
    return [{**rule_text(f), "priority": "high" if i < max(1, n // 3) else "medium" if i < 2 * n // 3 else "low",
             "source": "rule", "findings": [f]} for i, f in enumerate(findings[:MAX_TO_LLM])]


def store(client: Client, suggestions: list[dict]) -> list[db.Suggestion]:
    period = (clock.today(client.timezone) - timedelta(days=1)).isoformat()
    rows = []
    with db.SessionLocal.begin() as s:
        old = [x.id for x in s.scalars(select(db.Suggestion).where(
            db.Suggestion.client_id == client.id, db.Suggestion.period == period, db.Suggestion.status == "open"))]
        if old:   # a re-run replaces this week's open suggestions; their unapproved changes lapse
            s.execute(update(db.Action).where(db.Action.suggestion_id.in_(old), db.Action.status == "pending")
                      .values(status="expired", result="Replaced by a newer analysis"))
        s.execute(delete(db.Suggestion).where(db.Suggestion.client_id == client.id,
                                              db.Suggestion.period == period, db.Suggestion.status == "open"))
        for x in suggestions:
            fs = x["findings"]
            row = db.Suggestion(client_id=client.id, period=period, kinds=",".join(sorted({f.kind for f in fs})),
                                title=x["title"], issue=x["issue"], data=x["data"], action=x["action"],
                                impact=x["impact"], priority=x["priority"], value=sum(f.value for f in fs),
                                source=x["source"], findings_json=json.dumps([f.as_dict(0) for f in fs],
                                                                             ensure_ascii=False))
            s.add(row)
            rows.append(row)
    db.audit(client.id, "system", "suggestions_stored", count=len(rows))
    for row, x in zip(rows, suggestions):     # Phase 3: ready-to-approve changes, one bundle per suggestion
        props = [p for f in x["findings"] for p in f.proposals]
        if not props:
            continue
        bundle = f"s{row.id}"
        for p in props:
            try:
                actions.propose(client, x["findings"][0].platform, p["type"], p["level"], p["target_id"],
                                p["payload"], reason=row.title, proposed_by="detector",
                                target_name=p["target_name"], bundle=bundle, suggestion_id=row.id)
            except Exception as e:  # noqa: BLE001 - a suggestion stays useful even if its change can't be prepared
                db.audit(client.id, "system", "proposal_failed", suggestion=row.id, error=str(e))
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(rows, key=lambda r: (order[r.priority], -r.value))


def run(client: Client, use_llm: bool = True, pull: bool = True) -> list[db.Suggestion]:
    findings = find(client, pull=pull)
    if not findings:
        return []
    sugs = write_with_llm(client, findings) if use_llm else rule_only(findings)
    return store(client, sugs)
