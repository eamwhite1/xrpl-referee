"""v7.0.44 read-only MCP resources on /mcp and /mcp-core (T149).

Clients called resources/list and resources/templates/list thousands of times while both returned empty lists.
These tests go over HTTP, the way a remote MCP client does, and check both endpoints."""
import asyncio
import hashlib
import json

import pytest
from fastmcp import Client

import referee as R  # first: the app loads mcp_server itself (uvicorn referee:app), and importing mcp_server first breaks that
import mcp_resources as MR
import mcp_server as M
from tests.test_signed_receipts import _dvp_pass, key  # noqa: E402,F401  (key is a fixture)
from tests.test_unified_pipeline import env, seed_vault  # noqa: E402,F401  (env is a fixture)

PATHS = ["/mcp/", "/mcp-core/"]
H = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
STATIC = ["agenttrust://quickstart/testnet", "agenttrust://fees", "agenttrust://llms.txt",
          "agenttrust://verification", "agenttrust://receipts/verification"]


def rpc(client, path, method, params=None):
    r = client.post(path, headers=H, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    assert r.status_code == 200, (path, method, r.status_code)
    text = r.text
    for line in text.splitlines():
        if line.startswith("data: "):
            text = line[6:]
    return json.loads(text)


def read(client, path, uri):
    return rpc(client, path, "resources/read", {"uri": uri})


def content(client, path, uri):
    res = read(client, path, uri)
    assert "result" in res, res
    return res["result"]["contents"][0]


@pytest.fixture
def http(env):
    from fastapi.testclient import TestClient
    with TestClient(R.app) as c:
        yield c


@pytest.mark.parametrize("path", PATHS)
def test_t149_both_endpoints_advertise_resources_and_list_the_same_five_plus_the_template(http, path):
    init = rpc(http, path, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                          "clientInfo": {"name": "t", "version": "1"}})
    assert "resources" in init["result"]["capabilities"]
    listed = rpc(http, path, "resources/list")["result"]["resources"]
    assert [r["uri"] for r in listed] == STATIC
    for r in listed:
        assert r["description"].strip() and r["mimeType"] in ("text/markdown", "application/json") and r["name"]
    templates = rpc(http, path, "resources/templates/list")["result"]["resourceTemplates"]
    assert [t["uriTemplate"] for t in templates] == ["agenttrust://receipts/{escrow_id}"]


@pytest.mark.parametrize("path", PATHS)
def test_t149_every_static_resource_reads_and_matches_across_the_two_endpoints(http, path):
    for uri in STATIC:
        here = content(http, path, uri)
        there = content(http, "/mcp/" if path != "/mcp/" else "/mcp-core/", uri)
        if uri != "agenttrust://fees":          # live XRP amounts can move between two reads
            assert here["text"] == there["text"], uri
        assert here["text"].strip(), uri


@pytest.mark.parametrize("path", PATHS)
def test_t149_resource_text_has_no_em_dash_and_no_mpp(http, path):
    for uri in STATIC:
        text = content(http, path, uri)["text"]
        assert "\u2014" not in text, uri
        assert "MPP" not in text, uri


def test_t149_llms_txt_resource_is_the_served_file_apart_from_dashes_and_the_mpp_line(http):
    served = http.get("/llms.txt").text
    got = content(http, "/mcp/", "agenttrust://llms.txt")["text"]
    expected = [ln.replace(" \u2014 ", " - ").replace("\u2014", " - ") for ln in served.splitlines() if "MPP" not in ln]
    assert got.rstrip("\n").splitlines() == [ln.rstrip() for ln in expected] or \
        [ln.rstrip() for ln in got.splitlines()] == [ln.rstrip() for ln in expected]
    assert sum("MPP" in ln for ln in served.splitlines()) >= 1          # the source does carry the MPP line today


def test_t149_quickstart_and_verification_are_built_from_llms_txt(http):
    q = content(http, "/mcp-core/", "agenttrust://quickstart/testnet")["text"]
    for needle in ("create_testnet_wallet()", "network=\"testnet\"", "evaluate_escrow_work(escrow_id, work, evaluate_token)",
                   "TN-", "/mcp-core", "- Testnet: create_testnet_wallet()"):
        assert needle in q, needle
    v = content(http, "/mcp-core/", "agenttrust://verification")["text"]
    for needle in ("Proof gates (facts on the XRP Ledger)", "Code gates (deterministic checks on the submitted work",
                   "AI referee (judgment on open-ended work)", "proof gates, then code gates, then the AI referee"):
        assert needle in v, needle


