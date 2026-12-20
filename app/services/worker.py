"""Background worker: takes queued reels one at a time and processes them."""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import time
from datetime import datetime, timedelta
from typing import Awaitable, Callable, List, Optional

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal, is_postgres
from ..sources import local as local_src
from ..models import Job, User, utcnow
from . import embeddings as emb_svc
from . import extract as extract_svc
from . import geocode as geo_svc
from . import ingest as ingest_svc
from .process import ProcessResult, process_url

log = logging.getLogger(__name__)

Notifier = Callable[[Job, dict], Awaitable[None]]


def enqueue(
    session: Session, user: User, url: str, chat_id: Optional[int] = None,
    kind: str = "url", payload: Optional[str] = None,
) -> Job:
    """kind 'url': url is the link. 'file': payload is the stored upload path. 'text': payload is the text.

    Sending the same link again while it is still waiting or running returns that job instead of queueing a copy."""
    if kind == "url":
        same = session.scalars(
            select(Job).where(Job.user_id == user.id, Job.kind == "url", Job.url == url, Job.status.in_(("queued", "running")))
            .order_by(Job.id).limit(1)
        ).first()
        if same is not None:
            return same
    job = Job(user_id=user.id, url=url, kind=kind, payload=payload, chat_id=chat_id, status="queued",
              max_attempts=get_settings().job_max_attempts)
    session.add(job)
    session.flush()
    return job


def backoff_seconds(attempts: int) -> int:
    """Wait before retry number `attempts`: 30 s, 2 min, 8 min ... capped at 15 min."""
    return min(30 * 4 ** max(attempts - 1, 0), 900)


def claim_next(session: Session, worker_id: str = "worker", now: Optional[datetime] = None) -> Optional[Job]:
    """Take the oldest job that is ready and mark it running for this worker.

    On Postgres the candidate row is locked with FOR UPDATE SKIP LOCKED, so any number of workers can poll at the same
    time without blocking each other or taking the same job. The conditional UPDATE keeps SQLite correct too."""
    now = now or utcnow()
    q = (select(Job.id).where(Job.status == "queued", or_(Job.run_after.is_(None), Job.run_after <= now))
         .order_by(Job.id).limit(1))
    if is_postgres(session.get_bind()):
        q = q.with_for_update(skip_locked=True)
    job_id = session.scalar(q)
    if job_id is None:
        session.rollback()
        return None
    res = session.execute(
        update(Job).where(Job.id == job_id, Job.status == "queued")
        .values(status="running", locked_by=worker_id, started_at=now, heartbeat_at=now, attempts=Job.attempts + 1)
    )
    session.commit()
    if res.rowcount != 1:
        return None  # another worker took it
    job = session.get(Job, job_id)
    session.refresh(job)
    return job


def touch(job_id: int, worker_id: str, now: Optional[datetime] = None) -> bool:
    """Heartbeat: tell the queue this worker is still alive and holding the job."""
    with SessionLocal() as s:
        res = s.execute(update(Job).where(Job.id == job_id, Job.status == "running", Job.locked_by == worker_id)
                        .values(heartbeat_at=now or utcnow()))
        s.commit()
        return res.rowcount == 1


def reap_stale(session: Session, now: Optional[datetime] = None, lease_seconds: Optional[int] = None) -> List[Job]:
    """Take back jobs whose worker went silent (crash, kill, deploy). Other workers' live jobs are never touched.

    Returns the jobs that ran out of attempts and were failed, so the caller can tell their users."""
    now = now or utcnow()
    lease = lease_seconds or get_settings().job_lease_seconds
    last_seen = func.coalesce(Job.heartbeat_at, Job.started_at, Job.created_at)
    failed: List[Job] = []
    for job in session.scalars(select(Job).where(Job.status == "running", last_seen < now - timedelta(seconds=lease))):
        if job.attempts >= job.max_attempts:
            job.status, job.finished_at = "failed", now
            job.error = "That took too long and was stopped. Please try sending it again."
            job.result = {"error": job.error}
            failed.append(job)
        else:
            job.status, job.run_after = "queued", now + timedelta(seconds=backoff_seconds(job.attempts))
            job.error = "worker stopped; retrying"
        job.locked_by = None
    session.commit()
    return failed


