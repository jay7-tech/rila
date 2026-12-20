from datetime import datetime, timedelta

from app.live.corroborate import (Claim, cluster, corroborate, same_claim, score)

NOW = datetime(2026, 12, 19, 16, 0)


def mk(i, text, creator, hours_ago=1.0, grounded=True, source="speech", place=None, emb=None, score_=0.5):
    return Claim(claim_id=i, text=text, source_url=f"https://youtu.be/v{i}",
                 observed_at=NOW - timedelta(hours=hours_ago), creator=creator, place=place,
                 evidence=text, evidence_source=source, evidence_at=3.0, grounded=grounded,
                 embedding=emb, creator_score=score_)


def test_reupload_by_one_creator_is_not_corroboration():
    """The failure this whole module exists to prevent."""
    f = corroborate([mk(1, "road flooded at Ejipura", "a"), mk(2, "road flooded at Ejipura", "a"),
                     mk(3, "road flooded at Ejipura", "a")], NOW)[0]
    assert f.independent_sources == 1 and f.label == "single source"


def test_independent_sources_raise_confidence_with_diminishing_returns():
    def conf(n):
        claims = [mk(i, "metro line down near Majestic", f"c{i}") for i in range(n)]
        return corroborate(claims, NOW)[0].confidence

    one, two, three, five = conf(1), conf(2), conf(3), conf(5)
    assert one < two < three < five < 1.0
    assert (two - one) > (three - two) > (five - three)  # saturating, never certain from volume


def test_unknown_creators_are_not_merged_into_one_source():
    f = corroborate([mk(1, "bridge closed at Hebbal", None), mk(2, "bridge closed at Hebbal", None)], NOW)[0]
    assert f.independent_sources == 2  # distinct URLs, so distinct voices


def test_different_places_are_never_merged():
    a = mk(1, "metro delayed", "a", place="Indiranagar")
    b = mk(2, "metro delayed", "b", place="Majestic")
    assert not same_claim(a, b)
    assert len(corroborate([a, b], NOW)) == 2


def test_lexical_fallback_merges_paraphrases_without_embeddings():
    a = mk(1, "heavy flooding on Old Airport Road", "a")
    b = mk(2, "flooding on Old Airport Road traffic stopped", "b")
    assert same_claim(a, b)  # cosine threshold would wrongly reject this pair


def test_embeddings_take_priority_over_wording():
    a = mk(1, "the street is under water", "a", emb=[1.0, 0.0, 0.0])
    b = mk(2, "totally different words here", "b", emb=[0.98, 0.2, 0.0])
    assert same_claim(a, b)


def test_caption_only_evidence_is_worth_less_than_speech():
    spoken = corroborate([mk(1, "shop on fire at KR Market", "a", source="speech")], NOW)[0]
    caption = corroborate([mk(1, "shop on fire at KR Market", "a", source="caption")], NOW)[0]
    assert spoken.confidence > caption.confidence


def test_ungrounded_claims_are_worth_less():
    ok = corroborate([mk(1, "tree fell on Church Street", "a", grounded=True)], NOW)[0]
    bad = corroborate([mk(1, "tree fell on Church Street", "a", grounded=False)], NOW)[0]
    assert ok.confidence > bad.confidence


def test_confidence_decays_with_age():
    fresh = corroborate([mk(1, "water logging at Silk Board", "a", hours_ago=0.5)], NOW)[0]
    stale = corroborate([mk(1, "water logging at Silk Board", "a", hours_ago=48)], NOW)[0]
    assert fresh.confidence > stale.confidence * 1.5


def test_disagreeing_numbers_mark_a_finding_disputed():
    f = corroborate([mk(1, "about 200 people gathered at Town Hall", "a"),
                     mk(2, "about 2000 people gathered at Town Hall", "b")], NOW)[0]
    assert f.disputed and f.label == "disputed"
    agree = corroborate([mk(3, "about 200 people gathered at Town Hall", "a"),
                         mk(4, "about 200 people gathered at Town Hall", "b")], NOW)[0]
    assert not agree.disputed and agree.confidence > f.confidence


def test_citations_carry_quote_timestamp_and_deep_link():
    f = corroborate([mk(1, "power cut in Jayanagar", "a")], NOW)[0]
    c = f.citations()[0]
    assert c["quote"] == "power cut in Jayanagar" and c["at_seconds"] == 3.0
    assert c["deep_link"].endswith("?t=3") and c["heard_in"] == "speech"


