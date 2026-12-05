"""v7.0.35 signed, portable escrow receipts (T123-T132). Real functions; XRPL and Gemini are mocked by the shared env
fixture. The signing keys are generated here, held in memory and never printed or logged."""
import asyncio
import hashlib
import json
import logging

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

import receipts as RC
import referee as R
from tests.test_unified_pipeline import (  # noqa: F401  (env is a fixture)
    TRY_GOOD, _eval, env, gemini_body, seed_try_session, seed_vault, submit, vault,
)


def _pem():
    return ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setenv("RECEIPT_SIGNING_KEY", _pem())
    monkeypatch.delenv("RECEIPT_SIGNING_KID", raising=False)
    monkeypatch.delenv("RECEIPT_ISS", raising=False)
    RC._key_cache.clear()
    yield
    RC._key_cache.clear()


def _jwks(env):
    return env.client.get("/.well-known/jwks.json").json()


def _claims(env, jws):
    return RC.verify(jws, _jwks(env))


def _pass(env, **kw):
    """A PASS on an AI-off, non-DvP vault: deterministic, so no Gemini call; auto-finish is queued by the env fixture."""
    eid, tok = seed_vault(env, source="api", require_ai=False, criteria=[{"id": "c1", "type": "code", "gate": "regex", "pattern": "escrow", "description": "mentions escrow"}], **kw)
    return eid, _eval(env, eid, tok, TRY_GOOD).json()


def _dvp_pass(env):
    eid, tok = seed_vault(env, network="testnet", source=None, require_ai=False, criteria=None, task="Transfer the NFT", nft_dvp=True)
    return eid, env.client.post("/evaluate", json={"escrow_id": eid, "work": "NFT offer created", "evaluate_token": tok}).json()


ALLOWED = {"vct", "status", "iss", "iat", "reference", "payment_id", "psp_confirmation_id", "network_confirmation_id", "error",
           "error_description", "version", "network", "resourceUrl", "payer", "issuedAt", "transaction", "verdict",
           "verdict_hash", "gates", "payee", "amount", "asset"}


def test_t123_a_pass_returns_a_receipt_with_the_agreed_claims(env, key):
    eid, b = _dvp_pass(env)
    assert b["verdict"] == "PASS" and b["receipt"].count(".") == 2
    h = jwt.get_unverified_header(b["receipt"])
    assert (h["alg"], h["typ"], h["kid"]) == ("ES256", "escrow-receipt+jwt", "agenttrust-receipt-1")
    c = _claims(env, b["receipt"])
    v = vault(env, eid)
    assert c["vct"] == "agenttrust.escrow_receipt.1" and c["status"] == "Success" and c["verdict"] == "PASS"
    assert c["payment_id"] == eid and c["iss"] == "https://mcp.cryptovault.co.uk" and c["network"] in ("xrpl:0", "xrpl:1")
    assert "verdict_hash" not in c and vault(env, eid).verdict_hash is None                  # AI-off: nothing stored, so no claim
    assert c["psp_confirmation_id"] == v.escrow_tx_hash == "CD" * 32                      # the "escrow_tx" claim
    assert isinstance(c["iat"], int) and c["issuedAt"] == c["iat"] and len(c["reference"]) == 64
    assert c["resourceUrl"] == f"https://mcp.cryptovault.co.uk/escrow/{eid}" and c["payer"] == v.buyer_address and c["payee"] == "rWorker1"
    assert c["amount"] == "5000000" and c["asset"] == "XRP" and c["version"] == 1 and set(c) <= ALLOWED
    assert all(set(g) == {"name", "result"} for g in c["gates"])


def test_t123_a_judged_pass_lists_its_gates_by_name_and_result_only(env, key):
    sid, eid = seed_try_session(env)
    b = submit(env, sid, TRY_GOOD, True).json()
    assert b["verdict"] == "PASS"
    c = _claims(env, vault(env, eid).receipt_jws)
    assert c["verdict_hash"] == vault(env, eid).verdict_hash and len(c["verdict_hash"]) == 64          # the AI ran: the stored hash
    assert {g["name"] for g in c["gates"]} == {"c1", "task"} and all(g["result"] == "PASS" for g in c["gates"])
    assert "model reasoning" not in json.dumps(c)


