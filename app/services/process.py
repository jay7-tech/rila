"""The pipeline for one reel: ingest, extract, locate, de-duplicate, save."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, List, Optional

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.text import normalize as _normalize
from ..models import Document, Item, Signal, User
from ..recs.ranking import haversine_m
from ..signals.freshness import resolve_observed_at
from . import users as users_svc
from .embeddings import item_text
from .extract import ExtractionResult, ExtractedItem, parse_dt, parse_start

log = logging.getLogger(__name__)
DUP_RATIO = 85
DUP_RADIUS_M = 500


@dataclass
class ProcessResult:
    items: List[Item] = field(default_factory=list)
    duplicates: List[Item] = field(default_factory=list)
    signals: List[Signal] = field(default_factory=list)
    approx: List[str] = field(default_factory=list)  # real per the video, but only an area pin could be placed
    expired: List[str] = field(default_factory=list)  # offers whose window had already ended
    creator: Optional[str] = None


def norm(text: Optional[str]) -> str:
    return _normalize(text)  # Indic-safe: plain \w would strip Kannada/Hindi vowel signs


def area_key(city: Optional[str], area: Optional[str]) -> str:
    c, a = norm(city), norm(area)
    return f"{c}|{a}" if a else f"{c}|{c}"


def _is_duplicate(new: Item, existing: List[Item]) -> Optional[Item]:
    for ex in existing:
        if fuzz.ratio(ex.normalized, new.normalized) <= DUP_RATIO:
            continue
        if new.lat is not None and ex.lat is not None:
            if haversine_m(new.lat, new.lon, ex.lat, ex.lon) < DUP_RADIUS_M:
                return ex
        else:
            return ex
    return None


class _stage:
    """Log each pipeline stage with how long it took.

    Without this a job that is downloading a 3-minute clip, transcribing it, or waiting on a rate-limited
    LLM looks exactly like a hung worker: the process is silent from claim to completion. Each stage logs
    on entry and on exit with its duration, so a stall is attributable to a stage instead of a guess.
    """

    def __init__(self, name: str, **fields):
        self.name, self.fields = name, fields

    def __enter__(self):
        self.t0 = time.monotonic()
        log.info("stage start: %s", self.name, extra={"stage": self.name, **self.fields})
        return self

    def __exit__(self, exc_type, exc, tb):
        ms = int((time.monotonic() - self.t0) * 1000)
        if exc_type is None:
            log.info("stage done: %s (%d ms)", self.name, ms, extra={"stage": self.name, "ms": ms, **self.fields})
        else:
            log.warning("stage failed: %s (%d ms) %s", self.name, ms, exc_type.__name__,
                        extra={"stage": self.name, "ms": ms, "error": exc_type.__name__, **self.fields})
        return False


def process_url(
    session: Session,
    user: User,
    url: str,
    now: datetime,
    ingest_fn: Callable,
    extract_fn: Callable,
    geocode_place_fn: Callable,
    geocode_area_fn: Callable,
    embed_fn: Optional[Callable] = None,
) -> ProcessResult:
    """Run the full pipeline. All I/O is passed in so it can be tested offline."""
    with _stage("ingest", url=url[:200]):
        ing = ingest_fn(url)
    with _stage("extract", chars=len(ing.transcript or "") + len(ing.caption or "")):
        ex: ExtractionResult = extract_fn(ing.caption, ing.transcript, now, ing.posted_at)
    log.info("extracted %d candidate items", len(ex.items), extra={"items": len(ex.items)})
    out = ProcessResult(creator=ing.creator)

    doc_row: Optional[Document] = None
    if getattr(ing, "document", None) is not None:
        d = ing.document
        doc_row = Document(
            user_id=user.id, kind=d.kind, source_url=url[:2000], language=d.language, duration=d.duration,
            timeline=[sg.model_dump(mode="json") for sg in d.segments],
            meta={**dict(d.meta or {}), "creator": ing.creator, "kept": len(ex.items), "grounded_kept": sum(1 for x in ex.items if x.grounded), "ungrounded_dropped": int(ex.stats.get("ungrounded_dropped", 0))},
            created_at=now,
        )
        session.add(doc_row)
        session.flush()

    existing = list(session.scalars(select(Item).where(Item.user_id == user.id)))

    for it in ex.items:
        starts, ends = parse_start(it.starts_at), parse_dt(it.ends_at)
        if it.kind == "place":
            starts = ends = None  # a venue to visit does not expire; dates here are noise
        elif ends and ends < now:
            out.expired.append(it.title or it.venue or "item")
            continue  # already over, not worth saving
        if starts and ends and ends < starts:
            starts = None  # contradictory window: trust the end date
        lat = lon = None
        geo = "none"
        where = ", ".join(x for x in (it.area, it.city) if x)
        if it.kind in ("place", "offer") and where:
            name = it.venue_en or it.venue or it.title  # the English spelling geocodes best
            if name:
                lat, lon, st = geocode_place_fn(session, name, where)
                if st == "confirmed":
                    geo = "confirmed"
                else:
                    # The map did not know this exact name (common for small local places, or a different
                    # spelling). The quote check already proved the video names it, so keep it with an
                    # approximate pin on its area instead of losing it.
                    out.approx.append(name)
                    lat, lon, st2 = geocode_area_fn(session, where)
                    geo = "approx" if st2 == "approx" else "none"
                    if geo == "none":
                        lat = lon = None

        item = Item(
            user_id=user.id,
            kind=it.kind,
            category=it.category,
            title=it.title,
            normalized=norm(it.venue_en or it.venue or it.title) if it.kind != "offer"
            else norm(f"{it.venue_en or it.venue or ''} {it.title}"),
            venue=it.venue,
            venue_en=it.venue_en,
            evidence=it.evidence,
            evidence_source=it.evidence_source,
            evidence_at=it.evidence_at,
            grounded=it.grounded,
            document_id=doc_row.id if doc_row else None,
            city=it.city,
            area=it.area,
            summary=it.summary,
            price_text=it.price_text,
            duration_text=it.duration_text,
            starts_at=starts,
            ends_at=ends,
            lat=lat,
            lon=lon,
            geo_status=geo,
            source_url=url,
            creator=ing.creator,
            confidence=it.confidence,
            created_at=now,
        )
        dup = _is_duplicate(item, existing)
        if dup:
            if item.ends_at and (dup.ends_at is None or item.ends_at > dup.ends_at):
                dup.ends_at = item.ends_at  # newer reel extends the offer
            out.duplicates.append(dup)
            continue
        session.add(item)
        session.flush()
        existing.append(item)
        out.items.append(item)
        users_svc.bump_interest(user, item.category)

    log.info("kept %d items, %d duplicates, %d expired", len(out.items), len(out.duplicates), len(out.expired),
             extra={"kept": len(out.items), "duplicates": len(out.duplicates), "expired": len(out.expired)})

    if embed_fn and out.items:
        try:
            with _stage("embed", n=len(out.items)):
                for it, vec in zip(out.items, embed_fn([item_text(i) for i in out.items])):
                    it.embedding = vec
        except Exception:  # search quality degrades; saving must not fail
            log.exception("embedding failed; items saved without vectors")

    source_id = (ing.creator or url)[:300]
    for s in ex.signals:
        sig = Signal(
            signal_type=s.signal_type,
            area_key=area_key(s.city, s.area_name),
            city=s.city,
            area_name=s.area_name,
            value=s.value.strip(),
            severity=s.severity,
            summary=s.summary,
            confidence=s.confidence,
            observed_at=resolve_observed_at(s.time_hint, ing.posted_at, now),
            source_id=source_id,
            source_url=url,
            user_id=user.id,
            created_at=now,
        )
        session.add(sig)
        out.signals.append(sig)
    session.flush()
    return out
