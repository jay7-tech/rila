"""HTTP API and static web app."""
from __future__ import annotations

import hmac
import logging
import os
import time
import uuid
from collections import defaultdict, deque
from typing import Literal, Optional

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import Watch, Document, Event, Item, Job, User, utcnow
from .perception import media
from .recs import learner
from .services import creators as creators_svc
from .services import demo as demo_svc
from .services import places as places_svc
from .services import query as q
from .services import users as users_svc
from .live import ask as live_ask
from .live import digest as live_digest_mod
from .live import feedback as live_feedback_mod
from .services.worker import enqueue, queue_stats
from .sources.safeurl import UrlRejected, validate_url

MAX_QUEUED = 5
CHUNK = 1024 * 1024
WEB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")


def current_user(
    db: Session = Depends(get_db),
    x_rilla_token: Optional[str] = Header(default=None),
) -> User:
    """The token travels only in the X-Rilla-Token header. A ?t= query parameter would end up in server logs,
    browser history and Referer headers, so the API no longer accepts it."""
    user = users_svc.get_by_token(db, x_rilla_token or "")
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in first.")
    return user


class RateLimit:
    """Allow `limit` calls per `window` seconds for each key (in memory, per process)."""

    def __init__(self, limit: int, window: float):
        self.limit, self.window, self.hits = limit, window, defaultdict(deque)

    def check(self, key: str) -> None:
        now, q = time.monotonic(), self.hits[key]
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.limit:
            raise HTTPException(status_code=429, detail="Too many attempts. Try again later.")
        q.append(now)


def client_key(request: Request) -> str:
    # Behind the Cloudflare tunnel every request comes from the proxy, so prefer its header.
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "unknown")


class LocationIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class DemoIn(BaseModel):
    lat: Optional[float] = Field(default=None, ge=-90, le=90)
    lon: Optional[float] = Field(default=None, ge=-180, le=180)


class FeedbackIn(BaseModel):
    action: Literal["like", "dismiss", "visit", "open"]


class SubmitIn(BaseModel):
    url: str = Field(max_length=500)


class TextIn(BaseModel):
    text: str = Field(min_length=10, max_length=20000)


class SignupIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    code: str = Field(default="", max_length=100)


def _check_queue(db: Session, user: User) -> None:
    pending = db.scalar(select(Job.id).where(Job.user_id == user.id, Job.status.in_(("queued", "running"))).limit(1).offset(MAX_QUEUED - 1))
    if pending is not None:
        raise HTTPException(status_code=429, detail=f"You already have {MAX_QUEUED} items in the queue. Try again in a minute.")



def _live_trust(db: Session, now: datetime) -> dict:
    """Creator track record over the shared corpus: the share of a creator's claims that passed the
    quote check. Unknown creators sit at the neutral 0.5 rather than being penalised."""
    rows = db.execute(
        select(Item.creator, func.count(), func.sum(case((Item.grounded.is_(True), 1), else_=0)))
        .where(Item.creator.is_not(None)).group_by(Item.creator)
    ).all()
    out = {}
    for creator, total, grounded in rows:
        if total:
            # Pull towards 0.5 when there is little history (Laplace-style smoothing with 4 pseudo-claims).
            out[creator] = round((float(grounded or 0) + 2.0) / (float(total) + 4.0), 3)
    return out



def require_admin(request: Request) -> bool:
    """Writes that change what the service ingests need the metrics token.

    Reads are public; creating a watch spends CPU on every future run, so it is not.
    """
    token = get_settings().metrics_token
    if not token:
        raise HTTPException(status_code=503, detail="Set METRICS_TOKEN to manage watches.")
    given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(given.encode(), token.encode()):
        raise HTTPException(status_code=401, detail="Admin token required.")
    return True


class ClaimVerdictIn(BaseModel):
    """A reader's verdict on a live claim. Named apart from FeedbackIn, which is the private map's
    like/dismiss body: two different things that both wanted the obvious name."""
    claim_id: int
    verdict: str = Field(pattern="^(accurate|wrong|unclear)$")
    note: Optional[str] = Field(default=None, max_length=400)


