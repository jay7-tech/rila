"""Command line tools for running and testing Rila without any chat app.

    python -m app.cli doctor                  check that everything Rila needs is installed
    python -m app.cli make-user "Suresh"      create a web account and print its sign-in link
    python -m app.cli link "Suresh"           the sign-in link for that name (created if missing); the last line is the link
    python -m app.cli status                  counts, queued and failed jobs, settings in use (no secrets)
    python -m app.cli demo "Suresh"           add sample places, offers and reactions so every screen has something (--clear removes them)
    python -m app.cli read <link|file|text>   see what Rila perceives and extracts (no database writes)
    python -m app.cli capture <document id>   save a processed video as a draft evaluation case
    python -m app.cli batch <links.txt>       read many links, write draft cases and a review sheet
    python -m app.cli eval                    score extraction against the labelled cases
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime

from dotenv import load_dotenv

from .config import get_settings


def _db():
    from .db import SessionLocal, init_db

    s = get_settings()
    init_db(s.database_url, migrate=s.run_migrations)
    return SessionLocal()


def _redact(text: str) -> str:
    """Strip the password out of anything derived from a connection string before printing it."""
    return re.sub(r"(//[^:/@\s]+):[^@/\s]+@", r"\1:***@", text)


def _db_target(url: str) -> str:
    """host/database, no credentials, so an error line can say where it was trying to go."""
    m = re.search(r"@([^/?\s]+)/?([^?\s]*)", url or "")
    if not m:
        return (url or "").split("://")[0] or "unknown"
    return f"{m.group(1)}/{m.group(2)}" if m.group(2) else m.group(1)


def _db_hints(message: str) -> list:
    """Turn the common connection failures into the actual next action."""
    low = (message or "").lower()
    hints = []
    if "password authentication failed" in low or "no password supplied" in low:
        hints.append("The password is wrong or was truncated when copied. Copy the whole connection string again.")
    if "could not translate host name" in low or "name or service not known" in low or "nodename nor servname" in low:
        hints.append("The host name did not resolve. Check for a typo, or a stray '<' or '>' around the URL.")
    if "timeout expired" in low or "timed out" in low or "connection refused" in low:
        hints.append("Could not reach the server. A suspended Neon compute wakes on the first try: run it again.")
        hints.append("If it keeps timing out, your network may block outbound 5432. Try the pooled host "
                     "(the one with '-pooler') or a different network.")
    if "ssl" in low and "required" in low:
        hints.append("The server wants SSL. Keep '?sslmode=require' on the end of the URL.")
    if "channel_binding" in low:
        hints.append("Drop '&channel_binding=require' from the URL; this client does not support it.")
    if "does not exist" in low and "database" in low:
        hints.append("That database name does not exist on the server. Neon's default is 'neondb'.")
    if not hints:
        hints.append("Run the same URL through: --entrypoint python api -c \"import os,sqlalchemy as sa;"
                     " sa.create_engine(os.environ['DATABASE_URL']).connect()\" for the raw error.")
    return hints


def cmd_doctor(_args) -> int:
    from .perception import ocr

    s = get_settings()
    ok = True

    def line(name: str, good: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and good
        print(f"{'OK  ' if good else 'FAIL'} {name}{': ' + detail if detail else ''}")

    for tool in ("ffmpeg", "ffprobe", "tesseract", "node"):
        line(tool, bool(shutil.which(tool)))
    have = ocr.available_langs()
    wanted = [l for l in s.ocr_langs.split("+") if l]
    missing = [l for l in wanted if l not in have]
    line("OCR languages", not missing, f"have {'+'.join(l for l in wanted if l in have) or 'none'}" + (f", missing {'+'.join(missing)}" if missing else ""))
    for mod, label in (("faster_whisper", "faster-whisper"), ("fastembed", "fastembed"), ("yt_dlp", "yt-dlp"), ("groq", "groq")):
        try:
            __import__(mod)
            line(label, True)
        except ImportError:
            line(label, False, "not installed")
    line("GROQ_API_KEY", bool(s.groq_api_key), "set" if s.groq_api_key else "missing: extraction cannot run")
    try:
        from sqlalchemy import text

        with _db() as session:
            session.execute(text("select 1"))
        line("database", True, _db_target(s.database_url))
    except Exception as e:
        # The exception class alone ("OperationalError") says nothing about what to fix, and the
        # message carries the password, so it cannot simply be printed either.
        line("database", False, f"{type(e).__name__} connecting to {_db_target(s.database_url)}")
        print(f"     {_redact(str(e).strip().splitlines()[0] if str(e).strip() else repr(e))}")
        for hint in _db_hints(str(e)):
            print(f"     -> {hint}")
    print("\nReady." if ok else "\nFix the FAIL lines above, then run doctor again.")
    return 0 if ok else 1


def cmd_make_user(args) -> int:
    from .services import users as users_svc

    with _db() as session:
        user = users_svc.create_user(session, None, args.name)
        session.commit()
        print(f"Created {args.name}.\nSign-in link (keep it private):\n{get_settings().public_url}/#t={user.token}")
    return 0


def cmd_link(args) -> int:
    from sqlalchemy import func, select

    from .models import User
    from .services import users as users_svc

    with _db() as session:
        user = session.scalars(select(User).where(func.lower(User.name) == args.name.strip().lower()).order_by(User.id)).first()
        if user is None:
            user = users_svc.create_user(session, None, args.name)
        else:
            users_svc.rotate_token(session, user)  # tokens are stored hashed: an existing user gets a fresh link
        session.commit()
        print(f"{get_settings().public_url}/#t={user.token}")
    return 0


def cmd_status(_args) -> int:
    from sqlalchemy import func, select

    from .models import Document, Event, Item, Job, User

    s = get_settings()
    with _db() as session:
        count = lambda model, *where: session.scalar(select(func.count()).select_from(model).where(*where)) or 0
        print(f"users {count(User)} | items {count(Item)} | documents {count(Document)} | feedback events {count(Event)}")
        print("jobs  " + " | ".join(f"{st} {count(Job, Job.status == st)}" for st in ("queued", "running", "done", "failed")))
        failed = list(session.scalars(select(Job).where(Job.status == "failed").order_by(Job.id.desc()).limit(3)))
        for j in failed:
            print(f"  failed job {j.id}: {(j.error or '')[:110]}")
        print(f"asr {s.asr_engine} ({'groq whisper' if s.asr_engine != 'local' and s.groq_api_key else 'local ' + s.whisper_model}) | ocr {s.ocr_langs} | llm {s.groq_model}")
        print(f"sign-up {'invite code' if s.invite_code else 'open' if s.open_signup else 'closed'} | public url {s.public_url}")
    return 0


def cmd_reembed(args) -> int:
    """Recompute every item's vector with the current EMBED_MODEL. Needed after switching models."""
    from sqlalchemy import select

    from .models import Item
    from .services import embeddings as emb

    with _db() as session:
        items = list(session.scalars(select(Item)))
        done = 0
        for i in range(0, len(items), 32):
            batch = items[i:i + 32]
            for it, vec in zip(batch, emb.embed_texts([emb.item_text(x) for x in batch])):
                it.embedding = vec
            session.commit()
            done += len(batch)
            print(f"  {done}/{len(items)}", end="\r")
        print(f"re-embedded {done} items with {get_settings().embed_model}")
    return 0


