"""Settings from environment variables and per-client config from clients.yaml."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.split(" #", 1)[0].strip()   # allow trailing comments
        if v:
            os.environ.setdefault(k.strip(), v)


_load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{ROOT / 'ads_agent.db'}")
MODEL = os.getenv("ADS_AGENT_MODEL", "claude-opus-5-5")
SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN", "")
SLACK_APP_TOKEN = os.getenv("SLACK_APP_TOKEN", "")
GOOGLE_SERVICE_ACCOUNT_FILE = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "")
# Phase 3 kill switch. While false, approved actions run as a dry run: validated and logged, never sent.
WRITE_ENABLED = os.getenv("WRITE_ENABLED", "false").lower() == "true"
# Write credentials are separate from the read ones and are only read by adsagent/writers/.
META_WRITE_TOKEN_ENV = "META_WRITE_ACCESS_TOKEN"
GOOGLE_WRITE_REFRESH_TOKEN_ENV = "GOOGLE_ADS_WRITE_REFRESH_TOKEN"
CLIENTS_FILE = Path(os.getenv("CLIENTS_FILE", ROOT / "clients.yaml"))

# Alert defaults. Any of these can be overridden per client under `thresholds:`.
DEFAULT_THRESHOLDS = {
    "cpl_spike_pct": 30,          # CPL/CPA above 7-day avg by this %
    "cpl_min_conversions": 3,     # ...only if the period has at least this many conversions
    "ctr_drop_pct": 30,           # CTR below 7-day avg by this %
    "ctr_min_impressions": 1000,
    "pacing_high": 1.3,           # spend / expected spend so far
    "pacing_low": 0.6,
    "pacing_min_day_fraction": 0.2,  # don't judge pacing in the first ~5 hours
    "tracking_min_expected_conversions": 3,  # expected conversions so far before "zero" is suspicious
    "baseline_days": 7,

    # Phase 2: optimisation detectors
    "waste_cpl_multiple": 1.0,        # spent >= this x campaign CPL with zero conversions = wasted
    "poor_cpl_multiple": 1.75,        # CPL >= this x campaign CPL = underperforming
    "min_spend_share": 0.10,          # ...and at least this share of the campaign's spend
    "winner_min_conversions": 3,      # search term needs this many conversions to become a keyword
    "fatigue_frequency": 3.0,         # Meta frequency over the last 14 days
    "fatigue_ctr_drop_pct": 25,       # CTR fall vs the 14 days before
    "creative_gap_pct": 40,           # loser CPL this much above the winner in the same ad set
    "creative_min_conversions": 5,
    "low_quality_score": 4,
    "placement_cpl_multiple": 2.0,
    "overlap_min": 0.4,               # Jaccard similarity of ad set audiences
    "shift_donor_ratio": 1.3,         # donor campaign CPL >= this x platform CPL
    "shift_receiver_ratio": 0.8,      # receiver campaign CPL <= this x platform CPL
    "shift_max_pct": 20,              # max budget change per day (brief's guardrail)
    "shift_haircut": 0.6,             # extra budget converts at 60% of current efficiency
    "budget_capped_ratio": 0.9,       # Meta: spends >= 90% of budget = budget-limited
    "google_budget_lost_is": 0.10,    # Google: >= 10% impression share lost to budget = limited

    # Phase 3: hard limits enforced by the executor (not by the AI)
    "max_budget_change_pct": 20,      # per target per day, cumulative, vs its budget at the first change
    "max_actions_per_day": 20,        # executed changes per client per day
    "approval_valid_hours": 48,       # a pending change older than this must be proposed again
    "new_campaign_budget_share": 0.5, # a new draft's daily budget <= 50% of the platform's current total
}


@dataclass
class Account:
    platform: str                 # meta | google | demo
    account_id: str
    conversion_actions: list[str] = field(default_factory=lambda: ["lead"])
    timezone: str = "UTC"         # filled from the client


@dataclass
class Client:
    id: str
    name: str
    timezone: str
    currency: str
    slack_channel: str
    sheet_id: str
    accounts: list[Account]
    thresholds: dict
    approvers: list[str] = field(default_factory=list)   # Slack user IDs allowed to approve changes
    meta_page_id: str = ""        # Facebook Page that Meta ads run from (needed for drafts)
    meta_pixel_id: str = ""       # pixel for lead / sales objectives
    brand: dict = field(default_factory=dict)            # brand notes for ad copy: tone, usps, banned words

    def account(self, platform: str) -> Account | None:
        for a in self.accounts:
            if a.platform == platform or (a.platform == "demo" and platform in a.account_id):
                return a
        return None

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


def load_clients(path: Path = CLIENTS_FILE) -> list[Client]:
    data = yaml.safe_load(Path(path).read_text()) or {}
    clients = []
    for c in data.get("clients", []):
        clients.append(Client(
            id=c["id"],
            name=c.get("name", c["id"]),
            timezone=c.get("timezone", "UTC"),
            currency=c.get("currency", "USD"),
            slack_channel=c.get("slack_channel", ""),
            sheet_id=c.get("sheet_id", ""),
            accounts=[Account(**{**a, "timezone": c.get("timezone", "UTC")}) for a in c.get("accounts", [])],
            thresholds={**DEFAULT_THRESHOLDS, **(c.get("thresholds") or {})},
            approvers=[str(x) for x in c.get("approvers", [])],
            meta_page_id=str(c.get("meta_page_id", "")),
            meta_pixel_id=str(c.get("meta_pixel_id", "")),
            brand=c.get("brand") or {},
        ))
    ids = [c.id for c in clients]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate client id in clients.yaml")
    return clients


def get_client(client_id: str) -> Client:
    for c in load_clients():
        if c.id == client_id:
            return c
    raise KeyError(f"Unknown client: {client_id}")
