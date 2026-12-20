"""The question-answering layer: what an LLM calls to find out what is happening right now.

Design note
-----------
This deliberately does *not* write prose. It returns structured, corroborated findings with their
citations and lets the calling model do the writing. A grounding service that summarises in its own
words puts a second, unverifiable generation step between the video and the answer — exactly the thing
the verifier exists to prevent. The caller gets claims, confidence, and the words that were actually
said; whatever it writes can then be checked against them.

The corpus is shared rather than per-user: a claim about a flooded road is not private to whoever
happened to submit the reel.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import db as dbmod
from ..core.text import normalize as norm
from ..models import Item
from ..recs import retrieval
from ..services import embeddings
from .corroborate import Claim, Finding, corroborate

# Beyond this, a claim about a live situation is history rather than news. Callers can widen it.
DEFAULT_WINDOW_HOURS = 48
SEMANTIC_MAX_DISTANCE = 0.55


def item_to_claim(item: Item, creator_score: float = 0.5) -> Claim:
    """An extracted item, viewed as an assertion someone made on camera."""
    text = item.summary or item.title
    if item.venue and item.venue not in text:
        text = f"{text} ({item.venue})"
    return Claim(
        claim_id=item.id,
        text=text,
        source_url=item.source_url or "",
        observed_at=item.created_at,
        creator=item.creator,
        place=item.area or item.city,
        lat=item.lat,
        lon=item.lon,
        evidence=item.evidence,
        evidence_source=item.evidence_source,
        evidence_at=item.evidence_at,
        grounded=bool(item.grounded),
        embedding=item.embedding,
        creator_score=creator_score,
    )


def recent_items(session: Session, now: datetime, window_hours: float = DEFAULT_WINDOW_HOURS,
                 place: Optional[str] = None) -> list[Item]:
    """Every item seen inside the window, across all submitters."""
    q = select(Item).where(Item.created_at >= now - timedelta(hours=window_hours))
    if place:
        like = f"%{place.strip()}%"
        q = q.where((Item.area.ilike(like)) | (Item.city.ilike(like)) | (Item.venue.ilike(like)))
    return list(session.scalars(q.order_by(Item.created_at.desc()).limit(2000)))


def relevance(items: list[Item], question: str) -> dict[int, float]:
    """item id -> relevance to the question, for items that match at all.

    Returns scores rather than a filtered list, because filtering before corroboration is wrong: it
    drops the very claims that corroborate the ones it keeps. Searching "traffic" would find the one
    uploader who said "traffic" and report a three-source flood as single-source.
    """
    by_id = {i.id: i for i in items}
    if not by_id or not norm(question):
        return {i: 1.0 for i in by_id}
    dist: dict = {}
    try:
        vec = embeddings.embed_query(question)
    except Exception:
        vec = None  # embedding model unavailable: words only, and corroboration falls back to lexical
    if vec is not None:
        dist = {i.id: embeddings.cosine_distance(vec, i.embedding) for i in by_id.values() if i.embedding}
    docs = {
        i.id: {"venue": i.venue_en or i.venue or "", "title": i.title, "category": i.category,
               "area": i.area or "", "city": i.city or "", "price": i.price_text or "",
               "summary": i.summary or ""}
        for i in by_id.values()
    }
    hits = retrieval.search(docs, question, dist, k=len(docs), dense_max=SEMANTIC_MAX_DISTANCE,
                            venues={i.id: norm(i.venue_en or i.venue or "") for i in by_id.values()})
    return {h["id"]: h["score"] for h in hits}


def finding_to_dict(f: Finding) -> dict:
    from . import topics as topics_mod

    return {
        "claim": f.text,
        "topic": f.topic,
        "topic_label": topics_mod.label(f.topic),
        "claim_ids": [c.claim_id for c in f.claims],
        "confidence": f.confidence,
        "status": f.label,
        "stale": f.stale,
        "age_hours": f.age_hours,
        "independent_sources": f.independent_sources,
        "place": f.place,
        "first_seen": f.first_seen.isoformat(timespec="seconds"),
        "last_seen": f.last_seen.isoformat(timespec="seconds"),
        "why": f.breakdown,
        "citations": f.citations(),
    }


def ask(session: Session, question: str, now: datetime, window_hours: float = DEFAULT_WINDOW_HOURS,
        place: Optional[str] = None, limit: int = 8, min_confidence: float = 0.0,
        trust: Optional[dict] = None) -> dict:
    """Corroborated findings from recent video, for a question.

    Order matters: corroborate the whole window first, then rank the resulting findings by how well
    they answer the question. A finding is relevant if *any* of its claims matches, so a question that
    uses one uploader's wording still returns the full corroboration behind that event.

    Returns the findings and an explicit statement of what was searched, so a model that calls this can
    tell the difference between "nothing is happening" and "nothing has been ingested".
    """
    pool = recent_items(session, now, window_hours, place)
    trust = trust or {}
    claims = [item_to_claim(i, trust.get(i.creator or "", 0.5)) for i in pool]
    scores = relevance(pool, question)
    findings = []
    for f in corroborate(claims, now):
        best = max((scores.get(c.claim_id, 0.0) for c in f.claims), default=0.0)
        if best > 0.0 and f.confidence >= min_confidence:
            findings.append((best, f))
    findings = [f for _, f in sorted(findings, key=lambda p: (-p[0], -p[1].confidence))][:limit]
    return {
        "question": question,
        "asked_at": now.isoformat(timespec="seconds"),
        "window_hours": window_hours,
        "place": place,
        "searched_claims": len(pool),
        "findings": [finding_to_dict(f) for f in findings],
        "caveat": ("Sourced from short-form video, which is unverified by nature. Confidence reflects how many "
                   "independent uploaders said the same thing, how the claim was evidenced, and how recent it is. "
                   "Cite the linked clips rather than treating any single claim as established fact."),
    }


def whats_happening(session: Session, now: datetime, place: Optional[str] = None,
                    window_hours: float = DEFAULT_WINDOW_HOURS, limit: int = 8,
                    trust: Optional[dict] = None) -> dict:
    """Everything corroborated in a place lately, with no question to match against."""
    pool = recent_items(session, now, window_hours, place)
    trust = trust or {}
    claims = [item_to_claim(i, trust.get(i.creator or "", 0.5)) for i in pool]
    findings = corroborate(claims, now)[:limit]
    return {
        "place": place,
        "asked_at": now.isoformat(timespec="seconds"),
        "window_hours": window_hours,
        "searched_claims": len(pool),
        "findings": [finding_to_dict(f) for f in findings],
    }