def test_t124_a_fail_gets_an_error_receipt_including_the_code_gate_fail_path(env, key):
    eid, tok = seed_vault(env, source="api", require_ai=True)                              # code gate fails: the early return
    b = _eval(env, eid, tok, "hello").json()
    assert b["verdict"] == "FAIL" and b["status"] == "rejected"
    c = _claims(env, b["receipt"])
    assert c["status"] == "Error" and c["verdict"] == "FAIL" and c["error"] == "verdict_fail" and c["error_description"]
    assert "transaction" not in c and "network_confirmation_id" not in c
    assert any(g["result"] == "FAIL" for g in c["gates"])
    eid2, tok2 = seed_vault(env, source="api", require_ai=True, criteria=None, task="Do the thing")   # an AI FAIL
    env.gemini_reply[0] = httpx.Response(200, json=gemini_body("FAIL"))
    b2 = _eval(env, eid2, tok2, TRY_GOOD).json()
    assert b2["verdict"] == "FAIL" and _claims(env, b2["receipt"])["status"] == "Error"


def test_t125_held_and_inconclusive_responses_have_no_receipt(env, key):
    sid, eid = seed_try_session(env)
    env.gemini_reply[0] = httpx.Response(200, json=gemini_body("INCONCLUSIVE"))
    held = submit(env, sid, TRY_GOOD, True).json()
    assert held["verdict"] == "HELD" and not held.get("receipt")
    eid2, tok2 = seed_vault(env, source="api", require_ai=True)
    r = asyncio.run(R._evaluate_internal(eid2, TRY_GOOD, tok2))
    assert r["verdict"] == "INCONCLUSIVE" and not r.get("receipt")
    assert vault(env, eid).receipt_jws is None and vault(env, eid2).receipt_jws is None
    with env.SL() as d:
        v = d.query(R.EscrowVault).filter(R.EscrowVault.escrow_id == eid).first()
        assert R.issue_vault_receipt(v, "HELD", "x", []) is None and R.issue_vault_receipt(v, "INCONCLUSIVE", "x", []) is None


def test_t126_no_secret_or_submission_text_reaches_the_receipt_or_the_logs(env, key, caplog, monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "jwt-secret-canary-123")
    monkeypatch.setenv("XRPL_SEED", "sEdCanarySeed0123456789abcdefg")
    caplog.set_level(logging.DEBUG)
    eid, tok = seed_vault(env, source="api", require_ai=False, criteria=None, task="Transfer the NFT", nft_dvp=True,
                          buyer_email="buyer-canary@example.com")
    work = "WORK-BODY-CANARY-ZZZ delivered"
    b = env.client.post("/evaluate", json={"escrow_id": eid, "work": work, "evaluate_token": tok}).json()
    jws = b["receipt"]
    pem = __import__("os").environ["RECEIPT_SIGNING_KEY"]
    blob = jws + json.dumps(jwt.decode(jws, options={"verify_signature": False})) + json.dumps(_jwks(env)) + env.client.get(f"/escrow/{eid}/receipt").text
    full_ff = R.decrypt_fulfillment(vault(env, eid).fulfillment)
    for secret in (full_ff, "A0228020", work, "WORK-BODY-CANARY", tok, "sEdCanarySeed", "jwt-secret-canary", "buyer-canary@example.com",
                   "BEGIN PRIVATE KEY", pem.splitlines()[1]):
        assert secret not in blob, secret[:12]
        assert secret not in caplog.text, secret[:12]
    assert "RECEIPT_SIGNING_KEY" not in caplog.text


