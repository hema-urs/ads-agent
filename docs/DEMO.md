# Showing the demo

One command runs the whole agent on demo ad accounts for a made-up client, "Acme Dental". It needs no
Meta, Google or Slack access, and it never touches a real account.

## Before the meeting (10 minutes, once)

Install Python 3.13 (not 3.14 or newer: the Google Ads library does not support them yet). On Windows: `py install 3.13`, or the 3.13 installer from python.org with "Add python.exe to PATH" ticked.

Windows (Command Prompt):
```bat
git clone https://github.com/hema-urs/ads-agent
cd ads-agent
py -3.13 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python -m adsagent demo --fast
```

Mac / Linux:
```bash
git clone https://github.com/hema-urs/ads-agent && cd ads-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m adsagent demo --fast                          # check it works
```

**Strongly recommended:** add a Claude API key (console.anthropic.com → API keys) to `.env` as
`ANTHROPIC_API_KEY=...`. Then the daily summary, the suggestions and the ad copy are written by Claude
live, and an extra step lets you ask the agent a question. One demo run costs a few cents. Without the
key everything still runs, using rule-based wording and ad copy written in advance.

Make the terminal font large and the window wide (the Slack messages are long).

## In the meeting: the dashboard (recommended)

```bash
python -m adsagent web
```

Your browser opens http://localhost:8000 (open it yourself if it doesn't). Everything runs on the demo
accounts; each button calls the same code the real scheduler and Slack bot use. The dark panel on the right
shows exactly what the agent posts in the client's Slack channel. Stop it with Ctrl+C; starting it again
resets the demo.

Suggested order (about 10 minutes):
1. **Overview**: yesterday's numbers vs the 7-day average, spend chart, cost-per-lead chart (it jumps
   on the last day: that's a planted problem).
2. **Run hourly check** → Alerts: disapproved ad, overspend, tracking stopped. Click it again: nothing
   repeats. **Backtest 30 days**: past problems it would have caught.
3. **Run weekly analysis** → Suggestions in Issue / Data / Action / Impact with ₹ at stake. Click 👍/👎.
4. On the fatigued ad, click **Try approving as someone not on the list** (refused), then **Approve**:
   a dry run while Live writes is OFF.
5. Turn **Live writes** ON (top right), approve the negative keywords; open **Ad account**: the
   negatives are there. Click **+50%** on a campaign: blocked by the 20% rule. **+10%**: goes to approval.
6. **Approvals**: approve the +10%, then **Undo** it.
7. **Draft a campaign**: the Google ad preview, character counts, the headline dropped for "cheap".
8. **Ask the agent** (needs the Claude key): "Why did our cost per lead go up yesterday?"
9. **Audit log**: every step you just did, with who and when.

## In the meeting: terminal version

```bash
python -m adsagent demo
```

It stops before each step; press Enter to run it. What to say:

| Step | What they see | What to say (and which part of the brief it covers) |
|---|---|---|
| 1. Load history | 30 days loaded | "It connects to Meta and Google with read-only access per client and pulls every campaign's numbers daily. Adding a client is one config block." *(multi-account, OAuth per client)* |
| 2. Hourly check | 3 alerts: disapproved ad, overspend 1.8x, tracking stopped | "These would land in your Slack within the hour. Run it again: nothing repeats, no alert spam." *(Phase 1 alerts)* |
| 3. Daily report | CPL spike +78%, CTR drop −46%, yesterday's numbers | "Every morning: what went wrong yesterday and a client-ready summary. The numbers are computed by code; the AI only explains them, so it can't invent figures." *(daily summaries, CPL/CPA vs 7-day average, CTR drop)* |
| 4. Backtest | Past problems it would have caught, with dates | "Before switching it on for a client, we replay their last 30 days to prove the alerts would have fired." |
| 5. Weekly suggestions | 9 suggestions in Issue / Data / Action / Impact, ranked by ₹ | Point at: wasted search terms → negative keywords; a fatigued creative; a bad placement; overlapping ad sets; budget shift; a weak keyword with low Quality Score. "Each number is checked against the data. Your team marks each one Useful or Wrong, so we measure accuracy." *(all of Phase 2)* |
| 6. Pending changes | The suggestions that are a single clear change, ready to approve | "Nothing changes without a human clicking Approve." *(guardrail: no live change without approval)* |
| 7. Approve budget shift | Dry run | "Writes are off until you decide to switch them on; until then approvals are rehearsals." *(read-only first)* |
| 8. Safety limits | +50% budget blocked; approval from a non-approver refused | "Max 20% budget change per day is enforced in code. The AI can't override it, and only named people can approve." *(20% guardrail)* |
| 9. Pause and undo | Ad paused, undo prepared | "When it does make a change, it re-checks the account first, logs it, and can undo it." |
| 10. Draft a campaign | Full Google Search campaign from a 10-line brief, one headline dropped for using 'cheap' | "Copy follows Google's limits and your brand's banned words automatically. Created paused, only after approval." *(Phase 3: drafts, copy variations)* |
| 11. Audit log | Every action with who, when, why | *(guardrail: full log of every action and suggestion)* |

## Questions they may ask

* **Is this their real data?** No, generated data with problems planted on purpose. Next step is to
  connect one of their accounts read-only and run the backtest on its real history.
* **Does it work in Slack?** Yes; here the messages print in the terminal. With a Slack token they post to
  each client's channel with Approve / Reject / Useful / Wrong buttons, and the team can ask questions with
  @adsbot.
* **WhatsApp / Telegram / dashboard, PDF / email report?** Slack and Google Sheets are built; the others
  can be added on top of the same engine.
* **Can it go wrong and spend money?** Writes are off by default. When on: approval required, 20%/day
  budget limit, daily change cap, approvals expire after 48 hours, stale changes are blocked, new campaigns
  are created paused, and everything is logged and undoable.
* **Data privacy between clients?** Each client's data, tools and Slack channel are separate; the agent
  answering for one client can't read another's.
* **What does the AI cost?** Roughly a few dollars per client per month at these volumes (estimate; it
  depends on how much the team chats with it).
