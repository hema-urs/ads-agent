"""Database tables. Works on SQLite (dev) and Postgres (production)."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

from sqlalchemy import (Date, DateTime, Float, Integer, String, Text, UniqueConstraint,
                        create_engine, delete, select)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from . import config


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Metric(Base):
    """One row per client / platform / campaign / day. Re-pulled for the last 7 days every night."""
    __tablename__ = "metrics_daily"
    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    platform: Mapped[str] = mapped_column(String(16), primary_key=True)
    entity_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    level: Mapped[str] = mapped_column(String(16), default="campaign")
    entity_name: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(32), default="")
    daily_budget: Mapped[float | None] = mapped_column(Float, nullable=True)
    spend: Mapped[float] = mapped_column(Float, default=0)
    impressions: Mapped[int] = mapped_column(Integer, default=0)
    clicks: Mapped[int] = mapped_column(Integer, default=0)
    conversions: Mapped[float] = mapped_column(Float, default=0)
    conv_value: Mapped[float] = mapped_column(Float, default=0)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AdIssue(Base):
    """Current snapshot of disapproved / limited ads, replaced on every intraday run."""
    __tablename__ = "ad_issues"
    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    platform: Mapped[str] = mapped_column(String(16), primary_key=True)
    ad_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    ad_name: Mapped[str] = mapped_column(String(255), default="")
    campaign_name: Mapped[str] = mapped_column(String(255), default="")
    review_status: Mapped[str] = mapped_column(String(64), default="")
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Alert(Base):
    __tablename__ = "alerts"
    __table_args__ = (UniqueConstraint("client_id", "rule", "entity_id", "period"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    client_id: Mapped[str] = mapped_column(String(64), index=True)
    rule: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[str] = mapped_column(String(64))
    period: Mapped[str] = mapped_column(String(16))   # date the alert is about; dedupe key
    severity: Mapped[str] = mapped_column(String(8))
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class EntityPeriod(Base):
    """Phase 2: totals per ad set / ad / keyword / search term / placement over an analysis window.
    Replaced as a snapshot on every analysis run."""
    __tablename__ = "entity_periods"
    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    platform: Mapped[str] = mapped_column(String(16), primary_key=True)
    level: Mapped[str] = mapped_column(String(16), primary_key=True)
    window: Mapped[str] = mapped_column(String(8), primary_key=True)   # recent | prior | long
    entity_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    start: Mapped[date] = mapped_column(Date)
    end: Mapped[date] = mapped_column(Date)
    name: Mapped[str] = mapped_column(String(512), default="")
    campaign_id: Mapped[str] = mapped_column(String(64), default="")
    campaign_name: Mapped[str] = mapped_column(String(255), default="")
    parent_id: Mapped[str] = mapped_column(String(64), default="")
    parent_name: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(32), default="")
    spend: Mapped[float] = mapped_column(Float, default=0)
    impressions: Mapped[int] = mapped_column(Integer, default=0)
    clicks: Mapped[int] = mapped_column(Integer, default=0)
    conversions: Mapped[float] = mapped_column(Float, default=0)
    conv_value: Mapped[float] = mapped_column(Float, default=0)
    reach: Mapped[int | None] = mapped_column(Integer, nullable=True)
    frequency: Mapped[float | None] = mapped_column(Float, nullable=True)
    extra_json: Mapped[str] = mapped_column(Text, default="{}")

    @property
    def extra(self) -> dict:
        return json.loads(self.extra_json or "{}")


class Suggestion(Base):
    """Phase 2 output, in the brief's format. status: open | useful | wrong (reviewer feedback)."""
    __tablename__ = "suggestions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    client_id: Mapped[str] = mapped_column(String(64), index=True)
    period: Mapped[str] = mapped_column(String(16))          # analysis end date
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    kinds: Mapped[str] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(255))
    issue: Mapped[str] = mapped_column(Text)
    data: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    impact: Mapped[str] = mapped_column(Text)
    priority: Mapped[str] = mapped_column(String(8))
    value: Mapped[float] = mapped_column(Float, default=0)   # estimated monthly impact, for ranking
    source: Mapped[str] = mapped_column(String(8))           # llm | rule
    status: Mapped[str] = mapped_column(String(16), default="open")
    reviewed_by: Mapped[str] = mapped_column(String(64), default="")
    findings_json: Mapped[str] = mapped_column(Text, default="[]")