def cmd_recs_eval(args) -> int:
    """How well does the taste model predict what this user goes on to like? (replays their history)"""
    from sqlalchemy import select

    from .evalkit import recs_eval
    from .models import Event, Item, User
    from .services import query as q

    with _db() as session:
        user = session.scalar(select(User).where(User.name.ilike(args.name)))
        if user is None:
            print(f"No user named {args.name}")
            return 1
        items = {i.id: dict(q._taste_dict(i), created_at=i.created_at) for i in q.user_items(session, user)}
        events = [(e.action, e.item_id, e.created_at) for e in q.user_events(session, user) if e.item_id]
        print(recs_eval.report(recs_eval.evaluate(items, events, k=args.k)))
    return 0


def cmd_label(args) -> int:
    """Check the model's draft answers for the eval cases and mark them labelled."""
    from .evalkit import label
    from .evalkit.runner import CASES_DIR

    stats = label.run(CASES_DIR, relabel=args.relabel)
    print(f"labelled {stats['labelled']}, skipped {stats['skipped']}, left {stats['left']}. Now run:  .\\rila eval")
    return 0


def cmd_live_watch(args) -> int:
    """Create, list, remove or run the standing searches that keep the corpus current."""
    from .live import discover as discovery
    from .models import SeenVideo, Watch, utcnow
    from .services import worker as worker_svc
    from sqlalchemy import func, select

    with _db() as session:
        if args.action == "add":
            if not args.query:
                print("Give a query: live-watch add \"metro delay\" --place Bengaluru")
                return 1
            w = Watch(query=args.query.strip(), place=args.place, every_minutes=args.every,
                      max_per_run=args.max_per_run)
            session.add(w)
            session.commit()
            print(f"Watch {w.id}: {discovery.query_for(w)!r} every {w.every_minutes}m, up to {w.max_per_run} videos a run.")
            return 0
        if args.action == "list":
            now = utcnow()
            rows = list(session.scalars(select(Watch).order_by(Watch.id)))
            if not rows:
                print("No watches. Add one: live-watch add \"traffic\" --place Bengaluru")
                return 0
            seen = dict(session.execute(select(SeenVideo.watch_id, func.count()).group_by(SeenVideo.watch_id)).all())
            print(f"{'id':<4}{'query':<34}{'every':<8}{'last run':<21}{'found':<7}{'seen':<6}due")
            for w in rows:
                last = w.last_run_at.strftime("%Y-%m-%d %H:%M") if w.last_run_at else "never"
                print(f"{w.id:<4}{discovery.query_for(w)[:32]:<34}{str(w.every_minutes)+'m':<8}{last:<21}"
                      f"{w.last_found:<7}{seen.get(w.id, 0):<6}{'yes' if w.due(now) else 'no'}")
            return 0
        if args.action == "remove":
            w = session.get(Watch, int(args.query or 0))
            if w is None:
                print("No such watch. See: live-watch list")
                return 1
            session.delete(w)
            session.commit()
            print(f"Removed watch {args.query}.")
            return 0
        if args.action == "run":
            n = worker_svc.run_due_watches(session)
            print(f"Queued {n} video(s). Watch progress with: status")
            return 0
    print("Unknown action. Use: add | list | remove | run")
    return 1