def test_t127_verify_accepts_a_valid_receipt_and_rejects_a_tampered_or_wrongly_signed_one(env, key):
    eid, b = _dvp_pass(env)
    ok = env.client.post("/receipts/verify", json={"receipt": b["receipt"]}).json()
    assert ok["verified"] is True and ok["kid"] == "agenttrust-receipt-1" and ok["payload"]["payment_id"] == eid
    assert ok["matches"]["found"] is True and ok["matches"]["escrow_tx"]["match"] is True and ok["matches"]["drift"] == []
    head, payload, sig = b["receipt"].split(".")
    import base64
    body = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    body["verdict"] = "FAIL"
    forged = base64.urlsafe_b64encode(json.dumps(body, separators=(",", ":")).encode()).rstrip(b"=").decode()
    bad = env.client.post("/receipts/verify", json={"receipt": f"{head}.{forged}.{sig}"}).json()
    assert bad["verified"] is False and bad["error"] == "bad_signature" and bad["message"]
    other = ec.generate_private_key(ec.SECP256R1())                                          # same kid, different key
    claims = jwt.decode(b["receipt"], options={"verify_signature": False})
    wrong = jwt.encode(claims, other, algorithm="ES256", headers={"typ": "escrow-receipt+jwt", "kid": "agenttrust-receipt-1"})
    r = env.client.post("/receipts/verify", json={"receipt": wrong}).json()
    assert r["verified"] is False and r["error"] == "bad_signature"
    unk = jwt.encode(claims, other, algorithm="ES256", headers={"typ": "escrow-receipt+jwt", "kid": "someone-else"})
    assert env.client.post("/receipts/verify", json={"receipt": unk}).json()["error"] == "unknown_kid"
    assert env.client.post("/receipts/verify", json={"receipt": "not.a.jws"}).json()["verified"] is False
    assert env.client.post("/receipts/verify", json={"receipt": "abc"}).json()["error"] == "malformed"


def test_t127_the_issuer_must_equal_receipt_iss_and_a_foreign_vault_id_reports_found_false(env, key, monkeypatch):
    eid, b = _dvp_pass(env)
    monkeypatch.setenv("RECEIPT_ISS", "https://other.example")
    r = env.client.post("/receipts/verify", json={"receipt": b["receipt"]}).json()
    assert r["verified"] is False and r["error"] == "bad_issuer"
    monkeypatch.delenv("RECEIPT_ISS")
    claims = {**jwt.decode(b["receipt"], options={"verify_signature": False}), "payment_id": "NOT-OURS"}
    pem = __import__("os").environ["RECEIPT_SIGNING_KEY"]
    own = jwt.encode(claims, serialization.load_pem_private_key(pem.encode(), None), algorithm="ES256",
                     headers={"typ": "escrow-receipt+jwt", "kid": "agenttrust-receipt-1"})
    r2 = env.client.post("/receipts/verify", json={"receipt": own}).json()
    assert r2["verified"] is True and r2["matches"] == {"found": False}


def test_t128_get_escrow_and_the_receipt_route_return_the_same_jws_as_evaluate(env, key):
    eid, b = _dvp_pass(env)
    assert env.client.get(f"/escrow/{eid}").json()["receipt"] == b["receipt"]
    r = env.client.get(f"/escrow/{eid}/receipt")
    assert r.status_code == 200 and r.json() == {"receipt": b["receipt"], "jwks_url": "https://mcp.cryptovault.co.uk/.well-known/jwks.json"}
    plain, _ = seed_vault(env, source="api")
    assert env.client.get(f"/escrow/{plain}/receipt").status_code == 404
    assert env.client.get("/escrow/NOPE-NOPE/receipt").status_code == 404


def test_t129_auto_finish_setting_the_release_hash_refreshes_the_receipt_and_keeps_iat(env, key):
    eid, b = _dvp_pass(env)                                                                  # PASS, awaiting the NFT: not released yet
    first = _claims(env, b["receipt"])
    assert "transaction" not in first and "network_confirmation_id" not in first and vault(env, eid).release_tx_hash is None
    asyncio.run(R.auto_finish_escrow(escrow_id=eid))                                         # the env fixture's auto-finish sets release_tx_hash
    assert vault(env, eid).release_tx_hash == "AB" * 32
    later = vault(env, eid).receipt_jws
    c = _claims(env, later)
    assert later != b["receipt"] and c["status"] == "Success"
    assert c["transaction"] == c["network_confirmation_id"] == "AB" * 32
    assert c["iat"] == first["iat"] and c["issuedAt"] == first["issuedAt"]
    assert env.client.get(f"/escrow/{eid}/receipt").json()["receipt"] == later
    v = env.client.post("/receipts/verify", json={"receipt": b["receipt"]}).json()           # the older receipt still verifies, with drift reported
    assert v["verified"] is True and v["matches"]["drift"] == ["transaction"] and v["matches"]["current_receipt"] is False
    cur = env.client.post("/receipts/verify", json={"receipt": later}).json()
    assert cur["matches"]["drift"] == [] and cur["matches"]["current_receipt"] is True