def queue_stats(session: Session, now: Optional[datetime] = None) -> dict:
    """Numbers for /api/metrics and `cli status`."""
    now = now or utcnow()
    by_status = dict(session.execute(select(Job.status, func.count()).group_by(Job.status)).all())
    oldest = session.scalar(select(func.min(Job.created_at)).where(Job.status == "queued"))
    recent = list(session.execute(
        select(Job.started_at, Job.finished_at).where(Job.status == "done", Job.started_at.is_not(None), Job.finished_at.is_not(None))
        .order_by(Job.id.desc()).limit(100)
    ))
    secs = [(f - st).total_seconds() for st, f in recent]
    hour = now - timedelta(hours=1)
    return {
        "by_status": {k: by_status.get(k, 0) for k in ("queued", "running", "done", "failed")},
        "oldest_queued_seconds": (now - oldest).total_seconds() if oldest else 0.0,
        "avg_job_seconds": sum(secs) / len(secs) if secs else 0.0,
        "done_last_hour": session.scalar(select(func.count()).select_from(Job).where(Job.status == "done", Job.finished_at >= hour)) or 0,
        "failed_last_hour": session.scalar(select(func.count()).select_from(Job).where(Job.status == "failed", Job.finished_at >= hour)) or 0,
        "retrying": session.scalar(select(func.count()).select_from(Job).where(Job.status == "queued", Job.attempts > 0)) or 0,
    }


def summarize(result: ProcessResult) -> dict:
    return {
        "saved": [{"id": i.id, "title": i.title, "category": i.category, "kind": i.kind} for i in result.items],
        "duplicates": [{"id": i.id, "title": i.title} for i in result.duplicates],
        "signals": len(result.signals),
        "approx": result.approx,
        "expired": result.expired,
        "creator": result.creator,
    }


def _ingest_fn(job: Job):
    if job.kind == "file":
        return lambda _url: local_src.ingest_file(job.payload or "", name=job.url.removeprefix("file:"))
    if job.kind == "text":
        return lambda _url: local_src.ingest_text(job.payload or "")
    return ingest_svc.ingest


def _delete_upload(job: Job) -> None:
    """Uploads are deleted as soon as the job is finished for good (kept while it waits for a retry)."""
    if job.kind == "file" and job.payload and job.status in ("done", "failed"):
        try:
            os.remove(job.payload)
        except OSError:
            pass


def run_job(session: Session, job: Job, now: Optional[datetime] = None) -> dict:
    """Process one claimed job and record the outcome on it."""
    try:
        return _run_job(session, job, now)
    finally:
        _delete_upload(job)


def _run_job(session: Session, job: Job, now: Optional[datetime] = None) -> dict:
    now = now or utcnow()
    user = session.get(User, job.user_id)
    try:
        result = process_url(
            session, user, job.url, now,
            ingest_fn=_ingest_fn(job),
            extract_fn=extract_svc.extract,
            geocode_place_fn=geo_svc.geocode_place,
            geocode_area_fn=geo_svc.geocode_area,
            embed_fn=lambda texts: emb_svc.embed_texts(texts),
        )
        summary = summarize(result)
        job.status, job.result, job.error = "done", summary, None
    except ingest_svc.IngestError as e:  # the link or file itself is the problem: retrying cannot help
        session.rollback()
        job = session.get(Job, job.id)
        job.status, job.error, summary = "failed", str(e), {"error": str(e)}
    except Exception as e:  # an outage or a bug: try again later before giving up
        log.exception("job %s failed (attempt %s/%s)", job.id, job.attempts, job.max_attempts)
        session.rollback()
        job = session.get(Job, job.id)
        if job.attempts < job.max_attempts:
            job.status, job.locked_by = "queued", None
            job.run_after = now + timedelta(seconds=backoff_seconds(job.attempts))
            job.error = f"retrying after {type(e).__name__}"
            session.commit()
            return {"retry": True, "error": job.error}
        job.status, job.error = "failed", "Something went wrong while reading that reel. Please try again."
        summary = {"error": job.error}
    job.finished_at = utcnow()
    job.locked_by = None
    session.commit()
    return summary


NOTIFY_DELAYS = (0.0, 3.0, 10.0, 30.0)


async def notify_with_retry(notify: Notifier, job: Job, summary: dict, delays=NOTIFY_DELAYS) -> bool:
    """Telegram or the network can blip. Retry a few times; the result is already saved either way."""
    for attempt, delay in enumerate(delays, 1):
        if delay:
            await asyncio.sleep(delay)
        try:
            await notify(job, summary)
            return True
        except Exception as e:
            log.warning("notify for job %s failed (attempt %d/%d): %s", job.id, attempt, len(delays), type(e).__name__)
    log.error("could not notify chat %s about job %s; the items are saved (/saved)", job.chat_id, job.id)
    return False


async def _heartbeat(job_id: int, worker_id: str, every: float) -> None:
    while True:
        await asyncio.sleep(every)
        try:
            await asyncio.to_thread(touch, job_id, worker_id)
        except Exception:
            log.warning("heartbeat for job %s failed", job_id)


IDLE_LOG_SECONDS = 60.0