def cmd_live_discover(args) -> int:
    """Search for candidate videos and optionally queue them, without creating a standing watch."""
    from .api import CORPUS_USER_NAME
    from .live import discover as discovery
    from .models import User, utcnow
    from .services import users as users_svc
    from .services.worker import enqueue
    from sqlalchemy import select

    with _db() as session:
        now = utcnow()
        try:
            found = discovery.discover(session, args.query, now, limit=args.limit, max_age_hours=args.max_age)
        except discovery.SearchUnavailable as e:
            print(f"Search is unavailable, so nothing was queued: {e}")
            print("Nothing is wrong with the database or the queue. You can still add clips directly:")
            print('  .\\cloud.ps1 add "https://www.youtube.com/watch?v=..."')
            return 2
        if not found:
            print("Search worked, but nothing new matched: everything it returned has been seen before,")
            print("or nothing was posted in the window. Try a wider --max-age or a different query.")
            return 0
        print(f"{len(found)} new candidate(s):")
        for c in found:
            when = c.published_at.strftime("%Y-%m-%d") if c.published_at else "unknown date"
            print(f"  {c.url}\n    {c.title[:76]}  [{c.channel or 'unknown'} · {when}]")
        if not args.queue:
            print("\nAdd --queue to ingest these.")
            return 0
        user = session.scalars(select(User).where(User.name == CORPUS_USER_NAME).order_by(User.id)).first()
        if user is None:
            user = users_svc.create_user(session, None, CORPUS_USER_NAME)
            session.flush()
        for c in found:
            discovery.record(session, c, None, queued=True)
            enqueue(session, user, c.url)
        session.commit()
        print(f"\nQueued {len(found)}. Progress: status")
    return 0


