"""tools/list stays small (7.0.43): the cost an agent pays in context for every connection to the full server."""
import asyncio
import json

import pytest
from fastmcp import Client

import mcp_server as M

MAX_CHARS = 70_000          # json.dumps of the tools as served; was 97,508 before the trim


def _wire(server):
    async def go():
        async with Client(server) as c:
            return await c.list_tools()
    return [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in asyncio.run(go())]


def test_t148_tools_list_is_under_the_size_budget():
    tools = _wire(M.mcp)
    assert len(tools) == 52
    size = len(json.dumps(tools))
    assert size <= MAX_CHARS, f"tools/list is {size} chars; the budget is {MAX_CHARS}. Shorten descriptions instead of raising it."
    assert len(json.dumps(_wire(M.core_mcp))) <= 10_000                                                   # the 10-tool core profile stays small too


def test_t148_every_parameter_has_a_description_and_no_per_parameter_titles_or_generic_output_schemas_are_sent():
    for tool in _wire(M.mcp) + _wire(M.core_mcp):
        assert tool.get("outputSchema") is None, tool["name"]
        for pname, p in tool["inputSchema"].get("properties", {}).items():
            assert (p.get("description") or "").strip(), f"{tool['name']}.{pname} has no description"
            assert "title" not in p, f"{tool['name']}.{pname} sends a title"


def test_t148_the_trim_kept_the_rules_an_agent_needs_to_call_the_tools():
    tools = {t["name"]: t for t in _wire(M.mcp)}
    ev = tools["evaluate_escrow_work"]["description"]
    for needle in ("submission_limit_reached", "purchase_extra_attempt", "get_batch_dvp_payload", "pass_challenge_window", "INCONCLUSIVE"):
        assert needle in ev, needle
    assert "get_fees" in tools["create_escrow_vault"]["description"] and "get_fees" in tools["hire_and_pay"]["description"]
    assert "PASS_AWAITING_NFT" in tools["create_escrow_vault"]["inputSchema"]["properties"]["nft_dvp"]["description"]
    assert "job_type" in tools["recommend_release_conditions"]["inputSchema"]["properties"]
    assert tools["recommend_release_conditions"]["inputSchema"]["properties"]["job_type"]["description"]
    ref = asyncio.run(M.explain_agenttrust_trust_model())["evaluate_escrow_work_reference"]                    # the moved background is still reachable
    assert "pass_challenge_window".upper() in json.dumps(ref).upper() and "submission_limit_reached" in json.dumps(ref)
