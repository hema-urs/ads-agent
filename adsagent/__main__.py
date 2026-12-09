"""Command line.

  python -m adsagent web [--port=8000]    demo dashboard in the browser at http://localhost:8000 (no keys needed)
  python -m adsagent demo [--fast]        guided walkthrough on the demo accounts in the terminal
  python -m adsagent init                 create tables
  python -m adsagent backfill [client]    pull the last 30 days (run once per new client)
  python -m adsagent hourly [client]      intraday check + alerts
  python -m adsagent daily [client]       nightly pull, alerts, Claude summary, sheet row
                                          (--no-llm to skip the summary)
  python -m adsagent weekly [client]      Phase 2: analysis, suggestions, post (--no-llm: detector wording)
  python -m adsagent findings <client>    Phase 2: print raw detector findings (no LLM, no posting)
  python -m adsagent accuracy [client]    share of suggestions reviewers marked useful
  python -m adsagent changes [client]     Phase 3: list proposed / recent changes
  python -m adsagent approve <client> <bundle> --by=NAME   approve and run (dry run while WRITE_ENABLED=false)
  python -m adsagent reject <client> <bundle> --by=NAME
  python -m adsagent undo <client> <action_id> --by=NAME   propose the reverse of an executed change
  python -m adsagent draft <client> <brief.yaml>           draft a campaign + ad copy (needs approval)
  python -m adsagent ask <client> "question"
  python -m adsagent backtest <client> [days]
  python -m adsagent run                  scheduler: hourly :05, daily 08:00, weekly Monday 09:00 (client time)
  python -m adsagent slack                Slack Q&A bot
"""
from __future__ import annotations

import sys

from . import config, db


def _clients(arg: str | None):
    return [config.get_client(arg)] if arg else config.load_clients()


def _flag(flags: set[str], name: str) -> str:
    for f in flags:
        if f.startswith(f"--{name}="):
            return f.split("=", 1)[1]
    raise SystemExit(f"--{name}=... is required")


def _print_changes(client_id: str | None) -> None:
    from sqlalchemy import select

    from . import actions
    with db.SessionLocal() as s:
        q = select(db.Action).order_by(db.Action.id.desc()).limit(50)
        if client_id:
            q = q.where(db.Action.client_id == client_id)
        rows = list(s.scalars(q))
    if not rows:
        print("No changes proposed yet.")
    for a in reversed(rows):
        c = config.get_client(a.client_id)
        print(f"#{a.id:<4} {a.status:9} bundle {a.bundle:12} {actions.describe(a, c.currency)}"
              + (f"\n       {a.result}" if a.result else ""))


def run_scheduler() -> None:
    from apscheduler.schedulers.blocking import BlockingScheduler

    from . import jobs
    sched = BlockingScheduler()
    for c in config.load_clients():
        sched.add_job(jobs.hourly, "cron", minute=5, timezone=c.timezone, args=[c], id=f"hourly-{c.id}",
                      max_instances=1, coalesce=True, misfire_grace_time=600)
        sched.add_job(jobs.daily, "cron", hour=8, minute=0, timezone=c.timezone, args=[c], id=f"daily-{c.id}",
                      max_instances=1, coalesce=True, misfire_grace_time=3600)
        sched.add_job(jobs.weekly, "cron", day_of_week="mon", hour=9, minute=0, timezone=c.timezone, args=[c],
                      id=f"weekly-{c.id}", max_instances=1, coalesce=True, misfire_grace_time=6 * 3600)
    print(f"Scheduler running for {len(config.load_clients())} clients. Ctrl+C to stop.")
    sched.start()


def main(argv: list[str]) -> None:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return
    cmd, rest = argv[0], [a for a in argv[1:] if not a.startswith("--")]
    if cmd == "demo":
        from . import demo
        demo.launch(argv[1:])
    if cmd == "web":
        from . import web
        web.launch(argv[1:])
    if cmd == "_web":
        from . import web
        web.serve(argv[1:])
        return
    if cmd == "_demo":
        from . import demo
        demo.run(argv[1:])
        return
    flags = {a for a in argv[1:] if a.startswith("--")}
    db.init_db()
    from . import collect, jobs

    if cmd == "init":
        print("Tables ready.")
    elif cmd == "backfill":
        for c in _clients(rest[0] if rest else None):
            errs = collect.backfill(c)
            print(f"{c.id}: backfilled" + (f" with errors: {errs}" if errs else ""))
    elif cmd == "hourly":
        for c in _clients(rest[0] if rest else None):
            print(f"{c.id}: {len(jobs.hourly(c))} new alerts")
    elif cmd == "daily":
        for c in _clients(rest[0] if rest else None):
            jobs.daily(c, write_summary="--no-llm" not in flags)
    elif cmd == "weekly":
        for c in _clients(rest[0] if rest else None):
            jobs.weekly(c, use_llm="--no-llm" not in flags)
    elif cmd == "findings":
        from . import suggest
        for i, f in enumerate(suggest.find(config.get_client(rest[0])), 1):
            print(f"\n{i}. [{f.kind}] {f.issue}\n   " + "\n   ".join(f.facts)
                  + f"\n   Action: {f.action}\n   Impact: {f.impact}")
    elif cmd == "accuracy":
        print(jobs.accuracy(rest[0] if rest else None))
    elif cmd == "changes":
        _print_changes(rest[0] if rest else None)
    elif cmd in ("approve", "reject"):
        from . import actions, notify
        c, by = config.get_client(rest[0]), _flag(flags, "by")
        done = actions.decide(rest[1], cmd == "approve", by, c, via="cli")
        print(notify.actions_text(c, done))
    elif cmd == "undo":
        from . import actions, notify
        c = config.get_client(rest[0])
        a = actions.undo(c, int(rest[1]), _flag(flags, "by"))
        notify.post_bundle(c, a.bundle, intro=f"Undo requested for change #{rest[1]}")
    elif cmd == "draft":
        import yaml

        from . import drafting, notify
        c = config.get_client(rest[0])
        brief = yaml.safe_load(open(rest[1]))
        d, a, warnings = drafting.create(c, brief, proposed_by="user:cli")
        if warnings:
            print("Dropped copy that broke the rules:\n  " + "\n  ".join(warnings))
        notify.post_bundle(c, a.bundle, intro=drafting.preview(d, c.currency))
    elif cmd == "ask":
        from .agent import ClientAgent
        print(ClientAgent(config.get_client(rest[0])).ask(rest[1]))
    elif cmd == "backtest":
        c = config.get_client(rest[0])
        found = jobs.backtest(c, int(rest[1]) if len(rest) > 1 else 30)
        print(f"{c.name}: the daily rules would have raised {len(found)} alerts:")
        for a in sorted(found, key=lambda a: a.period):
            print(f"  {a.period}  {a.severity:6}  {a.message}")
    elif cmd == "run":
        run_scheduler()
    elif cmd == "slack":
        from .slack_bot import main as slack_main
        slack_main()
    else:
        print(f"Unknown command {cmd}\n{__doc__}")


if __name__ == "__main__":
    from .actions import ActionError
    try:
        main(sys.argv[1:])
    except ActionError as e:
        raise SystemExit(f"Not done: {e}")