def cmd_live_add(args) -> int:
    """Queue video URLs into the public corpus directly, without going through search.

    Discovery is a convenience, not a dependency: the pipeline only ever needed a URL. When the search
    backend is down this is the way real material still gets in.
    """
    from .api import CORPUS_USER_NAME
    from .models import User
    from .services import users as users_svc
    from .services.worker import enqueue
    from sqlalchemy import select

    with _db() as session:
        user = session.scalars(select(User).where(User.name == CORPUS_USER_NAME).order_by(User.id)).first()
        if user is None:
            user = users_svc.create_user(session, None, CORPUS_USER_NAME)
            session.flush()
        queued = 0
        for url in args.urls:
            url = url.strip()
            if not url.startswith("http"):
                print(f"  skipped (not a link): {url[:80]}")
                continue
            job = enqueue(session, user, url)
            # enqueue de-duplicates against queued/running jobs, so say which happened.
            print(f"  job {job.id}: {url[:90]}")
            queued += 1
        session.commit()
    print(f"{queued} queued. A running worker picks them up within a couple of seconds.")
    return 0


def cmd_live_digest(args) -> int:
    """Print the briefing the way /api/digest returns it."""
    from .api import _live_trust
    from .live import digest as digest_mod
    from .models import utcnow

    with _db() as session:
        now = utcnow()
        out = digest_mod.digest(session, now, place=args.place, window_hours=args.hours,
                                trust=_live_trust(session, now))
        print(f"{out['searched_claims']} claims in the last {args.hours:g}h -> {out['findings_total']} findings\n")
        if not out["sections"]:
            print("Nothing corroborated yet. Ingest some video: live-discover \"traffic\" --queue")
            return 0
        for section in out["sections"]:
            print(f"== {section['label']} ({section['count']})")
            for f in section["findings"]:
                print(f"   [{f['status']}, {f['independent_sources']} src, conf {f['confidence']}] {f['claim']}")
                for c in f["citations"][:3]:
                    print(f"      - {c['deep_link']}  \"{(c['quote'] or '')[:70]}\"")
            print()
    return 0


def cmd_live_demo(args) -> int:
    """Seed the shared live corpus with labelled demo claims so /live can be tried immediately."""
    from sqlalchemy import func, select

    from .models import User, utcnow
    from .live import seed as live_seed

    with _db() as session:
        user = session.scalars(
            select(User).where(func.lower(User.name) == args.name.strip().lower()).order_by(User.id)
        ).first()
        if user is None:
            print(f"No user called {args.name!r}. Run: python -m app.cli link \"{args.name}\"")
            return 1
        n = live_seed.seed_live_demo(session, user, utcnow(), clear=args.clear)
        session.commit()
        if args.clear:
            print(f"Removed {-n} demo claims.")
        else:
            print(f"Added {n} demo claims. Open /live and ask: \"what is happening\" or \"waterlogged\".")
    return 0


def cmd_demo(args) -> int:
    from sqlalchemy import func, select

    from .models import User, utcnow
    from .services import demo as demo_svc

    with _db() as session:
        user = session.scalars(select(User).where(func.lower(User.name) == args.name.strip().lower()).order_by(User.id)).first()
        if user is None:
            print(f"No user called {args.name!r}. Run: python -m app.cli link \"{args.name}\"")
            return 1
        if args.clear:
            print(f"Removed {demo_svc.clear_demo(session, user)} demo items.")
            return 0
        n = demo_svc.seed_demo(session, user, utcnow())
        print(f"Added {n} demo items. Open the app: Places, Plan and You now have data. Remove with: demo \"{args.name}\" --clear" if n else "Demo data is already there.")
    return 0


def _ingest(source: str):
    from .services import ingest as ingest_svc
    from .sources import local
    from .sources.safeurl import validate_url

    if os.path.isfile(source):
        return local.ingest_file(source, os.path.basename(source))
    if source.startswith(("http://", "https://")):
        return ingest_svc.ingest(validate_url(source, get_settings().allowed_hosts))
    return local.ingest_text(source)


