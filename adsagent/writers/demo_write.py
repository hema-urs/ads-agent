"""Demo 'ad account' with state in the database, so approvals and execution can be shown end to end."""
from __future__ import annotations

import json
import zlib

from .. import db
from ..connectors import demo


def _defaults(account, target_id: str) -> dict | None:
    kind = demo._kind(account)
    for name, budget, *_ in demo.CAMPAIGNS[kind]:
        if demo._cid(account, name) == target_id:
            return {"name": name, "status": "ACTIVE" if kind == "meta" else "ENABLED",
                    "daily_budget": float(budget), "shared_budget": False}
    for lv, name, *_ in (demo.META if kind == "meta" else demo.GOOGLE):
        if f"{account.account_id}:{lv}:{zlib.crc32(name.encode())}" == target_id:
            return {"name": name, "status": "ACTIVE" if kind == "meta" else "ENABLED",
                    "daily_budget": None, "shared_budget": False}
    return None


def _load(account, target_id):
    with db.SessionLocal() as s:
        row = s.get(db.DemoState, (account.account_id, target_id))
        return json.loads(row.data_json) if row else None


def _save(account, target_id, data):
    with db.SessionLocal.begin() as s:
        s.merge(db.DemoState(client_id=account.account_id, entity_id=target_id, data_json=json.dumps(data)))


def get_state(account, level, target_id):
    return _load(account, target_id) or _defaults(account, target_id)


def _update(account, target_id, **changes) -> dict:
    state = get_state(account, None, target_id)
    if state is None:
        raise LookupError(f"{target_id} not found")
    state.update(changes)
    _save(account, target_id, state)
    return state


def pause(account, level, target_id):
    _update(account, target_id, status="PAUSED")
    return f"Paused {level} {target_id}"


def enable(account, level, target_id):
    _update(account, target_id, status="ACTIVE" if demo._kind(account) == "meta" else "ENABLED")
    return f"Enabled {level} {target_id}"


def set_budget(account, level, target_id, amount):
    _update(account, target_id, daily_budget=float(amount))
    return f"Daily budget set to {amount:.2f}"


def add_negatives(account, campaign_id, terms):
    state = get_state(account, "campaign", campaign_id) or {}
    _update(account, campaign_id, negatives=sorted({t["text"] for t in terms} | set(state.get("negatives", []))))
    return f"Added {len(terms)} negative keywords"


def create_draft(account, client, plan):
    cid = f"{account.account_id}-draft-{zlib.crc32(plan['campaign_name'].encode()) % 100000}"
    _save(account, cid, {"name": plan["campaign_name"], "status": "PAUSED",
                         "daily_budget": float(plan["daily_budget"]), "shared_budget": False, "draft": plan})
    return {"campaign_id": cid, "status": "PAUSED"}
