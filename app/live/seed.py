"""A small, clearly-labelled demo corpus so the live page can be tried before any video is ingested.

Every row here is invented. It exists to exercise the four confidence states end to end — corroborated,
unconfirmed, disputed, single source — which is hard to demonstrate with real ingestion until several
uploaders happen to cover the same event. Real claims arrive through the normal pipeline.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Item, User

DEMO_MARKER = "demo://live/"

# (text, creator, hours ago, area, evidence source, passed the quote check)
ROWS = [
    ("Old Airport Road is completely waterlogged near the Domlur flyover", "rainwatchblr", 0.5, "Domlur", "speech", True),
    ("Old Airport Road waterlogged, traffic crawling past Domlur", "bangalore_now", 1.2, "Domlur", "screen", True),
    ("waterlogging on Old Airport Road, avoid the Domlur side", "citytrafficcam", 2.0, "Domlur", "speech", True),
    ("Purple line metro delayed at Indiranagar, huge crowd on the platform", "metrodaily", 0.8, "Indiranagar", "speech", True),
    ("Indiranagar metro platform packed, trains delayed", "bangalore_now", 1.5, "Indiranagar", "caption", False),
    ("around 200 people protesting outside Town Hall", "citytrafficcam", 3.0, "Town Hall", "speech", True),
    ("nearly 2000 people at the Town Hall protest right now", "rumourblr", 2.5, "Town Hall", "speech", True),
    ("Power cut across parts of Jayanagar since morning", "rumourblr", 6.0, "Jayanagar", "caption", False),
    # Two uploaders, but both caption-only and neither quote verified: corroborated in number,
    # weak in evidence. This is what "unconfirmed" is for.
    ("long queue outside the passport office", "rumourblr", 3.0, "Koramangala", "caption", False),
    ("passport office queue going around the block", "bangalore_now", 3.5, "Koramangala", "caption", False),
]


def seed_live_demo(session: Session, user: User, now: datetime, clear: bool = False) -> int:
    """Add the demo claims. Returns how many were added; removes them instead when `clear`."""
    existing = list(session.scalars(select(Item).where(Item.source_url.like(f"{DEMO_MARKER}%"))))
    for item in existing:
        session.delete(item)
    if clear:
        session.flush()
        return -len(existing)
    for n, (text, creator, hours, area, source, grounded) in enumerate(ROWS):
        session.add(Item(
            user_id=user.id, kind="info", category="other", title=text, normalized=text.lower(),
            summary=text, area=area, city="Bengaluru", creator=creator,
            source_url=f"{DEMO_MARKER}{n}", created_at=now - timedelta(hours=hours),
            evidence=text, evidence_source=source, evidence_at=6.0 + n * 3, grounded=grounded,
            confidence=0.8, geo_status="none",
        ))
    session.flush()
    return len(ROWS)
