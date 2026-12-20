from datetime import datetime, timedelta

from app.live.ask import ask, item_to_claim, recent_items, whats_happening
from app.models import Item

NOW = datetime(2026, 12, 19, 16, 0)


def add(session, user, title, creator, hours_ago=1.0, area="Indiranagar", grounded=True, summary=None):
    it = Item(user_id=user.id, kind="info", category="other", title=title, normalized=title.lower(),
              summary=summary or title, area=area, city="Bengaluru", source_url=f"https://youtu.be/{title[:6]}{creator}",
              creator=creator, created_at=NOW - timedelta(hours=hours_ago), evidence=title,
              evidence_source="speech", evidence_at=4.0, grounded=grounded, confidence=0.8)
    session.add(it)
    session.flush()
    return it


def test_item_to_claim_carries_the_proof(session, user):
    it = add(session, user, "water logging on 100 feet road", "newsguy")
    c = item_to_claim(it, 0.7)
    assert c.evidence_at == 4.0 and c.grounded and c.creator_score == 0.7 and c.place == "Indiranagar"


def test_recent_items_respects_the_window(session, user):
    add(session, user, "fresh thing happening now", "a", hours_ago=1)
    add(session, user, "old thing from last week", "b", hours_ago=200)
    session.commit()
    assert len(recent_items(session, NOW, window_hours=48)) == 1


def test_recent_items_filters_by_place(session, user):
    add(session, user, "protest at town hall", "a", area="Majestic")
    add(session, user, "protest at the park", "b", area="Indiranagar")
    session.commit()
    assert len(recent_items(session, NOW, place="Majestic")) == 1


def test_ask_returns_corroborated_findings_with_citations(session, user):
    add(session, user, "metro services stopped at Indiranagar station", "a", hours_ago=1)
    add(session, user, "metro services stopped at Indiranagar station", "b", hours_ago=2)
    session.commit()
    out = ask(session, "is the metro running", NOW)
    assert out["searched_claims"] == 2
    top = out["findings"][0]
    assert top["independent_sources"] == 2 and top["status"] in ("corroborated", "unconfirmed")
    assert top["citations"][0]["quote"] and top["citations"][0]["at_seconds"] == 4.0
    assert "unverified" in out["caveat"]


def test_ask_reports_an_empty_corpus_rather_than_silence(session, user):
    out = ask(session, "anything happening", NOW)
    assert out["findings"] == [] and out["searched_claims"] == 0


def test_min_confidence_filters(session, user):
    add(session, user, "rumour nobody else repeated", "a", hours_ago=40, grounded=False)
    session.commit()
    assert ask(session, "rumour", NOW, min_confidence=0.9)["findings"] == []
    assert ask(session, "rumour", NOW, min_confidence=0.0)["findings"]


def test_whats_happening_needs_no_question(session, user):
    add(session, user, "road closed near the flyover", "a")
    add(session, user, "road closed near the flyover", "b")
    session.commit()
    out = whats_happening(session, NOW, place="Indiranagar")
    assert out["findings"][0]["independent_sources"] == 2


def test_creator_trust_is_applied(session, user):
    add(session, user, "shop fire reported downtown", "trusted")
    session.commit()
    low = ask(session, "fire", NOW, trust={"trusted": 0.1})["findings"][0]["confidence"]
    high = ask(session, "fire", NOW, trust={"trusted": 0.9})["findings"][0]["confidence"]
    assert high > low


# ---- public HTTP surface -------------------------------------------------------------------

def _client():
    from fastapi.testclient import TestClient

    from app.api import create_app
    return TestClient(create_app())


def test_ask_endpoint_is_public_and_cites_sources(session, user):
    add(session, user, "bus stand flooded at Shivajinagar", "a", hours_ago=1)
    add(session, user, "bus stand flooded at Shivajinagar", "b", hours_ago=1)
    session.commit()
    r = _client().get("/api/ask", params={"q": "flooded"})  # no sign-in header on purpose
    assert r.status_code == 200
    body = r.json()
    assert body["findings"][0]["independent_sources"] == 2
    assert body["findings"][0]["citations"][0]["deep_link"].endswith("t=4")


def test_live_endpoint_is_public(session, user):
    add(session, user, "crowd building up at the stadium", "a")
    session.commit()
    r = _client().get("/api/live", params={"place": "Indiranagar"})
    assert r.status_code == 200 and r.json()["findings"]


