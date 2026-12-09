"""Phase 3 writers: the ONLY code that changes ad accounts, and the only code that reads write credentials.
Called only by actions.execute(), after a human approval and the hard-limit checks.

Each module offers:
  get_state(account, level, target_id) -> dict | None   name, status, daily_budget, shared_budget
  pause(account, level, target_id) / enable(account, level, target_id) -> str
  set_budget(account, level, target_id, amount) -> str
  add_negatives(account, campaign_id, terms) -> str              (Google)
  create_draft(account, client, plan) -> dict                    always creates everything PAUSED
"""
from __future__ import annotations


def get_writer(platform: str):
    if platform == "meta":
        from . import meta_write
        return meta_write
    if platform == "google":
        from . import google_write
        return google_write
    if platform == "demo":
        from . import demo_write
        return demo_write
    raise ValueError(f"Unknown platform: {platform}")
