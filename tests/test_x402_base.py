"""Standard x402 v2 'exact' EVM payments on Base (7.0.39). The payer is the reference x402 Python client signing real
EIP-3009 authorizations. The facilitator is a local stand-in that checks the signature for real (EIP-712 recovery) and
settles with a fake transaction hash, so no network, no chain and no key is touched."""
import asyncio
import base64
import json
import secrets
import time
import types

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from eth_account import Account
from eth_account.messages import encode_typed_data
from x402 import x402ClientSync
from x402.http.utils import decode_payment_required_header, encode_payment_signature_header
from x402.mechanisms.evm.exact.register import register_exact_evm_client

import referee as R
import x402_evm as XE
from tests.test_unified_pipeline import env, seed_vault, vault, gemini_body, TRY_GOOD  # noqa: F401  (env is a fixture)

PAY_TO = Account.create().address                      # "our" receiving address on Base, generated here
MAINNET_USDC, SEPOLIA_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "0x036CbD53842c5426634e7929541eC2318f3dCF7e"
AUDIT_BODY = {"task": "Write one sentence that explains what XRPL escrow is.", "work": TRY_GOOD}


@pytest.fixture
def base(env, monkeypatch):
    monkeypatch.setattr(R, "BASE_WALLET_ADDRESS", PAY_TO)
    for k in ("X402_BASE_SEPOLIA_ENABLED", "X402_FACILITATOR_URL", "X402_FACILITATOR_URL_TESTNET", "CDP_API_KEY_ID", "CDP_API_KEY_SECRET"):
        monkeypatch.delenv(k, raising=False)
    verdict = {"verdict": "PASS", "score": 92, "summary": "Accurate.", "details": "The work meets the task.",
               "criteria_met": ["task"], "criteria_failed": []}                                           # the standalone /audit schema
    env.gemini_reply[0] = httpx.Response(200, json=gemini_body(raw_text=json.dumps(verdict)))
    return env


def _challenge(env):
    r = env.client.post("/audit", json=AUDIT_BODY)
    assert r.status_code == 402
    return r, decode_payment_required_header(r.headers["payment-required"])


def _client(network):
    c = x402ClientSync()
    register_exact_evm_client(c, Account.create(), networks=[network])
    return c


def _pay_header(env, network):
    _, required = _challenge(env)
    payload = _client(network).create_payment_payload(required)
    return payload, encode_payment_signature_header(payload)


def _recover(body):
    """What a facilitator does: EIP-712 recovery of the transferWithAuthorization signer, then the requirement checks."""
    p, r = body["paymentPayload"], body["paymentRequirements"]
    a, sig = p["payload"]["authorization"], p["payload"]["signature"]
    typed = {
        "types": {
            "EIP712Domain": [{"name": "name", "type": "string"}, {"name": "version", "type": "string"},
                             {"name": "chainId", "type": "uint256"}, {"name": "verifyingContract", "type": "address"}],
            "TransferWithAuthorization": [
                {"name": "from", "type": "address"}, {"name": "to", "type": "address"}, {"name": "value", "type": "uint256"},
                {"name": "validAfter", "type": "uint256"}, {"name": "validBefore", "type": "uint256"}, {"name": "nonce", "type": "bytes32"}],
        },
        "primaryType": "TransferWithAuthorization",
        "domain": {"name": r["extra"]["name"], "version": r["extra"]["version"], "chainId": int(r["network"].split(":")[1]), "verifyingContract": r["asset"]},
        "message": {"from": a["from"], "to": a["to"], "value": int(a["value"]), "validAfter": int(a["validAfter"]),
                    "validBefore": int(a["validBefore"]), "nonce": bytes.fromhex(a["nonce"][2:])},
    }
    signer = Account.recover_message(encode_typed_data(full_message=typed), signature=sig)
    ok = (signer.lower() == a["from"].lower() and a["to"].lower() == r["payTo"].lower() and int(a["value"]) >= int(r["amount"])
          and int(a["validBefore"]) > time.time())
    return ok, a["from"]


class Facilitator:
    def __init__(self): self.calls = []
    async def post(self, url, path, body):
        self.calls.append((url, path, body))
        ok, payer = _recover(body)
        if path == "/verify":
            return {"isValid": ok, "payer": payer, **({} if ok else {"invalidReason": "invalid_exact_evm_signature"})}
        return {"success": True, "transaction": "0x" + secrets.token_hex(32), "network": body["paymentRequirements"]["network"], "payer": payer}