def test_creator_trust_rewards_a_grounded_history(session, user):
    for i in range(6):
        add(session, user, f"claim number {i} about traffic", "reliable", grounded=True)
    for i in range(6):
        add(session, user, f"other claim number {i} about traffic", "sloppy", grounded=False)
    session.commit()
    from app.api import _live_trust
    trust = _live_trust(session, NOW)
    assert trust["reliable"] > 0.7 > trust["sloppy"]


def test_unknown_creator_is_neutral_not_punished(session, user):
    add(session, user, "one single claim from a new account", "newbie", grounded=True)
    session.commit()
    from app.api import _live_trust
    assert 0.4 < _live_trust(session, NOW)["newbie"] < 0.8  # smoothed towards neutral, not 1.0


def test_no_lexical_match_returns_nothing_but_says_what_was_searched(session, user):
    """A grounding service must not pad an answer with claims that do not match the question. The
    caller is told the corpus was non-empty so it can distinguish "quiet" from "no match"."""
    add(session, user, "bakery reopened on Commercial Street", "a")
    session.commit()
    out = ask(session, "earthquake", NOW)
    assert out["findings"] == [] and out["searched_claims"] == 1


def test_live_demo_seed_is_idempotent_and_clearable(session, user):
    from app.live.seed import DEMO_MARKER, seed_live_demo
    from app.models import Item
    from sqlalchemy import func, select

    assert seed_live_demo(session, user, NOW) == 10
    assert seed_live_demo(session, user, NOW) == 10  # re-seeding replaces, never duplicates
    session.commit()
    count = lambda: session.scalar(select(func.count()).select_from(Item).where(Item.source_url.like(f"{DEMO_MARKER}%")))
    assert count() == 10
    seed_live_demo(session, user, NOW, clear=True)
    session.commit()
    assert count() == 0


def test_demo_corpus_shows_every_confidence_state(session, user):
    """The seed exists to demonstrate the scoring, so it must actually produce all four labels."""
    from app.live.seed import seed_live_demo
    seed_live_demo(session, user, NOW)
    session.commit()
    labels = {f["status"] for f in whats_happening(session, NOW, window_hours=48)["findings"]}
    assert labels == {"corroborated", "unconfirmed", "disputed", "single source"}


def test_corroboration_survives_a_question_only_one_uploader_matches(session, user):
    """The bug the first version had: searching before clustering throws away the corroborating
    claims, so a three-source event is reported as single-source."""
    add(session, user, "Old Airport Road is waterlogged near the Domlur flyover", "a", hours_ago=0.5)
    add(session, user, "Old Airport Road waterlogged, traffic crawling past Domlur", "b", hours_ago=1)
    add(session, user, "waterlogging on Old Airport Road, avoid the Domlur side", "c", hours_ago=2)
    session.commit()
    out = ask(session, "traffic", NOW)  # only the middle claim contains the word "traffic"
    assert out["findings"][0]["independent_sources"] == 3
    assert out["findings"][0]["status"] == "corroborated"


def test_irrelevant_findings_are_still_excluded(session, user):
    add(session, user, "Old Airport Road waterlogged past Domlur", "a")
    add(session, user, "bakery reopened on Commercial Street", "b")
    session.commit()
    out = ask(session, "waterlogged", NOW)
    assert len(out["findings"]) == 1 and "waterlogged" in out["findings"][0]["claim"]


def test_public_submit_queues_under_a_shared_corpus_user(session, user, monkeypatch):
    from app.models import Job, User
    from sqlalchemy import select
    c = _client()
    r = c.post("/api/live/submit", json={"url": "https://www.youtube.com/shorts/abcdefghijk"})
    assert r.status_code == 202
    job = session.get(Job, r.json()["job_id"])
    owner = session.get(User, job.user_id)
    assert owner.name == "public corpus" and owner.id != user.id  # not anyone's private map
    assert session.scalars(select(Job)).all()


def test_public_submit_rejects_hosts_outside_the_allow_list(session):
    r = _client().post("/api/live/submit", json={"url": "http://169.254.169.254/latest/meta-data/"})
    assert r.status_code == 422  # the SSRF guard applies to anonymous callers too


def test_public_job_status_leaks_nothing_but_progress(session, user):
    c = _client()
    jid = c.post("/api/live/submit", json={"url": "https://www.youtube.com/shorts/abcdefghijk"}).json()["job_id"]
    body = c.get(f"/api/live/job/{jid}").json()
    assert set(body) == {"id", "status", "error", "items"}
    assert c.get("/api/live/job/999999").status_code == 404
