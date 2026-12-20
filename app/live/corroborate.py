"""Turning many unreliable videos into one claim you can cite.

The problem
-----------
A single reel is not evidence. It can be staged, mislabelled, recycled from an older event, or simply
wrong. But short-form video is often hours ahead of news and blogs for things happening on the ground,
so throwing it away costs real information. The way out is not to trust any one clip: it is to ask how
many *independent* people are saying the same thing, and to show the user exactly what each of them said.

What counts as independent
--------------------------
Distinct uploaders, not distinct videos. One creator posting the same claim three times is one source,
and re-uploads are the single most common way a false claim looks corroborated. Confidence therefore
saturates in the number of independent creators: the second creator matters enormously, the fifth
barely moves it.

Everything here is plain Python over already-extracted claims, so it is testable without a GPU, a model
or a network.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..core.facts import numbers_in
from . import topics as topics_mod

# Two claims are the same claim above this cosine similarity. Deliberately strict: merging two different
# events is a worse failure than reporting them separately.
SIMILARITY = 0.78

# The lexical fallback used when embeddings are unavailable lives on a different scale from cosine, so
# it gets its own threshold. It is the overlap coefficient (shared / smaller set) rather than Jaccard:
# two people describing one event write descriptions of very different lengths, and Jaccard punishes
# the longer one for every extra detail it includes. Measured on real paraphrases of the same incident,
# Jaccard lands around 0.4 while overlap lands around 0.7.
LEXICAL_SIMILARITY = 0.55

# Overlap alone would merge a one-word claim ("traffic") into any longer claim containing that word, so
# a match also needs this many shared content words -- or all of them, when the shorter claim is itself
# shorter than this and so cannot supply three. A claim with only one content word never matches.
MIN_SHARED_TERMS = 3

# Dropped before comparing: they carry no information about *which* event is being described.
_STOP = frozenset("""the and for with that this they them then than from into onto over under near past
not but are was were has have had you your our its his her their there here when what which who whom
all any can cant come comes got get just like look more most now out some such take than too very
will would about after again against because been before being below between both during each few
further once only other same should some these those through until while""".split())

# Evidence is worth more when the words were spoken or shown in the video than when they were only in
# the uploader's caption, which costs nothing to write and is where most embellishment lives.
EVIDENCE_WEIGHT = {"speech": 1.0, "screen": 1.0, "multi": 0.95, "text": 0.9, "caption": 0.6}

# A claim about a live situation goes stale fast: "road flooded" is worthless tomorrow.
DEFAULT_HALF_LIFE_HOURS = 6.0
# Two uploaders with clear, verified spoken evidence reach ~0.68; two with unverified captions ~0.48.
# The bar sits between them, so "corroborated" means more than just "two people posted something".
ATTESTATION_CORROBORATED = 0.60


@dataclass
class Claim:
    """One assertion extracted from one video, with the proof that it was really said."""
    claim_id: int
    text: str
    source_url: str
    observed_at: datetime
    creator: str | None = None
    place: str | None = None
    lat: float | None = None
    lon: float | None = None
    evidence: str | None = None
    evidence_source: str | None = None       # speech | screen | caption | text | multi
    evidence_at: float | None = None         # seconds into the video
    grounded: bool = False                   # did the deterministic checker find the quote?
    embedding: list[float] | None = None
    creator_score: float = 0.5               # track record, 0..1

    @property
    def source_key(self) -> str:
        """Who is speaking. Falls back to the URL so an unknown creator is not merged with another."""
        return (self.creator or "").strip().lower() or f"url:{self.source_url}"


@dataclass
class Finding:
    """What several independent sources are saying, with everything needed to show your work."""
    text: str
    claims: list[Claim]
    confidence: float
    independent_sources: int
    first_seen: datetime
    last_seen: datetime
    breakdown: dict = field(default_factory=dict)
    disputed: bool = False
    place: str | None = None
    topic: str = "other"

    @property
    def label(self) -> str:
        """How many independent people said this, not how confident we are that it still holds.

        Source count is a fact; confidence also folds in age, evidence quality and track record. Deriving
        the label from confidence alone produced the contradiction "single source - 3 independent
        sources" on a finding whose claims had simply gone stale. Staleness is reported by `stale`.
        """
        if self.disputed:
            return "disputed"
        if self.independent_sources <= 1:
            return "single source"
        return "corroborated" if self.attestation >= ATTESTATION_CORROBORATED else "unconfirmed"

    @property
    def attestation(self) -> float:
        """Strength of evidence, with age excluded. See `score`."""
        return float(self.breakdown.get("attestation", self.confidence))

    @property
    def stale(self) -> bool:
        """Past its topic's half-life, so true-when-filmed may no longer be true now."""
        return self.breakdown.get("recency", 1.0) < 0.5

    @property
    def age_hours(self) -> float:
        return float(self.breakdown.get("age_hours", 0.0))

    def citations(self) -> list[dict]:
        """One entry per claim: the link, the timestamp, and the words that were actually said."""
        out = []
        for c in sorted(self.claims, key=lambda c: c.observed_at):
            out.append({
                "url": c.source_url,
                "creator": c.creator,
                "at_seconds": c.evidence_at,
                "deep_link": _deep_link(c.source_url, c.evidence_at),
                "quote": c.evidence,
                "heard_in": c.evidence_source,
                "observed_at": c.observed_at.isoformat(timespec="seconds"),
            })
        return out


