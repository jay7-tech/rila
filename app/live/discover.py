"""Finding videos worth ingesting, instead of waiting for someone to paste a link.

The corpus is only as current as the last ingestion, so this is what keeps it alive. It runs a search
against YouTube through yt-dlp — no API key, no quota, and the same downloader the ingest path already
depends on — filters to recent short-form uploads, and records every URL it has offered so the same
clip is never fetched twice.

Nothing here downloads a video. Discovery only produces candidate URLs; the normal job queue does the
expensive work, so a runaway search cannot melt the worker.
"""

from __future__ import annotations

from urllib.parse import urlencode

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import SeenVideo, Watch, utcnow

log = logging.getLogger(__name__)

# Shorts are the target: a 40-minute vlog costs minutes of Whisper for one passing remark.
MAX_DURATION_SECONDS = 180
DEFAULT_MAX_AGE_HOURS = 24.0


@dataclass
class Candidate:
    """A video discovery is offering. Not yet fetched, not yet trusted."""
    url: str
    video_id: str
    title: str = ""
    channel: str = ""
    duration: Optional[float] = None
    published_at: Optional[datetime] = None

    @property
    def is_short(self) -> bool:
        return self.duration is None or self.duration <= MAX_DURATION_SECONDS


def _parse_upload_date(raw) -> Optional[datetime]:
    """yt-dlp gives upload_date as YYYYMMDD (day resolution) and sometimes a timestamp. Prefer the
    timestamp: day resolution is useless for deciding whether something is from this afternoon."""
    if isinstance(raw, dict):
        ts = raw.get("timestamp") or raw.get("release_timestamp")
        if ts:
            try:
                return datetime.utcfromtimestamp(int(ts))
            except (ValueError, OSError, TypeError):
                pass
        raw = raw.get("upload_date")
    if isinstance(raw, str) and re.fullmatch(r"\d{8}", raw):
        try:
            return datetime.strptime(raw, "%Y%m%d")
        except ValueError:
            return None
    return None


class SearchUnavailable(RuntimeError):
    """The search backend could not be reached or refused the request.

    Distinct from an empty result: "nobody has filmed this" and "we could not ask" are different facts,
    and reporting the second as the first sends you looking for videos instead of fixing the client.
    """


def search_youtube(query: str, limit: int = 10) -> list[Candidate]:
    """Candidate shorts for a query, newest first, via yt-dlp's flat search.

    `extract_flat` means metadata only: no media is downloaded here.

    Two ways in, tried in order. The real results URL goes through an ordinary extractor that matches on
    https, so it works wherever yt-dlp works. The `ytsearchdate:` prefix is a pseudo-URL resolved by a
    search extractor, and when that extractor does not match -- which it did not here -- the string falls
    through to the networking layer and is reported as an unsupported URL scheme rather than as a search
    that did not run. The prefix is kept as a fallback because it is the documented path.
    """
    from yt_dlp import YoutubeDL

    n = max(1, limit)
    opts = {
        "quiet": True, "no_warnings": True, "skip_download": True, "extract_flat": "in_playlist",
        "playlist_items": f"1-{n}", "noprogress": True,
    }
    # sp=CAI%3D is YouTube's own "sort by upload date" filter, so newest-first survives this route too.
    targets = [
        "https://www.youtube.com/results?" + urlencode({"search_query": query, "sp": "CAI%3D"}, safe="%"),
        f"ytsearchdate{n}:{query}",
    ]

    info: dict = {}
    failures: list[str] = []
    for target in targets:
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(target, download=False) or {}
            if info.get("entries"):
                break
        except Exception as e:
            detail = str(e).strip() or "no message"
            for attr in ("unsupported_errors", "unexpected_errors"):
                errs = getattr(e, attr, None)
                if errs:
                    detail += " | " + attr + ": " + "; ".join(f"{type(x).__name__}: {x}" for x in errs)
            failures.append(f"{target.split('?')[0]}: {type(e).__name__}: {detail}")
            log.warning("discovery route failed for %r via %s: %s", query, target[:60], detail)
            info = {}

    if not info and failures:
        raise SearchUnavailable(" || ".join(failures))

    out: list[Candidate] = []
    for entry in info.get("entries") or []:
        if not entry:
            continue
        vid = entry.get("id") or ""
        url = entry.get("url") or (f"https://www.youtube.com/watch?v={vid}" if vid else "")
        if not url or not vid:
            continue
        out.append(Candidate(
            url=url if url.startswith("http") else f"https://www.youtube.com/watch?v={vid}",
            video_id=vid,
            title=entry.get("title") or "",
            channel=entry.get("channel") or entry.get("uploader") or "",
            duration=entry.get("duration"),
            published_at=_parse_upload_date(entry),
        ))
    return out


