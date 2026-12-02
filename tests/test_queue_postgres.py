"""Needs a real Postgres: TEST_DATABASE_URL=postgresql://... (uses its own schema, rila_queue_test, and removes it afterwards).

Proves what SQLite cannot: many workers polling at once never take the same job (FOR UPDATE SKIP LOCKED)."""
import os
import threading
from datetime import timedelta

import pytest

URL = os.environ.get("TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL.startswith("postgres"), reason="TEST_DATABASE_URL not set")

from app import db as dbmod  # noqa: E402
from app.models import Job, User, utcnow  # noqa: E402
from app.services import worker  # noqa: E402


@pytest.fixture()
def pg():
    """Own schema, so the other Postgres tests (which migrate the real tables) are not disturbed."""
    from sqlalchemy import create_engine, text

    base = dbmod.normalize_url(URL)
    admin = create_engine(base)
    with admin.begin() as c:
        c.execute(text("drop schema if exists rila_queue_test cascade"))
        c.execute(text("create schema rila_queue_test"))
    engine = create_engine(base, connect_args={"options": "-c search_path=rila_queue_test"})
    dbmod.Base.metadata.create_all(engine, tables=[User.__table__, Job.__table__])
    old = dbmod.SessionLocal.kw.get("bind")
    dbmod.SessionLocal.configure(bind=engine)
    yield
    dbmod.SessionLocal.configure(bind=old)
    engine.dispose()
    with admin.begin() as c:
        c.execute(text("drop schema if exists rila_queue_test cascade"))
    admin.dispose()


def test_many_workers_never_take_the_same_job(pg):
    with dbmod.SessionLocal() as s:
        u = User(token_hash="t", name="a")
        s.add(u)
        s.flush()
        for i in range(60):
            worker.enqueue(s, u, f"https://youtu.be/{i}")
        s.commit()
    taken, errors = [], []

    def run(name):
        try:
            with dbmod.SessionLocal() as s:
                while (job := worker.claim_next(s, name)) is not None:
                    taken.append(job.id)
        except Exception as e:  # pragma: no cover
            errors.append(e)

    threads = [threading.Thread(target=run, args=(f"w{i}",)) for i in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and len(taken) == 60 and len(set(taken)) == 60


def test_reaper_and_stats_work_on_postgres(pg):
    with dbmod.SessionLocal() as s:
        u = User(token_hash="t", name="a")
        s.add(u)
        s.flush()
        worker.enqueue(s, u, "https://youtu.be/a")
        s.commit()
        now = utcnow()
        job = worker.claim_next(s, "w1", now)
        assert worker.reap_stale(s, now + timedelta(seconds=30), 120) == []
        worker.reap_stale(s, now + timedelta(seconds=300), 120)
        s.refresh(job)
        assert job.status == "queued"
        assert worker.queue_stats(s, now)["by_status"]["queued"] == 1
