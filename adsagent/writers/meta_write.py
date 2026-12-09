"""Meta writes. Uses its own token (META_WRITE_ACCESS_TOKEN, ads_management) on a private API object,
never the global one the readers use.

Meta has no atomic multi-object create, so drafts are built step by step, everything PAUSED; if a step
fails, the IDs created so far are returned so the paused leftovers can be deleted.
"""
from __future__ import annotations

import os

from .. import config

_api = None
CTAS = {"LEARN_MORE", "SIGN_UP", "CONTACT_US", "GET_QUOTE", "APPLY_NOW", "SHOP_NOW", "GET_OFFER", "BOOK_NOW"}
GOALS = {  # objective -> (Meta objective, optimisation goal, pixel event)
    "leads": ("OUTCOME_LEADS", "OFFSITE_CONVERSIONS", "LEAD"),
    "sales": ("OUTCOME_SALES", "OFFSITE_CONVERSIONS", "PURCHASE"),
    "traffic": ("OUTCOME_TRAFFIC", "LINK_CLICKS", None),
}


def _a():
    global _api
    if _api is None:
        from facebook_business.api import FacebookAdsApi
        from facebook_business.session import FacebookSession
        token = os.environ.get(config.META_WRITE_TOKEN_ENV)
        if not token:
            raise RuntimeError(f"{config.META_WRITE_TOKEN_ENV} is not set: write access not configured")
        _api = FacebookAdsApi(FacebookSession(access_token=token))
    return _api


def _obj(level, target_id):
    from facebook_business.adobjects.ad import Ad
    from facebook_business.adobjects.adset import AdSet
    from facebook_business.adobjects.campaign import Campaign
    cls = {"campaign": Campaign, "adset": AdSet, "ad": Ad}.get(level)
    if cls is None:
        raise ValueError(f"Meta can't change {level}")
    return cls(target_id, api=_a())


def get_state(account, level, target_id):
    fields = ["name", "status", "effective_status", "account_id"] + (["daily_budget"] if level != "ad" else [])
    o = _obj(level, target_id).api_get(fields=fields)
    if str(o.get("account_id")) != account.account_id:      # never act outside this client's account
        return None
    b = o.get("daily_budget")
    return {"name": o.get("name", ""), "status": o.get("status", ""),
            "daily_budget": float(b) / 100 if b else None, "shared_budget": False}


def pause(account, level, target_id):
    _obj(level, target_id).api_update(params={"status": "PAUSED"})
    return f"Paused {level} {target_id}"


def enable(account, level, target_id):
    _obj(level, target_id).api_update(params={"status": "ACTIVE"})
    return f"Activated {level} {target_id}"


def set_budget(account, level, target_id, amount):
    if level not in ("campaign", "adset"):
        raise ValueError("Meta budgets are on campaigns or ad sets")
    _obj(level, target_id).api_update(params={"daily_budget": int(round(amount * 100))})  # minor units
    return f"Daily budget of {level} {target_id} set to {amount:.2f}"


def add_negatives(account, campaign_id, terms):
    raise ValueError("Meta has no negative keywords")


def _search(q: str, kind: str, extra: dict | None = None) -> dict | None:
    from facebook_business.adobjects.targetingsearch import TargetingSearch
    res = TargetingSearch.search(params={"q": q, "type": kind, **(extra or {})}, api=_a())
    return res[0] if res else None


def create_draft(account, client, plan):
    from facebook_business.adobjects.adaccount import AdAccount
    from facebook_business.adobjects.adimage import AdImage

    if not client.meta_page_id:
        raise ValueError("meta_page_id is not set for this client in clients.yaml")
    objective, goal, event = GOALS[plan["objective"]]
    if event and not client.meta_pixel_id:
        raise ValueError(f"'{plan['objective']}' needs meta_pixel_id in clients.yaml")
    acct = AdAccount(f"act_{account.account_id}", api=_a())
    made: dict = {"ads": []}
    try:
        camp = acct.create_campaign(params={
            "name": plan["campaign_name"], "objective": objective, "status": "PAUSED",
            "special_ad_categories": [], "daily_budget": int(round(plan["daily_budget"] * 100)),
            "bid_strategy": "LOWEST_COST_WITHOUT_CAP"})
        made["campaign_id"] = camp["id"]

        geo: dict = {"countries": plan.get("countries", [])}
        cities = [c for c in (_search(n, "adgeolocation", {"location_types": ["city"]})
                              for n in plan.get("cities", [])) if c]
        if cities:
            geo = {"cities": [{"key": c["key"], "radius": 15, "distance_unit": "kilometer"} for c in cities]}
        interests = [i for i in (_search(n, "adinterest") for n in plan.get("interests", [])) if i]
        targeting = {"geo_locations": geo, "age_min": plan.get("age_min", 18), "age_max": plan.get("age_max", 65),
                     "targeting_automation": {"advantage_audience": 0}}   # keep the brief's audience as given
        if interests:
            targeting["flexible_spec"] = [{"interests": [{"id": i["id"], "name": i["name"]} for i in interests]}]
        adset_params = {"name": plan["adset_name"], "campaign_id": camp["id"], "billing_event": "IMPRESSIONS",
                        "optimization_goal": goal, "targeting": targeting, "status": "PAUSED"}
        if event:
            adset_params["promoted_object"] = {"pixel_id": client.meta_pixel_id, "custom_event_type": event}
        adset = acct.create_ad_set(params=adset_params)
        made["adset_id"] = adset["id"]

        image_hash = plan.get("image_hash")
        if not image_hash and plan.get("image_path"):
            img = AdImage(parent_id=f"act_{account.account_id}", api=_a())
            img[AdImage.Field.filename] = plan["image_path"]
            img.remote_create()
            image_hash = img[AdImage.Field.hash]
        if not image_hash:
            raise ValueError("A draft Meta ad needs an image: set image_path or image_hash in the brief")

        for i, v in enumerate(plan["variations"], 1):
            creative = acct.create_ad_creative(params={
                "name": f"{plan['campaign_name']} - v{i}",
                "object_story_spec": {"page_id": client.meta_page_id, "link_data": {
                    "link": plan["final_url"], "message": v["primary_text"], "name": v["headline"],
                    "description": v["description"], "image_hash": image_hash,
                    "call_to_action": {"type": v["cta"], "value": {"link": plan["final_url"]}}}}})
            ad = acct.create_ad(params={"name": f"{plan['campaign_name']} - v{i}", "adset_id": adset["id"],
                                        "creative": {"creative_id": creative["id"]}, "status": "PAUSED"})
            made["ads"].append(ad["id"])
    except Exception as e:
        raise RuntimeError(f"Draft partly created (all PAUSED), delete these if not needed: {made}. Error: {e}") from e
    return {**made, "status": "PAUSED"}
