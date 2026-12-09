"""Google Ads writes. Uses its own refresh token (GOOGLE_ADS_WRITE_REFRESH_TOKEN), separate from reads.

Draft campaigns are created in ONE atomic request (all-or-nothing) and always PAUSED.
"""
from __future__ import annotations

import os

from .. import config
from ..connectors import google_ads as reader

_client = None


def _gc():
    global _client
    if _client is None:
        from google.ads.googleads.client import GoogleAdsClient
        token = os.environ.get(config.GOOGLE_WRITE_REFRESH_TOKEN_ENV)
        if not token:
            raise RuntimeError(f"{config.GOOGLE_WRITE_REFRESH_TOKEN_ENV} is not set: write access not configured")
        _client = GoogleAdsClient.load_from_dict({
            "developer_token": os.environ["GOOGLE_ADS_DEVELOPER_TOKEN"],
            "client_id": os.environ["GOOGLE_ADS_CLIENT_ID"],
            "client_secret": os.environ["GOOGLE_ADS_CLIENT_SECRET"],
            "refresh_token": token,
            "login_customer_id": os.environ["GOOGLE_ADS_LOGIN_CUSTOMER_ID"],
            "use_proto_plus": True,
        })
    return _client


def _cid(account) -> str:
    return account.account_id.replace("-", "")


def _split(target_id: str) -> tuple[str, str]:
    ag, _, rest = target_id.partition("~")
    return ag, rest


def _mask(obj):
    from google.api_core import protobuf_helpers
    return protobuf_helpers.field_mask(None, obj._pb)


# ---------- reads used for validation (read credentials) ----------
def get_state(account, level, target_id):
    if level == "campaign":
        q = f"""SELECT campaign.name, campaign.status, campaign_budget.amount_micros,
                campaign_budget.explicitly_shared FROM campaign WHERE campaign.id = {int(target_id)}"""
        for r in reader._stream(account.account_id, q):
            return {"name": r.campaign.name, "status": r.campaign.status.name,
                    "daily_budget": r.campaign_budget.amount_micros / 1e6,
                    "shared_budget": bool(r.campaign_budget.explicitly_shared)}
    elif level == "ad_group":
        q = f"SELECT ad_group.name, ad_group.status FROM ad_group WHERE ad_group.id = {int(target_id)}"
        for r in reader._stream(account.account_id, q):
            return {"name": r.ad_group.name, "status": r.ad_group.status.name, "daily_budget": None,
                    "shared_budget": False}
    elif level == "ad":
        ag, ad = _split(target_id)
        q = f"""SELECT ad_group_ad.status, ad_group.name FROM ad_group_ad
                WHERE ad_group.id = {int(ag)} AND ad_group_ad.ad.id = {int(ad)}"""
        for r in reader._stream(account.account_id, q):
            return {"name": f"RSA {ad} in {r.ad_group.name}", "status": r.ad_group_ad.status.name,
                    "daily_budget": None, "shared_budget": False}
    elif level == "keyword":
        ag, crit = _split(target_id)
        q = f"""SELECT ad_group_criterion.status, ad_group_criterion.keyword.text FROM keyword_view
                WHERE ad_group.id = {int(ag)} AND ad_group_criterion.criterion_id = {int(crit)}"""
        for r in reader._stream(account.account_id, q):
            return {"name": r.ad_group_criterion.keyword.text, "status": r.ad_group_criterion.status.name,
                    "daily_budget": None, "shared_budget": False}
    return None


