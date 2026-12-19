"""Database tables. Datetimes are stored as naive UTC."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from pgvector.sqlalchemy import Vector
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


EMBED_DIM = 384  # BAAI/bge-small-en-v1.5
# pgvector on Postgres; a JSON list on SQLite (local runs and fast tests).
EmbeddingType = Vector(EMBED_DIM).with_variant(JSON(), "sqlite")


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[Optional[int]] = mapped_column(BigInteger, unique=True, nullable=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    # Only the SHA-256 of the sign-in token is stored. `token` below is NOT a column: it holds the plaintext on the one
    # instance that just created or rotated it, so the caller can show it to the user once.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    token = None
    last_lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    last_lon: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    interests: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Document(Base):
    """What Rila perceived in one input: the full timeline of caption, speech and on-screen text."""

    __tablename__ = "documents"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(8), default="video")  # video | audio | image | text
    source_url: Mapped[str] = mapped_column(Text, default="")
    language: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    duration: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    timeline: Mapped[list] = mapped_column(JSON, default=list)  # list of Segment dicts
    meta: Mapped[dict] = mapped_column(JSON, default=dict)  # model names, frame counts, prompt version
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Item(Base):
    """Something saved from a reel: a place, an offer, or non-physical info."""

    __tablename__ = "items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="place")  # place | offer | info
    category: Mapped[str] = mapped_column(String(24), default="other")
    title: Mapped[str] = mapped_column(Text)
    normalized: Mapped[str] = mapped_column(Text, default="")
    venue: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    city: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    area: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    price_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    duration_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    starts_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    ends_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    lon: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    geo_status: Mapped[str] = mapped_column(String(16), default="none")  # confirmed | approx | none
    source_url: Mapped[str] = mapped_column(Text, default="")
    creator: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.8)
    embedding: Mapped[Optional[list]] = mapped_column(EmbeddingType, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    visited: Mapped[bool] = mapped_column(Boolean, default=False)
    # Where in the video this came from, so every fact can be checked against its source.
    venue_en: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    evidence: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    evidence_source: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)  # speech|screen|text|caption|multi
    evidence_at: Mapped[Optional[float]] = mapped_column(Float, nullable=True)  # seconds into the video
    grounded: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    document_id: Mapped[Optional[int]] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"), nullable=True, index=True)

    __table_args__ = (Index("ix_items_user_geo", "user_id", "lat", "lon"),)


class Signal(Base):
    """Same-day observation (crowd, weather, hazard...). Shared across users."""

    __tablename__ = "signals"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    signal_type: Mapped[str] = mapped_column(String(16))
    area_key: Mapped[str] = mapped_column(String(200), index=True)
    city: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    area_name: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    value: Mapped[str] = mapped_column(Text)
    severity: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    confidence: Mapped[float] = mapped_column(Float)
    observed_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    source_id: Mapped[str] = mapped_column(String(300))
    source_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Job(Base):
    """A reel waiting to be processed."""

    __tablename__ = "jobs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    url: Mapped[str] = mapped_column(Text)  # the link, or a label like 'file:menu.jpg' / 'text'
    kind: Mapped[str] = mapped_column(String(8), default="url")  # url | file | text
    payload: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # upload path (file) or pasted text (text)
    status: Mapped[str] = mapped_column(String(12), default="queued", index=True)  # queued|running|done|failed
    chat_id: Mapped[Optional[int]] = mapped_column(BigInteger, nullable=True)  # Telegram chat to notify
    result: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Durable-queue bookkeeping: who holds the job, when it last proved it was alive, and how often it was tried.
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    run_after: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)  # do not start before this (retry backoff)
    locked_by: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    __table_args__ = (Index("ix_jobs_status_run_after", "status", "run_after"),)


class GeoCache(Base):
    __tablename__ = "geocache"
    query: Mapped[str] = mapped_column(String(400), primary_key=True)
    lat: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    lon: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Event(Base):
    """Something the user did with an item (like, dismiss, visit, open). Denormalised so it outlives the item."""

    __tablename__ = "events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    item_id: Mapped[Optional[int]] = mapped_column(ForeignKey("items.id", ondelete="SET NULL"), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(12))  # like | dismiss | visit | open
    category: Mapped[Optional[str]] = mapped_column(String(24), nullable=True)
    creator: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class Watch(Base):
    """A standing instruction to keep a place or topic fresh.

    The corpus is only as current as the last ingestion, so something has to decide what to pull in.
    A watch is that something: a query (and optionally a place) that the discovery loop re-runs on a
    schedule, ingesting anything new it has not seen before.
    """

    __tablename__ = "watches"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    query: Mapped[str] = mapped_column(String(200))
    place: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    topic: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    every_minutes: Mapped[int] = mapped_column(Integer, default=60)
    max_per_run: Mapped[int] = mapped_column(Integer, default=5)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_found: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    __table_args__ = (Index("ix_watches_active_last_run", "active", "last_run_at"),)

    def due(self, now: datetime) -> bool:
        if not self.active:
            return False
        if self.last_run_at is None:
            return True
        return (now - self.last_run_at).total_seconds() >= self.every_minutes * 60


class SeenVideo(Base):
    """Every video URL discovery has already offered, so a watch never re-ingests the same clip.

    Kept separate from items because a video that produced no provable claim must still not be
    fetched again on the next run.
    """

    __tablename__ = "seen_videos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    url: Mapped[str] = mapped_column(String(500), unique=True, index=True)
    video_id: Mapped[Optional[str]] = mapped_column(String(64), index=True, nullable=True)
    watch_id: Mapped[Optional[int]] = mapped_column(ForeignKey("watches.id"), nullable=True)
    title: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    channel: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    queued: Mapped[bool] = mapped_column(Boolean, default=False)
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ClaimFeedback(Base):
    """A reader's verdict on a finding: this matched reality, or it did not.

    This is what turns creator track record from a guess into something learned. A creator whose
    claims are repeatedly marked wrong loses weight in future corroboration.
    """

    __tablename__ = "claim_feedback"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), index=True)
    verdict: Mapped[str] = mapped_column(String(16))  # accurate | wrong | unclear
    note: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    client: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)

    __table_args__ = (Index("ix_feedback_item_verdict", "item_id", "verdict"),)
