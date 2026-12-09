"""Phase 3: draft a campaign and ad copy from a simple brief.

Claude writes only words: names, keywords, interests and ad copy. Budget, locations, landing page and
objective come straight from the brief. Every platform limit (character counts, counts per field,
punctuation, banned words) is checked in code; anything that fails is dropped, and if too little is left
Claude gets one retry with the list of problems.

The result is a Draft plus a pending create_draft action: nothing is created in the ad account until
someone approves, and then only as PAUSED.
"""
from __future__ import annotations

import json
import re

from . import actions, config, db
from .config import Client

GOOGLE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["campaign_name", "ad_groups", "negative_keywords"],
    "properties": {
        "campaign_name": {"type": "string"},
        "negative_keywords": {"type": "array", "items": {"type": "string"}},
        "ad_groups": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["name", "keywords", "headlines", "descriptions"],
            "properties": {
                "name": {"type": "string"},
                "keywords": {"type": "array", "items": {
                    "type": "object", "additionalProperties": False, "required": ["text", "match_type"],
                    "properties": {"text": {"type": "string"},
                                   "match_type": {"type": "string", "enum": ["PHRASE", "EXACT"]}}}},
                "headlines": {"type": "array", "items": {"type": "string"}},
                "descriptions": {"type": "array", "items": {"type": "string"}}}}}}}

META_CTAS = ["LEARN_MORE", "SIGN_UP", "CONTACT_US", "GET_QUOTE", "APPLY_NOW", "SHOP_NOW", "GET_OFFER", "BOOK_NOW"]
META_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["campaign_name", "adset_name", "interests", "variations"],
    "properties": {
        "campaign_name": {"type": "string"}, "adset_name": {"type": "string"},
        "interests": {"type": "array", "items": {"type": "string"}},
        "variations": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["angle", "primary_text", "headline", "description", "cta"],
            "properties": {"angle": {"type": "string"}, "primary_text": {"type": "string"},
                           "headline": {"type": "string"}, "description": {"type": "string"},
                           "cta": {"type": "string", "enum": META_CTAS}}}}}}

LIMITS = {"g_headline": 30, "g_description": 90, "g_keyword": 80, "m_primary": 500, "m_primary_ideal": 125,
          "m_headline": 40, "m_description": 30}

SYSTEM = """You are an expert direct-response copywriter and paid-media strategist. You write campaign drafts \
that a media buyer will review before anything goes live.

Hard rules (copy that breaks them is thrown away):
Google Search: 1-3 tightly themed ad groups; per ad group 5-15 PHRASE/EXACT keywords (no broad), 12-15 headlines \
of at most 30 characters each, 4 descriptions of at most 90 characters each. No exclamation marks in headlines. \
No ALL-CAPS words (short acronyms are fine). Include the main keyword in several headlines. Vary the angles: \
offer, proof, location, urgency, call to action. Add negative keywords for obviously irrelevant intent \
(jobs, free, DIY, courses...).
Meta: 3 variations with different angles (e.g. offer, social proof, problem/solution). Primary text ideally \
under 125 characters, headline at most 40, description at most 30. Suggest 3-6 interests if the audience \
calls for it.
Both: only claims supported by the brief or the brand notes. Never invent prices, discounts, guarantees, \
statistics or awards. Respect the words to avoid. Count characters carefully."""


def _avoid_hit(text: str, avoid: list[str]) -> str | None:
    low = text.lower()
    return next((w for w in avoid if w.lower() in low), None)


def _shouty(text: str) -> bool:
    return any(len(w) >= 5 and w.isalpha() and w.isupper() for w in re.findall(r"[A-Za-z]+", text))


