"""Delivery: Slack messages and a Google Sheets daily log. Without credentials, prints to the console."""
from __future__ import annotations

from datetime import date

from . import config, db
from .config import Client


def slack(client: Client, text: str, thread_ts: str | None = None) -> None:
    if not (config.SLACK_BOT_TOKEN and client.slack_channel):
        print(f"\n--- Slack {client.slack_channel or '(no channel)'} ---\n{text}\n")
        return
    from slack_sdk import WebClient
    WebClient(token=config.SLACK_BOT_TOKEN).chat_postMessage(
        channel=client.slack_channel, text=text, thread_ts=thread_ts, unfurl_links=False)
    db.audit(client.id, "system", "slack_post", channel=client.slack_channel, chars=len(text))


def sheet_row(client: Client, day: date, totals: dict, summary_headline: str) -> None:
    """Append one row per day to the client's sheet (tab "Daily")."""
    if not (client.sheet_id and config.GOOGLE_SERVICE_ACCOUNT_FILE):
        return
    import gspread
    ws = gspread.service_account(filename=config.GOOGLE_SERVICE_ACCOUNT_FILE) \
        .open_by_key(client.sheet_id).worksheet("Daily")
    r = lambda v, n=2: round(v, n) if v is not None else ""  # noqa: E731
    ws.append_row([day.isoformat(), r(totals["spend"]), int(totals["impressions"]), int(totals["clicks"]),
                   r(totals["ctr"], 4), r(totals["cpc"]), r(totals["cpm"]), r(totals["conversions"], 1),
                   r(totals["cpl"]), r(totals["roas"]), summary_headline], value_input_option="USER_ENTERED")
    db.audit(client.id, "system", "sheet_append", day=day)


PRIORITY = {"high": "🔴 High", "medium": "🟠 Medium", "low": "⚪ Low"}


def suggestion_text(i: int, s) -> str:
    return (f"*{i}. {s.title}*  ·  {PRIORITY[s.priority]}\n*Issue:* {s.issue}\n*Data:* {s.data}\n"
            f"*Action:* {s.action}\n*Impact:* {s.impact}")


def post_suggestions(client: Client, suggestions, limit: int = 10) -> None:
    """Header, then one message per suggestion with Useful / Wrong buttons (reviewer feedback)."""
    shown = suggestions[:limit]
    head = (f"*Weekly optimisation suggestions · {client.name}*\n{len(shown)} suggestions, most valuable first. "
            f"Nothing changes in the ad accounts until someone acts on them.")
    if not (config.SLACK_BOT_TOKEN and client.slack_channel):
        print(f"\n--- Slack {client.slack_channel or '(no channel)'} ---\n{head}\n")
        for i, s in enumerate(shown, 1):
            change = _pending_change_text(client, f"s{s.id}")
            print(suggestion_text(i, s) + (f"\n{change}\n[Approve / Reject: bundle s{s.id}]" if change else "")
                  + f"\n_(source: {s.source}, id {s.id})_\n")
        return
    from slack_sdk import WebClient
    web = WebClient(token=config.SLACK_BOT_TOKEN)
    web.chat_postMessage(channel=client.slack_channel, text=head)
    for i, s in enumerate(shown, 1):
        text = suggestion_text(i, s)
        buttons = [{"type": "button", "action_id": "suggestion_useful", "value": str(s.id),
                    "text": {"type": "plain_text", "text": "👍 Useful"}},
                   {"type": "button", "action_id": "suggestion_wrong", "value": str(s.id),
                    "text": {"type": "plain_text", "text": "👎 Wrong"}}]
        change = _pending_change_text(client, f"s{s.id}")
        if change:
            text += "\n\n" + change
            buttons = _approve_buttons(f"s{s.id}") + buttons
        web.chat_postMessage(channel=client.slack_channel, text=text, unfurl_links=False, blocks=[
            {"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}},
            {"type": "actions", "elements": buttons}])
    db.audit(client.id, "system", "suggestions_posted", count=len(shown))


# ---------------- Phase 3: approval cards ----------------
STATUS_ICON = {"pending": "⏳", "approved": "👌", "executed": "✅", "dry_run": "🧪", "blocked": "⛔",
               "failed": "❌", "rejected": "🚫", "expired": "⌛"}


def _approve_buttons(bundle: str) -> list[dict]:
    return [{"type": "button", "action_id": "change_approve", "value": bundle, "style": "primary",
             "text": {"type": "plain_text", "text": "✅ Approve change"},
             "confirm": {"title": {"type": "plain_text", "text": "Apply this change?"},
                         "text": {"type": "plain_text", "text": "It will be checked against the hard limits "
                                  "again and then sent to the ad account."},
                         "confirm": {"type": "plain_text", "text": "Approve"},
                         "deny": {"type": "plain_text", "text": "Cancel"}}},
            {"type": "button", "action_id": "change_reject", "value": bundle, "style": "danger",
             "text": {"type": "plain_text", "text": "Reject change"}}]


def actions_text(client: Client, acts) -> str:
    from .actions import describe
    return "\n".join(f"{STATUS_ICON.get(a.status, '')} #{a.id} {describe(a, client.currency)}"
                     + (f"\n      {a.result}" if a.result else "") for a in acts)


def _pending_change_text(client: Client, bundle: str) -> str:
    from .actions import bundle_actions
    acts = bundle_actions(bundle)
    if not acts:
        return ""
    head = "*Proposed change (needs approval):*" if any(a.status == "pending" for a in acts) else "*Change:*"
    return head + "\n" + actions_text(client, acts)


def post_bundle(client: Client, bundle: str, intro: str = "") -> None:
    """Post an approval card for a bundle of proposed changes (or its outcome)."""
    from .actions import bundle_actions
    acts = bundle_actions(bundle)
    pending = any(a.status == "pending" for a in acts)
    text = (intro + "\n\n" if intro else "") + ("*Change needs approval:*\n" if pending else "*Change:*\n") \
        + actions_text(client, acts) + (f"\n_Reason: {acts[0].reason}_" if acts and acts[0].reason else "")
    if not (config.SLACK_BOT_TOKEN and client.slack_channel):
        print(f"\n--- Slack {client.slack_channel or '(no channel)'} ---\n{text}"
              + (f"\n[Approve / Reject: bundle {bundle}]" if pending else "") + "\n")
        return
    from slack_sdk import WebClient
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": text[:2900]}}]
    if pending:
        blocks.append({"type": "actions", "elements": _approve_buttons(bundle)})
    WebClient(token=config.SLACK_BOT_TOKEN).chat_postMessage(channel=client.slack_channel, text=text[:3000],
                                                             blocks=blocks, unfurl_links=False)