def test_t129_a_non_dvp_pass_is_refreshed_the_same_way(env, key):
    eid, b = _pass(env)
    assert b["verdict"] == "PASS" and env.finishes == [eid]
    c = _claims(env, vault(env, eid).receipt_jws)
    assert c["transaction"] == "AB" * 32 and c["iat"] == _claims(env, b["receipt"])["iat"]


def test_t130_the_jwks_key_verifies_the_receipt_and_no_key_means_no_receipt_but_a_200(env, monkeypatch):
    monkeypatch.setenv("RECEIPT_SIGNING_KEY", _pem())
    RC._key_cache.clear()
    eid, b = _dvp_pass(env)
    jw = _jwks(env)
    assert len(jw["keys"]) == 1 and jw["keys"][0]["kty"] == "EC" and jw["keys"][0]["crv"] == "P-256" and "d" not in jw["keys"][0]
    assert jw["keys"][0]["kid"] == jwt.get_unverified_header(b["receipt"])["kid"]
    public = jwt.algorithms.ECAlgorithm.from_jwk(json.dumps(jw["keys"][0]))
    assert jwt.decode(b["receipt"], public, algorithms=["ES256"], options={"verify_aud": False})["payment_id"] == eid
    monkeypatch.delenv("RECEIPT_SIGNING_KEY")
    RC._key_cache.clear()
    r = env.client.post("/evaluate", json={"escrow_id": eid, "work": "again", "evaluate_token": "x"})
    eid2, b2 = _dvp_pass(env)
    assert b2["verdict"] == "PASS" and b2.get("receipt") is None
    assert env.client.get(f"/escrow/{eid2}").status_code == 200 and env.client.get(f"/escrow/{eid2}/receipt").status_code == 404
    assert env.client.get("/.well-known/jwks.json").json() == {"keys": []}
    assert env.client.post("/receipts/verify", json={"receipt": b["receipt"]}).json()["verified"] is False
    assert env.client.get("/health").status_code == 200