def test_t149_receipt_guide_comes_from_the_docs_without_operator_settings(http):
    g = content(http, "/mcp/", "agenttrust://receipts/verification")["text"]
    assert "POST /receipts/verify" in g and "/.well-known/jwks.json" in g and "verify_escrow_receipt" in g
    assert "Operator settings" not in g and "RECEIPT_SIGNING_KEY" not in g


def test_t149_fees_resource_is_the_live_fee_schedule(http):
    c = content(http, "/mcp/", "agenttrust://fees")
    assert c["mimeType"] == "application/json"
    got = json.loads(c["text"])
    live = http.get("/fees").json()
    assert set(got) == set(live)
    assert got["audit_fee"]["usd"] == live["audit_fee"]["usd"] and got["free_tier"] == live["free_tier"]


def test_t149_receipt_template_returns_the_same_receipt_as_the_rest_endpoint(env, http, key):
    eid, b = _dvp_pass(env)
    assert b["verdict"] == "PASS" and b.get("receipt")
    rest = env.client.get(f"/escrow/{eid}/receipt").json()
    for path in PATHS:
        c = content(http, path, f"agenttrust://receipts/{eid}")
        assert c["mimeType"] == "application/json"
        body = json.loads(c["text"])
        assert body["receipt"] == rest["receipt"] == b["receipt"] and body["jwks_url"] == rest["jwks_url"]
        assert body["escrow_id"] == eid


def test_t149_receipt_template_is_not_found_when_there_is_no_receipt(env, http, key):
    plain, _ = seed_vault(env, network="testnet", source=None)
    for path in PATHS:
        for uri in (f"agenttrust://receipts/{plain}", "agenttrust://receipts/NOPE-0000", "agenttrust://receipts/a%2Fb",
                    "agenttrust://receipts/" + "x" * 80):
            res = read(http, path, uri)
            assert "error" in res, (uri, res)
            assert res["error"]["code"] == -32602, (uri, res["error"])
        guide = content(http, path, "agenttrust://receipts/verification")   # the static guide is not swallowed by the template
        assert "POST /receipts/verify" in guide["text"]


def test_t149_unknown_uri_is_still_not_found(http):
    res = read(http, "/mcp/", "agenttrust://nope")
    assert res["error"]["code"] == -32602


def _wire_tools(server):
    async def go():
        async with Client(server) as c:
            return await c.list_tools()
    return json.dumps([t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in asyncio.run(go())])


def test_t149_tools_list_is_unchanged_by_the_resources():
    full, core = _wire_tools(M.mcp), _wire_tools(M.core_mcp)
    # Loaded the way the server loads it (referee first). Importing mcp_server first gives a different hash at the same
    # size on main too. 7.0.45 re-pinned this on purpose: evaluate_escrow_work gained three optional worker-signature
    # parameters and a longer evaluate_token description (the worker submit credential). 7.0.46 re-pinned it again for the reworded
    # "This tool doesn't sign or move funds" opening sentence on hire_and_pay, prepare_escrow and prepare_challenge_escrow; nothing else moved.
    # 7.0.51 re-pinned it for the agent-card wording pass: get_rlusd_quote and get_dex_quote no longer say "Use before an RLUSD escrow",
    # submit_escrow_transaction opens "...signed locally with its own XRPL key. Send only the signed blob.", request_escrow and
    # recommend_release_conditions lost their em dashes. No name, parameter or annotation changed.
    assert len(full) == 68_227 and hashlib.sha256(full.encode()).hexdigest() == "42c05ad197901abab920dfc5e261c078f9ac5b4905da7aad279a58946b8534ae"
    assert len(core) == 9_106 and hashlib.sha256(core.encode()).hexdigest() == "e2ca8644fda86cb5a2441839f54e72487113642c74f949135dcec189bb063428"


def test_t149_resources_are_registered_on_the_stdio_server_too():
    import stdio_server  # imports mcp_server, which registers the resources
    names = [str(r.uri) for r in asyncio.run(stdio_server.mcp.list_resources())]
    assert names == STATIC
    assert MR.RESOURCE_URIS == STATIC
