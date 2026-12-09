# Turning on writes (Phase 3)

Until `WRITE_ENABLED=true`, every approved change is a dry run: fully checked and logged, never sent.
Switch it on only after these steps.

## 1. Write access
* **Meta:** give the agency System User **ads_management** on the client ad accounts (Business Settings →
  System users → Assign assets → Manage campaigns). Generate a separate token and set
  `META_WRITE_ACCESS_TOKEN`. Keep `META_ACCESS_TOKEN` (ads_read) for everything else.
* **Google:** your developer token needs Basic access (already needed for reads). Create a refresh token for an
  MCC user with Standard access and set `GOOGLE_ADS_WRITE_REFRESH_TOKEN`.

## 2. Test on test accounts first
* Google: create a test MCC and test client account (they serve no ads), point a test client in
  `clients.yaml` at it, and run the checks below with `WRITE_ENABLED=true`.
* Meta: use a sandbox ad account, or a real account with only PAUSED test campaigns.

Check, in this order:
1. `python -m adsagent draft test briefs/example-google.yaml`, approve it, and confirm a PAUSED campaign
   appears with the right budget, locations, keywords and ads.
2. Propose and approve a 10% budget change on that paused campaign; confirm it in the UI.
3. Propose a 30% change: it must be blocked.
4. Edit the budget in the UI, then approve an older pending change for it: it must be blocked as stale.
5. Pause and `undo`.
6. Add negative keywords to a test campaign.
7. Read `audit_log` for the test client: every step should be there with who and why.

## 3. Go live gradually
* Turn on `WRITE_ENABLED=true` for production.
* For the first 2 weeks, approve only budget and pause changes; review each result in Ads Manager.
* Set `max_actions_per_day` low (e.g. 5) per client at first; raise it later.

## Off switch
Set `WRITE_ENABLED=false` and restart: everything goes back to dry run immediately.
