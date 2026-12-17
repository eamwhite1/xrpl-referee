"""7.0.47 x402 offer-receipt format (T164-T168): additive next to `receipt`; same key, did:web document, released PASS only."""
import asyncio
import base64
import json

import jwt
import pytest

import receipts as RC
import referee as R
from tests.test_signed_receipts import key, _pass, _dvp_pass, _jwks, _pem  # noqa: F401
from tests.test_unified_pipeline import TRY_GOOD, _eval, env, seed_vault, vault  # noqa: F401

KID = "did:web:mcp.cryptovault.co.uk#agenttrust-receipt-1"
SIX = ["issuedAt", "network", "payer", "resourceUrl", "transaction", "version"]


def _x(body):
    return body["x402_receipt"]["offer-receipt"]["info"]["receipt"]


def _payload(jws):
    seg = jws.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))


def test_t164_a_released_pass_carries_a_verifying_x402_receipt_with_exactly_six_fields(env, key):
    eid, b = _pass(env)
    assert b["verdict"] == "PASS" and env.finishes == [eid]
    body = env.client.get(f"/escrow/{eid}").json()
    env_ = _x(body)
    assert env_["format"] == "jws" and list(env_) == ["format", "signature"]
    assert body["receipt"] == vault(env, eid).receipt_jws                                        # the existing field is untouched
    h = jwt.get_unverified_header(env_["signature"])
    assert h == {"alg": "ES256", "kid": KID}
    p = _payload(env_["signature"])
    assert sorted(p) == SIX and p["transaction"] == "AB" * 32 and p["version"] == 1
    assert p["resourceUrl"] == f"https://mcp.cryptovault.co.uk/escrow/{eid}" and p["payer"] == vault(env, eid).buyer_address
    assert base64.urlsafe_b64decode(env_["signature"].split(".")[1] + "==") == json.dumps(p, sort_keys=True, separators=(",", ":")).encode()
    assert env.client.get(f"/escrow/{eid}/receipt").json()["x402_receipt"] == body["x402_receipt"]
    old = _jwks(env)["keys"][0]                                                                   # same key as the escrow receipt
    pub = jwt.algorithms.ECAlgorithm.from_jwk(json.dumps(old))
    from jwt.api_jws import PyJWS
    assert json.loads(PyJWS().decode(env_["signature"], pub, algorithms=["ES256"])) == p
    v = env.client.post("/receipts/verify", json={"x402_receipt": env_}).json()
    assert v["verified"] is True and v["format"] == "x402-offer-receipt-jws" and v["payload"] == p and v["matches"]["transaction"]["match"] is True
    bad = dict(env_, signature=env_["signature"][:-4] + "AAAA")
    assert env.client.post("/receipts/verify", json={"x402_receipt": bad}).json()["verified"] is False


def test_t165_absent_on_fail_and_on_a_pass_before_release(env, key):
    eid, tok = seed_vault(env, source="api", require_ai=True)
    b = _eval(env, eid, tok, "hello").json()
    assert b["verdict"] == "FAIL" and b["receipt"] and "x402_receipt" not in b
    assert "x402_receipt" not in env.client.get(f"/escrow/{eid}").json()
    assert "x402_receipt" not in env.client.get(f"/escrow/{eid}/receipt").json()
    eid2, b2 = _dvp_pass(env)                                                                     # PASS, nothing released yet
    assert b2["verdict"] == "PASS" and "x402_receipt" not in b2
    assert "x402_receipt" not in env.client.get(f"/escrow/{eid2}").json()
    asyncio.run(R.auto_finish_escrow(escrow_id=eid2))                                             # released: now it appears
    assert _x(env.client.get(f"/escrow/{eid2}").json())["format"] == "jws"
    claims = RC.decode_unverified(vault(env, eid2).receipt_jws)                                   # never for an overturned or cancelled receipt
    assert RC.build_x402_receipt(dict(claims, status="Error", verdict="FAIL")) is None
    assert RC.build_x402_receipt(dict(claims, error="challenge_overturned")) is None
    assert RC.build_x402_receipt({k: v for k, v in claims.items() if k != "transaction"}) is None


def test_t166_did_document_lists_the_public_key_only_and_404s_when_signing_is_off(env, monkeypatch):
    r = env.client.get("/.well-known/did.json")
    monkeypatch.setenv("RECEIPT_SIGNING_KEY", _pem()); RC._key_cache.clear()
    d = env.client.get("/.well-known/did.json").json()
    jwk = _jwks(env)["keys"][0]
    assert d["id"] == "did:web:mcp.cryptovault.co.uk" and d["verificationMethod"][0]["id"] == KID
    pk = d["verificationMethod"][0]["publicKeyJwk"]
    assert all(pk[k] == jwk[k] for k in ("kty", "crv", "x", "y")) and "d" not in pk
    assert d["assertionMethod"] == [KID]
    monkeypatch.delenv("RECEIPT_SIGNING_KEY"); RC._key_cache.clear()
    assert env.client.get("/.well-known/did.json").status_code == 404 and env.client.get("/health").status_code == 200


def test_t167_existing_receipts_and_verify_are_unchanged(env, key):
    eid, b = _pass(env)
    rec = vault(env, eid).receipt_jws
    h = jwt.get_unverified_header(rec)
    assert (h["alg"], h["typ"], h["kid"]) == ("ES256", "escrow-receipt+jwt", "agenttrust-receipt-1")
    v = env.client.post("/receipts/verify", json={"receipt": rec}).json()
    assert v["verified"] is True and "format" not in v and set(v) == {"verified", "payload", "kid", "matches"}
    assert env.client.post("/receipts/verify", json={"receipt": _x(env.client.get(f"/escrow/{eid}").json())["signature"]}).json()["verified"] is False
    assert env.client.post("/receipts/verify", json={}).json()["verified"] is False


@pytest.mark.asyncio
async def test_t168_the_mcp_tools_pass_the_field_through(monkeypatch):
    import types, mcp_server as M
    field = {"offer-receipt": {"info": {"receipt": {"format": "jws", "signature": "a.b.c"}}}}
    class C:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, url, **k):
            return types.SimpleNamespace(status_code=200, is_success=True, text="", json=lambda: {"escrow_id": "AT-1", "receipt": "r", "x402_receipt": field})
        async def post(self, url, **k):
            return types.SimpleNamespace(status_code=200, is_success=True, text="", json=lambda: {"verdict": "PASS", "status": "approved", "receipt": "r", "x402_receipt": field})
    monkeypatch.setattr(M.httpx, "AsyncClient", C)
    info = await M.get_escrow_info.fn("AT-1") if hasattr(M.get_escrow_info, "fn") else await M.get_escrow_info("AT-1")
    assert info["x402_receipt"] == field and info["receipt"] == "r"
    ev = await (M.evaluate_escrow_work.fn if hasattr(M.evaluate_escrow_work, "fn") else M.evaluate_escrow_work)("AT-1", "work", "tok")
    assert ev["x402_receipt"] == field