async def _consume(worker_id: str, notify: Optional[Notifier], poll_seconds: float, beat: float) -> None:
    idle_since: Optional[float] = None
    while True:
        try:
            with SessionLocal() as s:
                job = claim_next(s, worker_id)
                if job is None:
                    # Say so periodically. A silent worker with an empty queue and a silent worker that
                    # has stopped polling look the same from outside, and the difference matters.
                    nowm = time.monotonic()
                    if idle_since is None:
                        idle_since = nowm
                    elif nowm - idle_since >= IDLE_LOG_SECONDS:
                        log.info("queue empty, waiting (%s)", worker_id, extra={"idle_seconds": int(nowm - idle_since)})
                        idle_since = nowm
                    await asyncio.sleep(poll_seconds)
                    continue
                idle_since = None
                log.info("claimed job %s (attempt %s/%s): %s", job.id, job.attempts, job.max_attempts,
                         (job.url or job.kind)[:200],
                         extra={"job_id": job.id, "attempt": job.attempts, "kind": job.kind})
                t0 = time.monotonic()
                hb = asyncio.create_task(_heartbeat(job.id, worker_id, beat))
                try:
                    summary = await asyncio.to_thread(run_job, s, job)
                finally:
                    hb.cancel()
                log.info("job %s %s in %.1fs: %s", job.id, job.status, time.monotonic() - t0,
                         summary.get("error") or f"{len(summary.get('saved', []))} saved",
                         extra={"job_id": job.id, "status": job.status,
                                "seconds": round(time.monotonic() - t0, 1)})
                if notify and job.chat_id and job.status in ("done", "failed"):
                    await notify_with_retry(notify, job, summary)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("worker loop error")
            await asyncio.sleep(poll_seconds)


async def _reaper(notify: Optional[Notifier], every: float) -> None:
    while True:
        try:
            with SessionLocal() as s:
                for job in await asyncio.to_thread(reap_stale, s):
                    log.warning("job %s ran out of attempts after its worker stopped", job.id)
                    if notify and job.chat_id:
                        await notify_with_retry(notify, job, job.result or {})
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("reaper error")
        await asyncio.sleep(every)


def run_due_watches(session: Session, now: Optional[datetime] = None) -> int:
    """Run every watch that is due and queue what it found. Returns how many videos were queued.

    Discovery is deliberately cheap (metadata only) and the expensive work goes through the normal
    queue, so a watch that suddenly finds fifty clips cannot stall the worker: it queues its cap and
    records the rest as seen.
    """
    from ..api import CORPUS_USER_NAME
    from ..live import discover as discovery
    from ..services import users as users_svc

    now = now or utcnow()
    due = discovery.due_watches(session, now)
    if not due:
        return 0
    user = session.scalars(select(User).where(User.name == CORPUS_USER_NAME).order_by(User.id)).first()
    if user is None:
        user = users_svc.create_user(session, None, CORPUS_USER_NAME)
        session.flush()
    queued = 0
    for watch in due:
        try:
            found = discovery.run_watch(session, watch, lambda url: enqueue(session, user, url), now)
            queued += len(found)
            session.commit()
            if found:
                log.info("watch queued videos", extra={"watch_id": watch.id, "query": watch.query,
                                                       "queued": len(found)})
        except Exception:
            session.rollback()
            log.exception("watch %s failed", watch.id)
    return queued


async def _watcher(every: float) -> None:
    """Keep the corpus current without anyone pasting links."""
    while True:
        try:
            with SessionLocal() as s:
                await asyncio.to_thread(run_due_watches, s)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("watch loop error")
        await asyncio.sleep(every)


async def worker_loop(notify: Optional[Notifier] = None, poll_seconds: float = 2.0, concurrency: Optional[int] = None) -> None:
    """Run until cancelled: `concurrency` consumers plus one reaper.

    A job whose worker dies is taken back after the lease runs out (JOB_LEASE_SECONDS), not at the next restart:
    restarting one worker must never steal a job another worker is still running."""
    st = get_settings()
    n = concurrency or st.worker_concurrency
    base = f"{socket.gethostname()}:{os.getpid()}"
    beat = max(5.0, st.job_lease_seconds / 4)
    log.info("worker started (%s, %d at a time, lease %ss)", base, n, st.job_lease_seconds)
    tasks = [asyncio.create_task(_consume(f"{base}:{i}", notify, poll_seconds, beat)) for i in range(n)]
    tasks.append(asyncio.create_task(_reaper(notify, max(10.0, st.job_lease_seconds / 4))))
    if st.watch_interval_seconds > 0:
        tasks.append(asyncio.create_task(_watcher(st.watch_interval_seconds)))
    try:
        await asyncio.gather(*tasks)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
