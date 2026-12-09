"""Phase 2 detectors: find optimisation opportunities in plain, tested code.

Each detector returns Findings with the evidence (facts), a recommended action and an impact estimate,
all computed here. Claude later ranks and rewrites them, but cannot change the numbers
(see suggest.verify).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .metrics import money

PLATFORM = {"meta": "Meta", "google": "Google"}


@dataclass
class Finding:
    kind: str
    platform: str
    campaign: str
    entity: str
    issue: str
    facts: list[str]
    action: str
    impact: str
    value: float                 # estimated monthly impact in currency, used for ranking
    entity_ids: list[str] = field(default_factory=list)
    # Phase 3: concrete changes this finding maps to (approved together, as one bundle)
    proposals: list[dict] = field(default_factory=list)

    def as_dict(self, i: int) -> dict:
        return {"id": i, "kind": self.kind, "platform": PLATFORM.get(self.platform, self.platform),
                "campaign": self.campaign, "entity": self.entity, "issue": self.issue,
                "facts": self.facts, "action": self.action, "impact": self.impact}


def _cpl(spend: float, conv: float) -> float | None:
    return spend / conv if conv else None


def _ctr(e) -> float:
    return e.clicks / e.impressions if e.impressions else 0.0


def campaign_stats(daily_rows) -> dict[tuple[str, str], dict]:
    """(platform, campaign_id) -> spend, conversions, cpl, avg daily spend, budget, name."""
    g: dict = defaultdict(lambda: {"spend": 0.0, "conversions": 0.0, "days": set(), "budget": None, "name": ""})
    for r in daily_rows:
        s = g[(r.platform, r.entity_id)]
        s["spend"] += r.spend
        s["conversions"] += r.conversions
        s["days"].add(r.date)
        s["budget"] = r.daily_budget or s["budget"]
        s["name"] = r.entity_name
    out = {}
    for k, s in g.items():
        n = len(s["days"]) or 1
        out[k] = {"spend": s["spend"], "conversions": s["conversions"], "cpl": _cpl(s["spend"], s["conversions"]),
                  "daily_spend": s["spend"] / n, "budget": s["budget"], "name": s["name"]}
    return out


class Detect:
    def __init__(self, th: dict, currency: str, data: dict, camp_recent: dict, camp_long: dict,
                 days: dict[str, int]):
        self.th, self.cur, self.data = th, currency, data
        self.camp = {"recent": camp_recent, "prior": camp_recent, "long": camp_long}
        self.days = days

    def m(self, v):
        return money(v, self.cur)

    def monthly(self, v: float, window: str) -> float:
        return v * 30 / self.days[window]

    def ccpl(self, e, window: str) -> float | None:
        return (self.camp[window].get((e.platform, e.campaign_id)) or {}).get("cpl")

    def rows(self, platform, level, window="recent"):
        return [e for e in self.data.get((platform, level, window), []) if e.status in ("ACTIVE", "ENABLED", "")]

    # ---------- Google ----------
    def search_terms(self) -> list[Finding]:
        out = []
        by_campaign: dict[str, list] = defaultdict(list)
        winners: dict[str, list] = defaultdict(list)
        for e in self.rows("google", "search_term", "long"):
            if e.extra.get("term_status") not in ("NONE", "UNKNOWN", "UNSPECIFIED", None):
                continue                                   # already added or excluded
            cpl = self.ccpl(e, "long")
            if not cpl:
                continue
            if e.conversions == 0 and e.spend >= self.th["waste_cpl_multiple"] * cpl:
                by_campaign[e.campaign_name].append((e, cpl))
            elif e.conversions >= self.th["winner_min_conversions"] and e.spend / e.conversions <= cpl:
                winners[e.campaign_name].append((e, cpl))

        for camp, items in by_campaign.items():
            items.sort(key=lambda x: -x[0].spend)
            total = sum(e.spend for e, _ in items)
            terms = [f'"{e.name}" {self.m(e.spend)}, {e.clicks} clicks' for e, _ in items[:10]]
            out.append(Finding(
                "negative_keywords", "google", camp, f"{len(items)} search terms",
                f"{len(items)} search terms in {camp} spent {self.m(total)} in 30 days with zero conversions",
                [f"Campaign CPL (30 days): {self.m(items[0][1])}", *terms],
                "Add these as negative keywords (exact match for one-off queries, phrase match for "
                "off-topic words like 'free', 'college', 'how to')",
                f"Saves about {self.m(self.monthly(total, 'long'))} a month if these queries keep their volume",
                self.monthly(total, "long"), [e.entity_id for e, _ in items],
                [{"type": "add_negatives", "level": "campaign", "target_id": items[0][0].campaign_id,
                  "target_name": camp,
                  "payload": {"terms": [{"text": e.name, "match_type": "EXACT"} for e, _ in items[:50]]}}]))

        for camp, items in winners.items():
            items.sort(key=lambda x: -x[0].conversions)
            conv = sum(e.conversions for e, _ in items)
            terms = [f'"{e.name}" {e.conversions:.0f} conversions at {self.m(e.spend / e.conversions)} CPL'
                     for e, _ in items[:10]]
            out.append(Finding(
                "add_keywords", "google", camp, f"{len(items)} converting search terms",
                f"{len(items)} search terms in {camp} convert below the campaign CPL but are not keywords yet",
                [f"Campaign CPL (30 days): {self.m(items[0][1])}", *terms],
                "Add them as exact-match keywords in their ad groups so you control bids and ad copy for them",
                f"Protects {conv:.0f} conversions a month from match-type drift; often lowers their CPC",
                conv * items[0][1] * 0.1, [e.entity_id for e, _ in items]))
        return out

    def keywords(self) -> list[Finding]:
        out = []
        kws = self.rows("google", "keyword", "long")
        camp_spend: dict[str, float] = defaultdict(float)
        for e in kws:
            camp_spend[e.campaign_id] += e.spend
        for e in kws:
            cpl, x = self.ccpl(e, "long"), e.extra
            if not cpl:
                continue
            share = e.spend / camp_spend[e.campaign_id] if camp_spend[e.campaign_id] else 0
            kcpl = _cpl(e.spend, e.conversions)
            wasted = e.conversions == 0 and e.spend >= self.th["waste_cpl_multiple"] * cpl * 2
            poor = kcpl and kcpl >= self.th["poor_cpl_multiple"] * cpl and share >= self.th["min_spend_share"]
            qs = x.get("quality_score")
            low_qs = qs is not None and qs <= self.th["low_quality_score"] and share >= self.th["min_spend_share"] / 2
            if not (wasted or poor or low_qs):
                continue
            below = [k.replace("_", " ") for k in ("expected_ctr", "ad_relevance", "landing_page")
                     if x.get(k) == "BELOW_AVERAGE"]
            facts = [f"Spend (30 days): {self.m(e.spend)}, {share:.0%} of the campaign",
                     f"Conversions: {e.conversions:.0f}, CPL {self.m(kcpl)} vs campaign {self.m(cpl)}",
                     f"Match type: {x.get('match_type', '?').lower()}",
                     f"Quality Score: {qs if qs is not None else 'n/a'}"
                     + (f" (below average: {', '.join(below)})" if below else "")]
            actions = []
            if x.get("match_type") == "BROAD" and (poor or wasted):
                actions.append("switch it to phrase match (or exact) to cut irrelevant queries")
            if low_qs and below:
                fix = {"expected ctr": "tighter ad copy with the keyword in headline 1",
                       "ad relevance": "a dedicated ad group and RSA for this keyword",
                       "landing page": "a landing page that matches the query"}
                actions.append("fix Quality Score: " + "; ".join(fix[b] for b in below))
            if not actions:
                actions.append("lower its bid by 20% or pause it if CPL doesn't improve in 2 weeks")
            excess = e.spend - e.conversions * cpl
            out.append(Finding(
                "keyword", "google", e.campaign_name, f'keyword "{e.name}"',
                f'Keyword "{e.name}" ({e.parent_name}) ' + (
                    "is spending with no conversions" if wasted else
                    f"costs {kcpl / cpl:.1f}x the campaign CPL" if poor else f"has Quality Score {qs}"),
                facts, actions[0][0].upper() + actions[0][1:] + ("; " + "; ".join(actions[1:]) if actions[1:] else ""),
                f"Up to {self.m(self.monthly(max(excess, 0), 'long'))} a month of spend above the campaign's CPL"
                if excess > 0 else "Higher Quality Score lowers CPC for the same position",
                self.monthly(max(excess, 0), "long") or e.spend * 0.05, [e.entity_id]))
        return out

    def ad_strength(self) -> list[Finding]:
        out = []
        for e in self.rows("google", "ad", "long"):
            s = e.extra.get("ad_strength")
            if s in ("POOR", "AVERAGE") and e.impressions >= 1000:
                out.append(Finding(
                    "ad_strength", "google", e.campaign_name, f"RSA in {e.parent_name}",
                    f"Responsive search ad in {e.parent_name} has {s.lower()} ad strength",
                    [f"Ad: {e.name}", f"Headlines: {e.extra.get('headlines', '?')} of 15",
                     f"Impressions (30 days): {e.impressions:,}", f"CTR: {_ctr(e):.2%}"],
                    "Add headlines up to 10-15 with distinct angles (price, location, proof, urgency), "
                    "include the main keyword, and avoid pinning",
                    "Better ad strength usually lifts CTR and Quality Score; check CTR after 2 weeks",
                    e.spend * 30 / self.days["long"] * 0.05, [e.entity_id]))
        return out

    # ---------- Meta ----------
    def creative_fatigue(self) -> list[Finding]:
        out = []
        prior = {e.entity_id: e for e in self.data.get(("meta", "ad", "prior"), [])}
        for e in self.rows("meta", "ad", "recent"):
            p = prior.get(e.entity_id)
            if not p or p.impressions < 1000 or not e.frequency or e.frequency < self.th["fatigue_frequency"]:
                continue
            drop = 1 - _ctr(e) / _ctr(p) if _ctr(p) else 0
            if drop * 100 < self.th["fatigue_ctr_drop_pct"]:
                continue
            cpl_now, cpl_before = _cpl(e.spend, e.conversions), _cpl(p.spend, p.conversions)
            excess = e.spend - e.conversions * cpl_before if cpl_before else 0
            out.append(Finding(
                "creative_fatigue", "meta", e.campaign_name, f'ad "{e.name}"',
                f'Ad "{e.name}" in {e.parent_name} shows creative fatigue',
                [f"Frequency (14 days): {e.frequency:.1f}, was {p.frequency:.1f}" if p.frequency else
                 f"Frequency (14 days): {e.frequency:.1f}",
                 f"CTR: {_ctr(e):.2%}, was {_ctr(p):.2%} the 14 days before (-{drop:.0%})",
                 f"CPL: {self.m(cpl_now)}, was {self.m(cpl_before)}",
                 f"Spend (14 days): {self.m(e.spend)}"],
                "Pause it or replace it with 2 new variations of the same concept (new hook, first frame, "
                "and thumbnail); keep the message that worked",
                f"Back at its earlier CPL, the same spend would save about {self.m(self.monthly(max(excess, 0), 'recent'))} a month"
                if excess > 0 else "Stops CTR and CPL from worsening further",
                self.monthly(max(excess, 0), "recent"), [e.entity_id],
                [{"type": "pause", "level": "ad", "target_id": e.entity_id, "target_name": e.name, "payload": {}}]))
        return out

    def creative_ranking(self, skip: set[str]) -> list[Finding]:
        out = []
        by_set: dict[str, list] = defaultdict(list)
        for e in self.rows("meta", "ad", "recent"):
            if e.conversions >= self.th["creative_min_conversions"]:
                by_set[e.parent_id].append(e)
        for ads in by_set.values():
            if len(ads) < 2:
                continue
            ads.sort(key=lambda a: a.spend / a.conversions)
            win = ads[0]
            wcpl = win.spend / win.conversions
            for lose in ads[1:]:
                if lose.entity_id in skip:
                    continue
                lcpl = lose.spend / lose.conversions
                if lcpl < wcpl * (1 + self.th["creative_gap_pct"] / 100):
                    continue
                extra_conv = (lose.spend / wcpl * self.th["shift_haircut"]) - lose.conversions
                out.append(Finding(
                    "creative_ranking", "meta", win.campaign_name, f'ad "{lose.name}"',
                    f'In {win.parent_name}, "{lose.name}" costs {lcpl / wcpl:.1f}x the CPL of "{win.name}"',
                    [f'Winner "{win.name}": CPL {self.m(wcpl)}, CTR {_ctr(win):.2%}, {win.conversions:.0f} conversions',
                     f'Loser "{lose.name}": CPL {self.m(lcpl)}, CTR {_ctr(lose):.2%}, {lose.conversions:.0f} conversions',
                     f"Loser spend (14 days): {self.m(lose.spend)}"],
                    f'Pause "{lose.name}" so the ad set budget goes to "{win.name}", and brief a new variation '
                    f"based on the winner",
                    f"About {max(extra_conv, 0) * 30 / self.days['recent']:.0f} more conversions a month, "
                    f"assuming the winner keeps {self.th['shift_haircut']:.0%} of its efficiency at higher spend",
                    max(extra_conv, 0) * 30 / self.days["recent"] * wcpl, [lose.entity_id],
                    [{"type": "pause", "level": "ad", "target_id": lose.entity_id, "target_name": lose.name,
                      "payload": {}}]))
        return out

    def placements(self) -> list[Finding]:
        out = []
        rows = self.rows("meta", "placement", "recent")
        camp_spend: dict[str, float] = defaultdict(float)
        for e in rows:
            camp_spend[e.campaign_id] += e.spend
        for e in rows:
            cpl = self.ccpl(e, "recent")
            share = e.spend / camp_spend[e.campaign_id] if camp_spend[e.campaign_id] else 0
            pcpl = _cpl(e.spend, e.conversions)
            if not cpl or share < 0.05:
                continue
            bad = (pcpl and pcpl >= self.th["placement_cpl_multiple"] * cpl) or \
                  (e.conversions == 0 and e.spend >= 1.5 * cpl)
            if not bad:
                continue
            excess = e.spend - e.conversions * cpl
            name = e.name.replace("_", " ").capitalize()
            out.append(Finding(
                "placement", "meta", e.campaign_name, f"placement {name}",
                f"{name} in {e.campaign_name} converts far worse than the campaign",
                [f"Spend (14 days): {self.m(e.spend)}, {share:.0%} of the campaign",
                 f"Conversions: {e.conversions:.0f}, CPL {self.m(pcpl)} vs campaign {self.m(cpl)}",
                 f"CTR: {_ctr(e):.2%}"],
                f"Exclude {name} from this campaign's ad sets (switch to manual placements)",
                f"Saves about {self.m(self.monthly(excess, 'recent'))} a month; Meta moves that spend to other placements",
                self.monthly(excess, "recent"), [e.entity_id]))
        return out

    def audience_overlap(self) -> list[Finding]:
        out = []
        sets = [e for e in self.rows("meta", "adset", "recent") if e.extra.get("audiences")]
        for i, a in enumerate(sets):
            for b in sets[i + 1:]:
                A, B = set(a.extra["audiences"]), set(b.extra["audiences"])
                j = len(A & B) / len(A | B)
                if j < self.th["overlap_min"] or not (set(a.extra.get("geo", [])) & set(b.extra.get("geo", []))):
                    continue
                out.append(Finding(
                    "audience_overlap", "meta", a.campaign_name, f'"{a.name}" and "{b.name}"',
                    f'Ad sets "{a.name}" and "{b.name}" target largely the same people',
                    [f"Shared audiences/interests: {len(A & B)} of {len(A | B)} ({j:.0%} similar)",
                     f'"{a.name}": spend {self.m(a.spend)}, CPL {self.m(_cpl(a.spend, a.conversions))}',
                     f'"{b.name}": spend {self.m(b.spend)}, CPL {self.m(_cpl(b.spend, b.conversions))}',
                     "Same locations targeted"],
                    "Merge them into one ad set (or exclude one's audiences from the other) so they stop "
                    "bidding against each other; confirm with Ads Manager's Audience Overlap tool",
                    "Less self-competition in auctions, usually a lower CPM and steadier delivery",
                    (a.spend + b.spend) * 30 / self.days["recent"] * 0.05, [a.entity_id, b.entity_id]))
        return out

    # ---------- both ----------
    def underperformers(self) -> list[Finding]:
        out = []
        for platform, level, label in (("meta", "adset", "ad set"), ("google", "ad_group", "ad group")):
            rows = self.rows(platform, level, "recent")
            camp_spend: dict[str, float] = defaultdict(float)
            for e in rows:
                camp_spend[e.campaign_id] += e.spend
            for e in rows:
                cpl = self.ccpl(e, "recent")
                if not cpl:
                    continue
                share = e.spend / camp_spend[e.campaign_id] if camp_spend[e.campaign_id] else 0
                ecpl = _cpl(e.spend, e.conversions)
                wasted = e.conversions == 0 and e.spend >= 2 * cpl
                poor = ecpl and ecpl >= self.th["poor_cpl_multiple"] * cpl and share >= self.th["min_spend_share"]
                if not (wasted or poor):
                    continue
                excess = e.spend - e.conversions * cpl
                out.append(Finding(
                    "underperformer", platform, e.campaign_name, f'{label} "{e.name}"',
                    f'{label.capitalize()} "{e.name}" ' + ("spent with no conversions" if wasted else
                                                           f"costs {ecpl / cpl:.1f}x the campaign CPL"),
                    [f"Spend (14 days): {self.m(e.spend)}, {share:.0%} of the campaign",
                     f"Conversions: {e.conversions:.0f}, CPL {self.m(ecpl)} vs campaign {self.m(cpl)}"],
                    "Cut its budget by 20% now and pause it if CPL hasn't improved in 7 days",
                    f"Up to {self.m(self.monthly(excess, 'recent'))} a month of spend above the campaign's CPL",
                    self.monthly(excess, "recent"), [e.entity_id]))
        return out

    def budget_shifts(self) -> list[Finding]:
        out = []
        th = self.th
        lost_is = {e.campaign_id: e.extra.get("budget_lost_is") for e in self.rows("google", "campaign", "recent")}
        for platform in ("meta", "google"):
            camps = {cid: s for (p, cid), s in self.camp["recent"].items() if p == platform and s["cpl"]}
            spend = sum(s["spend"] for s in camps.values())
            conv = sum(s["conversions"] for s in camps.values())
            if len(camps) < 2 or not conv:
                continue
            pcpl = spend / conv

            def limited(cid, s):
                if platform == "google":
                    return (lost_is.get(cid) or 0) >= th["google_budget_lost_is"]
                return bool(s["budget"]) and s["daily_spend"] >= th["budget_capped_ratio"] * s["budget"]

            donors = sorted([(cid, s) for cid, s in camps.items()
                             if s["cpl"] >= th["shift_donor_ratio"] * pcpl and s["budget"]],
                            key=lambda x: -x[1]["cpl"])
            receivers = sorted([(cid, s) for cid, s in camps.items()
                                if s["cpl"] <= th["shift_receiver_ratio"] * pcpl and s["budget"] and limited(cid, s)],
                               key=lambda x: x[1]["cpl"])
            if not donors or not receivers:
                continue
            (dc, d), (rc, r) = donors[0], receivers[0]
            amount = min(d["budget"], r["budget"]) * th["shift_max_pct"] / 100
            gain_week = 7 * (amount / r["cpl"] * th["shift_haircut"] - amount / d["cpl"])
            if gain_week <= 0:
                continue
            why = (f"{lost_is.get(rc, 0):.0%} of impression share lost to budget" if platform == "google"
                   else f"spends {r['daily_spend'] / r['budget']:.0%} of its daily budget")
            out.append(Finding(
                "budget_shift", platform, f"{d['name']} → {r['name']}", "campaign budgets",
                f"Move budget from {d['name']} (CPL {self.m(d['cpl'])}) to {r['name']} (CPL {self.m(r['cpl'])})",
                [f"{d['name']}: CPL {self.m(d['cpl'])}, budget {self.m(d['budget'])}/day",
                 f"{r['name']}: CPL {self.m(r['cpl'])}, budget {self.m(r['budget'])}/day, {why}",
                 f"{PLATFORM[platform]} average CPL (14 days): {self.m(pcpl)}"],
                f"Lower {d['name']} by {self.m(amount)}/day and raise {r['name']} by {self.m(amount)}/day "
                f"({th['shift_max_pct']:.0f}% or less of each budget). Re-check after 7 days",
                f"About {gain_week:.0f} more conversions a week at the same total spend, assuming the extra "
                f"budget converts at {th['shift_haircut']:.0%} of {r['name']}'s current efficiency",
                gain_week * 30 / 7 * pcpl, [dc, rc],
                [{"type": "set_budget", "level": "campaign", "target_id": dc, "target_name": d["name"],
                  "payload": {"daily_budget": round(d["budget"] - amount, 2)}},
                 {"type": "set_budget", "level": "campaign", "target_id": rc, "target_name": r["name"],
                  "payload": {"daily_budget": round(r["budget"] + amount, 2)}}]))
        return out

    def run(self) -> list[Finding]:
        fatigue = self.creative_fatigue()
        found = (self.budget_shifts() + self.search_terms() + self.keywords() + self.ad_strength() + fatigue
                 + self.creative_ranking({i for f in fatigue for i in f.entity_ids}) + self.placements()
                 + self.audience_overlap() + self.underperformers())
        return sorted(found, key=lambda f: -f.value)