def cmd_read(args) -> int:
    from .services import extract as extract_svc
    from .services.ingest import IngestError
    from .sources.safeurl import UrlRejected

    try:
        ing = _ingest(args.source)
    except (IngestError, UrlRejected) as e:
        print(f"Could not read that: {e}")
        return 1
    doc = ing.document
    print(f"== Perceived ({doc.kind}, language {doc.language or 'unknown'}, {doc.duration or 0:.0f}s) ==")
    print(json.dumps(doc.meta, ensure_ascii=False))
    if ing.caption:
        print(f"[caption] {ing.caption[:500]}")
    print(ing.transcript or "(no speech or on-screen text)")
    if args.no_llm:
        return 0
    if not get_settings().groq_api_key:
        print("\nSet GROQ_API_KEY to also run extraction (or pass --no-llm).")
        return 1
    res = extract_svc.extract(ing.caption, ing.transcript, datetime.utcnow(), ing.posted_at)
    print(f"\n== Extracted ({len(res.items)} items, {len(res.signals)} signals, "
          f"{res.stats.get('ungrounded_dropped', 0)} dropped as ungrounded) ==")
    print(json.dumps([i.model_dump(exclude_none=True) for i in res.items], ensure_ascii=False, indent=2))
    return 0


def cmd_capture(args) -> int:
    from sqlalchemy import select

    from .evalkit.runner import CASES_DIR
    from .models import Document, Item

    with _db() as session:
        doc = session.get(Document, args.document_id)
        if doc is None:
            print("No such document.")
            return 1
        from .core.document import Segment, VideoDocument

        vd = VideoDocument(kind=doc.kind, segments=[Segment(**sg) for sg in doc.timeline])
        items = list(session.scalars(select(Item).where(Item.document_id == doc.id)))
        case = {
            "id": f"doc{doc.id}", "labeled": False, "language": doc.language, "source": doc.source_url,
            "now": doc.created_at.replace(microsecond=0).isoformat(), "caption": vd.caption,
            "transcript": vd.render_body(),
            "expected": {"items": [{"kind": i.kind, "venue": i.venue or i.title, "names": [n for n in (i.venue_en,) if n],
                                    "city": i.city} for i in items]},
        }
    os.makedirs(CASES_DIR, exist_ok=True)
    path = os.path.join(CASES_DIR, f"doc{args.document_id}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(case, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print(f"Wrote {path}\nWatch the video, correct 'expected' by hand, then set \"labeled\": true.")
    return 0


def cmd_batch(args) -> int:
    from .evalkit import batch, runner
    from .services.extract import _groq_json
    from .sources.safeurl import UrlRejected, validate_url

    if not get_settings().groq_api_key:
        print("Set GROQ_API_KEY first.")
        return 1
    with open(args.links, encoding="utf-8") as f:
        urls = batch.clean_links(f.read())
    good = []
    for u in urls:
        try:
            good.append(validate_url(u, get_settings().allowed_hosts))
        except UrlRejected as e:
            print(f"Skipping {u}: {e}")
    print(f"{len(good)} links. Each takes about a minute; you can stop and re-run, finished ones are skipped.")
    status = batch.run_batch(good, _ingest, runner.cached(_groq_json), runner.CASES_DIR, pause=args.pause, force=args.force)
    sheet = os.path.join(os.path.dirname(runner.CASES_DIR), "review.md")
    with open(sheet, "w", encoding="utf-8") as f:
        f.write(batch.review_sheet(runner.CASES_DIR))
    bad = {u: m for u, m in status.items() if m not in ("ok", "skipped")}
    print(f"\nDone: {sum(m == 'ok' for m in status.values())} new, {sum(m == 'skipped' for m in status.values())} skipped, {len(bad)} failed.")
    for u, m in bad.items():
        print(f"  FAILED {u}: {m}")
    print(f"Review sheet: {sheet}")
    return 0


