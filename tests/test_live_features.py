"""Discovery, topics, feedback-driven creator trust, digest and watches."""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.live import discover as discovery
from app.live import feedback as fb
from app.live import topics
from app.live.digest import URGENCY, digest, weight
from app.live.seed import seed_live_demo
from app.models import ClaimFeedback, Item, SeenVideo, Watch

NOW = datetime(2026, 12, 19, 16, 0)


def add(session, user, title, creator, hours_ago=1.0, area="Indiranagar", grounded=True):
    it = Item(user_id=user.id, kind="info", category="other", title=title, normalized=title.lower(),
              summary=title, area=area, city="Bengaluru", creator=creator,
              source_url=f"https://youtu.be/{abs(hash((title, creator))) % 10**8}",
              created_at=NOW - timedelta(hours=hours_ago), evidence=title, evidence_source="speech",
              evidence_at=5.0, grounded=grounded, confidence=0.8)
    session.add(it)
    session.flush()
    return it


# ---- topics ---------------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("Old Airport Road is waterlogged", "weather"),
    ("metro delayed at Indiranagar", "transport"),
    ("power cut in Jayanagar since morning", "utility"),
    ("crowds gathered outside Town Hall", "civic"),
    ("fire at the market", "hazard"),
    ("new bakery opened on Church Street", "event"),
    ("the sky is a nice colour", "other"),
])
def test_topic_classification(text, expected):
    assert topics.classify(text) == expected


def test_word_boundaries_stop_false_topics():
    """"match" must not fire inside "matches", "sale" not inside "wholesale"."""
    assert topics.classify("nothing matches here") == "other"
    assert topics.classify("wholesale prices rose") == "other"


def test_group_topic_is_the_majority_and_ignores_other():
    assert topics.classify_all(["metro delayed", "traffic jam", "unrelated words"]) == "transport"
    assert topics.classify_all(["nothing", "at all"]) == "other"


def test_half_life_is_topic_aware():
    assert topics.half_life("transport") < topics.half_life("event")


def test_topic_decay_is_applied_to_findings(session, user):
    """Traffic goes stale faster than a shop opening, so identical-age claims score differently."""
    from app.live.ask import whats_happening
    add(session, user, "metro delayed at Indiranagar station", "a", hours_ago=10)
    add(session, user, "new cafe opened on Church Street today", "b", hours_ago=10)
    session.commit()
    out = {f["topic"]: f["confidence"] for f in whats_happening(session, NOW, window_hours=48)["findings"]}
    assert out["transport"] < out["event"]


# ---- discovery ------------------------------------------------------------------------------

def cand(vid, title="clip", dur=45, hours_ago=2, channel="chan"):
    return discovery.Candidate(url=f"https://www.youtube.com/watch?v={vid}", video_id=vid, title=title,
                               channel=channel, duration=dur,
                               published_at=NOW - timedelta(hours=hours_ago))


def test_long_videos_are_skipped():
    kept = discovery.filter_candidates([cand("a", dur=45), cand("b", dur=3600)], NOW)
    assert [c.video_id for c in kept] == ["a"]


def test_unknown_upload_date_is_kept():
    """yt-dlp often omits the date for fresh uploads; dropping those discards the newest clips."""
    c = cand("x")
    c.published_at = None
    assert discovery.filter_candidates([c], NOW) == [c]


def test_old_videos_are_dropped():
    assert discovery.filter_candidates([cand("old", hours_ago=24 * 10)], NOW, max_age_hours=24) == []


def test_unseen_filters_by_url_and_video_id(session):
    session.add(SeenVideo(url="https://www.youtube.com/watch?v=a", video_id="a"))
    session.commit()
    out = discovery.unseen(session, [cand("a"), cand("b"), cand("b")])
    assert [c.video_id for c in out] == ["b"]  # 'a' known, duplicate 'b' collapsed


def test_query_for_folds_in_the_place():
    assert discovery.query_for(Watch(query="traffic", place="Bengaluru")) == "traffic Bengaluru"
    assert discovery.query_for(Watch(query="traffic", place=None)) == "traffic"