@pytest.fixture
def facilitator(monkeypatch):
    f = Facilitator()
    async def fake(url, path, body): return await f.post(url, path, body)
    monkeypatch.setattr(XE, "_facilitator_post", fake)
    return f


# T137 ----------------------------------------------------------------------------------------------------------------
def test_t137_the_base_usdc_accept_is_the_standard_challenge(base):
    r, required = _challenge(base)
    body = r.json()
    entry = next(a for a in body["accepts"] if a["network"] == "eip155:8453")
    assert entry["scheme"] == "exact" and entry["asset"] == MAINNET_USDC and entry["payTo"] == PAY_TO
    assert entry["amount"] == "100000" and entry["maxTimeoutSeconds"] == 300
    assert entry["extra"]["name"] == "USD Coin" and entry["extra"]["version"] == "2"
    assert entry["extra"]["contractAddress"] == MAINNET_USDC and entry["extra"]["headerName"] == "X-PAYMENT"      # old clients keep working
    assert "PAYMENT-SIGNATURE" in entry["extra"]["instruction"] and "resource" not in entry
    assert not any(a["network"] == "eip155:84532" for a in body["accepts"])                                       # Sepolia is off by default
    assert any(a.network == "eip155:8453" for a in required.accepts)                                           # the SDK parses it as standard
    v1 = json.loads(base64.b64decode(r.headers["x-payment-required"]))
    e1 = next(a for a in v1["accepts"] if a["network"] == "eip155:8453")
    assert e1["asset"] == MAINNET_USDC and e1["maxAmountRequired"] == "100000" and e1["amount"] == "100000"
    assert e1["resource"] == "/audit" and e1["extra"]["name"] == "USD Coin" and e1["extra"]["version"] == "2"
    xrp = next(a for a in body["accepts"] if a["asset"] == "XRP")
    rl = next(a for a in body["accepts"] if a["asset"] == "RLUSD")
    assert xrp["payTo"] == R.PROTOCOL_WALLET and rl["payTo"] == R.PROTOCOL_WALLET and rl["amount"] == str(R.MIN_FEE_USD)   # untouched


def test_t137_wellknown_payment_required_carries_the_same_base_accept_and_sepolia_only_when_enabled(base, monkeypatch):
    acc = base.client.get("/.well-known/payment-required").json()["accepts"]
    e = next(a for a in acc if a["network"] == "eip155:8453")
    assert e["asset"] == MAINNET_USDC and e["extra"]["name"] == "USD Coin" and e["extra"]["version"] == "2" and e["amount"] == "100000"
    assert not any(a["network"] == "eip155:84532" for a in acc)
    monkeypatch.setenv("X402_BASE_SEPOLIA_ENABLED", "1")
    s = next(a for a in base.client.get("/.well-known/payment-required").json()["accepts"] if a["network"] == "eip155:84532")
    assert s["asset"] == SEPOLIA_USDC and s["extra"]["name"] == "USDC" and s["extra"]["version"] == "2" and s["amount"] == "100000"
    body, _ = _challenge(base)[0].json(), None
    assert any(a["network"] == "eip155:84532" for a in body["accepts"])


# T138 ----------------------------------------------------------------------------------------------------------------
def test_t138_a_standard_x402_client_pays_on_base_sepolia_and_gets_a_verdict(base, facilitator, monkeypatch):
    monkeypatch.setenv("X402_BASE_SEPOLIA_ENABLED", "1")
    payload, header = _pay_header(base, "eip155:84532")
    acc = payload.accepted
    assert acc.network == "eip155:84532" and acc.asset == SEPOLIA_USDC and acc.amount == "100000"
    r = base.client.post("/audit", json=AUDIT_BODY, headers={"PAYMENT-SIGNATURE": header})
    assert r.status_code == 200, r.text
    assert r.json()["verdict"] == "PASS" and len(base.gemini_calls) == 1
    settled = json.loads(base64.b64decode(r.headers["payment-response"]))
    assert settled["success"] is True and settled["transaction"].startswith("0x") and settled["network"] == "eip155:84532"
    assert [c[1] for c in facilitator.calls] == ["/verify", "/settle"]
    assert facilitator.calls[0][0] == "https://x402.org/facilitator"
    sent = facilitator.calls[0][2]
    assert sent["x402Version"] == 2 and sent["paymentRequirements"]["payTo"] == PAY_TO and sent["paymentRequirements"]["amount"] == "100000"
    assert sent["paymentPayload"]["payload"]["authorization"]["from"] == settled["payer"]
    # the same signed authorization cannot buy a second verdict
    again = base.client.post("/audit", json=AUDIT_BODY, headers={"PAYMENT-SIGNATURE": header})
    assert again.status_code == 403 and "already used" in again.json()["detail"] and len(base.gemini_calls) == 1
    # and the settled transaction hash cannot be replayed through the pay-then-send-the-hash path
    replay = base.client.post("/audit", json=AUDIT_BODY, headers={"X-PAYMENT": settled["transaction"]})
    assert replay.status_code == 403 and len(base.gemini_calls) == 1


