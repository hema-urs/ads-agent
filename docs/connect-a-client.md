# Connect a new client (about 10 minutes)

One-time agency setup (do this once, before the first client):

* **Meta:** a Business Manager for your agency, a Meta developer app (type Business) linked to it,
  and a System User with a long-lived token that has `ads_read`. Put the token in `META_ACCESS_TOKEN`.
* **Google:** a Google Ads Manager (MCC) account with an approved developer token (Basic access),
  an OAuth client in Google Cloud, and a refresh token for your MCC user. Fill the `GOOGLE_ADS_*` values in `.env`.
* **Slack:** a Slack app with `chat:write`, `app_mentions:read`, `channels:read` scopes, Socket Mode on.
  Fill `SLACK_BOT_TOKEN` and `SLACK_APP_TOKEN`.
* **Sheets (optional):** a Google service account JSON file; set `GOOGLE_SERVICE_ACCOUNT_FILE`.

## For each new client

1. **Meta access.** The client opens Business Settings → Partners and shares their ad account with your
   Business Manager. In your Business Manager, assign that ad account to your System User (view performance).
2. **Google access.** In your MCC, send a link request to the client's customer ID
   (Accounts → + → Link existing account). The client accepts it in their Google Ads account.
3. **Slack.** Create `#client-<name>` and invite the bot (`/invite @adsbot`).
4. **Sheet (optional).** Create a Google Sheet with a tab named `Daily`, header row:
   `Date, Spend, Impressions, Clicks, CTR, CPC, CPM, Conversions, CPL, ROAS, Headline`.
   Share it with the service account's email as Editor.
5. **Add the client to `clients.yaml`:**

   ```yaml
   - id: bluefit
     name: BlueFit Gyms
     timezone: Asia/Kolkata
     currency: INR
     slack_channel: "#client-bluefit"
     sheet_id: "1AbC...xyz"                 # from the sheet URL
     accounts:
       - platform: meta
         account_id: "1234567890"            # without act_
         conversion_actions: ["lead", "offsite_conversion.fb_pixel_lead"]
       - platform: google
         account_id: "1234567890"            # digits only
     thresholds:
       cpl_spike_pct: 25
     approvers: ["U01ABCDEF"]               # Slack user IDs allowed to approve changes
     meta_page_id: "1122334455"             # Page the drafted Meta ads run from
     meta_pixel_id: "5566778899"            # needed for lead / sales drafts
     brand:
       tone: warm, expert, no jargon
       usps: ["Gyms open 24/7", "No joining fee in December"]
       avoid: ["cheap", "guaranteed results"]
   ```

   Find a Slack user ID from their profile → ⋮ → Copy member ID. Phase 3 changes for this client can only
   be approved in Slack by these people.

   `conversion_actions` lists the Meta action types that count as a lead or purchase for this client.

6. **Load history and check it:**

   ```bash
   python -m adsagent backfill bluefit
   python -m adsagent backtest bluefit 30
   python -m adsagent daily bluefit --no-llm
   ```

   Compare yesterday's spend and conversions with Ads Manager and Google Ads. They should match
   (small differences in today's numbers are normal).

7. **Restart the scheduler** (`python -m adsagent run`) so it picks up the new client.