def _deep_link(url: str, at: float | None) -> str:
    """A link that opens the video at the moment the claim was made, where the host supports it."""
    if at is None or not url:
        return url
    secs = max(0, int(at))
    if "youtu" in url:
        joiner = "&" if "?" in url else "?"
        return f"{url}{joiner}t={secs}"
    return url


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return 0.0 if na == 0 or nb == 0 else dot / (na * nb)


def _stem(word: str) -> str:
    """Crudest useful stemming: "waterlogged" and "waterlogging" must be the same term, or two people
    describing one flood never match. Not linguistics — just enough to survive English inflection."""
    for suffix in ("ing", "ed", "es", "s"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def _tokens(text: str) -> set[str]:
    words = "".join(ch.lower() if ch.isalnum() else " " for ch in text).split()
    return {_stem(w) for w in words if len(w) > 2 and w not in _STOP}


def overlap(a: set[str], b: set[str]) -> float:
    """Shared terms as a fraction of the smaller set."""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def similarity(a: Claim, b: Claim) -> tuple[float, str]:
    """(score, which scale it is on): "cosine" when both claims are embedded, else "lexical".

    The caller must compare against the matching threshold; the two scales are not interchangeable.

    Claims pinned to different named places are never merged however similar the wording: "metro
    delayed at Indiranagar" and "metro delayed at Majestic" are two facts, not one.
    """
    if a.place and b.place and a.place.strip().lower() != b.place.strip().lower():
        return 0.0, "place-mismatch"
    if a.embedding and b.embedding:
        return cosine(a.embedding, b.embedding), "cosine"
    ta, tb = _tokens(a.text), _tokens(b.text)
    smaller = min(len(ta), len(tb)) if ta and tb else 0
    if smaller < 2 or len(ta & tb) < min(MIN_SHARED_TERMS, smaller):
        return 0.0, "lexical"
    return overlap(ta, tb), "lexical"


def same_claim(a: Claim, b: Claim, threshold: float = SIMILARITY,
               lexical_threshold: float = LEXICAL_SIMILARITY) -> bool:
    score_, kind = similarity(a, b)
    if kind == "place-mismatch":
        return False
    return score_ >= (lexical_threshold if kind == "lexical" else threshold)


def cluster(claims: list[Claim], threshold: float = SIMILARITY,
            lexical_threshold: float = LEXICAL_SIMILARITY) -> list[list[Claim]]:
    """Single-link agglomerative grouping: a claim joins a group if it matches any member.

    Single-link is the right choice here because corroboration is transitive in practice — three people
    describing one event rarely use wording that is pairwise similar, but each matches the one before.
    """
    groups: list[list[Claim]] = []
    for claim in sorted(claims, key=lambda c: c.observed_at):
        for group in groups:
            if any(same_claim(claim, other, threshold, lexical_threshold) for other in group):
                group.append(claim)
                break
        else:
            groups.append([claim])
    return groups


def _numbers_disagree(claims: list[Claim]) -> bool:
    """Same claim, different numbers: '200 people' against '2000 people' is a dispute, not support."""
    sets = [numbers_in(c.text) for c in claims]
    sets = [s for s in sets if s]
    return any(a and b and not (a & b) for i, a in enumerate(sets) for b in sets[i + 1:])


def score(group: list[Claim], now: datetime, half_life_hours: float = DEFAULT_HALF_LIFE_HOURS) -> tuple[float, dict]:
    """Confidence in 0..1 for one group, plus the named parts it was built from.

    The parts are kept separate and returned so a user (or an LLM citing this) can see *why* a claim is
    trusted, rather than being handed a number with no provenance.
    """
    sources = {c.source_key for c in group}
    n = len(sources)

    # Saturating: 1 source 0.50, 2 -> 0.75, 3 -> 0.875. Nothing reaches certainty from volume alone.
    support = 1.0 - 0.5 ** n

    # Best evidence in the group, not the average: one clear spoken quote is enough to anchor a claim.
    quality = max(
        (EVIDENCE_WEIGHT.get(c.evidence_source or "", 0.5) * (1.0 if c.grounded else 0.45) for c in group),
        default=0.45,
    )

    last_seen = max(c.observed_at for c in group)
    age_hours = max(0.0, (now - last_seen).total_seconds() / 3600.0)
    recency = 0.5 ** (age_hours / half_life_hours)

    creators = sum(c.creator_score for c in group) / len(group)

    # How well attested the claim is: who said it, how good their evidence was, how reliable they have been.
    # Deliberately free of time. A thing three people filmed yesterday is just as well attested today as it
    # was then; what changed is whether it still holds, which is `recency` and is reported separately.
    # Folding age in here is what produced "unconfirmed, 3 src" on the best-evidenced finding in the corpus.
    attestation = support * (0.45 + 0.35 * quality + 0.20 * creators)

    # Confidence answers a different question: how much weight should a reader give this *now*. That one
    # does decay, so it drives ranking and the headline number, never the label.
    confidence = attestation * (0.35 + 0.65 * recency)
    disputed = _numbers_disagree(group)
    if disputed:
        confidence *= 0.5

    return round(min(1.0, confidence), 3), {
        "independent_sources": n,
        "attestation": round(min(1.0, attestation), 3),
        "support": round(support, 3),
        "evidence_quality": round(quality, 3),
        "recency": round(recency, 3),
        "age_hours": round(age_hours, 2),
        "creator_track_record": round(creators, 3),
        "numbers_disagree": disputed,
    }


def _representative(group: list[Claim]) -> Claim:
    """The claim that best speaks for the group: grounded first, then the earliest sighting."""
    return sorted(group, key=lambda c: (not c.grounded, c.observed_at))[0]


def corroborate(claims: list[Claim], now: datetime, threshold: float = SIMILARITY,
                half_life_hours: float | None = None,
                lexical_threshold: float = LEXICAL_SIMILARITY) -> list[Finding]:
    """Group claims into findings, score each, and return them most-trusted first.

    Decay is per topic unless `half_life_hours` overrides it: traffic is stale in hours, a shop
    opening is not. One global half-life either buries live incidents or keeps dead ones alive.
    """
    findings = []
    for group in cluster(claims, threshold, lexical_threshold):
        topic = topics_mod.classify_all([c.text for c in group])
        decay = half_life_hours if half_life_hours is not None else topics_mod.half_life(topic)
        confidence, breakdown = score(group, now, decay)
        breakdown["topic"] = topic
        breakdown["half_life_hours"] = decay
        rep = _representative(group)
        findings.append(Finding(
            text=rep.text,
            claims=group,
            confidence=confidence,
            independent_sources=breakdown["independent_sources"],
            first_seen=min(c.observed_at for c in group),
            last_seen=max(c.observed_at for c in group),
            breakdown=breakdown,
            disputed=breakdown["numbers_disagree"],
            place=rep.place,
            topic=topic,
        ))
    return sorted(findings, key=lambda f: (-f.confidence, -f.independent_sources))
