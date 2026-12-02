"""Latency of /api/near and /api/search, and the average job time from /api/metrics.

Two ways to run it:

  In-process (no server needed; SQLite; fine for a quick number):
      python scripts/bench.py --inprocess --items 0 --items 5000 --save docs/bench.json

  Against a running stack (the real thing: Docker, Postgres + PostGIS + pgvector, real embeddings):
      python scripts/bench.py --url http://localhost:8000 --token <your sign-in token> --save docs/bench.json

Each endpoint gets one warm-up call (reported as "first call"), then --calls timed calls (default 100).
p50/p95 use the nearest-rank method. Nothing here is estimated: a value that cannot be measured is null.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import random
import re
import statistics
import sys
import tempfile
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

CENTRE = (12.9716, 77.6412)  # Indiranagar, the demo data's centre
QUERIES = ["biryani", "coffee", "meghana foods", "comedy night", "dosa", "book sale", "cheap food", "walk", "pitcher", "ice cream"]


def percentile(values, p):
    """Nearest-rank percentile."""
    s = sorted(values)
    return s[max(0, math.ceil(p / 100 * len(s)) - 1)]


def summarize(ms, first_ms, count_hint):
    return {
        "calls": len(ms), "first_call_ms": round(first_ms, 2), "p50_ms": round(percentile(ms, 50), 2),
        "p95_ms": round(percentile(ms, 95), 2), "mean_ms": round(statistics.mean(ms), 2),
        "min_ms": round(min(ms), 2), "max_ms": round(max(ms), 2), "results_per_call": count_hint,
    }


def timed(fn, calls):
    t0 = time.perf_counter()
    first = fn(0)
    first_ms = (time.perf_counter() - t0) * 1000
    out = []
    for i in range(calls):
        t = time.perf_counter()
        fn(i)
        out.append((time.perf_counter() - t) * 1000)
    return out, first_ms, first


def seed_synthetic(session, user, n, now):
    """n extra items spread over ~15 km around the centre, so the numbers show how the endpoints scale."""
    from app.models import Item

    rng = random.Random(7)
    words = ["biryani", "coffee", "dosa", "burger", "pizza", "sale", "comedy", "walk", "bakery", "thali", "brew", "market"]
    cats = ["food", "food", "food", "attraction", "event", "store"]
    for i in range(n):
        a, b = rng.choice(words), rng.choice(words)
        title = f"{a.title()} {b} {i}"
        session.add(Item(
            user_id=user.id, kind=rng.choice(["place", "offer"]), category=rng.choice(cats), title=title,
            normalized=title.lower(), venue=f"{a.title()} House {i}", venue_en=f"{a.title()} House {i}", city="Bengaluru",
            summary=f"{a} and {b} spot", lat=CENTRE[0] + rng.uniform(-0.12, 0.12), lon=CENTRE[1] + rng.uniform(-0.12, 0.12),
            geo_status="confirmed", source_url=f"https://bench.local/{i}", creator=f"creator{i % 40}", confidence=0.8,
            grounded=True, evidence=title, evidence_source="speech", evidence_at=3.0, created_at=now,
        ))
    session.commit()


def parse_metrics(text):
    done = re.search(r'rila_jobs\{status="done"\} (\d+)', text)
    avg = re.search(r"rila_avg_job_seconds ([0-9.]+)", text)
    n = int(done.group(1)) if done else 0
    return {"jobs_done": n, "avg_job_seconds": float(avg.group(1)) if (avg and n) else None}


def run_endpoints(get, calls):
    def near(i):
        r = get("/api/near", {"lat": CENTRE[0], "lon": CENTRE[1], "radius": 3000, "limit": 20})
        return len(r.json().get("items", []))

    def search(i):
        r = get("/api/search", {"q": QUERIES[i % len(QUERIES)], "lat": CENTRE[0], "lon": CENTRE[1]})
        return len(r.json().get("items", []))

    out = {}
    for name, fn in (("/api/near", near), ("/api/search", search)):
        ms, first_ms, hint = timed(fn, calls)
        counts = [fn(i) for i in range(len(QUERIES))]
        out[name] = summarize(ms, first_ms, round(statistics.mean(counts), 1))
    return out


def env_info(mode, db):
    return {"when": datetime.now(timezone.utc).isoformat(timespec="seconds"), "mode": mode, "database": db,
            "python": platform.python_version(), "platform": platform.platform(), "cpus": os.cpu_count()}


def bench_inprocess(items, calls):
    tmp = tempfile.mkdtemp()
    os.environ["DATABASE_URL"] = f"sqlite:///{tmp}/bench.db"
    from fastapi.testclient import TestClient

    from app import db as dbmod
    from app.api import create_app
    from app.models import utcnow
    from app.services import demo as demo_svc
    from app.services import embeddings as emb
    from app.services import users as users_svc

    dbmod.init_db(os.environ["DATABASE_URL"])
    with dbmod.SessionLocal() as s:
        user = users_svc.create_user(s, None, "Bench")
        s.commit()
        token = user.token
        demo_svc.seed_demo(s, user, utcnow(), CENTRE)
        s.commit()
        if items:
            seed_synthetic(s, user, items, utcnow())
    from sqlalchemy import func, select

    from app.models import Item
    with dbmod.SessionLocal() as s:
        n_items = s.scalar(select(func.count()).select_from(Item))
    try:
        emb.embed_texts(["probe"])
        dense = True
    except Exception:
        dense = False
    client = TestClient(create_app())
    headers = {"X-Rilla-Token": token}
    result = run_endpoints(lambda path, params: client.get(path, params=params, headers=headers), calls)
    metrics = parse_metrics(client.get("/api/metrics").text)
    return {**env_info("in-process (FastAPI TestClient, no network)", "SQLite"), "items_in_database": n_items,
            "semantic_search_leg_used": dense, "endpoints": result, "metrics": metrics}


def bench_url(url, token, calls, metrics_token):
    import httpx

    client = httpx.Client(base_url=url.rstrip("/"), timeout=60)
    headers = {"X-Rilla-Token": token}
    me = client.get("/api/me", headers=headers)
    me.raise_for_status()
    result = run_endpoints(lambda path, params: client.get(path, params=params, headers=headers), calls)
    mh = {"Authorization": f"Bearer {metrics_token}"} if metrics_token else {}
    metrics = parse_metrics(client.get("/api/metrics", headers=mh).text)
    return {**env_info(f"HTTP to {url}", "server's (see docker compose)"), "items_in_database": me.json().get("saved"),
            "semantic_search_leg_used": None, "endpoints": result, "metrics": metrics}


def table(run):
    rows = [f"{run['mode']} | {run['database']} | items: {run['items_in_database']} | semantic leg: {run['semantic_search_leg_used']}"]
    rows.append(f"{'endpoint':<14}{'p50 ms':>9}{'p95 ms':>9}{'mean':>9}{'first':>9}{'results':>9}")
    for name, e in run["endpoints"].items():
        rows.append(f"{name:<14}{e['p50_ms']:>9}{e['p95_ms']:>9}{e['mean_ms']:>9}{e['first_call_ms']:>9}{e['results_per_call']:>9}")
    m = run["metrics"]
    rows.append(f"jobs done: {m['jobs_done']}   average job time: " + (f"{m['avg_job_seconds']:.1f} s" if m["avg_job_seconds"] is not None else "not measured (no finished jobs)"))
    return "\n".join(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--inprocess", action="store_true")
    ap.add_argument("--items", type=int, action="append", help="extra synthetic items (repeat for several sizes; 0 = demo data only)")
    ap.add_argument("--url")
    ap.add_argument("--token", default=os.environ.get("RILA_TOKEN", ""))
    ap.add_argument("--metrics-token", default=os.environ.get("METRICS_TOKEN", ""))
    ap.add_argument("--calls", type=int, default=100)
    ap.add_argument("--save", help="write the runs to this JSON file")
    args = ap.parse_args()
    runs = []
    if args.inprocess:
        for n in args.items or [0]:
            # a fresh interpreter state per size would be cleaner; the per-run temp database gives the same isolation
            runs.append(bench_inprocess(n, args.calls))
            print(table(runs[-1]) + "\n")
    elif args.url:
        if not args.token:
            ap.error("--token (or RILA_TOKEN) is required with --url")
        runs.append(bench_url(args.url, args.token, args.calls, args.metrics_token))
        print(table(runs[-1]))
    else:
        ap.error("choose --inprocess or --url")
    if args.save:
        os.makedirs(os.path.dirname(os.path.abspath(args.save)), exist_ok=True)
        with open(args.save, "w", encoding="utf-8") as f:
            json.dump({"runs": runs}, f, indent=2)
        print(f"saved {args.save}")


if __name__ == "__main__":
    main()
