"""Guided demo: `python -m adsagent demo` (add --fast to run without pausing).

Runs the whole agent on the demo accounts of "Acme Dental" (generated Meta + Google data with problems
planted in it). Needs no API keys. With ANTHROPIC_API_KEY set, the Claude parts (daily summary, suggestion
wording, ad copy, chat) are real; without it, the demo uses the rule-based wording and sample ad copy.

It uses its own database (demo/demo.db) and client file (demo/clients.yaml), and never touches a real account:
the demo platform's "writes" only change the demo database.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from types import SimpleNamespace

from .config import ROOT

DEMO_DIR = ROOT / "demo"
BAR = "═" * 78


def launch(argv: list[str]) -> None:
    """Start the demo in a child process with demo-only settings, so a real setup is never touched."""
    db_file = DEMO_DIR / "demo.db"
    db_file.unlink(missing_ok=True)
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db_file}", "CLIENTS_FILE": str(DEMO_DIR / "clients.yaml"),
           "SLACK_BOT_TOKEN": "", "WRITE_ENABLED": "false", "PYTHONIOENCODING": "utf-8"}
    code = subprocess.call([sys.executable, "-m", "adsagent", "_demo", *argv], env=env, cwd=ROOT)
    db_file.unlink(missing_ok=True)
    raise SystemExit(code)


class _Show:
    def __init__(self, fast: bool):
        self.fast = fast or not sys.stdin.isatty()
        self.n = 0

    def step(self, title: str, say: str) -> None:
        self.n += 1
        print(f"\n{BAR}\n STEP {self.n}. {title}\n{BAR}\n{say.strip()}\n")
        if not self.fast:
            input("   ⏎ press Enter to run it ")
            print()


def _sample_copy() -> dict:
    """Stand-in for Claude when there is no API key. One headline uses a word the client banned ("cheap"),
    to show that code drops copy that breaks the rules."""
    return {
        "campaign_name": "Leads | Search | Dental Implants Kolkata",
        "negative_keywords": ["free", "jobs", "course", "diy"],
        "ad_groups": [{
            "name": "Dental Implants - Kolkata",
            "keywords": [{"text": "dental implants kolkata", "match_type": "PHRASE"},
                         {"text": "implant dentist kolkata", "match_type": "PHRASE"},
                         {"text": "tooth implant cost kolkata", "match_type": "EXACT"},
                         {"text": "best dental implant clinic", "match_type": "PHRASE"}],
            "headlines": ["Dental Implants in Kolkata", "Free Implant Consultation", "Free 3D Scan This Month",
                          "EMI From ₹1,999/Month", "15+ Years of Implant Care", "Same-Day Consultation",
                          "Natural-Looking Implants", "Book Your Free Scan Today",
                          "Cheap Dental Implants Kolkata", "Kolkata's Trusted Implant Team"],
            "descriptions": [
                "Free implant consultation and 3D scan this month. Book a same-day visit in Kolkata.",
                "Replace missing teeth with natural-looking implants. Easy EMI from ₹1,999/month.",
                "15+ years of implant experience. Clear pricing, no surprises. Book online in 2 minutes.",
                "Compare your options with a specialist. Free 3D scan for new patients this month."]}]}


class _StubClaude:
    def __init__(self):
        self.beta = SimpleNamespace(messages=self)

    def create(self, **_):
        return SimpleNamespace(stop_reason="end_turn", usage=SimpleNamespace(input_tokens=0, output_tokens=0),
                               content=[SimpleNamespace(type="text", text=json.dumps(_sample_copy()))])


def run(argv: list[str]) -> None:
    from sqlalchemy import select

    from . import actions, analyze, config, db, drafting, jobs, notify
    from .__main__ import _print_changes

    show = _Show("--fast" in argv)
    has_claude = bool(os.getenv("ANTHROPIC_API_KEY"))
    db.init_db()
    c = config.get_client("acme")

    print(f"\n{BAR}\n ADS AGENT · live demo on {c.name} (Meta + Google demo accounts)\n{BAR}")
    print("Claude: " + ("ON (real summaries, wording and ad copy)" if has_claude else
                        "OFF (no ANTHROPIC_API_KEY: rule-based wording and sample ad copy)"))
    print("Slack: messages are printed here in the terminal, exactly as they would be posted.")

    show.step("Connect the accounts and load 30 days of history",
              """The agent pulls spend, impressions, clicks, conversions and budgets for every campaign,
every day, from Meta and Google, and stores them. A real client is connected by adding one block to
clients.yaml. This demo account has problems planted in it, to show what the agent catches.""")
    errs = jobs.collect.backfill(c)
    with db.SessionLocal() as s:
        n = s.query(db.Metric).filter(db.Metric.client_id == c.id).count()
    print(f"Loaded {n} campaign-days of data" + (f" (errors: {errs})" if errs else "") + ".")

    show.step("Hourly check: alerts within the hour (Phase 1)",
              """Every hour the agent checks today's numbers against the last 7 days: cost per lead jumping,
