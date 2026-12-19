"""A briefing: everything corroborated lately, grouped by topic and ordered by what matters.

`/api/live` answers "show me findings". A digest answers the question someone actually has when they
open the page cold — "what should I know right now" — which needs grouping and a sense of weight, not
a flat list sorted by confidence.

Weight is confidence multiplied by topic urgency: a corroborated fire outranks a corroborated shop
opening even when the shop opening is better evidenced, because the reader's cost of missing it
differs. That is a product judgement, stated here rather than buried in a sort key.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from . import topics as topics_mod
from .ask import finding_to_dict, item_to_claim, recent_items
from .corroborate import Finding, corroborate

# How much a topic raises or lowers a finding's place in the briefing.
URGENCY = {
    "hazard": 1.6,
    "weather": 1.3,
    "transport": 1.2,
    "utility": 1.15,
    "civic": 1.0,
    "event": 0.8,
    "other": 0.7,
}


def topic_of(finding: Finding) -> str:
    return topics_mod.classify_all([c.text for c in finding.claims])


def weight(finding: Finding, topic: str) -> float:
    """Ordering score for the briefing: how sure we are, times how much it matters if true."""
    return round(finding.confidence * URGENCY.get(topic, 0.7), 4)


def digest(session: Session, now: datetime, place: Optional[str] = None, window_hours: float = 24.0,
           per_topic: int = 4, min_confidence: float = 0.25,
           trust: Optional[dict] = None) -> dict:
    """Recent findings, grouped by topic, each group ordered by weight.

    `min_confidence` defaults above zero: a briefing is a claim about what matters, so an uncorroborated
    one-off does not belong in it by default, even though `/api/ask` will still return it on request.
    """
    pool = recent_items(session, now, window_hours, place)
    trust = trust or {}
    claims = [item_to_claim(i, trust.get(i.creator or "", 0.5)) for i in pool]

    groups: dict[str, list[tuple[float, Finding]]] = {}
    kept = 0
    for finding in corroborate(claims, now):
        if finding.confidence < min_confidence:
            continue
        topic = topic_of(finding)
        groups.setdefault(topic, []).append((weight(finding, topic), finding))
        kept += 1

    sections = []
    for topic, entries in groups.items():
        entries.sort(key=lambda p: -p[0])
        top = entries[:per_topic]
        sections.append({
            "topic": topic,
            "label": topics_mod.label(topic),
            "weight": round(max(w for w, _ in top), 4),
            "count": len(entries),
            "findings": [dict(finding_to_dict(f), topic=topic, weight=w) for w, f in top],
        })
    sections.sort(key=lambda s: -s["weight"])

    headline = sections[0]["findings"][0] if sections else None
    return {
        "place": place,
        "asked_at": now.isoformat(timespec="seconds"),
        "window_hours": window_hours,
        "searched_claims": len(pool),
        "findings_total": kept,
        "headline": headline,
        "sections": sections,
        "caveat": ("Ordered by confidence weighted by how much the topic matters if true, not by how "
                   "certain it is alone. Every claim is sourced from unverified short-form video."),
    }