def validate_google(plan: dict, avoid: list[str]) -> tuple[dict, list[str]]:
    problems, groups = [], []
    for g in plan["ad_groups"][:3]:
        heads, seen = [], set()
        for h in (x.strip() for x in g["headlines"]):
            why = ("over 30 chars" if len(h) > LIMITS["g_headline"] else "has '!'" if "!" in h else
                   "ALL CAPS" if _shouty(h) else f"uses '{_avoid_hit(h, avoid)}'" if _avoid_hit(h, avoid) else
                   "duplicate" if h.lower() in seen or not h else None)
            if why:
                problems.append(f'Headline "{h}" ({len(h)} chars) {why}')
            else:
                heads.append(h)
                seen.add(h.lower())
        descs = []
        for d in (x.strip() for x in g["descriptions"]):
            why = ("over 90 chars" if len(d) > LIMITS["g_description"] else "ALL CAPS" if _shouty(d) else
                   f"uses '{_avoid_hit(d, avoid)}'" if _avoid_hit(d, avoid) else None)
            if why:
                problems.append(f'Description "{d}" ({len(d)} chars) {why}')
            elif d:
                descs.append(d)
        kws = {}
        for k in g["keywords"]:
            t = " ".join(k["text"].lower().split())
            if 0 < len(t) <= LIMITS["g_keyword"] and len(t.split()) <= 10 and k["match_type"] in ("PHRASE", "EXACT"):
                kws[(t, k["match_type"])] = {"text": t, "match_type": k["match_type"]}
            else:
                problems.append(f'Keyword "{k["text"]}" invalid')
        if len(heads) < 3 or len(descs) < 2 or not kws:
            problems.append(f'Ad group "{g["name"]}" needs at least 3 valid headlines, 2 descriptions and 1 keyword '
                            f"(has {len(heads)}, {len(descs)}, {len(kws)})")
            continue
        groups.append({"name": g["name"].strip()[:255], "keywords": list(kws.values())[:20],
                       "headlines": heads[:15], "descriptions": descs[:4]})
    if not groups:
        problems.append("No usable ad group")
    negs = sorted({" ".join(n.lower().split()) for n in plan.get("negative_keywords", []) if 0 < len(n) <= 80})
    return {"campaign_name": plan["campaign_name"].strip()[:255], "ad_groups": groups,
            "negative_keywords": negs[:50]}, problems


def validate_meta(plan: dict, avoid: list[str]) -> tuple[dict, list[str]]:
    problems, out = [], []
    for v in plan["variations"][:5]:
        p, h, d = v["primary_text"].strip(), v["headline"].strip(), v["description"].strip()
        why = ("primary text over 500 chars" if len(p) > LIMITS["m_primary"] else
               f"headline over 40 chars ({len(h)})" if len(h) > LIMITS["m_headline"] else
               f"description over 30 chars ({len(d)})" if len(d) > LIMITS["m_description"] else
               f"uses '{_avoid_hit(p + ' ' + h + ' ' + d, avoid)}'" if _avoid_hit(p + " " + h + " " + d, avoid) else
               "invalid call to action" if v["cta"] not in META_CTAS else None)
        if why:
            problems.append(f'Variation "{v["angle"]}": {why}')
        else:
            out.append({**v, "primary_text": p, "headline": h, "description": d})
    if len(out) < 2:
        problems.append(f"Need at least 2 valid variations (have {len(out)})")
    return {"campaign_name": plan["campaign_name"].strip()[:255], "adset_name": plan["adset_name"].strip()[:255],
            "interests": [i.strip() for i in plan.get("interests", []) if i.strip()][:10],
            "variations": out[:3]}, problems


def _fatal(platform: str, problems: list[str]) -> bool:
    return any(p.startswith(("No usable", "Need at least")) for p in problems) or (
        platform == "google" and any("needs at least" in p for p in problems))