def test_t138_a_mainnet_payment_goes_through_the_cdp_facilitator(base, facilitator, monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    monkeypatch.setenv("CDP_API_KEY_ID", "key-id-123")
    monkeypatch.setenv("CDP_API_KEY_SECRET", pem)
    _, header = _pay_header(base, "eip155:8453")
    r = base.client.post("/audit", json=AUDIT_BODY, headers={"PAYMENT-SIGNATURE": header})
    assert r.status_code == 200 and r.json()["verdict"] == "PASS"
    assert facilitator.calls[0][0] == "https://api.cdp.coinbase.com/platform/v2/x402"
    assert facilitator.calls[0][2]["paymentRequirements"]["asset"] == MAINNET_USDC


# T139 ----------------------------------------------------------------------------------------------------------------
def test_t139_we_verify_against_our_own_requirement_not_the_callers_copy(base, facilitator, monkeypatch):
    monkeypatch.setenv("X402_BASE_SEPOLIA_ENABLED", "1")
    # a caller that signs for a different recipient
    _, required = _challenge(base)
    for e in required.accepts:
        if e.network == "eip155:84532":
            e.pay_to = Account.create().address
    p = _client("eip155:84532").create_payment_payload(required)
    r = base.client.post("/audit", json=AUDIT_BODY, headers={"PAYMENT-SIGNATURE": encode_payment_signature_header(p)})
    assert r.status_code == 402 and "different address" in r.json()["error"] and facilitator.calls == []
    # a caller that signs for less than the price
    _, required = _challenge(base)
    for e in required.accepts:
        if e.network == "eip155:84532":
            e.amount = "1"
    p = _client("eip155:84532").create_payment_payload(required)
    r = base.client.post("/audit", json=AUDIT_BODY, headers={"PAYMENT-SIGNATURE": encode_payment_signature_header(p)})
    assert r.status_code == 402 and "required" in r.json()["error"] and facilitator.calls == [] and len(base.gemini_calls) == 0
    # a network we do not offer
    _, h = _pay_header(base, "eip155:84532")
    monkeypatch.delenv("X402_BASE_SEPOLIA_ENABLED")
    r = base.client.post("/audit", json=AUDIT_BODY, headers={"PAYMENT-SIGNATURE": h})
    assert r.status_code == 402 and "Unsupported network" in r.json()["error"]


def test_t139_an_invalid_signature_gets_a_fresh_402_and_a_failed_payment_can_be_retried(base, monkeypatch):
    monkeypatch.setenv("X402_BASE_SEPOLIA_ENABLED", "1")
    state = {"valid": False}
    async def fake(url, path, body):
        if path == "/verify":
            return {"isValid": state["valid"], "invalidReason": "invalid_exact_evm_signature"}
        return {"success": True, "transaction": "0x" + "ab" * 32, "network": body["paymentRequirements"]["network"], "payer": "0xp"}
    monkeypatch.setattr(XE, "_facilitator_post", fake)
    _, header = _pay_header(base, "eip155:84532")
    r = base.client.post("/audit", json=AUDIT_BODY, headers={"PAYMENT-SIGNATURE": header})
    assert r.status_code == 402 and "invalid_exact_evm_signature" in r.json()["error"] and r.json()["accepts"]
    assert len(base.gemini_calls) == 0
    state["valid"] = True                                                                           # the claim was released: retry works
    assert base.client.post("/audit", json=AUDIT_BODY, headers={"PAYMENT-SIGNATURE": header}).status_code == 200


def test_t139_unconfigured_or_unreachable_facilitators_answer_503_and_the_hash_path_still_works(base, monkeypatch):
    # mainnet with no CDP key: 503 that points at the old path, and nothing is claimed or served
    _, header = _pay_header(base, "eip155:8453")
    r = base.client.post("/audit", json=AUDIT_BODY, headers={"PAYMENT-SIGNATURE": header})
    assert r.status_code == 503 and "X-PAYMENT" in r.json()["detail"] and len(base.gemini_calls) == 0
    monkeypatch.setenv("CDP_API_KEY_ID", "k")
    monkeypatch.setenv("CDP_API_KEY_SECRET", "not a key")
    assert base.client.post("/audit", json=AUDIT_BODY, headers={"PAYMENT-SIGNATURE": header}).status_code == 503
    # the pay-then-send-the-hash path, with the Base RPC mocked, is unchanged
    tx = "0x" + "cd" * 32
    pad = lambda a: "0x" + a.lower().replace("0x", "").zfill(64)
    receipt = {"status": "0x1", "logs": [{"address": MAINNET_USDC, "topics": [R._USDC_TRANSFER_TOPIC, pad("0x" + "11" * 20), pad(PAY_TO)],
                                         "data": hex(100000)}]}
    class Rpc:
        def __init__(self, *a, **k): self.real = _REAL(*a, **k)
        async def __aenter__(self): await self.real.__aenter__(); return self
        async def __aexit__(self, *a): return await self.real.__aexit__(*a)
        async def post(self, url, **kw):
            if url == R.BASE_RPC_URL:
                return types.SimpleNamespace(json=lambda: {"result": receipt})
            return await self.real.post(url, **kw)
        def __getattr__(self, n): return getattr(self.real, n)
    _REAL = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", Rpc)
    from sqlalchemy import event as _ev                     # SQLite cannot read the server default NOW(); Postgres can
    _set = lambda mapper, conn, target: setattr(target, "created_at", __import__("datetime").datetime.now())
    _ev.listen(R.PaymentLog, "before_insert", _set)
    monkeypatch.setattr(_ev, "_noop", None, raising=False)
    ok = base.client.post("/audit", json=AUDIT_BODY, headers={"X-PAYMENT": tx})
    assert ok.status_code == 200 and ok.json()["verdict"] == "PASS"
    with base.SL() as d:                                                                                         # recorded, so the hash is single use
        assert d.query(R.PaymentLog).filter(R.PaymentLog.payment_hash == tx).count() == 1
    _ev.remove(R.PaymentLog, "before_insert", _set)


def test_t139_the_facilitator_http_layer_sends_the_standard_body_and_a_cdp_bearer_token(monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    monkeypatch.setenv("CDP_API_KEY_ID", "key-id-123")
    monkeypatch.setenv("CDP_API_KEY_SECRET", pem)
    seen = []
    class Http:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None, headers=None):
            seen.append((url, json, headers))
            return types.SimpleNamespace(status_code=200, json=lambda: {"isValid": True})
    monkeypatch.setattr(XE.httpx, "AsyncClient", Http)
    out = asyncio.run(XE._facilitator_post(XE.CDP_FACILITATOR, "/verify", {"x402Version": 2}))
    url, body, headers = seen[0]
    assert out == {"isValid": True} and url == "https://api.cdp.coinbase.com/platform/v2/x402/verify" and body == {"x402Version": 2}
    tok = headers["Authorization"].removeprefix("Bearer ")
    claims = jwt.decode(tok, key.public_key(), algorithms=["ES256"])
    assert claims["sub"] == "key-id-123" and claims["iss"] == "cdp" and claims["uris"] == ["POST api.cdp.coinbase.com/platform/v2/x402/verify"]
    assert jwt.get_unverified_header(tok)["kid"] == "key-id-123" and "BEGIN" not in json.dumps(headers)
    seen.clear()                                                                                    # x402.org needs no key
    asyncio.run(XE._facilitator_post(XE.X402_ORG_FACILITATOR, "/verify", {}))
    assert "Authorization" not in seen[0][2]


def test_t139_a_garbage_payment_signature_still_gets_the_xrpl_error_and_xrpl_payments_are_not_misrouted(base):
    r = base.client.post("/audit", json=AUDIT_BODY, headers={"PAYMENT-SIGNATURE": "not-base64-json"})
    assert r.status_code == 400 and "invalid_tx_blob" in r.json()["detail"]
    xrpl_like = base64.b64encode(json.dumps({"x402Version": 2, "accepted": {"network": "xrpl:0", "scheme": "exact"}, "payload": {}}).encode()).decode()
    r = base.client.post("/audit", json=AUDIT_BODY, headers={"PAYMENT-SIGNATURE": xrpl_like})
    assert r.status_code == 400 and "invalid_tx_blob" in r.json()["detail"]
