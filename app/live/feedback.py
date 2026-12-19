"""Reader verdicts, and the creator track record learned from them.

Corroboration starts out trusting every uploader equally, which is the only honest default but a weak
one: an account that reliably posts recycled footage should not carry the same weight as one that does
not. This module closes that loop. A reader marks a finding accurate or wrong, the verdict is attached
to the underlying claims, and each creator's score becomes a smoothed ratio of their verdicts, blended
with how often their claims survived the quote check.

Two deliberate choices:

* A verdict applies to the *claims* of a finding, not the finding, because findings are recomputed on
  every request and have no stable identity.
* One client gets one vote per claim. Without that, the score measures enthusiasm, not accuracy.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ..models import ClaimFeedback, Item, utcnow

VERDICTS = ("accurate", "wrong", "unclear")

# Pseudo-counts pulling an unproven creator toward neutral, so a new account starts at 0.5.
PRIOR_STRENGTH = 4.0
NEUTRAL = 0.5

# Verdicts get a weaker prior and a faster ramp than the quote-check rate, because the two measure
# different things. Passing the quote check only proves the creator really said what was extracted;
# a verdict says whether it was true. A creator with a perfect quote-check record and six verdicts of
# "wrong" is a reliable narrator of false things, and must not be propped up by the former.
VERDICT_PRIOR = 2.0
VERDICT_RAMP = 2.0

# A verdict from a year ago says little about an account's behaviour this week.
VERDICT_WINDOW_DAYS = 120


def record_feedback(session: Session, item_id: int, verdict: str, client: Optional[str] = None,
                    note: Optional[str] = None, now: Optional[datetime] = None) -> ClaimFeedback:
    """Store one verdict, replacing this client's previous verdict on the same claim."""
    if verdict not in VERDICTS:
        raise ValueError(f"verdict must be one of {VERDICTS}")
    if session.get(Item, item_id) is None:
        raise LookupError(f"no claim {item_id}")
    existing = None
    if client:
        existing = session.scalars(
            select(ClaimFeedback).where(ClaimFeedback.item_id == item_id, ClaimFeedback.client == client)
        ).first()
    if existing is not None:
        existing.verdict = verdict
        existing.note = note
        existing.created_at = now or utcnow()
        session.flush()
        return existing
    row = ClaimFeedback(item_id=item_id, verdict=verdict, client=client, note=note,
                        created_at=now or utcnow())
    session.add(row)
    session.flush()
    return row


def verdict_counts(session: Session, item_ids: Optional[list[int]] = None) -> dict[int, dict[str, int]]:
    """claim id -> {accurate, wrong, unclear}."""
    q = select(ClaimFeedback.item_id, ClaimFeedback.verdict, func.count()).group_by(
        ClaimFeedback.item_id, ClaimFeedback.verdict)
    if item_ids:
        q = q.where(ClaimFeedback.item_id.in_(item_ids))
    out: dict[int, dict[str, int]] = {}
    for item_id, verdict, n in session.execute(q):
        out.setdefault(item_id, {v: 0 for v in VERDICTS})[verdict] = n
    return out


def grounding_rate(session: Session) -> dict[str, tuple[int, int]]:
    """creator -> (claims that passed the quote check, total claims)."""
    rows = session.execute(
        select(Item.creator, func.count(), func.sum(case((Item.grounded.is_(True), 1), else_=0)))
        .where(Item.creator.is_not(None)).group_by(Item.creator)
    ).all()
    return {creator: (int(grounded or 0), int(total)) for creator, total, grounded in rows}


def verdict_rate(session: Session, now: Optional[datetime] = None) -> dict[str, tuple[int, int]]:
    """creator -> (accurate verdicts, decided verdicts) inside the window. `unclear` is not a vote."""
    now = now or utcnow()
    cutoff = now - timedelta(days=VERDICT_WINDOW_DAYS)
    rows = session.execute(
        select(Item.creator,
               func.sum(case((ClaimFeedback.verdict == "accurate", 1), else_=0)),
               func.sum(case((ClaimFeedback.verdict.in_(("accurate", "wrong")), 1), else_=0)))
        .join(ClaimFeedback, ClaimFeedback.item_id == Item.id)
        .where(Item.creator.is_not(None), ClaimFeedback.created_at >= cutoff)
        .group_by(Item.creator)
    ).all()
    return {creator: (int(good or 0), int(decided or 0)) for creator, good, decided in rows}


def creator_scores(session: Session, now: Optional[datetime] = None) -> dict[str, float]:
    """creator -> 0..1 track record, smoothed toward neutral.

    Reader verdicts are the stronger signal and dominate once a creator has a handful of them; the
    quote-check rate carries the creator until then. Both are smoothed, so a new account sits at 0.5
    rather than being treated as either trustworthy or suspect.
    """
    grounded = grounding_rate(session)
    verdicts = verdict_rate(session, now)
    out: dict[str, float] = {}
    for creator in set(grounded) | set(verdicts):
        g_good, g_total = grounded.get(creator, (0, 0))
        v_good, v_total = verdicts.get(creator, (0, 0))
        g_score = (g_good + PRIOR_STRENGTH * NEUTRAL) / (g_total + PRIOR_STRENGTH)
        if v_total:
            v_score = (v_good + VERDICT_PRIOR * NEUTRAL) / (v_total + VERDICT_PRIOR)
            # Verdicts take over smoothly as they accumulate: half the weight at 2, three quarters at 6.
            w = v_total / (v_total + VERDICT_RAMP)
            out[creator] = round(w * v_score + (1 - w) * g_score, 3)
        else:
            out[creator] = round(g_score, 3)
    return out
