"""Slack Q&A: mention the bot in a client's channel, e.g. "@adsbot how is this week vs last week?".

The channel decides the client, so a question in #client-acme can only ever see Acme's data.
Also records reviewer feedback from the Useful / Wrong buttons on Phase 2 suggestions, and handles
Approve / Reject on proposed changes (Phase 3) - only for users listed as the client's approvers.
Runs in Socket Mode (no public URL needed): needs SLACK_BOT_TOKEN and SLACK_APP_TOKEN.
"""
from __future__ import annotations

import re

from . import config
from .agent import ClientAgent


def main() -> None:
    from slack_bolt import App
    from slack_bolt.adapter.socket_mode import SocketModeHandler

    app = App(token=config.SLACK_BOT_TOKEN)

    def client_for_channel(channel_id: str):
        name = app.client.conversations_info(channel=channel_id)["channel"]["name"]
        for c in config.load_clients():
            if c.slack_channel.lstrip("#") in (name, channel_id):
                return c
        return None

    @app.event("app_mention")
    def on_mention(event, say):
        client = client_for_channel(event["channel"])
        thread = event.get("thread_ts", event["ts"])
        if client is None:
            say(text="This channel isn't linked to a client in clients.yaml.", thread_ts=thread)
            return
        question = re.sub(r"<@[A-Z0-9]+>", "", event.get("text", "")).strip() or "How are we doing this week?"
        say(text="Looking at the numbers…", thread_ts=thread)
        say(text=ClientAgent(client).ask(question), thread_ts=thread)

    def feedback(ack, body, action, respond, status):
        ack()
        from . import db
        user = body["user"].get("username") or body["user"]["id"]
        with db.SessionLocal.begin() as s:
            sug = s.get(db.Suggestion, int(action["value"]))
            if sug is None:
                return
            sug.status, sug.reviewed_by, cid = status, user, sug.client_id
        db.audit(cid, "user", "suggestion_feedback", suggestion=int(action["value"]), status=status, by=user)
        respond(text=f"Marked as {status} by {user}. Thanks.", replace_original=False, response_type="ephemeral")

    @app.action("suggestion_useful")
    def on_useful(ack, body, action, respond):
        feedback(ack, body, action, respond, "useful")

    @app.action("suggestion_wrong")
    def on_wrong(ack, body, action, respond):
        feedback(ack, body, action, respond, "wrong")

    def decide(ack, body, action, respond, approve: bool):
        """Phase 3: only users listed under approvers for the channel's client can approve or reject."""
        ack()
        from . import actions as acts
        from . import notify
        client = client_for_channel(body["channel"]["id"])
        user = body["user"]["id"]
        if client is None:
            respond(text="This channel isn't linked to a client.", response_type="ephemeral", replace_original=False)
            return
        try:
            done = acts.decide(action["value"], approve, user, client, via="slack")
        except acts.ActionError as e:
            respond(text=f"Not done: {e}", response_type="ephemeral", replace_original=False)
            return
        verb = "approved" if approve else "rejected"
        respond(text=f"<@{user}> {verb} this change.\n" + notify.actions_text(client, done),
                replace_original=False, response_type="in_channel")

    @app.action("change_approve")
    def on_approve(ack, body, action, respond):
        decide(ack, body, action, respond, True)

    @app.action("change_reject")
    def on_reject(ack, body, action, respond):
        decide(ack, body, action, respond, False)

    SocketModeHandler(app, config.SLACK_APP_TOKEN).start()


if __name__ == "__main__":
    main()
