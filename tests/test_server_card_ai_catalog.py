"""Server card and AI catalog routes (7.0.46)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import json
import pytest
from fastapi.testclient import TestClient

BANNED = ["Batch", "trust-minimized", "Trust-minimized", "AI referee", "\u2014", "MPP", "dogfood"]
ROUTES = [
    "/.well-known/mcp/server-card.json",
    "/.well-known/mcp.json",
    "/.well-known/ai-catalog.json",
]
REMOTES = ["https://mcp.cryptovault.co.uk/mcp", "https://mcp.cryptovault.co.uk/mcp-core"]


@pytest.fixture(scope="module")
def client():
    import referee as ref
    return TestClient(ref.app)


@pytest.mark.parametrize("route", ROUTES)
def test_route_ok_json_and_remotes(client, route):
    r = client.get(route)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    assert r.headers.get("access-control-allow-origin") == "*"
    body = r.json()
    text = json.dumps(body, ensure_ascii=False)
    for remote in REMOTES:
        assert remote in text
    for banned in BANNED:
        assert banned not in r.text, banned


def test_card_shape_and_version_follows_app_version(client):
    import referee as ref
    card = client.get("/.well-known/mcp/server-card.json").json()
    assert card["$schema"].endswith("/v1/server-card.schema.json")
    assert card["name"] == "com.agenttrustxrpl/agenttrust-xrpl-escrow"
    assert card["version"] == ref.APP_VERSION
    assert [x["url"] for x in card["remotes"]] == REMOTES
    assert "tools" not in card


def test_mcp_json_matches_server_card(client):
    a = client.get("/.well-known/mcp/server-card.json").json()
    b = client.get("/.well-known/mcp.json").json()
    assert a == b


def test_ai_catalog_inlines_the_card(client):
    import referee as ref
    cat = client.get("/.well-known/ai-catalog.json").json()
    assert cat["specVersion"] == "0.9"
    assert len(cat["entries"]) == 1
    entry = cat["entries"][0]
    assert entry["type"] == "application/mcp-server-card+json"
    assert entry["version"] == ref.APP_VERSION
    assert entry["data"] == client.get("/.well-known/mcp/server-card.json").json()