# ---------- writes ----------
def _set_status(account, level, target_id, status: str) -> str:
    gc, cid = _gc(), _cid(account)
    if level == "campaign":
        svc, op = gc.get_service("CampaignService"), gc.get_type("CampaignOperation")
        obj = op.update
        obj.resource_name = svc.campaign_path(cid, target_id)
        obj.status = gc.enums.CampaignStatusEnum[status]
        gc.copy_from(op.update_mask, _mask(obj))
        res = svc.mutate_campaigns(customer_id=cid, operations=[op])
    elif level == "ad_group":
        svc, op = gc.get_service("AdGroupService"), gc.get_type("AdGroupOperation")
        obj = op.update
        obj.resource_name = svc.ad_group_path(cid, target_id)
        obj.status = gc.enums.AdGroupStatusEnum[status]
        gc.copy_from(op.update_mask, _mask(obj))
        res = svc.mutate_ad_groups(customer_id=cid, operations=[op])
    elif level == "ad":
        ag, ad = _split(target_id)
        svc, op = gc.get_service("AdGroupAdService"), gc.get_type("AdGroupAdOperation")
        obj = op.update
        obj.resource_name = svc.ad_group_ad_path(cid, ag, ad)
        obj.status = gc.enums.AdGroupAdStatusEnum[status]
        gc.copy_from(op.update_mask, _mask(obj))
        res = svc.mutate_ad_group_ads(customer_id=cid, operations=[op])
    elif level == "keyword":
        ag, crit = _split(target_id)
        svc, op = gc.get_service("AdGroupCriterionService"), gc.get_type("AdGroupCriterionOperation")
        obj = op.update
        obj.resource_name = svc.ad_group_criterion_path(cid, ag, crit)
        obj.status = gc.enums.AdGroupCriterionStatusEnum[status]
        gc.copy_from(op.update_mask, _mask(obj))
        res = svc.mutate_ad_group_criteria(customer_id=cid, operations=[op])
    else:
        raise ValueError(f"Can't change status of {level}")
    return f"{status}: {res.results[0].resource_name}"


def pause(account, level, target_id):
    return _set_status(account, level, target_id, "PAUSED")


def enable(account, level, target_id):
    return _set_status(account, level, target_id, "ENABLED")


def set_budget(account, level, target_id, amount):
    if level != "campaign":
        raise ValueError("Google budgets are set on campaigns")
    gc, cid = _gc(), _cid(account)
    rn = None
    q = f"SELECT campaign_budget.resource_name, campaign_budget.explicitly_shared FROM campaign WHERE campaign.id = {int(target_id)}"
    for r in reader._stream(account.account_id, q):
        if r.campaign_budget.explicitly_shared:
            raise ValueError("Shared budget: changing it would affect other campaigns")
        rn = r.campaign_budget.resource_name
    if rn is None:
        raise LookupError(f"Campaign {target_id} not found")
    svc, op = gc.get_service("CampaignBudgetService"), gc.get_type("CampaignBudgetOperation")
    b = op.update
    b.resource_name = rn
    b.amount_micros = int(round(amount * 100)) * 10_000          # whole cents/paise
    gc.copy_from(op.update_mask, _mask(b))
    res = svc.mutate_campaign_budgets(customer_id=cid, operations=[op])
    return f"Budget {res.results[0].resource_name} set to {amount:.2f}"


def add_negatives(account, campaign_id, terms):
    gc, cid = _gc(), _cid(account)
    svc = gc.get_service("CampaignCriterionService")
    ops = []
    for t in terms:
        op = gc.get_type("CampaignCriterionOperation")
        c = op.create
        c.campaign = svc.campaign_path(cid, campaign_id)
        c.negative = True
        c.keyword.text = t["text"]
        c.keyword.match_type = gc.enums.KeywordMatchTypeEnum[t["match_type"]]
        ops.append(op)
    res = svc.mutate_campaign_criteria(customer_id=cid, operations=ops)
    return f"Added {len(res.results)} negative keywords to campaign {campaign_id}"


def _geo_targets(gc, names: list[str], country: str) -> list[str]:
    req = gc.get_type("SuggestGeoTargetConstantsRequest")
    req.locale = "en"
    req.country_code = country
    req.location_names.names.extend(names)
    res = gc.get_service("GeoTargetConstantService").suggest_geo_target_constants(request=req)
    found = [s.geo_target_constant.resource_name for s in res.geo_target_constant_suggestions]
    if not found:
        raise LookupError(f"No Google location found for {names}")
    return found[:len(names)]


