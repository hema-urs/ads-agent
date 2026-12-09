"""Phase 3: proposed changes, human approval, and the executor with hard limits.

    propose()  -> status pending (or blocked straight away if a hard limit already fails)
    approve()  -> only listed approvers; then execute() runs immediately
    execute()  -> re-reads the live state, re-checks every limit, then writes (or dry-runs while
                  WRITE_ENABLED=false). Actions in a bundle are checked together; if one fails, none run.
    undo()     -> proposes the reverse change, which needs its own approval

The limits live here, in code. The AI can only call propose().
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from . import clock, config, db
from .config import Client
from .metrics import money
from .writers import get_writer

TYPES = {"pause", "enable", "set_budget", "add_negatives", "create_draft"}
DONE = ("executed", "dry_run")


class ActionError(Exception):
    pass


def _account(client: Client, platform: str):
    acct = client.account(platform)
    if acct is None:
        raise ActionError(f"{client.name} has no {platform} account")
    return acct


def _writer(client: Client, platform: str):
    acct = _account(client, platform)
    return acct, get_writer(acct.platform)


def _state(client: Client, a) -> dict | None:
    if a.type == "create_draft":
        return {"name": a.target_name, "status": "NEW", "daily_budget": None}
    acct, w = _writer(client, a.platform)
    return w.get_state(acct, a.level, a.target_id)


def _today_start(client: Client) -> datetime:
    t = clock.now(client.timezone)
    return t.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


# ---------------------------------------------------------------- limits
def check(client: Client, a, state: dict | None, s) -> list[str]:
    """Every hard limit. Returns the reasons to block (empty = allowed)."""
    th, problems = client.thresholds, []
    if a.type not in TYPES:
        return [f"Unknown action type {a.type}"]
    if state is None:
        return [f"{a.level} {a.target_id} not found in {client.name}'s {a.platform} account"]

    before, p = a.before, a.payload
    if before and a.type != "create_draft":       # changed since it was proposed? Then a human must look again
        if before.get("status") != state.get("status"):
            problems.append(f"Status changed since proposal ({before.get('status')} → {state.get('status')})")
        b0, b1 = before.get("daily_budget"), state.get("daily_budget")
        if b0 and b1 and abs(b0 - b1) > 0.01 * b0:
            problems.append(f"Budget changed since proposal ({money(b0, client.currency)} → {money(b1, client.currency)})")

    done_today = s.scalar(select(func.count()).select_from(db.Action).where(
        db.Action.client_id == client.id, db.Action.status.in_(DONE),
        db.Action.executed_at >= _today_start(client)))
    if done_today >= th["max_actions_per_day"]:
        problems.append(f"Daily limit of {th['max_actions_per_day']} changes reached for {client.name}")

    if a.type == "set_budget":
        new, cur = p.get("daily_budget"), state.get("daily_budget")
        if not cur:
            problems.append("This item has no daily budget of its own (budget is set elsewhere)")
        elif state.get("shared_budget"):
            problems.append("Shared budget: changing it would affect other campaigns")
        elif not new or new <= 0:
            problems.append("New budget must be above zero")
        else:
            first = s.scalars(select(db.Action).where(
                db.Action.client_id == client.id, db.Action.platform == a.platform,
                db.Action.target_id == a.target_id, db.Action.type == "set_budget",
                db.Action.status.in_(DONE), db.Action.executed_at >= _today_start(client))
                .order_by(db.Action.executed_at)).first()
            base = (first.before.get("daily_budget") if first else None) or cur
            pct = th["max_budget_change_pct"] / 100
            lo, hi = base * (1 - pct), base * (1 + pct)
            if not lo - 0.005 <= new <= hi + 0.005:
                problems.append(
                    f"Budget change over the {th['max_budget_change_pct']}%/day limit: {money(new, client.currency)} "
                    f"is outside {money(lo, client.currency)}–{money(hi, client.currency)} "
                    f"(today's starting budget {money(base, client.currency)})")

    if a.type == "add_negatives":
        terms = p.get("terms", [])
        if not terms or len(terms) > 50:
            problems.append("Between 1 and 50 negative keywords per change")
        for t in terms:
            if t.get("match_type") not in ("EXACT", "PHRASE") or not 0 < len(t.get("text", "")) <= 80:
                problems.append(f"Invalid negative keyword {t}")

    if a.type == "create_draft":
        d = s.get(db.Draft, p.get("draft_id"))
        if d is None or d.client_id != client.id:
            problems.append("Draft not found for this client")
        else:
            latest = s.scalar(select(func.max(db.Metric.date)).where(
                db.Metric.client_id == client.id, db.Metric.platform == a.platform))
            total = sum(m.daily_budget or 0 for m in s.scalars(select(db.Metric).where(
                db.Metric.client_id == client.id, db.Metric.platform == a.platform, db.Metric.date == latest)))
            cap = total * th["new_campaign_budget_share"]
            if total and d.plan["daily_budget"] > cap:
                problems.append(f"Draft budget {money(d.plan['daily_budget'], client.currency)}/day is above "
                                f"{th['new_campaign_budget_share']:.0%} of current {a.platform} budgets "
                                f"({money(cap, client.currency)})")
    return problems


# ---------------------------------------------------------------- lifecycle
def propose(client: Client, platform: str, type_: str, level: str, target_id: str, payload: dict | None = None,
            reason: str = "", proposed_by: str = "agent", target_name: str = "", bundle: str = "",
            suggestion_id: int | None = None) -> db.Action:
    a = db.Action(client_id=client.id, platform=platform, type=type_, level=level, target_id=str(target_id),
                  target_name=target_name, payload_json=json.dumps(payload or {}), reason=reason,
                  proposed_by=proposed_by, bundle=bundle, suggestion_id=suggestion_id)
    state = _state(client, a)
    with db.SessionLocal.begin() as s:
        a.before_json = json.dumps(state or {})
        a.target_name = target_name or (state or {}).get("name", "")
        a.status = "pending"
        s.add(a)
        s.flush()
        if not a.bundle:
            a.bundle = f"a{a.id}"
        problems = check(client, a, state, s)
        if problems:
            a.status, a.result = "blocked", "; ".join(problems)
    db.audit(client.id, proposed_by.split(":")[0] if ":" in proposed_by else proposed_by, "action_proposed",
             action=a.id, type=type_, target=a.target_name, payload=payload, reason=reason, status=a.status,
             result=a.result)
    return a


def bundle_actions(bundle: str) -> list[db.Action]:
    with db.SessionLocal() as s:
        return list(s.scalars(select(db.Action).where(db.Action.bundle == bundle).order_by(db.Action.id)))


def describe(a, currency: str) -> str:
    p, b = a.payload, a.before
    plat = {"meta": "Meta", "google": "Google"}.get(a.platform, a.platform)
    if a.type == "set_budget":
        old, new = b.get("daily_budget"), p.get("daily_budget")
        ch = f" ({(new / old - 1):+.0%})" if old else ""
        return f"{plat} · set daily budget of {a.level} \"{a.target_name}\": {money(old, currency)} → {money(new, currency)}{ch}"
    if a.type == "add_negatives":
        terms = ", ".join(f'"{t["text"]}" ({t["match_type"].lower()})' for t in p.get("terms", [])[:10])
        return f"{plat} · add negative keywords to \"{a.target_name}\": {terms}"
    if a.type == "create_draft":
        return f"{plat} · create draft campaign \"{a.target_name}\" (PAUSED, {money(p.get('daily_budget'), currency)}/day)"
    return f"{plat} · {a.type} {a.level} \"{a.target_name}\""


def decide(bundle: str, approve: bool, by: str, client: Client, via: str = "cli") -> list[db.Action]:
    """Approve or reject every pending action in a bundle. Approval runs them straight away."""
    if via == "slack" and by not in client.approvers:
        raise ActionError("You're not an approver for this client (set approvers in clients.yaml)")
    acts = [a for a in bundle_actions(bundle) if a.client_id == client.id]
    pending = [a for a in acts if a.status == "pending"]
    if not pending:
        raise ActionError(f"Nothing pending in {bundle}")
    now = datetime.now(timezone.utc)
    hours = client.thresholds["approval_valid_hours"]
    with db.SessionLocal.begin() as s:
        for a in pending:
            row = s.get(db.Action, a.id)
            created = row.created_at if row.created_at.tzinfo else row.created_at.replace(tzinfo=timezone.utc)
            if approve and now - created > timedelta(hours=hours):
                row.status, row.result = "expired", f"Older than {hours}h; propose it again"
            else:
                row.status = "approved" if approve else "rejected"
            row.decided_by, row.decided_at = by, now
    db.audit(client.id, "user", "action_" + ("approved" if approve else "rejected"), bundle=bundle, by=by, via=via)
    return execute(client, bundle) if approve else bundle_actions(bundle)


def execute(client: Client, bundle: str) -> list[db.Action]:
    acts = [a for a in bundle_actions(bundle) if a.client_id == client.id and a.status == "approved"]
    if not acts:
        return bundle_actions(bundle)
    states = {a.id: _state(client, a) for a in acts}
    with db.SessionLocal.begin() as s:                     # check the whole bundle before touching anything
        problems = {a.id: check(client, a, states[a.id], s) for a in acts}
        if any(problems.values()):
            for a in acts:
                row = s.get(db.Action, a.id)
                row.status = "blocked"
                row.result = "; ".join(problems[a.id]) or "Blocked because another change in this bundle failed its checks"
            blocked = True
        else:
            blocked = False
    if blocked:
        db.audit(client.id, "system", "action_blocked", bundle=bundle, problems=problems)
        return bundle_actions(bundle)

    for a in acts:
        status, result, extra = _run(client, a)
        with db.SessionLocal.begin() as s:
            row = s.get(db.Action, a.id)
            row.status, row.result, row.executed_at = status, result, datetime.now(timezone.utc)
            if extra is not None:
                d = s.get(db.Draft, a.payload["draft_id"])
                d.status, d.created_ids_json = ("created", json.dumps(extra)) if status == "executed" else (d.status, d.created_ids_json)
        db.audit(client.id, "system", "action_" + status, action=a.id, type=a.type, target=a.target_name,
                 payload=a.payload, result=result, write_enabled=config.WRITE_ENABLED)
    return bundle_actions(bundle)


def _run(client: Client, a) -> tuple[str, str, dict | None]:
    if not config.WRITE_ENABLED:
        return "dry_run", "Dry run (WRITE_ENABLED=false): checks passed, nothing was sent", None
    acct, w = _writer(client, a.platform)
    try:
        if a.type == "pause":
            return "executed", w.pause(acct, a.level, a.target_id), None
        if a.type == "enable":
            return "executed", w.enable(acct, a.level, a.target_id), None
        if a.type == "set_budget":
            return "executed", w.set_budget(acct, a.level, a.target_id, a.payload["daily_budget"]), None
        if a.type == "add_negatives":
            return "executed", w.add_negatives(acct, a.target_id, a.payload["terms"]), None
        if a.type == "create_draft":
            with db.SessionLocal() as s:
                plan = s.get(db.Draft, a.payload["draft_id"]).plan
            ids = w.create_draft(acct, client, plan)
            return "executed", f"Created PAUSED: {ids}", ids
    except Exception as e:  # noqa: BLE001
        return "failed", f"{type(e).__name__}: {e}", None
    return "failed", f"Unsupported action {a.type}", None


def undo(client: Client, action_id: int, by: str) -> db.Action:
    with db.SessionLocal() as s:
        a = s.get(db.Action, action_id)
    if a is None or a.client_id != client.id or a.status != "executed":
        raise ActionError("Only an executed change of this client can be undone")
    b = a.before
    if a.type == "set_budget":
        return propose(client, a.platform, "set_budget", a.level, a.target_id, {"daily_budget": b["daily_budget"]},
                       f"Undo of action #{a.id}", f"user:{by}", a.target_name)
    if a.type in ("pause", "enable"):
        back = "enable" if a.type == "pause" else "pause"
        return propose(client, a.platform, back, a.level, a.target_id, {}, f"Undo of action #{a.id}",
                       f"user:{by}", a.target_name)
    raise ActionError(f"{a.type} can't be undone automatically")


def new_bundle() -> str:
    return "b" + uuid.uuid4().hex[:10]
