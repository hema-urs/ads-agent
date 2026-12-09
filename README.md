# Ads Agent: monitoring and alerts (Phase 1), optimisation suggestions (Phase 2), approved changes and drafts (Phase 3)

Watches every client's Meta Ads and Google Ads accounts, sends alerts to Slack within the hour,
writes a daily client-ready summary with Claude, logs a row to Google Sheets, answers questions in Slack,
suggests optimisations every week, and drafts campaigns. It changes an ad account only after a listed
approver clicks Approve, within hard limits, and only once `WRITE_ENABLED=true`.


**See it work in 2 minutes, no keys needed:** `python -m adsagent web` opens a demo dashboard at
http://localhost:8000 (`python -m adsagent demo` is the terminal version). Presenter notes: `docs/DEMO.md`.

## How it works

```
scheduler ─┬─ hourly  → pull today + ad statuses → rules → new alerts → Slack
           └─ 08:00   → re-pull last 7 days → rules → Claude summary → Slack + Sheet
Slack @mention → Claude with read-only tools for that channel's client → answer in thread
Everything → audit_log table
```

* **Numbers and alerts are plain code** (`metrics.py`, `rules.py`), unit-tested. Claude explains, it never calculates.
* **One client per agent session.** Tools are bound to the client, so no data can cross accounts.
* **Re-pulls 7 days nightly**, because both platforms update conversions after the fact.
* **Repeat alerts are dropped**: one alert per client, rule, campaign and day.
* **A failing account doesn't stop the others**; the failure is posted to Slack.

## Try it now with demo data (no API access needed)

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python -m adsagent backfill          # 30 days of generated data with planted problems
python -m adsagent hourly            # disapproved ad, overspend, tracking stopped
python -m adsagent daily --no-llm    # CPL spike, CTR drop, tracking stopped
python -m adsagent backtest acme     # "what would it have caught?" over 30 days
pytest -q
```

Add `ANTHROPIC_API_KEY` to `.env`, then:

```bash
python -m adsagent daily             # adds the Claude-written summary
python -m adsagent ask acme "Which campaign should get more budget this week?"
```

Without `SLACK_BOT_TOKEN`, Slack messages print to the console.

## Run in production

```bash
python -m adsagent run      # scheduler: hourly at :05, daily at 08:00 in each client's timezone
python -m adsagent slack    # Slack Q&A bot (separate process)
```

Use Postgres (`DATABASE_URL=postgresql+psycopg://...`) and run both processes on one small server or container.

## Files

| File | What it does |
|---|---|
| `clients.yaml` | One block per client: accounts, Slack channel, sheet, timezone, alert thresholds |
| `adsagent/connectors/` | `meta.py`, `google_ads.py` (official SDKs), `demo.py` (generated data) |
| `adsagent/collect.py` | Pull and upsert; nightly / intraday / backfill |
| `adsagent/metrics.py` | CTR, CPC, CPM, CPL, ROAS, period comparisons |
| `adsagent/rules.py` | The five alert rules |
| `adsagent/agent.py` | Claude tool loop, daily summary prompt |
| `adsagent/analyze.py` | Phase 2 pulls: ad sets, ads, placements, keywords, search terms, RSAs |
| `adsagent/detectors.py` | Phase 2 detectors and impact maths |
| `adsagent/suggest.py` | Claude rewrite (structured output), number check, storage |
| `adsagent/jobs.py` | Hourly, daily, weekly, backtest, accuracy |
| `adsagent/notify.py` | Slack and Google Sheets |
| `adsagent/slack_bot.py` | Q&A in Slack |
| `adsagent/actions.py` | Phase 3: approval queue, hard limits, executor, undo |
| `adsagent/drafting.py` | Phase 3: campaign + ad copy from a brief, copy rules |
| `adsagent/writers/` | Phase 3: the only code that writes to ad accounts (`meta_write.py`, `google_write.py`, `demo_write.py`) |
| `briefs/` | Example campaign briefs |
| `adsagent/db.py` | Tables, including `audit_log`, `actions`, `drafts` |

## Alert rules (thresholds per client in `clients.yaml`)

| Rule | Fires when |
|---|---|
| CPL / CPA spike | CPL > 7-day avg × (1 + 30%), with at least 3 conversions |
| Tracking stopped | 0 conversions while spending, when ≥ 3 were expected by this hour |
| CTR drop | CTR < 7-day avg × 0.7, with at least 1,000 impressions |
| Pacing | Today's spend ÷ (budget × share of day passed) > 1.3 or < 0.6, after ~5 hours |
| Ad issue | Ad disapproved or limited (Meta `effective_status`, Google policy approval status) |

Both platforms may spend above the daily budget on single days by design (Meta up to ~75%, Google up to 2x),
so tune `pacing_high` per client if overspend alerts are noisy.

## Phase 2: optimisation suggestions (weekly, Monday 09:00)

```
pull entity data (≈8 API calls/client) → detectors (code) → Claude ranks + rewrites → number check → Slack
```

1. **Pull** (`analyze.py`): Meta ad sets, ads and placements for the last 14 days (ads also the 14 before,
   for trends); Google campaigns and ad groups (14 days), keywords, search terms and RSAs (30 days).
2. **Detect** (`detectors.py`): every opportunity, its evidence and its impact estimate are computed in code.
3. **Write** (`suggest.py`): Claude orders them by value, merges related ones and rewrites them as
   Issue / Data / Action / Impact (structured JSON output).
4. **Check**: any suggestion containing a number that isn't in its evidence is rejected and replaced by the
   detector's own wording. The client never sees a made-up figure.