def test_findings_are_ordered_by_confidence():
    claims = [mk(1, "alpha event at Park", "a"), mk(2, "alpha event at Park", "b"),
              mk(9, "unrelated beta thing elsewhere entirely", "c")]
    out = corroborate(claims, NOW)
    assert out[0].independent_sources == 2 and out[0].confidence >= out[1].confidence


def test_breakdown_is_inspectable():
    f = corroborate([mk(1, "hailstorm in Whitefield", "a"), mk(2, "hailstorm in Whitefield", "b")], NOW)[0]
    assert set(f.breakdown) == {"independent_sources", "attestation", "support", "evidence_quality",
                                "recency", "age_hours", "creator_track_record", "numbers_disagree",
                                "topic", "half_life_hours"}
    assert f.breakdown["support"] == 0.75


def test_empty_input():
    assert corroborate([], NOW) == []


def test_paraphrases_of_one_incident_merge_without_embeddings():
    """The case the first lexical threshold got wrong: same flood, three different descriptions."""
    claims = [mk(1, "Old Airport Road is completely waterlogged near the Domlur flyover", "a"),
              mk(2, "Old Airport Road waterlogged, traffic crawling past Domlur", "b"),
              mk(3, "waterlogging on Old Airport Road, avoid Domlur side", "c")]
    out = corroborate(claims, NOW)
    assert len(out) == 1 and out[0].independent_sources == 3


def test_a_single_common_word_does_not_merge_unrelated_claims():
    a = mk(1, "traffic", "a")
    b = mk(2, "traffic is fine but the bakery on Church Street has shut down today", "b")
    assert not same_claim(a, b)


def test_two_word_claims_still_merge_when_identical():
    out = corroborate([mk(1, "hailstorm Whitefield", "a"), mk(2, "hailstorm Whitefield", "b")], NOW)
    assert len(out) == 1 and out[0].independent_sources == 2


def test_unrelated_events_stay_separate():
    claims = [mk(1, "Old Airport Road waterlogged near Domlur", "a"),
              mk(2, "Purple line metro delayed at Indiranagar with a huge crowd", "b")]
    assert len(corroborate(claims, NOW)) == 2


def test_label_reports_source_count_not_confidence():
    """A stale three-source finding is corroborated-but-old, never 'single source'."""
    old = corroborate([mk(1, "road flooded near Domlur bridge", "a", hours_ago=40),
                       mk(2, "road flooded near Domlur bridge", "b", hours_ago=41),
                       mk(3, "road flooded near Domlur bridge", "c", hours_ago=42)], NOW)[0]
    assert old.independent_sources == 3
    assert old.label != "single source"
    assert old.stale and old.age_hours >= 40


def test_one_source_is_always_labelled_single_source():
    fresh = corroborate([mk(1, "fire at the market hall", "a", hours_ago=0.1)], NOW)[0]
    assert fresh.independent_sources == 1 and fresh.label == "single source" and not fresh.stale


def test_fresh_multi_source_is_corroborated():
    f = corroborate([mk(1, "metro stopped at Indiranagar", "a", hours_ago=0.2),
                     mk(2, "metro stopped at Indiranagar", "b", hours_ago=0.3)], NOW)[0]
    assert f.label == "corroborated" and not f.stale


def test_age_does_not_downgrade_a_well_attested_finding():
    """Three uploaders filming the same flood are corroborated today and still corroborated tomorrow.

    Regression: confidence folds in recency, and the label used to read confidence, so the best-evidenced
    finding in the corpus displayed as "unconfirmed, 3 src" once it was a few hours old.
    """
    claims = [mk(i, "Old Airport Road is waterlogged near Domlur", f"u{i}") for i in range(3)]
    fresh = corroborate(claims, NOW)[0]
    assert fresh.label == "corroborated"

    old = corroborate(claims, NOW + timedelta(hours=18))[0]
    assert old.label == "corroborated", "age is reported by `stale`, not by downgrading the label"
    assert old.stale is True
    assert old.confidence < fresh.confidence, "confidence still decays; only the label is time-free"
    assert old.attestation == fresh.attestation