def write_copy(client: Client, brief: dict, api=None) -> tuple[dict, list[str]]:
    import anthropic

    api = api or anthropic.Anthropic()
    platform = brief["platform"]
    schema, check = (GOOGLE_SCHEMA, validate_google) if platform == "google" else (META_SCHEMA, validate_meta)
    avoid = client.brand.get("avoid", [])
    msg = (f"Client: {client.name}\nBrand notes: {json.dumps(client.brand, ensure_ascii=False)}\n"
           f"Brief for a {platform.upper()} campaign:\n{json.dumps(brief, ensure_ascii=False)}")
    messages = [{"role": "user", "content": msg}]
    plan, problems = None, []
    for attempt in range(2):
        resp = api.beta.messages.create(
            model=config.MODEL, max_tokens=16000, system=SYSTEM, messages=messages,
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        db.audit(client.id, "agent", "draft_copy_llm", attempt=attempt, stop=resp.stop_reason,
                 in_tokens=resp.usage.input_tokens, out_tokens=resp.usage.output_tokens)
        if resp.stop_reason != "end_turn":
            raise RuntimeError(f"Copy generation stopped: {resp.stop_reason}")
        text = next(b.text for b in resp.content if b.type == "text")
        plan, problems = check(json.loads(text), avoid)
        if not _fatal(platform, problems):
            break
        messages += [{"role": "assistant", "content": text},
                     {"role": "user", "content": "These items broke the rules and were removed:\n- "
                      + "\n- ".join(problems) + "\nReturn the full draft again with fixed replacements."}]
    if _fatal(platform, problems):
        raise RuntimeError("Copy still invalid after a retry: " + "; ".join(problems))
    return plan, problems


REQUIRED = {"platform", "objective", "daily_budget", "landing_page", "offer"}


def check_brief(brief: dict) -> None:
    missing = REQUIRED - {k for k, v in brief.items() if v not in (None, "", [])}
    if missing:
        raise ValueError(f"Brief is missing: {', '.join(sorted(missing))}")
    if brief["platform"] not in ("google", "meta"):
        raise ValueError("platform must be google or meta")
    if brief["objective"] not in ("leads", "sales", "traffic"):
        raise ValueError("objective must be leads, sales or traffic")
    if not str(brief["landing_page"]).startswith("https://"):
        raise ValueError("landing_page must be an https:// URL")
    if not brief.get("locations") and not brief.get("countries"):
        raise ValueError("Give locations (cities/regions) or countries")


def create(client: Client, brief: dict, api=None, proposed_by: str = "agent") -> tuple[db.Draft, db.Action, list[str]]:
    check_brief(brief)
    copy, warnings = write_copy(client, brief, api=api)
    plan = {**copy, "objective": brief["objective"], "daily_budget": float(brief["daily_budget"]),
            "final_url": brief["landing_page"], "country": brief.get("country", "IN")}
    if brief["platform"] == "google":
        plan["locations"] = brief.get("locations") or brief.get("countries")
    else:
        plan |= {"cities": brief.get("locations", []), "countries": brief.get("countries", []),
                 "age_min": int(brief.get("age_min", 18)), "age_max": int(brief.get("age_max", 65)),
                 "interests": brief.get("interests") or copy["interests"],
                 "image_path": brief.get("image_path", ""), "image_hash": brief.get("image_hash", "")}
    with db.SessionLocal.begin() as s:
        d = db.Draft(client_id=client.id, platform=brief["platform"], brief_json=json.dumps(brief, ensure_ascii=False),
                     plan_json=json.dumps(plan, ensure_ascii=False))
        s.add(d)
        s.flush()
        draft_id = d.id
    db.audit(client.id, "agent", "draft_created", draft=draft_id, warnings=warnings)
    a = actions.propose(client, brief["platform"], "create_draft", "campaign", f"draft-{draft_id}",
                        {"draft_id": draft_id, "daily_budget": plan["daily_budget"]},
                        reason=f"New {brief['objective']} campaign from brief: {brief['offer']}",
                        proposed_by=proposed_by, target_name=plan["campaign_name"])
    with db.SessionLocal() as s:
        return s.get(db.Draft, draft_id), a, warnings


def preview(d: db.Draft, currency: str) -> str:
    from .metrics import money
    p = d.plan
    lines = [f"*Draft #{d.id}: {p['campaign_name']}* ({d.platform.title()}, {p['objective']}, "
             f"{money(p['daily_budget'], currency)}/day, created PAUSED)",
             f"Landing page: {p['final_url']}"]
    if d.platform == "google":
        lines.append(f"Locations: {', '.join(p['locations'])}")
        for g in p["ad_groups"]:
            lines.append(f"\n*Ad group: {g['name']}*")
            lines.append("Keywords: " + ", ".join(
                f"[{k['text']}]" if k["match_type"] == "EXACT" else f'"{k["text"]}"' for k in g["keywords"]))
            lines += [f"• H: {h} ({len(h)})" for h in g["headlines"]]
            lines += [f"• D: {x} ({len(x)})" for x in g["descriptions"]]
        if p.get("negative_keywords"):
            lines.append("\nNegative keywords: " + ", ".join(p["negative_keywords"]))
    else:
        lines.append(f"Audience: {', '.join(p.get('cities') or p.get('countries'))}, age {p['age_min']}-{p['age_max']}"
                     + (f", interests: {', '.join(p['interests'])}" if p.get("interests") else ""))
        for i, v in enumerate(p["variations"], 1):
            lines.append(f"\n*Variation {i}: {v['angle']}*\nPrimary text: {v['primary_text']}\n"
                         f"Headline: {v['headline']}\nDescription: {v['description']}\nButton: {v['cta']}")
    return "\n".join(lines)
