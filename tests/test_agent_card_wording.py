"""7.0.51: the A2A agent card carries each tool's full first paragraph (no 120-character cut) and no claims we do not make (T179)."""
import asyncio
import json
import os
import re

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-for-request-auth")     # referee reads it once, at first import
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from fastmcp import Client

import referee as R                      # referee first
import mcp_server as M
from tests.test_unified_pipeline import env  # noqa: F401

EM = chr(8212)
BANNED = (EM, "AI-verified", "RLUSD-denominated", "never a private key")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _first_paragraph(text):
    return " ".join(re.split(r"\n\s*\n", (text or "").strip(), maxsplit=1)[0].split())


def _card():
    asyncio.run(R._prime_server_card_cache())
    return R._build_agent_card()


def test_t179_every_skill_description_is_its_tools_full_first_paragraph(env):
    async def tools():
        async with Client(M.mcp) as c:
            return {t.name: t.description for t in await c.list_tools()}
    full = asyncio.run(tools())
    skills = {s["id"]: s["description"] for s in _card()["skills"]}
    assert skills and set(skills) <= set(full)
    for name, desc in skills.items():
        assert desc == _first_paragraph(full[name]), name
    assert any(len(d) > 120 for d in skills.values())                              # nothing is cut at 120 any more
    assert all(not d.endswith(("-", ",")) for d in skills.values())


def test_t179_the_card_description_and_no_banned_wording_anywhere_in_it(env):
    card = _card()
    assert card["description"] == (
        "Trust-minimized payment and verification rail for agent-to-agent work. Lock XRP in XRPL crypto-condition escrow, submit proof of work, "
        "and get paid automatically when every configured check passes: on-ledger proof gates, code gates, and an AI check for off-chain work. "
        "Free testnet sandbox (no real XRP).")
    text = json.dumps(card, ensure_ascii=False)
    for bad in BANNED:
        assert bad not in text, bad


def test_t179_the_other_descriptions_use_the_same_wording(env):
    legacy = R._agent_json_legacy_unused()
    mk = env.client.get("/.well-known/marketplace.json").json()
    plugin = env.client.get("/.well-known/ai-plugin.json").json()
    static = open(os.path.join(ROOT, "agent.json"), encoding="utf-8").read()
    for name, blob in (("legacy", json.dumps(legacy, ensure_ascii=False)), ("marketplace", json.dumps(mk, ensure_ascii=False)),
                       ("ai-plugin", json.dumps(plugin, ensure_ascii=False)), ("agent.json", static)):
        assert "AI-verified" not in blob, name
        assert EM not in blob or name in ("legacy", "agent.json"), name   # em dashes remain in unused legacy skill text and the static agent.json body (out of scope)
        assert "every configured check passes" in blob, name