CTR dropping, overspending or underspending against budget, conversion tracking that stops firing, and
disapproved ads. Alerts go to the client's Slack channel, once each, never repeated.""")
    new = jobs.hourly(c)
    print(f"→ {len(new)} alerts today. Running the hourly check again sends nothing new: "
          f"{len(jobs.hourly(c))} repeats.")

    show.step("Daily report for yesterday (Phase 1)",
              """Every morning: yesterday's alerts, a client-ready summary written by Claude from the numbers
(Claude never computes numbers, it only explains them), and a row in the client's Google Sheet.""")
    jobs.daily(c, write_summary=has_claude)
    if not has_claude:
        from .metrics import period_report
        day = jobs.clock.today(c.timezone) - jobs.timedelta(days=1)
        rep = period_report(jobs._rows_for(c, day), day, day)
        print("Yesterday's numbers the summary would be written from:\n"
              + json.dumps(rep.get("totals", rep), indent=2, ensure_ascii=False, default=str)[:1500])

    show.step("Backtest: would it have caught past problems?",
              """Replays the daily rules over the last 30 days. This is how we prove the alerts work on a
client's real history before switching them on.""")
    found = jobs.backtest(c, 30)
    for a in sorted(found, key=lambda a: a.period):
        print(f"  {a.period}  {a.severity:6}  {a.message}")

    show.step("Weekly optimisation suggestions (Phase 2)",
              """Every Monday the agent looks at ad sets, ads, keywords, search terms and placements, and
posts suggestions in the brief's format: Issue / Data / Action / Impact, ranked by money at stake.
Every number in a suggestion is checked against the data; if Claude gets one wrong, the rule-based
wording is used instead. Reviewers mark each suggestion Useful or Wrong, so accuracy is measured.""")
    analyze.pull(c)
    jobs.weekly(c, use_llm=has_claude)

    show.step("Changes waiting for approval (Phase 3)",
              """Where a suggestion is a single clear change (pause an ad, add negative keywords, move budget)
the agent prepares it, but nothing happens until an approver clicks Approve in Slack.""")
    _print_changes(c.id)

    with db.SessionLocal() as s:
        pending = list(s.scalars(select(db.Action).where(db.Action.client_id == c.id,
                                                         db.Action.status == "pending")))
    by_type = {}
    for a in pending:
        by_type.setdefault(a.type, a.bundle)

    if "set_budget" in by_type:
        show.step("Approve the budget shift: while writes are switched off it is a dry run",
                  f"""Approving bundle {by_type['set_budget']}. Until WRITE_ENABLED=true is set, an approved change
is fully checked (limits, current budget, approver) and logged, but not sent to the ad account.""")
        print(notify.actions_text(c, actions.decide(by_type["set_budget"], True, "demo-approver", c)))

    show.step("Safety limits the AI cannot override",
              """Someone asks for a 50% budget increase. The rule is at most 20% per campaign per day, so it
is blocked the moment it is proposed. Then a change from someone not on the approver list.""")
    with db.SessionLocal() as s:
        m = s.scalars(select(db.Metric).where(db.Metric.client_id == c.id, db.Metric.daily_budget > 0)
                      .order_by(db.Metric.date.desc())).first()
    big = actions.propose(c, m.platform, "set_budget", "campaign", m.entity_id, {"daily_budget": m.daily_budget * 1.5},
                          reason="Demo: +50%", proposed_by="user:demo", target_name=m.entity_name)
    print(f"Proposed: {actions.describe(big, c.currency)}\n→ {big.status.upper()}: {big.result}\n")
    try:
        other = next(iter(set(by_type.values()) - {by_type.get("set_budget")}), None)
        if other:
            actions.decide(other, True, "U_SOMEONE_ELSE", c, via="slack")
    except actions.ActionError as e:
        print(f"Approve clicked in Slack by someone not on the list → refused: {e}")

    if "pause" in by_type:
        show.step("Writes switched on: approve pausing a tired ad, then undo it",
                  """With WRITE_ENABLED=true the approved change is made in the ad account (here, the demo
account). Before writing, the agent re-reads the live state and re-checks every limit. Undo prepares the
reverse change, which needs its own approval.""")
        config.WRITE_ENABLED = True
        done = actions.decide(by_type["pause"], True, "demo-approver", c)
        print(notify.actions_text(c, done))
        u = actions.undo(c, done[0].id, "demo-approver")
        print(f"\nUndo prepared, waiting for approval:\n⏳ #{u.id} {actions.describe(u, c.currency)}")
        config.WRITE_ENABLED = False

    show.step("Draft a new campaign from a brief (Phase 3)",
              """Brief: Google Search, leads, ₹1,500/day, Kolkata, free implant consultation.
Claude writes keywords and ad copy; budget, locations and landing page come straight from the brief.
Code then enforces Google's rules (headlines ≤ 30 characters, no '!', no ALL CAPS) and the client's banned
words, and drops anything that breaks them. The campaign would be created PAUSED, only after approval.""")
    import yaml
    brief = yaml.safe_load(open(ROOT / "briefs" / "example-google.yaml"))
    if not has_claude:
        print("(Claude is off, so this uses ad copy written in advance. One headline in it uses the banned word 'cheap'.)\n")
    d, a, warnings = drafting.create(c, brief, api=None if has_claude else _StubClaude(), proposed_by="user:demo")
    if warnings:
        print("Dropped copy that broke the rules:\n  " + "\n  ".join(warnings))
    notify.post_bundle(c, a.bundle, intro=drafting.preview(d, c.currency))

    if has_claude:
        show.step("Ask the agent in Slack", """@adsbot why did our cost per lead go up yesterday?""")
        from .agent import ClientAgent
        print(ClientAgent(c).ask("Why did our cost per lead go up yesterday, and what should we do?"))

    show.step("Full audit log",
              """Every data pull, alert, suggestion, proposal, approval, block and change is logged with who,
when and why. Last 15 entries:""")
    with db.SessionLocal() as s:
        rows = list(s.scalars(select(db.AuditLog).order_by(db.AuditLog.id.desc()).limit(15)))
    for r in reversed(rows):
        print(f"  {r.ts:%H:%M:%S}  {r.actor:7} {r.event:22} {r.detail[:90]}")
    print(f"\n{BAR}\n Demo finished. Nothing outside demo/demo.db was changed.\n{BAR}")
