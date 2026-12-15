"""/logo.png, /about, /brand, the server card icon and the scoped key wording (7.0.46)."""
import os
import pathlib

import pytest
from fastapi.testclient import TestClient

# referee reads JWT_SECRET once, when it is first imported. This file sorts before test_escrow_request_auth.py, so it must set the same
# value that file expects before importing referee, or that file's cookie test signs with a different secret.
os.environ.setdefault("JWT_SECRET", "test-jwt-secret-for-request-auth")
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

import referee as R  # noqa: E402
import mcp_server as M  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64                    # a stand-in file: the route serves whatever is at the path


@pytest.fixture
def client():
    return TestClient(R.app)


@pytest.fixture
def logo(tmp_path, monkeypatch):
    p = tmp_path / "logo.png"
    p.write_bytes(PNG)
    monkeypatch.setattr(R, "_LOGO_PATH", str(p))
    return p


def test_t156_logo_png_is_served_with_the_png_type_and_a_day_of_caching(client, logo):
    r = client.get("/logo.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "public, max-age=86400" and r.content == PNG
    h = client.head("/logo.png")
    assert h.status_code == 200 and h.headers["content-type"] == "image/png" and h.headers["cache-control"] == "public, max-age=86400"
    assert h.content == b"" and int(h.headers["content-length"]) == len(PNG)
    assert "/logo.png" not in client.get("/openapi.json").json()["paths"]                                          # not in the schema


def test_t156_a_missing_logo_is_a_404_not_a_500(client, tmp_path, monkeypatch):
    monkeypatch.setattr(R, "_LOGO_PATH", str(tmp_path / "nope.png"))
    assert client.get("/logo.png").status_code == 404 and client.head("/logo.png").status_code == 404


def test_t157_about_shows_the_logo_the_name_the_site_and_the_payout_address(client):
    r = client.get("/about")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    body, addr = r.text, R.PROTOCOL_WALLET
    assert '<img src="/logo.png" width="128" height="128"' in body and "<h1>AgentTrust</h1>" in body
    assert 'href="https://agenttrustxrpl.com"' in body
    assert f"is AgentTrust's x402 payout address for POST /audit." in body and body.count(addr) >= 3
    assert f'href="https://xrpl-ai.org/address/{addr}"' in body and f'href="https://livenet.xrpl.org/accounts/{addr}"' in body
    assert '<meta property="og:image" content="https://mcp.cryptovault.co.uk/logo.png">' in body
    assert "—" not in body and client.head("/about").status_code == 200
    assert "/about" not in client.get("/openapi.json").json()["paths"]


def test_t157_the_address_comes_from_protocol_wallet_not_a_second_copy(client, monkeypatch):
    monkeypatch.setattr(R, "PROTOCOL_WALLET", "rTestWalletAddress1234567890123456")
    body = client.get("/about").text
    assert "rTestWalletAddress1234567890123456" in body and "rmcSrkpZ2i2kuvtCPeTVetee9SixP4djR" not in body
    monkeypatch.setattr(R, "PROTOCOL_WALLET", "r<script>x</script>")                                            # escaped, never raw HTML
    assert "<script>x</script>" not in client.get("/about").text


def test_t157_brand_redirects_to_about(client):
    for call in (client.get, client.head):
        r = call("/brand", follow_redirects=False)
        assert r.status_code in (301, 302, 307, 308) and r.headers["location"] == "/about"
    assert client.get("/brand").status_code == 200                                                              # followed: the about page
    assert "/brand" not in client.get("/openapi.json").json()["paths"]


def test_t158_the_server_card_carries_the_icon_and_the_ai_catalog_reuses_it(client):
    icon = [{"src": "https://mcp.cryptovault.co.uk/logo.png", "mimeType": "image/png", "sizes": ["512x512"]}]
    card = client.get("/.well-known/mcp/server-card.json").json()
    assert card["icons"] == icon and card["name"] == R._SERVER_CARD_NAME and len(card["remotes"]) == 2
    cat = client.get("/.well-known/ai-catalog.json").json()
    assert cat["entries"][0]["data"]["icons"] == icon and cat["entries"][0]["data"] == card
    assert client.post("/audit", json={}).status_code == 402                                                    # the paid route is untouched


def test_t159_no_tool_or_doc_claims_agenttrust_holds_no_keys():
    new = "This tool doesn't sign or move funds; the agent signs with its own wallet."
    full = {t.name: t.description for t in __import__("asyncio").run(M.mcp.list_tools())}
    core = {t.name: t.description for t in __import__("asyncio").run(M.core_mcp.list_tools())}
    for name in ("hire_and_pay", "prepare_escrow", "prepare_challenge_escrow"):
        assert full[name].strip().startswith(new), name
    assert core["hire_and_pay"].startswith(new)
    root = pathlib.Path(R.__file__).parent
    for path in ("mcp_server.py", "referee.py", "README.md", "llms.txt", "server.json", "agent.json", "openapi.json"):
        text = (root / path).read_text(encoding="utf-8")
        assert "holds keys" not in text and "never holds keys" not in text and "never sees private keys" not in text, path
    # create_agent_wallet and create_testnet_wallet generate keys on the server, so no description may say otherwise
    assert "never" not in full["create_agent_wallet"].lower().split("seed")[0]