class WatchIn(BaseModel):
    query: str = Field(min_length=2, max_length=200)
    place: Optional[str] = Field(default=None, max_length=120)
    topic: Optional[str] = Field(default=None, max_length=40)
    every_minutes: int = Field(default=60, ge=15, le=1440)
    max_per_run: int = Field(default=5, ge=1, le=20)


CORPUS_USER_NAME = "public corpus"  # one shared owner for publicly contributed and discovered video

access_log = logging.getLogger("rila.access")


def create_app(lifespan=None) -> FastAPI:
    app = FastAPI(title="Rila", version="0.2.0", lifespan=lifespan)

    @app.middleware("http")
    async def log_requests(request: Request, call_next):
        """One structured line per API call: method, path (never the query string), status, milliseconds."""
        start = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            if request.url.path.startswith("/api/"):
                access_log.info("request", extra={"method": request.method, "path": request.url.path, "status": status,
                                                  "ms": round((time.perf_counter() - start) * 1000, 1)})

    signup_limit, submit_limit = RateLimit(10, 3600), RateLimit(30, 600)
    feedback_limit = RateLimit(300, 600)
    ask_limit = RateLimit(60, 600)  # the live endpoints are public, so they get their own budget
    public_submit_limit = RateLimit(6, 3600)  # ingestion costs real CPU, so anonymous adds are tight

    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.get("/api/metrics", response_class=PlainTextResponse)
    def metrics(request: Request, db: Session = Depends(get_db)):
        """Prometheus text format: queue depth, failures, job time. Set METRICS_TOKEN to require it (Bearer header)."""
        token = get_settings().metrics_token
        if token:
            given = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
            if not hmac.compare_digest(given.encode(), token.encode()):
                raise HTTPException(status_code=401, detail="Metrics need a token.")
        st = queue_stats(db)
        lines = ["# TYPE rila_jobs gauge"]
        lines += [f'rila_jobs{{status="{k}"}} {v}' for k, v in st["by_status"].items()]
        lines += [
            "# TYPE rila_oldest_queued_seconds gauge", f"rila_oldest_queued_seconds {st['oldest_queued_seconds']:.1f}",
            "# TYPE rila_avg_job_seconds gauge", f"rila_avg_job_seconds {st['avg_job_seconds']:.2f}",
            "# TYPE rila_jobs_done_last_hour gauge", f"rila_jobs_done_last_hour {st['done_last_hour']}",
            "# TYPE rila_jobs_failed_last_hour gauge", f"rila_jobs_failed_last_hour {st['failed_last_hour']}",
            "# TYPE rila_jobs_retrying gauge", f"rila_jobs_retrying {st['retrying']}",
            "# TYPE rila_items gauge", f"rila_items {db.scalar(select(func.count()).select_from(Item)) or 0}",
            "# TYPE rila_users gauge", f"rila_users {db.scalar(select(func.count()).select_from(User)) or 0}",
        ]
        return "\n".join(lines) + "\n"

    @app.get("/api/live/status")
    def live_status(db: Session = Depends(get_db)):
        """What this instance can actually do, so the page does not offer what it cannot deliver."""
        st = get_settings()
        now = utcnow()
        last = db.scalar(select(func.max(Job.heartbeat_at)))
        return {
            "ingest_enabled": st.ingest_enabled,
            "discovery_enabled": st.watch_interval_seconds > 0,
            "worker_seen_seconds_ago": round((now - last).total_seconds()) if last else None,
            "queued": db.scalar(select(func.count()).select_from(Job).where(Job.status == "queued")) or 0,
        }

    @app.get("/api/config")
    def public_config():
        st = get_settings()
        return {
            "signup": "open" if st.open_signup else "invite" if st.invite_code else "closed",
            "max_upload_mb": st.max_upload_mb, "hosts": list(st.allowed_hosts),
        }

    @app.post("/api/signup")
    def signup(body: SignupIn, request: Request, db: Session = Depends(get_db)):
        """Create a web account without Telegram. Closed unless OPEN_SIGNUP=1 or an INVITE_CODE is set."""
        signup_limit.check(client_key(request))
        st = get_settings()
        ok = st.open_signup or (bool(st.invite_code) and hmac.compare_digest(body.code.encode(), st.invite_code.encode()))
        if not ok:
            raise HTTPException(status_code=403, detail="Sign-up needs a valid invite code.")
        user = users_svc.create_user(db, None, body.name.strip())
        db.commit()
        return {"token": user.token, "name": user.name}

    @app.get("/api/me")
    def me(user: User = Depends(current_user), db: Session = Depends(get_db)):
        count = len(q.user_items(db, user))
        return {
            "name": user.name, "interests": user.interests or {}, "saved": count,
            "location": {"lat": user.last_lat, "lon": user.last_lon} if user.last_lat is not None else None,
        }

    @app.post("/api/location")
    def set_location(body: LocationIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
        users_svc.set_location(user, body.lat, body.lon)
        db.merge(user)
        db.commit()
        return {"ok": True}

    @app.get("/api/near")
    def near(
        lat: float = Query(ge=-90, le=90), lon: float = Query(ge=-180, le=180),
        radius: float = Query(default=3000, ge=100, le=50000),
        category: Optional[str] = None, limit: int = Query(default=20, ge=1, le=50),
        user: User = Depends(current_user), db: Session = Depends(get_db),
    ):
        return {"items": q.recommend_for_user(db, user, lat, lon, utcnow(), radius, category, limit)}

    @app.get("/api/plan")
    def plan(
        lat: float = Query(ge=-90, le=90), lon: float = Query(ge=-180, le=180),
        minutes: int = Query(default=180, ge=30, le=720), mode: Literal["auto", "walk", "drive"] = "auto",
        category: Optional[str] = None, user: User = Depends(current_user), db: Session = Depends(get_db),
    ):
        """An ordered outing over saved places that fits the time available, with arrival estimates."""
        return q.plan_for_user(db, user, lat, lon, utcnow(), minutes, mode, category)

    @app.get("/api/items")
    def items(
        category: Optional[str] = None, q_text: Optional[str] = Query(default=None, alias="q"),
        lat: Optional[float] = None, lon: Optional[float] = None, include_expired: bool = False,
        user: User = Depends(current_user), db: Session = Depends(get_db),
    ):
        return {"items": q.annotate(db, user, utcnow(), q.list_saved(db, user, utcnow(), category, q_text, lat, lon, include_expired))}

    @app.get("/api/search")
    def search(
        q_text: str = Query(min_length=2, max_length=120, alias="q"),
        lat: Optional[float] = None, lon: Optional[float] = None, limit: int = Query(default=10, ge=1, le=30),
        user: User = Depends(current_user), db: Session = Depends(get_db),
    ):
        return {"items": q.search_saved(db, user, q_text, utcnow(), lat, lon, limit)}

    @app.get("/api/places")
    def places(
        q_text: Optional[str] = Query(default=None, alias="q", max_length=120),
        lat: Optional[float] = Query(default=None, ge=-90, le=90), lon: Optional[float] = Query(default=None, ge=-180, le=180),
        limit: int = Query(default=50, ge=1, le=100),
        user: User = Depends(current_user), db: Session = Depends(get_db),
    ):
        """Saved venues merged across reels: one record per real place, with mentions, prices, offers and proof."""
        return {"places": places_svc.list_places(q.user_items(db, user), utcnow(), lat, lon, q_text, limit)}

    @app.post("/api/demo")
    def add_demo(body: DemoIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
        """Add sample places and offers around the given point (or the last known location) so every screen can be tried."""
        feedback_limit.check(f"u{user.id}")
        centre = (body.lat, body.lon) if body.lat is not None and body.lon is not None else None
        return {"added": demo_svc.seed_demo(db, user, utcnow(), centre)}

    @app.delete("/api/demo")
    def remove_demo(user: User = Depends(current_user), db: Session = Depends(get_db)):
        return {"removed": demo_svc.clear_demo(db, user)}

    @app.get("/api/creators")
    def creators(user: User = Depends(current_user), db: Session = Depends(get_db)):
        """Who Rila trusts among the creators you save from, and why (quotes verified, dropped, your reactions)."""
        return {"creators": creators_svc.creator_stats(db, user, utcnow())}

    @app.post("/api/items/{item_id}/feedback")
    def feedback(item_id: int, body: FeedbackIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
        """Record like / dismiss / visit / open. Rila learns interests from these and hides dismissed items from 'near me'."""
        item = db.get(Item, item_id)
        if item is None or item.user_id != user.id:
            raise HTTPException(status_code=404, detail="Not found")
        feedback_limit.check(f"u{user.id}")
        db.add(Event(user_id=user.id, item_id=item.id, action=body.action, category=item.category, creator=item.creator))
        if body.action == "visit":
            item.visited = True
        db.commit()
        return {"ok": True}

    @app.get("/api/me/interests")
    def my_interests(user: User = Depends(current_user), db: Session = Depends(get_db)):
        """What Rila has learned about this user, with the evidence, so nothing is hidden."""
        obs = [(e.action, e.category, e.created_at) for e in q.user_events(db, user)]
        return {"interests": learner.explain(user.interests or {}, obs, utcnow())}

    @app.get("/api/foryou")
    def foryou(lat: Optional[float] = Query(None, ge=-90, le=90), lon: Optional[float] = Query(None, ge=-180, le=180),
               limit: int = Query(12, ge=1, le=30), user: User = Depends(current_user), db: Session = Depends(get_db)):
        """Feed ranked by a taste model trained from the user's own actions, diversified, with reasons and a reliability score."""
        return q.for_you(db, user, utcnow(), lat, lon, limit)

    @app.delete("/api/items/{item_id}")
    def delete_item(item_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
        item = db.get(Item, item_id)
        if item is None or item.user_id != user.id:
            raise HTTPException(status_code=404, detail="Not found")
        db.delete(item)
        db.commit()
        return {"ok": True}


    # ---- Live grounding: public, no sign-in. This is the surface an LLM calls. -----------------



    def _corpus_user(db: Session) -> User:
        """One shared owner for publicly contributed video. The live corpus is not anyone's private map."""
        user = db.scalars(select(User).where(User.name == CORPUS_USER_NAME).order_by(User.id)).first()
        if user is None:
            user = users_svc.create_user(db, None, CORPUS_USER_NAME)
            db.flush()
        return user

    @app.post("/api/live/submit", status_code=202)
    def live_submit(request: Request, body: SubmitIn, db: Session = Depends(get_db)):
        """Add a public video to the shared corpus. No sign-in: anyone testing the demo can contribute.

        Rate limited per client, and the URL goes through the same allow-list and SSRF check as every
        other submission.
        """
        if not get_settings().ingest_enabled:
            # A serving-only deployment (no worker) would queue this and never process it. Saying so
            # is better than accepting a link that silently disappears.
            raise HTTPException(
                status_code=503,
                detail="This instance serves the corpus but does not process video. Ingestion runs elsewhere.",
            )
        key = client_key(request)
        public_submit_limit.check(key)
        try:
            url = validate_url(body.url, get_settings().allowed_hosts)
        except UrlRejected as e:
            raise HTTPException(status_code=422, detail=str(e))
        user = _corpus_user(db)
        _check_queue(db, user)
        job = enqueue(db, user, url)
        db.commit()
        return {"job_id": job.id, "status": job.status}

    @app.get("/api/live/job/{job_id}")
    def live_job(job_id: int, db: Session = Depends(get_db)):
        """Progress of a public submission. Public, and deliberately returns nothing but status."""
        job = db.get(Job, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Not found")
        return {"id": job.id, "status": job.status,
                "error": job.error if job.status == "failed" else None,
                "items": (job.result or {}).get("saved") if job.status == "done" else None}

    @app.get("/api/digest")
    def live_digest(
        request: Request,
        place: Optional[str] = Query(default=None, max_length=80),
        hours: float = Query(default=24, ge=1, le=336),
        per_topic: int = Query(default=4, ge=1, le=10),
        min_confidence: float = Query(default=0.25, ge=0.0, le=1.0),
        db: Session = Depends(get_db),
    ):
        """What a reader should know right now, grouped by topic and weighted by how much it matters."""
        ask_limit.check(client_key(request))
        now = utcnow()
        return live_digest_mod.digest(db, now, place=place, window_hours=hours, per_topic=per_topic,
                                      min_confidence=min_confidence, trust=_live_trust(db, now))

    @app.post("/api/live/feedback", status_code=201)
    def live_feedback(request: Request, body: ClaimVerdictIn, db: Session = Depends(get_db)):
        """Mark a claim accurate or wrong. This is what makes creator track record learned rather than assumed."""
        feedback_limit.check(client_key(request))
        try:
            row = live_feedback_mod.record_feedback(db, body.claim_id, body.verdict,
                                                    client=client_key(request), note=body.note)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
        except LookupError:
            raise HTTPException(status_code=404, detail="No such claim.")
        db.commit()
        counts = live_feedback_mod.verdict_counts(db, [body.claim_id]).get(body.claim_id, {})
        return {"id": row.id, "claim_id": body.claim_id, "verdict": row.verdict, "counts": counts}

    @app.get("/api/live/creators")
    def live_creators(request: Request, db: Session = Depends(get_db)):
        """Every creator's learned track record, so the scoring is inspectable rather than opaque."""
        ask_limit.check(client_key(request))
        scores = live_feedback_mod.creator_scores(db, utcnow())
        grounded = live_feedback_mod.grounding_rate(db)
        verdicts = live_feedback_mod.verdict_rate(db, utcnow())
        return {"creators": sorted(
            ({"creator": c, "score": s,
              "claims": grounded.get(c, (0, 0))[1], "grounded": grounded.get(c, (0, 0))[0],
              "verdicts_accurate": verdicts.get(c, (0, 0))[0], "verdicts_decided": verdicts.get(c, (0, 0))[1]}
             for c, s in scores.items()), key=lambda r: -r["score"])}

    # ---- watches: what keeps the corpus current ------------------------------------------------

    @app.get("/api/watches")
    def list_watches(request: Request, db: Session = Depends(get_db)):
        ask_limit.check(client_key(request))
        now = utcnow()
        return {"watches": [
            {"id": w.id, "query": w.query, "place": w.place, "topic": w.topic, "active": w.active,
             "every_minutes": w.every_minutes, "max_per_run": w.max_per_run,
             "last_run_at": w.last_run_at.isoformat(timespec="seconds") if w.last_run_at else None,
             "last_found": w.last_found, "due": w.due(now)}
            for w in db.scalars(select(Watch).order_by(Watch.id))]}

    @app.post("/api/watches", status_code=201)
    def create_watch(request: Request, body: WatchIn, admin: bool = Depends(require_admin),
                     db: Session = Depends(get_db)):
        w = Watch(query=body.query.strip(), place=(body.place or "").strip() or None,
                  topic=(body.topic or "").strip() or None,
                  every_minutes=body.every_minutes, max_per_run=body.max_per_run)
        db.add(w)
        db.commit()
        return {"id": w.id, "query": w.query, "place": w.place}

    @app.delete("/api/watches/{watch_id}")
    def delete_watch(watch_id: int, admin: bool = Depends(require_admin), db: Session = Depends(get_db)):
        w = db.get(Watch, watch_id)
        if w is None:
            raise HTTPException(status_code=404, detail="Not found")
        db.delete(w)
        db.commit()
        return {"deleted": watch_id}

    @app.get("/api/ask")
    def ask_live(
        request: Request,
        q_text: str = Query(min_length=2, max_length=300, alias="q"),
        place: Optional[str] = Query(default=None, max_length=80),
        hours: float = Query(default=48, ge=1, le=336),
        limit: int = Query(default=8, ge=1, le=20),
        min_confidence: float = Query(default=0.0, ge=0.0, le=1.0),
        db: Session = Depends(get_db),
    ):
        """What recent short-form video says about a question, as corroborated claims with citations.

        Public on purpose: the corpus is shared, and the point of the service is that any model can call
        it. Each finding carries its independent-source count and the exact words that were said.
        """
        ask_limit.check(client_key(request))
        now = utcnow()
        return live_ask.ask(db, q_text, now, window_hours=hours, place=place, limit=limit,
                            min_confidence=min_confidence, trust=_live_trust(db, now))

    @app.get("/api/live")
    def live_feed(
        request: Request,
        place: Optional[str] = Query(default=None, max_length=80),
        hours: float = Query(default=24, ge=1, le=336),
        limit: int = Query(default=10, ge=1, le=30),
        db: Session = Depends(get_db),
    ):
        """Everything corroborated lately, with no question: the "what is going on" feed."""
        ask_limit.check(client_key(request))
        now = utcnow()
        return live_ask.whats_happening(db, now, place=place, window_hours=hours, limit=limit,
                                        trust=_live_trust(db, now))

    @app.get("/api/briefing")
    def briefing(place: str = Query(min_length=2, max_length=80), user: User = Depends(current_user), db: Session = Depends(get_db)):
        return q.briefing_for(db, place, utcnow())

    @app.post("/api/submit", status_code=202)
    def submit(body: SubmitIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
        submit_limit.check(f"u{user.id}")
        try:
            url = validate_url(body.url, get_settings().allowed_hosts)
        except UrlRejected as e:
            raise HTTPException(status_code=422, detail=str(e))
        _check_queue(db, user)
        job = enqueue(db, user, url)
        db.commit()
        return {"job_id": job.id, "status": job.status}

    @app.post("/api/submit/text", status_code=202)
    def submit_text(body: TextIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
        submit_limit.check(f"u{user.id}")
        _check_queue(db, user)
        job = enqueue(db, user, "text", kind="text", payload=body.text.strip())
        db.commit()
        return {"job_id": job.id, "status": job.status}

    @app.post("/api/submit/file", status_code=202)
    def submit_file(
        request: Request, file: UploadFile = File(...),
        user: User = Depends(current_user), db: Session = Depends(get_db),
    ):
        """A video, audio clip or screenshot. Checked with ffprobe (not the file name), stored under a random
        name, and deleted by the worker as soon as it has been read."""
        submit_limit.check(f"u{user.id}")
        st = get_settings()
        limit = st.max_upload_mb * 1024 * 1024
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit + CHUNK:
            raise HTTPException(status_code=413, detail=f"Files can be up to {st.max_upload_mb} MB.")
        _check_queue(db, user)
        os.makedirs(st.uploads_dir, exist_ok=True)
        dest = os.path.join(st.uploads_dir, uuid.uuid4().hex)  # no extension, no user-controlled name
        size = 0
        try:
            with open(dest, "wb") as out:
                while True:
                    block = file.file.read(CHUNK)
                    if not block:
                        break
                    size += len(block)
                    if size > limit:
                        raise HTTPException(status_code=413, detail=f"Files can be up to {st.max_upload_mb} MB.")
                    out.write(block)
            if size == 0:
                raise HTTPException(status_code=422, detail="That file is empty.")
            try:
                media.probe(dest)
            except media.MediaError as e:
                raise HTTPException(status_code=422, detail=str(e))
        except BaseException:
            if os.path.exists(dest):
                os.remove(dest)
            raise
        label = "file:" + os.path.basename(file.filename or "upload")[:80]
        job = enqueue(db, user, label, kind="file", payload=dest)
        db.commit()
        return {"job_id": job.id, "status": job.status}

    @app.get("/api/items/{item_id}/source")
    def item_source(item_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
        """Why Rila saved this: the quote, where it came from, and the lines around it."""
        item = db.get(Item, item_id)
        if item is None or item.user_id != user.id:
            raise HTTPException(status_code=404, detail="Not found")
        around = []
        doc = db.get(Document, item.document_id) if item.document_id else None
        if doc and item.evidence_at is not None:
            around = sorted((sg for sg in (doc.timeline or []) if sg.get("start") is not None and abs(sg["start"] - item.evidence_at) <= 6),
                            key=lambda sg: sg["start"])
        return {
            "evidence": item.evidence, "source": item.evidence_source, "at": item.evidence_at,
            "grounded": item.grounded, "language": doc.language if doc else None, "around": around[:12],
            "source_url": item.source_url,
        }

    @app.get("/api/jobs/{job_id}")
    def job_status(job_id: int, user: User = Depends(current_user), db: Session = Depends(get_db)):
        job = db.get(Job, job_id)
        if job is None or job.user_id != user.id:
            raise HTTPException(status_code=404, detail="Not found")
        return {"id": job.id, "status": job.status, "result": job.result, "error": job.error}

    if os.path.isdir(WEB_DIR):
        @app.get("/live", response_class=FileResponse)
        def live_page():
            """The public demo: ask a question, see corroborated claims with their citations."""
            return FileResponse(os.path.join(WEB_DIR, "live.html"))

        @app.get("/")
        def index():
            return FileResponse(os.path.join(WEB_DIR, "index.html"))

        app.mount("/", StaticFiles(directory=WEB_DIR), name="web")
    return app