def create_draft(account, client, plan):
    """Budget + campaign (PAUSED, Maximize conversions) + locations + ad groups + keywords + RSAs
    + negatives, in one atomic mutate with temporary IDs."""
    gc, cid = _gc(), _cid(account)
    ga = gc.get_service("GoogleAdsService")
    ops, temp = [], iter(range(-1, -10_000, -1))

    def mop(kind):
        m = gc.get_type("MutateOperation")
        ops.append(m)
        return getattr(m, kind).create

    budget_rn = ga.campaign_budget_path(cid, next(temp))
    b = mop("campaign_budget_operation")
    b.resource_name = budget_rn
    b.name = f"{plan['campaign_name']} budget"
    b.amount_micros = int(round(plan["daily_budget"] * 100)) * 10_000
    b.delivery_method = gc.enums.BudgetDeliveryMethodEnum.STANDARD
    b.explicitly_shared = False

    camp_rn = ga.campaign_path(cid, next(temp))
    c = mop("campaign_operation")
    c.resource_name = camp_rn
    c.name = plan["campaign_name"]
    c.status = gc.enums.CampaignStatusEnum.PAUSED
    c.advertising_channel_type = gc.enums.AdvertisingChannelTypeEnum.SEARCH
    c.campaign_budget = budget_rn
    gc.copy_from(c.maximize_conversions, gc.get_type("MaximizeConversions"))
    c.network_settings.target_google_search = True
    c.network_settings.target_search_network = False
    c.network_settings.target_content_network = False
    c.contains_eu_political_advertising = \
        gc.enums.EuPoliticalAdvertisingStatusEnum.DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING

    for geo in _geo_targets(gc, plan["locations"], plan.get("country", "IN")):
        cc = mop("campaign_criterion_operation")
        cc.campaign = camp_rn
        cc.location.geo_target_constant = geo
    for neg in plan.get("negative_keywords", []):
        cc = mop("campaign_criterion_operation")
        cc.campaign = camp_rn
        cc.negative = True
        cc.keyword.text = neg
        cc.keyword.match_type = gc.enums.KeywordMatchTypeEnum.PHRASE

    for g in plan["ad_groups"]:
        ag_rn = ga.ad_group_path(cid, next(temp))
        ag = mop("ad_group_operation")
        ag.resource_name = ag_rn
        ag.name = g["name"]
        ag.campaign = camp_rn
        ag.type_ = gc.enums.AdGroupTypeEnum.SEARCH_STANDARD
        ag.status = gc.enums.AdGroupStatusEnum.ENABLED      # campaign is paused, so nothing serves
        for kw in g["keywords"]:
            k = mop("ad_group_criterion_operation")
            k.ad_group = ag_rn
            k.status = gc.enums.AdGroupCriterionStatusEnum.ENABLED
            k.keyword.text = kw["text"]
            k.keyword.match_type = gc.enums.KeywordMatchTypeEnum[kw["match_type"]]
        ad = mop("ad_group_ad_operation")
        ad.ad_group = ag_rn
        ad.status = gc.enums.AdGroupAdStatusEnum.ENABLED
        ad.ad.final_urls.append(plan["final_url"])
        for text in g["headlines"]:
            a = gc.get_type("AdTextAsset")
            a.text = text
            ad.ad.responsive_search_ad.headlines.append(a)
        for text in g["descriptions"]:
            a = gc.get_type("AdTextAsset")
            a.text = text
            ad.ad.responsive_search_ad.descriptions.append(a)

    res = ga.mutate(customer_id=cid, mutate_operations=ops)
    camp = next(r.campaign_result.resource_name for r in res.mutate_operation_responses
                if r.campaign_result.resource_name)
    return {"campaign_id": camp.split("/")[-1], "resource_name": camp, "status": "PAUSED",
            "operations": len(ops)}