class Action(Base):
    """Phase 3: a proposed change. Nothing reaches an ad account unless a human approves it and the
    executor's hard limits pass at execution time.

    status: pending -> approved -> executed | dry_run | blocked | failed;  or pending -> rejected | expired
    """
    __tablename__ = "actions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    client_id: Mapped[str] = mapped_column(String(64), index=True)
    platform: Mapped[str] = mapped_column(String(16))
    type: Mapped[str] = mapped_column(String(32))     # pause | enable | set_budget | add_negatives | create_draft
    level: Mapped[str] = mapped_column(String(16))    # campaign | adset | ad | keyword | ad_group
    target_id: Mapped[str] = mapped_column(String(255))
    target_name: Mapped[str] = mapped_column(String(512), default="")
    payload_json: Mapped[str] = mapped_column(Text, default="{}")   # new budget, negatives, draft id...
    before_json: Mapped[str] = mapped_column(Text, default="{}")    # state seen when proposed (staleness check, undo)
    reason: Mapped[str] = mapped_column(Text, default="")
    bundle: Mapped[str] = mapped_column(String(64), default="")     # actions approved and run together
    suggestion_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    proposed_by: Mapped[str] = mapped_column(String(64))           # agent | detector | user:<name>
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    decided_by: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result: Mapped[str] = mapped_column(Text, default="")

    @property
    def payload(self) -> dict:
        return json.loads(self.payload_json or "{}")

    @property
    def before(self) -> dict:
        return json.loads(self.before_json or "{}")


class Draft(Base):
    """Phase 3: a campaign drafted from a brief. Created in the ad account only as PAUSED, after approval."""
    __tablename__ = "drafts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    client_id: Mapped[str] = mapped_column(String(64), index=True)
    platform: Mapped[str] = mapped_column(String(16))
    brief_json: Mapped[str] = mapped_column(Text)
    plan_json: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="draft")   # draft | created | failed
    created_ids_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    @property
    def plan(self) -> dict:
        return json.loads(self.plan_json)


class DemoState(Base):
    """State of the demo 'ad account' so Phase 3 can be exercised without real API access."""
    __tablename__ = "demo_state"
    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    entity_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    data_json: Mapped[str] = mapped_column(Text, default="{}")


class AuditLog(Base):
    """Append-only: every pull, alert, prompt, tool call and report. What, when, why."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    client_id: Mapped[str] = mapped_column(String(64), index=True)
    actor: Mapped[str] = mapped_column(String(16))     # system | agent | user
    event: Mapped[str] = mapped_column(String(48))
    detail: Mapped[str] = mapped_column(Text, default="{}")


engine = create_engine(config.DATABASE_URL, future=True)
SessionLocal = sessionmaker(engine, expire_on_commit=False)


def init_db() -> None:
    Base.metadata.create_all(engine)


def audit(client_id: str, actor: str, event: str, **detail) -> None:
    with SessionLocal.begin() as s:
        s.add(AuditLog(client_id=client_id, actor=actor, event=event,
                       detail=json.dumps(detail, default=str)[:20000]))


def upsert_metrics(s: Session, rows: list[Metric]) -> None:
    for r in rows:
        s.merge(r)


def replace_ad_issues(s: Session, client_id: str, platform: str, issues: list[AdIssue]) -> None:
    s.execute(delete(AdIssue).where(AdIssue.client_id == client_id, AdIssue.platform == platform))
    s.add_all(issues)


def metrics_between(s: Session, client_id: str, start: date, end: date) -> list[Metric]:
    q = select(Metric).where(Metric.client_id == client_id, Metric.date >= start, Metric.date <= end)
    return list(s.scalars(q.order_by(Metric.date)))
