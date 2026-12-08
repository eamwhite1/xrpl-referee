"""verify_wallet_domain passes the domain it is given (7.0.40). Bithomp is stubbed; the ledger is never reached."""
import asyncio

import mcp_server as M
import referee as R
from tests.test_unified_pipeline import env  # noqa: F401  (fixture)

WALLET = "rDomainWallet" + "x" * 20


def _stub(monkeypatch, wallet_domain="example.com"):
    seen = []
    async def fake(wallet, expected=None):
        seen.append(expected)
        if expected and wallet_domain.lower() != expected.lower():
            return {"verified": False, "detail": f"Bithomp shows domain '{wallet_domain}', expected '{expected}'.", "source": "bithomp"}
        return {"verified": True, "detail": "ok", "domain": wallet_domain, "source": "bithomp"}
    monkeypatch.setattr(R, "_verify_domain_via_bithomp", fake)
    return seen


def test_t140_the_rest_endpoint_enforces_expected_domain_and_its_domain_alias(env, monkeypatch):
    seen = _stub(monkeypatch)
    for field in ("expected_domain", "domain"):
        r = env.client.post("/domain/verify", json={"wallet_address": WALLET, field: "HTTPS://Example.com/"})
        assert r.status_code == 200 and r.json()["verified"] is True, field
    assert seen == ["example.com", "example.com"]                                                  # normalised, and actually passed on
    bad = env.client.post("/domain/verify", json={"wallet_address": WALLET, "domain": "other.com"})
    assert bad.status_code == 400 and "expected 'other.com'" in bad.json()["detail"]                # a wrong domain no longer verifies
    assert env.client.post("/domain/verify", json={"wallet_address": WALLET, "domain": "not a domain"}).status_code == 400
    none = env.client.post("/domain/verify", json={"wallet_address": WALLET})                      # no domain given: unchanged
    assert none.status_code == 200 and seen[-1] is None


class _ToApp:
    """httpx.AsyncClient stand-in that sends the MCP tool's REST call to the app under test and records the body."""
    def __init__(self, env): self.env, self.bodies = env, []
    def __call__(self, *a, **k): return self
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def post(self, url, json=None, **k):
        self.bodies.append(json)
        r = self.env.client.post(url.split("mcp.cryptovault.co.uk", 1)[-1], json=json)
        r.raise_for_status = lambda: None if r.status_code < 400 else (_ for _ in ()).throw(RuntimeError(f"http {r.status_code}"))
        return r


def test_t140_the_mcp_tool_sends_the_field_the_endpoint_reads_and_a_mismatch_is_an_answer(env, monkeypatch):
    _stub(monkeypatch)
    app = _ToApp(env)
    monkeypatch.setattr(M.httpx, "AsyncClient", app)
    monkeypatch.setattr(M, "REFEREE_BASE", "https://mcp.cryptovault.co.uk")
    ok = asyncio.run(M.verify_wallet_domain(WALLET, "example.com"))
    assert ok["verified"] is True and app.bodies[-1] == {"wallet_address": WALLET, "expected_domain": "example.com"}
    miss = asyncio.run(M.verify_wallet_domain(WALLET, "other.com"))
    assert miss["verified"] is False and miss["domain"] == "other.com" and "expected 'other.com'" in miss["detail"]
