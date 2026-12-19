"""Classifying a claim into a handful of live-information topics, in code rather than with a model.

Why not an LLM call: topic is used for grouping and filtering on every request, it has to be stable
across re-runs so a finding does not drift between categories, and the label set is small and known.
A keyword classifier is deterministic, instant, free, and trivially testable. The cost is that it
misses phrasing nobody anticipated, which `other` absorbs.
"""

from __future__ import annotations

import re

# Ordered: the first topic whose pattern fires wins, so put the more specific ones first.
TOPICS: list[tuple[str, str, tuple[str, ...]]] = [
    ("hazard", "Hazard or emergency",
     ("fire", "burning", "blaze", "smoke", "collapse", "collapsed", "accident", "crash", "injured",
      "ambulance", "rescue", "explosion", "blast", "gas leak", "landslide", "sinkhole")),
    ("weather", "Weather and flooding",
     ("rain", "raining", "downpour", "flood", "flooded", "flooding", "waterlog", "waterlogged",
      "waterlogging", "hail", "hailstorm", "storm", "cyclone", "fog", "heatwave", "thunder",
      "drizzle", "showers", "flooding")),
    ("transport", "Transport and traffic",
     ("traffic", "jam", "gridlock", "metro", "train", "bus", "flight", "airport", "road closed",
      "roadblock", "diversion", "diverted", "signal", "flyover", "underpass", "toll", "cab",
      "auto strike", "parking", "crawling", "bumper to bumper", "delayed", "cancelled", "detour")),
    ("utility", "Power, water and network",
     ("power cut", "powercut", "outage", "blackout", "load shedding", "no water", "water supply",
      "water cut", "internet down", "network down", "no signal", "server down")),
    ("civic", "Protests, crowds and civic",
     ("protest", "protesting", "protesters", "rally", "march", "strike", "bandh", "dharna", "crowd",
      "crowds", "gathering", "gathered", "queue", "queues", "long line", "police", "barricade")),
    ("event", "Events and openings",
     ("concert", "gig", "festival", "fest", "match", "screening", "exhibition", "pop up", "popup",
      "opening", "opened", "opens", "reopened", "reopening", "reopens", "launch", "launched",
      "sale", "discount", "offer", "offers", "free entry", "shut down", "shutting", "closing down",
      "closed permanently")),
]

LABELS = {key: label for key, label, _ in TOPICS}
LABELS["other"] = "Other"

# Word boundaries matter: without them "match" fires inside "matches" and "sale" inside "wholesale",
# so an unrelated sentence lands in a topic it has nothing to do with.
_COMPILED = [
    (key, re.compile(r"\b(?:" + "|".join(re.escape(w) for w in words) + r")\b", re.I))
    for key, _, words in TOPICS
]


def classify(text: str) -> str:
    """The topic of a claim. Returns `other` when nothing matches rather than guessing."""
    blob = text or ""
    for key, pattern in _COMPILED:
        if pattern.search(blob):
            return key
    return "other"


def classify_all(texts: list[str]) -> str:
    """Topic for a group of claims: whichever topic the most members agree on, ties broken by order."""
    votes: dict[str, int] = {}
    for t in texts:
        votes[classify(t)] = votes.get(classify(t), 0) + 1
    if not votes:
        return "other"
    named = {k: v for k, v in votes.items() if k != "other"}
    pool = named or votes
    order = [k for k, _, _ in TOPICS] + ["other"]
    return min(pool, key=lambda k: (-pool[k], order.index(k)))


def label(key: str) -> str:
    return LABELS.get(key, "Other")


# How quickly a topic goes stale, in hours. A flood matters for an afternoon; a shop closing for days.
HALF_LIFE = {
    "hazard": 4.0,
    "weather": 5.0,
    "transport": 3.0,
    "utility": 6.0,
    "civic": 6.0,
    "event": 36.0,
    "other": 12.0,
}


def half_life(topic: str) -> float:
    """Topic-aware decay. A single global half-life either buries live traffic or keeps dead floods."""
    return HALF_LIFE.get(topic, 12.0)
