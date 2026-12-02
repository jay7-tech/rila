import os
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

import app.db as dbmod
from app.api import create_app
from app.models import Job, utcnow
from app.services import worker
from app.services.ingest import Ingested

from conftest import NOW
from test_worker import ITEM, patch_pipeline


def _queue(session, user, url="https://youtu.be/a", **kw):
    j = worker.enqueue(session, user, url, **kw)
    session.commit()
    return j


def test_claim_records_owner_and_attempt(session, user):
    _queue(session, user)
    job = worker.claim_next(session, "w1", NOW)
    assert (job.status, job.locked_by, job.attempts, job.heartbeat_at) == ("running", "w1", 1, NOW)


def test_claim_waits_for_run_after(session, user):
    j = _queue(session, user)
    j.run_after = NOW + timedelta(seconds=60)
    session.commit()
    assert worker.claim_next(session, "w1", NOW) is None
    assert worker.claim_next(session, "w1", NOW + timedelta(seconds=61)).id == j.id


def test_same_link_is_not_queued_twice(session, user):
    a = _queue(session, user)
    b = _queue(session, user)
    assert a.id == b.id and len(session.scalars(select(Job)).all()) == 1
    worker.claim_next(session, "w1", NOW)  # running counts as active too
    assert _queue(session, user).id == a.id
    assert _queue(session, user, "https://youtu.be/other").id != a.id


def test_reaper_leaves_live_workers_jobs_alone(session, user):
    j = _queue(session, user)
    worker.claim_next(session, "w1", NOW)
    assert worker.reap_stale(session, NOW + timedelta(seconds=60), lease_seconds=120) == []
    assert session.get(Job, j.id).status == "running"  # a restarting worker must not steal it


def test_reaper_requeues_silent_job_with_backoff(session, user):
    j = _queue(session, user)
    worker.claim_next(session, "w1", NOW)
    later = NOW + timedelta(seconds=300)
    assert worker.reap_stale(session, later, lease_seconds=120) == []
    session.refresh(j)
    assert j.status == "queued" and j.locked_by is None and j.run_after == later + timedelta(seconds=30)


def test_reaper_fails_job_out_of_attempts(session, user):
    j = _queue(session, user)
    j.max_attempts = 1
    session.commit()
    worker.claim_next(session, "w1", NOW)
    failed = worker.reap_stale(session, NOW + timedelta(seconds=300), lease_seconds=120)
    assert [f.id for f in failed] == [j.id] and session.get(Job, j.id).status == "failed"


def test_heartbeat_keeps_job_alive(session, user):
    j = _queue(session, user)
    worker.claim_next(session, "w1", NOW)
    assert worker.touch(j.id, "w1", NOW + timedelta(seconds=100)) is True
    assert worker.touch(j.id, "someone-else", NOW) is False
    assert worker.reap_stale(session, NOW + timedelta(seconds=200), lease_seconds=120) == []
    assert session.get(Job, j.id).status == "running"


def test_outage_is_retried_then_succeeds(session, user, monkeypatch):
    calls = {"n": 0}

    def flaky(url):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("groq down")
        return Ingested("c", "t", "@x", None)

    patch_pipeline(monkeypatch, flaky, [ITEM])
    j = _queue(session, user)
    job = worker.claim_next(session, "w1", NOW)
    assert worker.run_job(session, job, NOW)["retry"] is True
    session.refresh(j)
    assert j.status == "queued" and j.run_after == NOW + timedelta(seconds=30) and j.attempts == 1
    job = worker.claim_next(session, "w1", NOW + timedelta(seconds=31))
    worker.run_job(session, job, NOW + timedelta(seconds=31))
    assert session.get(Job, j.id).status == "done" and job.attempts == 2


def test_upload_survives_a_retry_and_is_deleted_at_the_end(session, user, monkeypatch, tmp_path):
    f = tmp_path / "clip.mp4"
    f.write_bytes(b"x")
    monkeypatch.setattr(worker.local_src, "ingest_file", lambda path, name="": (_ for _ in ()).throw(RuntimeError("boom")))
    patch_pipeline(monkeypatch, lambda url: None)
    j = worker.enqueue(session, user, "file:clip.mp4", kind="file", payload=str(f))
    j.max_attempts = 2
    session.commit()
    worker.run_job(session, worker.claim_next(session, "w1", NOW), NOW)
    assert os.path.exists(f) and session.get(Job, j.id).status == "queued"
    worker.run_job(session, worker.claim_next(session, "w1", NOW + timedelta(seconds=31)), NOW)
    assert session.get(Job, j.id).status == "failed" and not os.path.exists(f)


def test_backoff_grows_and_caps():
    assert [worker.backoff_seconds(n) for n in (1, 2, 3, 4, 9)] == [30, 120, 480, 900, 900]


def test_queue_stats(session, user):
    _queue(session, user, "https://youtu.be/a")
    b = _queue(session, user, "https://youtu.be/b")
    worker.claim_next(session, "w1", NOW)
    st = worker.queue_stats(session, utcnow() + timedelta(seconds=10))
    assert st["by_status"]["queued"] == 1 and st["by_status"]["running"] == 1 and st["oldest_queued_seconds"] > 0
    assert b.id


def test_metrics_endpoint(session, user, monkeypatch):
    _queue(session, user)
    client = TestClient(create_app())
    body = client.get("/api/metrics").text
    assert 'rila_jobs{status="queued"} 1' in body and "rila_users 1" in body
    monkeypatch.setenv("METRICS_TOKEN", "s3cret")
    assert client.get("/api/metrics").status_code == 401
    assert client.get("/api/metrics", headers={"Authorization": "Bearer s3cret"}).status_code == 200