def test_run_watch_queues_up_to_the_cap_and_records_the_rest(session):
    w = Watch(query="traffic", place="Bengaluru", max_per_run=2)
    session.add(w)
    session.flush()
    queued = []
    found = discovery.run_watch(session, w, queued.append, NOW,
                                search_fn=lambda q, n: [cand(f"v{i}") for i in range(5)])
    session.commit()
    assert len(found) == 2 and len(queued) == 2
    assert session.query(SeenVideo).count() == 5     # the rest are remembered, not re-offered
    assert w.last_found == 2 and w.last_run_at == NOW
    # a second run finds nothing new
    assert discovery.run_watch(session, w, queued.append, NOW,
                               search_fn=lambda q, n: [cand(f"v{i}") for i in range(5)]) == []


def test_due_respects_the_interval():
    w = Watch(query="x", every_minutes=60, active=True)
    assert w.due(NOW)                                  # never run
    w.last_run_at = NOW - timedelta(minutes=30)
    assert not w.due(NOW)
    w.last_run_at = NOW - timedelta(minutes=61)
    assert w.due(NOW)
    w.active = False
    assert not w.due(NOW)


def test_search_failure_is_reported_not_silently_empty(monkeypatch):
    """A broken search must not look like "nobody filmed anything".

    Returning [] on failure made a dead backend indistinguishable from a quiet city, which sent the
    operator hunting for videos instead of fixing the client. The typed error carries the reason.
    """
    class Boom:
        def __enter__(self): raise RuntimeError("network down")
        def __exit__(self, *a): return False
    monkeypatch.setattr("yt_dlp.YoutubeDL", lambda *a, **k: Boom())
    with pytest.raises(discovery.SearchUnavailable) as e:
        discovery.search_youtube("anything")
    assert "network down" in str(e.value), "the cause has to survive into the message"


def test_watch_loop_survives_a_broken_search(session, monkeypatch):
    """The standing-watch loop must keep running even though search_youtube now raises."""
    from app.services import worker as worker_svc

    def boom(*a, **k):
        raise discovery.SearchUnavailable("NoSupportingHandlers: nothing to try")
    monkeypatch.setattr(discovery, "search_youtube", boom)
    discovery.add_watch(session, "flooding", place="Bengaluru") if hasattr(discovery, "add_watch") else None
    session.commit()
    assert worker_svc.run_due_watches(session) == 0  # survives, queues nothing


# ---- feedback and learned trust -------------------------------------------------------------

def test_feedback_is_one_vote_per_client_per_claim(session, user):
    it = add(session, user, "road closed at Hebbal", "a")
    session.commit()
    fb.record_feedback(session, it.id, "accurate", client="c1")
    fb.record_feedback(session, it.id, "wrong", client="c1")      # same client changes its mind
    fb.record_feedback(session, it.id, "accurate", client="c2")
    session.commit()
    assert session.query(ClaimFeedback).count() == 2
    assert fb.verdict_counts(session)[it.id] == {"accurate": 1, "wrong": 1, "unclear": 0}


def test_bad_verdict_and_missing_claim_are_rejected(session, user):
    it = add(session, user, "x y z", "a")
    session.commit()
    with pytest.raises(ValueError):
        fb.record_feedback(session, it.id, "nonsense")
    with pytest.raises(LookupError):
        fb.record_feedback(session, 999999, "accurate")


def test_verdicts_move_creator_score_and_dominate_once_numerous(session, user):
    good = [add(session, user, f"claim {i} about traffic jam", "truthful") for i in range(6)]
    bad = [add(session, user, f"other claim {i} about traffic", "liar") for i in range(6)]
    session.commit()
    base = fb.creator_scores(session, NOW)
    assert abs(base["truthful"] - base["liar"]) < 0.01  # identical history, identical score
    for n, it in enumerate(good):
        fb.record_feedback(session, it.id, "accurate", client=f"c{n}")
    for n, it in enumerate(bad):
        fb.record_feedback(session, it.id, "wrong", client=f"c{n}")
    session.commit()
    after = fb.creator_scores(session, NOW)
    assert after["truthful"] > 0.65 > 0.35 > after["liar"]