5. **Review**: each suggestion is posted with 👍 Useful / 👎 Wrong buttons; `python -m adsagent accuracy`
   reports the share marked useful, overall and per detector.

| Detector | Platform | Flags | Recommends |
|---|---|---|---|
| Negative keywords | Google | Search terms with spend ≥ campaign CPL and 0 conversions (30 days), not yet added or excluded | Exact / phrase negatives |
| Add keywords | Google | Search terms with ≥ 3 conversions below campaign CPL, not yet keywords | Add as exact match |
| Keyword | Google | CPL ≥ 1.75x campaign with ≥ 10% of spend, big spend with 0 conversions, or Quality Score ≤ 4 | Tighten broad match, fix the below-average QS parts, or bid down |
| Ad strength | Google | RSA rated Poor or Average with ≥ 1,000 impressions | More, more varied headlines |
| Creative fatigue | Meta | Frequency ≥ 3 and CTR down ≥ 25% vs the previous 14 days | Replace with new variations |
| Creative ranking | Meta | Ad in the same ad set with CPL ≥ 40% above the best ad (≥ 5 conversions each) | Pause the loser |
| Placement | Meta | Placement with ≥ 5% of spend and CPL ≥ 2x campaign | Exclude it |
| Audience overlap | Meta | Ad sets with ≥ 40% shared audiences/interests and the same locations | Merge or exclude |
| Underperformer | Both | Ad set / ad group with CPL ≥ 1.75x campaign (≥ 10% of spend), or 2x CPL spent with 0 conversions | Cut 20%, then pause |
| Budget shift | Both (within a platform) | Donor CPL ≥ 1.3x platform average; receiver CPL ≤ 0.8x **and budget-limited** (Meta: spends ≥ 90% of budget; Google: ≥ 10% impression share lost to budget) | Move ≤ 20% of either budget |

Impact estimates are deliberately conservative (e.g. extra budget converts at 60% of current efficiency) and
always state their assumption. All thresholds can be overridden per client in `clients.yaml`.

Audience overlap is estimated from ad set targeting; Meta's exact overlap % is only available in Ads Manager,
so the suggestion asks to confirm there.

```bash
python -m adsagent findings acme        # raw detector output, no LLM
python -m adsagent weekly acme --no-llm # store + post in detector wording
python -m adsagent weekly acme          # with Claude (needs ANTHROPIC_API_KEY)
python -m adsagent accuracy
```

The Slack Q&A agent can also read this data (`get_breakdown`, `get_suggestions`), e.g.
"@adsbot which search terms are wasting money?"


## Phase 3: changes with approval, and campaign drafts

```
detector / chat / brief → proposed change → hard-limit check → Slack card → approver clicks Approve
   → live state re-read + every check again → write (or dry run) → result in Slack + audit log
```

**Where changes come from**
* Weekly suggestions that map to one API change carry a ready-to-approve change: pause a fatigued or losing
  ad, add negative keywords, or a budget shift (two budget changes in one bundle).
* Slack: "@adsbot cut Leads - Interests budget to ₹1,800" → the agent proposes it (`propose_change`).
* Briefs: "@adsbot draft a Google campaign for implants in Kolkata, ₹1,500/day, …" (`draft_campaign`) or
  `python -m adsagent draft acme briefs/example-google.yaml`.

**Hard limits (in `actions.py`, not up to the AI)**

| Limit | Default |
|---|---|
| Nothing runs without approval; in Slack only the client's `approvers` can approve | always |
| Writes switched off until you turn them on: approved changes are a dry run (checked and logged, not sent) | `WRITE_ENABLED=false` |
| Budget change per item per day, cumulative vs the day's starting budget | ±20% |
| Changes per client per day | 20 |
| Approval must come within | 48 hours |
| If the item changed since the proposal (budget or status edited in Ads Manager) | blocked, propose again |
| Changes in a bundle (e.g. a budget shift) | all pass the checks or none run |
| New draft campaign daily budget | ≤ 50% of the platform's current total |
| Drafts | always created PAUSED; going live is a separate approved `enable` |
| Shared Google budgets, deletes, bid changes | not supported on purpose |
| Write credentials | separate tokens, only read by `adsagent/writers/` |

Every proposal, approval, rejection, block, dry run and write is in `audit_log`, with who and why.
`python -m adsagent undo acme <id> --by=NAME` proposes the reverse of an executed pause or budget change.

**Drafts.** Claude writes only words (names, keywords, interests, ad copy). Budget, locations, landing page
and objective are copied from the brief. Code then enforces the platform rules: Google headlines ≤ 30
characters with no "!", descriptions ≤ 90, phrase/exact keywords only, no ALL-CAPS words; Meta headline
≤ 40, description ≤ 30, a valid call to action; and the client's words to avoid (`brand.avoid` in
`clients.yaml`). Lines that break a rule are dropped and listed; if too few survive, Claude gets one retry
with the list of problems. Google drafts are created in one all-or-nothing request: budget, campaign
(Maximize conversions, Search only), locations, ad groups, keywords, RSAs and negatives. Meta drafts are
campaign (with campaign budget), ad set and one ad per copy variation; they need `meta_page_id`, a
`meta_pixel_id` for lead/sales objectives, and an image.

```bash
python -m adsagent changes                       # what's pending / done
python -m adsagent approve acme s5 --by=hema     # dry run while WRITE_ENABLED=false
python -m adsagent reject acme s9 --by=hema
python -m adsagent draft acme briefs/example-google.yaml
```

Before turning writes on, follow `docs/going-live.md`.
