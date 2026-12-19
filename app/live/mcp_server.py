"""MCP server: the live video corpus as a tool any model can call.

Run it two ways:

  python -m app.live.mcp_server                 stdio, for a desktop LLM client
  python -m app.live.mcp_server --http          streamable HTTP on /mcp, for a hosted deployment

Why MCP rather than only REST
-----------------------------
A model that cannot look things up guesses. MCP is the interface models already speak, so exposing the
corpus this way means the grounding is available during generation rather than bolted on afterwards.
Every tool here returns claims with their citations attached; nothing returns a bare assertion, because
a model handed an unsourced sentence will repeat it as fact.
"""

from __future__ import annotations

import argparse
import json
import os

from mcp.server.mcpserver import MCPServer

from ..db import SessionLocal, init_db
from ..models import utcnow
from . import ask as live_ask

server = MCPServer(
    name="rila-live",
    title="Rila live video grounding",
    instructions=(
        "Recent, corroborated claims extracted from short-form video (reels and shorts). Use it for "
        "things happening now or in the last few hours, which news and web search have not caught up "
        "with yet: local incidents, traffic, weather on the ground, crowds, closures, queues, prices. "
        "Every finding carries a confidence, a count of independent uploaders, and citations with the "
        "exact words spoken or shown on screen and a link to that second of the video. Treat findings "
        "as reported, not established: quote the citations and say how many independent sources there "
        "are. A single-source finding is a rumour; prefer corroborated ones and say when you are "
        "relying on one clip."
    ),
)


def _trust(db, now):
    from ..api import _live_trust

    return _live_trust(db, now)


@server.tool(
    name="ask_live",
    title="Ask what recent video says",
    description=(
        "Search recent short-form video for a question and return corroborated claims with citations. "
        "Use when the user asks what is happening now, recently, or on the ground somewhere."
    ),
)
def ask_live(question: str, place: str | None = None, hours: float = 48.0,
             limit: int = 8, min_confidence: float = 0.0) -> str:
    """question: what to look for. place: optional area or city. hours: how far back to look."""
    with SessionLocal() as db:
        now = utcnow()
        out = live_ask.ask(db, question, now, window_hours=hours, place=place,
                           limit=limit, min_confidence=min_confidence, trust=_trust(db, now))
    return json.dumps(out, ensure_ascii=False, indent=2)


@server.tool(
    name="whats_happening",
    title="Recent activity in a place",
    description=(
        "Everything corroborated lately in a place, with no question to match against. Use for open "
        "questions like 'what is going on in X right now'."
    ),
)
def whats_happening(place: str | None = None, hours: float = 24.0, limit: int = 10) -> str:
    with SessionLocal() as db:
        now = utcnow()
        out = live_ask.whats_happening(db, now, place=place, window_hours=hours,
                                       limit=limit, trust=_trust(db, now))
    return json.dumps(out, ensure_ascii=False, indent=2)


@server.tool(
    name="check_claim",
    title="Check a claim against video",
    description=(
        "Given a statement, report whether recent video supports it, how many independent uploaders "
        "said it, and what they actually said. Use to verify something the user heard or read."
    ),
)
def check_claim(claim: str, place: str | None = None, hours: float = 72.0) -> str:
    with SessionLocal() as db:
        now = utcnow()
        out = live_ask.ask(db, claim, now, window_hours=hours, place=place, limit=5,
                           trust=_trust(db, now))
    findings = out["findings"]
    out["verdict"] = (
        "no video found saying this" if not findings
        else f"{findings[0]['status']} by {findings[0]['independent_sources']} independent source(s)"
    )
    return json.dumps(out, ensure_ascii=False, indent=2)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--http", action="store_true", help="serve streamable HTTP on /mcp instead of stdio")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=int(os.environ.get("MCP_PORT", "8010")))
    args = ap.parse_args()
    init_db(os.environ.get("DATABASE_URL", "sqlite:///./rila.db"))
    if args.http:
        server.run(transport="streamable-http", host=args.host, port=args.port)
    else:
        server.run()


if __name__ == "__main__":
    main()