def cmd_eval(args) -> int:
    from .evalkit import runner
    from .services.extract import _groq_json

    cases = runner.load_cases(args.cases or runner.CASES_DIR, include_synthetic=args.include_synthetic)
    if not cases:
        print("No labelled cases yet. Capture some with `capture`, label them, and run again.")
        return 1
    if not get_settings().groq_api_key:
        print("Set GROQ_API_KEY first: the evaluation calls the same model the app uses (answers are cached afterwards).")
        return 1
    llm = _groq_json if args.no_cache else runner.cached(_groq_json)
    result = runner.run(cases, llm)
    print(runner.report(result))
    if args.save:
        out_dir = os.path.join(os.path.dirname(runner.CASES_DIR), "runs")
        os.makedirs(out_dir, exist_ok=True)
        path = os.path.join(out_dir, result["when"].replace(":", "") + ".json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"\nSaved {path}")
    return 0


def main(argv=None) -> int:
    load_dotenv()
    p = argparse.ArgumentParser(prog="python -m app.cli", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    a = sub.add_parser("make-user")
    a.add_argument("name")
    a.set_defaults(fn=cmd_make_user)
    a = sub.add_parser("link")
    a.add_argument("name")
    a.set_defaults(fn=cmd_link)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    sub.add_parser("reembed").set_defaults(fn=cmd_reembed)
    a = sub.add_parser("label")
    a.add_argument("--relabel", action="store_true")
    a.set_defaults(fn=cmd_label)
    a = sub.add_parser("recs-eval")
    a.add_argument("name")
    a.add_argument("-k", type=int, default=5)
    a.set_defaults(fn=cmd_recs_eval)
    a = sub.add_parser("live-watch", help="standing searches that keep the corpus current")
    a.add_argument("action", choices=["add", "list", "remove", "run"])
    a.add_argument("query", nargs="?", help="the search text, or a watch id for remove")
    a.add_argument("--place")
    a.add_argument("--every", type=int, default=60, help="minutes between runs")
    a.add_argument("--max-per-run", dest="max_per_run", type=int, default=5)
    a.set_defaults(fn=cmd_live_watch)
    a = sub.add_parser("live-discover", help="search for candidate videos right now")
    a.add_argument("query")
    a.add_argument("--limit", type=int, default=10)
    a.add_argument("--max-age", dest="max_age", type=float, default=24.0, help="hours")
    a.add_argument("--queue", action="store_true", help="ingest what was found")
    a.set_defaults(fn=cmd_live_discover)
    a = sub.add_parser("live-add", help="queue video URLs directly, bypassing search")
    a.add_argument("urls", nargs="+")
    a.set_defaults(fn=cmd_live_add)
    a = sub.add_parser("live-digest", help="print the briefing")
    a.add_argument("--place")
    a.add_argument("--hours", type=float, default=24.0)
    a.set_defaults(fn=cmd_live_digest)
    a = sub.add_parser("live-demo")
    a.add_argument("name")
    a.add_argument("--clear", action="store_true")
    a.set_defaults(fn=cmd_live_demo)
    a = sub.add_parser("demo")
    a.add_argument("name")
    a.add_argument("--clear", action="store_true")
    a.set_defaults(fn=cmd_demo)
    a = sub.add_parser("read")
    a.add_argument("source", help="a video link, a path to a video/audio/image file, or some text")
    a.add_argument("--no-llm", action="store_true", help="only show what was seen and heard")
    a.set_defaults(fn=cmd_read)
    a = sub.add_parser("capture")
    a.add_argument("document_id", type=int)
    a.set_defaults(fn=cmd_capture)
    a = sub.add_parser("batch")
    a.add_argument("links", help="text file with one video link per line")
    a.add_argument("--pause", type=float, default=3.0, help="seconds between links (be gentle with YouTube)")
    a.add_argument("--force", action="store_true", help="redo links that already have a case")
    a.set_defaults(fn=cmd_batch)
    a = sub.add_parser("eval")
    a.add_argument("--cases")
    a.add_argument("--include-synthetic", action="store_true")
    a.add_argument("--no-cache", action="store_true")
    a.add_argument("--save", action="store_true", help="write the result to eval/runs/")
    a.set_defaults(fn=cmd_eval)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
