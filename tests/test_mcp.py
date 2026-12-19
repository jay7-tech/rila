"""End-to-end through the MCP layer: a model calling these tools must get cited claims back."""
import json
from datetime import datetime, timedelta

import pytest

from app.models import Item

NOW = datetime(2026, 12, 19, 16, 0)


def seed(session, user, title, creator, hours_ago=1.0, area="Indiranagar"):
    session.add(Item(user_id=user.id, kind="info", category="other", title=title, normalized=title.lower(),
                     summary=title, area=area, city="Bengaluru", creator=creator,
                     source_url=f"https://youtu.be/{creator}{int(hours_ago)}",
                     created_at=NOW - timedelta(hours=hours_ago), evidence=title, evidence_source="speech",
                     evidence_at=7.0, grounded=True, confidence=0.8))
    session.commit()


async def call(name, args):
    """Call a tool the way a client does, and unwrap the JSON the tool returned."""
    from app.live.mcp_server import server
    result = await server.call_tool(name, args)
    assert not result.is_error, result.content
    return json.loads(result.content[0].text)


@pytest.mark.asyncio
async def test_tools_are_advertised_with_usable_descriptions():
    from app.live.mcp_server import server
    tools = {t.name: t for t in await server.list_tools()}
    assert set(tools) == {"ask_live", "whats_happening", "check_claim"}
    for t in tools.values():
        assert t.description and len(t.description) > 40  # a model picks the tool from this text


@pytest.mark.asyncio
async def test_ask_live_returns_citations(session, user):
    seed(session, user, "underpass closed at Silk Board", "a", 1)
    seed(session, user, "underpass closed at Silk Board", "b", 2)
    out = await call("ask_live", {"question": "underpass closed"})
    top = out["findings"][0]
    assert top["independent_sources"] == 2
    assert top["citations"][0]["quote"] == "underpass closed at Silk Board"
    assert top["citations"][0]["deep_link"].endswith("t=7")
    assert "unverified" in out["caveat"]  # the model is told not to overstate


@pytest.mark.asyncio
async def test_check_claim_gives_a_verdict(session, user):
    seed(session, user, "hailstorm hit Whitefield this evening", "a", 1)
    supported = await call("check_claim", {"claim": "hailstorm hit Whitefield"})
    assert "source" in supported["verdict"]
    absent = await call("check_claim", {"claim": "volcano erupted downtown"})
    assert absent["verdict"] == "no video found saying this"


@pytest.mark.asyncio
async def test_whats_happening_needs_no_question(session, user):
    seed(session, user, "long queue outside the passport office", "a", 1)
    seed(session, user, "long queue outside the passport office", "b", 1)
    out = await call("whats_happening", {"place": "Indiranagar"})
    assert out["findings"][0]["independent_sources"] == 2