def test_t131_reference_is_the_sha256_of_the_canonical_job_terms_and_reads_are_stable(env, key):
    eid, b = _dvp_pass(env)
    v = vault(env, eid)
    terms = {"task_description": v.task_description, "criteria_v2": v.criteria_v2, "require_nft_proof": bool(v.require_nft_proof),
             "required_nft_issuer": v.required_nft_issuer, "required_domain": v.required_domain,
             "required_vc_issuer_did": v.required_vc_issuer_did, "nft_dvp": bool(v.nft_dvp), "amount_xrp": v.amount_xrp,
             "amount_rlusd": v.amount_rlusd, "currency": v.currency, "buyer_address": v.buyer_address,
             "worker_address": v.worker_address, "network": v.network}
    expected = hashlib.sha256(json.dumps(terms, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    assert _claims(env, b["receipt"])["reference"] == expected
    assert expected == RC.canonical_reference({**terms, "buyer_email": "x@y.z", "callback_url": "https://c/?t=1", "evaluate_token": "t"})
    g1, g2 = env.client.get(f"/escrow/{eid}").json()["receipt"], env.client.get(f"/escrow/{eid}").json()["receipt"]
    assert g1 == g2 == b["receipt"]
    assert env.client.get(f"/escrow/{eid}/receipt").json()["receipt"] == env.client.get(f"/escrow/{eid}/receipt").json()["receipt"]


class _ToTestClient:
    """httpx.AsyncClient stand-in that sends the MCP tool's REST call to the app under test."""
    def __init__(self, env): self.env = env
    def __call__(self, *a, **k): return self
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def post(self, url, json=None, **k):
        return self.env.client.post(url.split("mcp.cryptovault.co.uk", 1)[-1], json=json)


def test_t132_the_mcp_tool_verifies_a_receipt_and_is_on_the_full_server_only(env, key, monkeypatch):
    import mcp_server as M
    eid, b = _dvp_pass(env)
    monkeypatch.setattr(M.httpx, "AsyncClient", _ToTestClient(env))
    monkeypatch.setattr(M, "REFEREE_BASE", "https://mcp.cryptovault.co.uk")
    out = asyncio.run(M.verify_escrow_receipt(b["receipt"]))
    assert out["verified"] is True and out["payload"]["payment_id"] == eid and out["matches"]["found"] is True
    assert asyncio.run(M.verify_escrow_receipt("a.b.c"))["verified"] is False
    full = {t.name: t for t in asyncio.run(M.mcp.list_tools())}
    core = {t.name for t in asyncio.run(M.core_mcp.list_tools())}
    assert "verify_escrow_receipt" in full and "verify_escrow_receipt" not in core and len(core) == 10
    ann = full["verify_escrow_receipt"].annotations
    assert ann.readOnlyHint is True and ann.idempotentHint is True and ann.destructiveHint is False
    assert len(full) == R.TOOL_COUNT == 52
    assert "52 tools" in (__import__("pathlib").Path(R.__file__).parent / "server.json").read_text()


def test_t133_an_ai_off_receipt_has_no_verdict_hash_claim_and_verify_shows_no_null_live_mismatch(env, key):
    eid, b = _dvp_pass(env)                                                                  # require_ai_audit false, no AI call
    assert len(env.gemini_calls) == 0 and vault(env, eid).verdict_hash is None
    c = _claims(env, b["receipt"])
    assert "verdict_hash" not in c and c["verdict"] == "PASS"
    m = env.client.post("/receipts/verify", json={"receipt": b["receipt"]}).json()["matches"]
    assert m["verdict_hash"] == {"receipt": None, "live": None, "match": None}               # not {receipt: <hash>, live: null}
    assert m["drift"] == [] and m["escrow_tx"]["match"] is True
    # an AI-judged receipt still carries the stored hash and matches it
    sid, eid2 = seed_try_session(env)
    assert submit(env, sid, TRY_GOOD, True).json()["verdict"] == "PASS"
    jws = vault(env, eid2).receipt_jws
    m2 = env.client.post("/receipts/verify", json={"receipt": jws}).json()["matches"]
    assert m2["verdict_hash"]["match"] is True and m2["verdict_hash"]["live"] == vault(env, eid2).verdict_hash
    # a code-gate FAIL stores a hash, so its receipt carries and matches it
    eid3, tok3 = seed_vault(env, source="api", require_ai=True)
    f = _eval(env, eid3, tok3, "hello").json()
    m3 = env.client.post("/receipts/verify", json={"receipt": f["receipt"]}).json()["matches"]
    assert m3["verdict_hash"]["match"] is True and m3["drift"] == []


def test_t133_a_receipt_issued_before_7_0_36_with_a_computed_hash_loses_it_on_the_next_refresh(env, key):
    eid, b = _dvp_pass(env)
    claims = {**jwt.decode(b["receipt"], options={"verify_signature": False}), "verdict_hash": "ab" * 32}
    with env.SL() as d:
        v = d.query(R.EscrowVault).filter(R.EscrowVault.escrow_id == eid).first()
        v.receipt_jws = RC.sign(claims)                                                       # the 7.0.35 shape
        d.commit()
    assert _claims(env, vault(env, eid).receipt_jws)["verdict_hash"] == "ab" * 32
    asyncio.run(R.auto_finish_escrow(escrow_id=eid))                                          # release hash arrives: refresh
    c = _claims(env, vault(env, eid).receipt_jws)
    assert "verdict_hash" not in c and c["transaction"] == "AB" * 32 and c["iat"] == claims["iat"]