def test_unclear_is_not_a_vote(session, user):
    it = add(session, user, "ambiguous thing happening", "a")
    session.commit()
    fb.record_feedback(session, it.id, "unclear", client="c1")
    session.commit()
    assert fb.verdict_rate(session, NOW).get("a", (0, 0))[1] == 0


def test_old_verdicts_fall_out_of_the_window(session, user):
    it = add(session, user, "something from long ago", "a")
    session.commit()
    fb.record_feedback(session, it.id, "wrong", client="c1",
                       now=NOW - timedelta(days=fb.VERDICT_WINDOW_DAYS + 5))
    session.commit()
    assert fb.verdict_rate(session, NOW) == {}


def test_learned_trust_changes_confidence(session, user):
    from app.live.ask import whats_happening
    it = add(session, user, "shop fire reported near the market", "a")
    session.commit()
    before = whats_happening(session, NOW, trust=fb.creator_scores(session, NOW))["findings"][0]["confidence"]
    for n in range(8):
        other = add(session, user, f"unrelated claim {n} by same creator", "a")
        fb.record_feedback(session, other.id, "wrong", client=f"c{n}")
    session.commit()
    after = whats_happening(session, NOW, trust=fb.creator_scores(session, NOW))["findings"]
    fire = [f for f in after if "fire" in f["claim"]][0]["confidence"]
    assert fire < before


# ---- digest ---------------------------------------------------------------------------------

def test_digest_groups_by_topic_and_orders_by_urgency(session, user):
    seed_live_demo(session, user, NOW)
    session.commit()
    out = digest(session, NOW, window_hours=48)
    labels = [s["topic"] for s in out["sections"]]
    assert "weather" in labels and "transport" in labels
    assert out["headline"] is not None
    weights = [s["weight"] for s in out["sections"]]
    assert weights == sorted(weights, reverse=True)  # heaviest section first
    assert out["headline"]["claim"] == out["sections"][0]["findings"][0]["claim"]


def test_urgency_lifts_a_hazard_above_an_event_at_equal_confidence(session, user):
    add(session, user, "fire at the market building", "a", hours_ago=1)
    add(session, user, "fire at the market building", "b", hours_ago=1)
    add(session, user, "new cafe opened on Church Street", "c", hours_ago=1)
    add(session, user, "new cafe opened on Church Street", "d", hours_ago=1)
    session.commit()
    out = digest(session, NOW, window_hours=48, min_confidence=0.0)
    assert out["sections"][0]["topic"] == "hazard"
    assert URGENCY["hazard"] > URGENCY["event"]


def test_digest_excludes_weak_findings_by_default(session, user):
    add(session, user, "rumour nobody repeated", "a", hours_ago=40, grounded=False)
    session.commit()
    assert digest(session, NOW, window_hours=48)["sections"] == []
    assert digest(session, NOW, window_hours=48, min_confidence=0.0)["sections"]


# ---- HTTP surface ---------------------------------------------------------------------------

def test_digest_endpoint(session, user):
    seed_live_demo(session, user, NOW)
    session.commit()
    body = TestClient(create_app()).get("/api/digest", params={"hours": 48}).json()
    assert body["sections"] and body["headline"]["citations"]


def test_feedback_endpoint_records_and_returns_counts(session, user):
    it = add(session, user, "tree down on the road", "a")
    session.commit()
    c = TestClient(create_app())
    r = c.post("/api/live/feedback", json={"claim_id": it.id, "verdict": "accurate"})
    assert r.status_code == 201 and r.json()["counts"]["accurate"] == 1
    assert c.post("/api/live/feedback", json={"claim_id": it.id, "verdict": "nope"}).status_code == 422
    assert c.post("/api/live/feedback", json={"claim_id": 999999, "verdict": "accurate"}).status_code == 404