def query_for(watch: Watch) -> str:
    """The search string for a watch. The place is folded in so results are local rather than global."""
    parts = [watch.query.strip()]
    if watch.place:
        parts.append(watch.place.strip())
    return " ".join(p for p in parts if p)


def filter_candidates(candidates: list[Candidate], now: datetime,
                      max_age_hours: float = DEFAULT_MAX_AGE_HOURS) -> list[Candidate]:
    """Keep short, recent clips. An unknown date is kept: yt-dlp often omits it for fresh uploads, and
    discarding those would systematically throw away exactly the newest videos."""
    cutoff = now - timedelta(hours=max_age_hours)
    keep = []
    for c in candidates:
        if not c.is_short:
            continue
        if c.published_at is not None and c.published_at < cutoff - timedelta(days=1):
            continue
        keep.append(c)
    return keep


def unseen(session: Session, candidates: list[Candidate]) -> list[Candidate]:
    """Drop anything already offered, by URL or by video id (the same clip has several URL forms)."""
    if not candidates:
        return []
    ids = [c.video_id for c in candidates if c.video_id]
    urls = [c.url for c in candidates]
    known_ids = set(session.scalars(select(SeenVideo.video_id).where(SeenVideo.video_id.in_(ids)))) if ids else set()
    known_urls = set(session.scalars(select(SeenVideo.url).where(SeenVideo.url.in_(urls))))
    out, local = [], set()
    for c in candidates:
        if c.video_id in known_ids or c.url in known_urls or c.video_id in local:
            continue
        local.add(c.video_id)
        out.append(c)
    return out


def record(session: Session, candidate: Candidate, watch_id: Optional[int], queued: bool) -> SeenVideo:
    row = SeenVideo(url=candidate.url, video_id=candidate.video_id, watch_id=watch_id,
                    title=candidate.title[:2000] if candidate.title else None,
                    channel=candidate.channel[:200] if candidate.channel else None,
                    published_at=candidate.published_at, queued=queued)
    session.add(row)
    return row


def discover(session: Session, query: str, now: Optional[datetime] = None, limit: int = 10,
             max_age_hours: float = DEFAULT_MAX_AGE_HOURS,
             search_fn: Optional[Callable[[str, int], list[Candidate]]] = None) -> list[Candidate]:
    """Fresh, unseen, short candidates for a query. Pure discovery: nothing is queued or downloaded."""
    now = now or utcnow()
    found = (search_fn or search_youtube)(query, limit)
    return unseen(session, filter_candidates(found, now, max_age_hours))


def run_watch(session: Session, watch: Watch, enqueue_fn: Callable[[str], object],
              now: Optional[datetime] = None,
              search_fn: Optional[Callable[[str, int], list[Candidate]]] = None) -> list[Candidate]:
    """Run one watch: search, drop what was seen before, queue up to `max_per_run`, record everything.

    Candidates beyond the cap are still recorded as seen, so a busy query does not re-offer the same
    backlog every hour and starve newer clips.
    """
    now = now or utcnow()
    candidates = discover(session, query_for(watch), now, limit=max(watch.max_per_run * 3, 10),
                          search_fn=search_fn)
    queued = []
    for n, c in enumerate(candidates):
        take = n < watch.max_per_run
        record(session, c, watch.id, queued=take)
        if take:
            enqueue_fn(c.url)
            queued.append(c)
    watch.last_run_at = now
    watch.last_found = len(queued)
    session.flush()
    return queued


def due_watches(session: Session, now: Optional[datetime] = None) -> list[Watch]:
    now = now or utcnow()
    return [w for w in session.scalars(select(Watch).where(Watch.active.is_(True)).order_by(Watch.id)) if w.due(now)]