def test_creators_endpoint_is_inspectable(session, user):
    add(session, user, "a claim from someone", "a", grounded=True)
    session.commit()
    rows = TestClient(create_app()).get("/api/live/creators").json()["creators"]
    assert rows and set(rows[0]) == {"creator", "score", "claims", "grounded",
                                     "verdicts_accurate", "verdicts_decided"}


def test_watch_writes_need_the_admin_token(session, monkeypatch):
    c = TestClient(create_app())
    assert c.post("/api/watches", json={"query": "traffic"}).status_code == 503  # no token configured
    monkeypatch.setenv("METRICS_TOKEN", "s3cret")
    assert c.post("/api/watches", json={"query": "traffic"}).status_code == 401
    r = c.post("/api/watches", json={"query": "traffic", "place": "Bengaluru"},
               headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 201
    assert c.get("/api/watches").json()["watches"][0]["query"] == "traffic"   # reads stay public
    wid = r.json()["id"]
    assert c.delete(f"/api/watches/{wid}", headers={"Authorization": "Bearer s3cret"}).status_code == 200


def test_run_due_watches_queues_through_the_job_table(session, monkeypatch):
    from app.models import Job
    from app.services import worker as worker_svc
    session.add(Watch(query="traffic", place="Bengaluru", max_per_run=2))
    session.commit()
    monkeypatch.setattr(discovery, "search_youtube", lambda q, n: [cand(f"w{i}") for i in range(3)])
    assert worker_svc.run_due_watches(session, NOW) == 2
    assert session.query(Job).count() == 2
    assert worker_svc.run_due_watches(session, NOW) == 0   # not due again


def test_serving_only_instance_refuses_submissions_rather_than_queueing_them(session, monkeypatch):
    """On a host with no worker, accepting a link would queue it forever with no sign to the user."""
    from app.models import Job
    monkeypatch.setenv("INGEST_ENABLED", "0")
    c = TestClient(create_app())
    r = c.post("/api/live/submit", json={"url": "https://www.youtube.com/shorts/abcdefghijk"})
    assert r.status_code == 503 and "does not process video" in r.json()["detail"]
    assert session.query(Job).count() == 0
    assert c.get("/api/live/status").json()["ingest_enabled"] is False


def test_status_reports_what_the_instance_can_do(session, user):
    body = TestClient(create_app()).get("/api/live/status").json()
    assert body["ingest_enabled"] is True
    assert set(body) == {"ingest_enabled", "discovery_enabled", "worker_seen_seconds_ago", "queued"}


def test_search_tries_the_results_url_before_the_search_prefix(monkeypatch):
    """Regression: `ytsearchdate10:...` reached the networking layer as an unsupported URL scheme.

    That happens when no search extractor matches the pseudo-URL. A real results URL matches an ordinary
    https extractor, so it is tried first; the prefix stays as a documented fallback.
    """
    seen: list[str] = []

    class Fake:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def extract_info(self, target, download=False):
            seen.append(target)
            if target.startswith("http"):
                raise RuntimeError("results page blocked")
            return {"entries": [{"id": "abc123", "title": "t", "channel": "c"}]}

    monkeypatch.setattr("yt_dlp.YoutubeDL", lambda *a, **k: Fake())
    got = discovery.search_youtube("flooding", limit=3)

    assert seen[0].startswith("https://www.youtube.com/results?"), "the https route goes first"
    assert "search_query=flooding" in seen[0]
    assert seen[1] == "ytsearchdate3:flooding", "the prefix is the fallback, not the primary"
    assert [c.video_id for c in got] == ["abc123"], "the fallback's results are still used"


def test_search_reports_every_route_it_tried(monkeypatch):
    class Fake:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def extract_info(self, target, download=False):
            raise RuntimeError("no network")

    monkeypatch.setattr("yt_dlp.YoutubeDL", lambda *a, **k: Fake())
    with pytest.raises(discovery.SearchUnavailable) as e:
        discovery.search_youtube("anything")
    msg = str(e.value)
    assert "youtube.com/results" in msg and "ytsearchdate" in msg, "both failures have to be reported"
