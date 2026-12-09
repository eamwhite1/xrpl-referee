"""MPP "xrpl" charge (pull mode) on POST /audit (7.0.41). The XRP Ledger is a local stand-in; the signed blobs are real
(xrpl-py signs them), so the decode, hash and field checks run for real."""
import asyncio
import base64
import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from xrpl.core.binarycodec import decode as xdecode
from xrpl.models.amounts import IssuedCurrencyAmount
from xrpl.models.transactions import Payment
from xrpl.transaction import sign
from xrpl.wallet import Wallet

import mpp_xrpl as M
import referee as R
from tests.test_unified_pipeline import env, gemini_body, TRY_GOOD  # noqa: F401  (env is a fixture)

SECRET = "mpp-test-secret-" + "x" * 32
NET = "testnet"
AUDIT = {"task": "Write one sentence that explains what XRPL escrow is.", "work": TRY_GOOD}
TEMA = "tecNO_DST"


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def parse_www(value: str) -> dict:
    assert value.startswith("Payment ")
    return dict(re.findall(r'(\w+)="([^"]*)"', value))


class Ledger:
    """Stand-in for the XRP Ledger connection: remembers submitted blobs and answers submit and tx."""
    def __init__(self):
        self.submitted, self.engine, self.validated, self.result, self.delivered = [], "tesSUCCESS", True, "tesSUCCESS", None
        self.api2 = False
    def client(self):
        ledger = self
        class Client:
            def __init__(self, *a, **k): pass
            async def request(self, req):
                name = type(req).__name__
                if name == "SubmitOnly":
                    if req.tx_blob in ledger.submitted:
                        return type("R", (), {"result": {"engine_result": "tefPAST_SEQ"}})()
                    if ledger.engine in ("tesSUCCESS", "terQUEUED"):
                        ledger.submitted.append(req.tx_blob)                                                        # a rejected blob is not in any ledger
                    return type("R", (), {"result": {"engine_result": ledger.engine}})()
                blob = next((b for b in ledger.submitted if M.tx_hash_of_blob(b) == req.transaction.upper()), None)
                if blob is None:
                    return type("R", (), {"result": {"error": "txnNotFound"}})()
                tx = xdecode(blob)
                paid = tx["Amount"]
                if ledger.api2:                                                                                     # rippled API v2 names Amount DeliverMax
                    tx["DeliverMax"] = tx.pop("Amount")
                meta = {"TransactionResult": ledger.result, "delivered_amount": ledger.delivered or paid}
                return type("R", (), {"result": {"validated": ledger.validated, "hash": req.transaction.upper(), "ledger_index": 4242,
                                                  "tx_json": tx, "meta": meta}})()
        return Client


@pytest.fixture
def mpp(env, monkeypatch):
    monkeypatch.setenv("MPP_ENABLED", "1")
    monkeypatch.setenv("MPP_SECRET_KEY", SECRET)
    monkeypatch.setenv("MPP_XRPL_NETWORK", NET)
    led = Ledger()
    monkeypatch.setattr(R, "AsyncJsonRpcClient", led.client())

    async def nosleep(_): return None
    monkeypatch.setattr(asyncio, "sleep", nosleep)
    verdict = {"verdict": "PASS", "score": 92, "summary": "Accurate.", "details": "The work meets the task.",
               "criteria_met": ["task"], "criteria_failed": []}
    env.gemini_reply[0] = httpx.Response(200, json=gemini_body(raw_text=json.dumps(verdict)))
    env.ledger, env.payer = led, Wallet.create()
    return env


def challenge(env, body=None):
    r = env.client.post("/audit", json=body if body is not None else {})
    assert r.status_code == 402, r.text
    return r, parse_www(r.headers["www-authenticate"])


def credential(chal, wallet, *, amount=None, dest=None, invoice="derive", flags=0, source=None, payload=None, seq=1, tx_amount=None):
    req = json.loads(unb64u(chal["request"]))
    inv = M.invoice_id_for(chal["id"]) if invoice == "derive" else invoice
    tx = Payment(account=wallet.address, destination=dest or req["recipient"], amount=tx_amount if tx_amount is not None else (amount or req["amount"]),
                 fee="12", sequence=seq, last_ledger_sequence=100000, flags=flags, **({"invoice_id": inv} if inv else {}))
    blob = sign(tx, wallet).blob()
    cred = {"challenge": {k: chal[k] for k in ("id", "realm", "method", "intent", "request", "expires")},
            "source": source or f"did:pkh:xrpl:{NET}:{wallet.address}",
            "payload": payload if payload is not None else {"type": "transaction", "blob": blob}}
    return b64u(json.dumps(cred).encode()), blob


def pay(env, chal, wallet=None, body=None, **kw):
    header, blob = credential(chal, wallet or env.payer, **kw)
    return env.client.post("/audit", json=body if body is not None else AUDIT, headers={"Authorization": "Payment " + header}), blob


def assert_problem(r, slug, env_ledger=None):
    assert r.status_code == 402 and r.headers["content-type"].startswith("application/problem+json")
    b = r.json()
    assert b["type"] == "https://paymentauth.org/problems/" + slug and b["status"] == 402 and b["detail"]
    assert "WWW-Authenticate".lower() in r.headers and r.headers["www-authenticate"].startswith("Payment ")      # a fresh challenge
    assert r.headers["cache-control"] == "no-store" and "payment-required" in r.headers                         # and the x402 headers stay
    assert not re.search(r"\b(tec|tef|tem|ter|tes)[A-Z_]+", json.dumps(b))                                       # no raw ledger strings


# T141 -----------------------------------------------------------------------------------------------------------------
def test_t141_the_challenge_shape_and_the_spec_vector(mpp, monkeypatch):
    r, ch = challenge(mpp)
    assert r.headers["cache-control"] == "no-store"
    assert list(ch) == ["id", "realm", "method", "intent", "request", "expires"]
    assert ch["realm"] == "mcp.cryptovault.co.uk" and ch["method"] == "xrpl" and ch["intent"] == "charge"
    assert "=" not in ch["request"] and re.match(r"^[A-Za-z0-9_-]+$", ch["request"])
    raw = unb64u(ch["request"]).decode()
    req = json.loads(raw)
    assert raw == json.dumps(req, sort_keys=True, separators=(",", ":"))                                          # JCS
    xrp = next(a for a in r.json()["accepts"] if a["asset"] == "XRP")
    assert req["amount"] == xrp["amount"] and req["currency"] == "XRP" and req["recipient"] == R.PROTOCOL_WALLET
    assert req["methodDetails"]["network"] == NET and re.match(r"^[0-9a-f-]{36}$", req["methodDetails"]["reference"])
    assert set(req) == {"amount", "currency", "recipient", "methodDetails"}
    exp = datetime.strptime(ch["expires"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert 280 <= (exp - datetime.now(timezone.utc)).total_seconds() <= 305
    mac = hmac.new(SECRET.encode(), f"{ch['realm']}|xrpl|charge|{ch['request']}|{ch['expires']}||".encode(), hashlib.sha256).digest()
    assert ch["id"] == b64u(mac)
    assert r.json()["x402Version"] == 2 and "x-payment-required" in r.headers and "payment-required" in r.headers   # body and x402 headers stay
    monkeypatch.setenv("MPP_SECRET_KEY", "test-vector-secret")                                                    # the core spec's HMAC vector
    assert M.challenge_id("api.example.com", "tempo", "charge", "eyJhbW91bnQiOiIxMDAwMDAwIn0", "") == "X6v1eo7fJ76gAxqY0xN9Jd__4lUyDDYmriryOM-5FO4"
    assert M.invoice_id_for("abc") == hashlib.sha512(b"abc").hexdigest()[:64].upper()


def test_t141_the_premium_audit_challenge_carries_the_premium_fee(mpp):
    r, ch = challenge(mpp, {"require_consensus": True})
    xrp = next(a for a in r.json()["accepts"] if a["asset"] == "XRP")
    assert json.loads(unb64u(ch["request"]))["amount"] == xrp["amount"]
    _, std = challenge(mpp)
    assert int(json.loads(unb64u(ch["request"]))["amount"]) > int(json.loads(unb64u(std["request"]))["amount"])


# T142 -----------------------------------------------------------------------------------------------------------------
def _strip(r):
    b = r.json()
    for a in b["accepts"]:
        (a.get("extra") or {}).pop("invoiceId", None)
    hdr = json.loads(base64.b64decode(r.headers["payment-required"]))
    for a in hdr["accepts"]:
        (a.get("extra") or {}).pop("invoiceId", None)
    v1 = json.loads(base64.b64decode(r.headers["x-payment-required"]))
    return b, hdr, v1


def test_t142_the_x402_402_is_identical_when_mpp_is_off_and_ignores_a_payment_credential(env, monkeypatch):
    monkeypatch.delenv("MPP_ENABLED", raising=False)
    monkeypatch.setenv("MPP_SECRET_KEY", SECRET)
    off = env.client.post("/audit", json={})
    assert off.status_code == 402 and "www-authenticate" not in off.headers and "cache-control" not in off.headers
    monkeypatch.setenv("MPP_ENABLED", "1")
    on = env.client.post("/audit", json={})
    assert _strip(off) == _strip(on)                                                                              # body and every x402 header unchanged
    assert "www-authenticate" in on.headers
    monkeypatch.setenv("MPP_SECRET_KEY", "too short")                                                              # a weak secret keeps MPP off
    weak = env.client.post("/audit", json={})
    assert "www-authenticate" not in weak.headers and _strip(weak) == _strip(off)
    monkeypatch.delenv("MPP_ENABLED")
    cred = b64u(json.dumps({"challenge": {}, "source": "x", "payload": {}}).encode())
    r = env.client.post("/audit", json={}, headers={"Authorization": "Payment " + cred})                          # off: not a credential, plain 402
    assert r.status_code == 402 and "www-authenticate" not in r.headers and r.json()["x402Version"] == 2


# T143 -----------------------------------------------------------------------------------------------------------------
def test_t143_a_valid_pull_credential_pays_for_a_verdict_and_returns_a_receipt(mpp):
    _, ch = challenge(mpp)
    r, blob = pay(mpp, ch)
    assert r.status_code == 200, r.text
    assert r.json()["verdict"] == "PASS" and len(mpp.gemini_calls) == 1
    h = M.tx_hash_of_blob(blob)
    rec = json.loads(unb64u(r.headers["payment-receipt"]))
    assert rec["status"] == "success" and rec["method"] == "xrpl" and rec["reference"] == rec["txHash"] == h
    assert re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", rec["timestamp"]) and rec["ledgerIndex"] == 4242
    assert mpp.ledger.submitted == [blob]
    with mpp.SL() as d:
        rows = {p.payment_hash: p.purpose for p in d.query(R.PaymentLog).all()}
    assert rows[f"mpp:{ch['id']}"] == "mpp_claim" and rows[h] == "mpp_xrpl"


def test_t143_replay_of_the_same_credential_is_refused_without_a_second_submission_or_verdict(mpp):
    _, ch = challenge(mpp)
    header, blob = credential(ch, mpp.payer)
    ok = mpp.client.post("/audit", json=AUDIT, headers={"Authorization": "Payment " + header})
    assert ok.status_code == 200
    again = mpp.client.post("/audit", json=AUDIT, headers={"Authorization": "Payment " + header})
    assert_problem(again, "invalid-challenge")
    assert mpp.ledger.submitted == [blob] and len(mpp.gemini_calls) == 1 and "payment-receipt" not in again.headers
    # the same challenge with a freshly signed blob is also refused: one challenge, one payment
    header2, _ = credential(ch, mpp.payer, seq=2)
    assert_problem(mpp.client.post("/audit", json=AUDIT, headers={"Authorization": "Payment " + header2}), "invalid-challenge")
    # and the settled hash cannot be replayed through the x402 pay-then-send-the-hash path
    via_x402 = mpp.client.post("/audit", json=AUDIT, headers={"X-PAYMENT": M.tx_hash_of_blob(blob)})
    assert via_x402.status_code != 200 and len(mpp.gemini_calls) == 1


def test_t143_a_lowercase_invoice_id_and_a_credential_without_one_are_accepted(mpp):
    _, ch = challenge(mpp)
    assert pay(mpp, ch, invoice=M.invoice_id_for(ch["id"]).lower())[0].status_code == 200
    _, ch2 = challenge(mpp)
    assert pay(mpp, ch2, invoice=None)[0].status_code == 200                                                     # optional on the transaction path


# T144 -----------------------------------------------------------------------------------------------------------------
def test_t144_local_checks_refuse_before_anything_is_submitted(mpp):
    other = Wallet.create()
    _, ch = challenge(mpp)
    amount = json.loads(unb64u(ch["request"]))["amount"]
    cases = [
        ("tampered challenge amount", dict(), "invalid-challenge"),                                               # filled below
        ("pays 1 drop less", dict(tx_amount=str(int(amount) - 1)), "verification-failed"),
        ("pays 1 drop more", dict(tx_amount=str(int(amount) + 1)), "verification-failed"),
        ("wrong destination", dict(dest=other.address), "verification-failed"),
        ("wrong InvoiceID", dict(invoice="AB" * 32), "verification-failed"),
        ("source is someone else", dict(source=f"did:pkh:xrpl:{NET}:{other.address}"), "verification-failed"),
        ("mainnet DID on a testnet challenge", dict(source=f"did:pkh:xrpl:mainnet:{mpp.payer.address}"), "verification-failed"),
        ("malformed source", dict(source="not-a-did"), "malformed-credential"),
        ("bad source address", dict(source=f"did:pkh:xrpl:{NET}:rNotAnAddress"), "malformed-credential"),
        ("partial payment flag", dict(flags=0x00020000), "verification-failed"),
        ("issued currency amount", dict(tx_amount=IssuedCurrencyAmount(currency="USD", issuer=other.address, value="1")), "verification-failed"),
        ("hash payload", dict(payload={"type": "hash", "hash": "AB" * 32}), "verification-failed"),
        ("unknown payload type", dict(payload={"type": "channel"}), "malformed-credential"),
        ("blob is not hex", dict(payload={"type": "transaction", "blob": "zzzz"}), "malformed-credential"),
        ("blob is not a transaction", dict(payload={"type": "transaction", "blob": "ABCD"}), "malformed-credential"),
    ]
    for label, kw, slug in cases:
        if label == "tampered challenge amount":
            req = json.loads(unb64u(ch["request"]))
            req["amount"] = "1"
            forged = dict(ch, request=b64u(json.dumps(req, sort_keys=True, separators=(",", ":")).encode()))
            r, _ = pay(mpp, forged)
        else:
            _, c2 = challenge(mpp)
            r, _ = pay(mpp, c2, **kw)
        assert_problem(r, slug)
        assert mpp.ledger.submitted == [], label
    assert len(mpp.gemini_calls) == 0
    # a refused credential does not burn its challenge: the honest payment still goes through
    _, c3 = challenge(mpp)
    bad, _ = pay(mpp, c3, dest=other.address)
    assert_problem(bad, "verification-failed")
    assert pay(mpp, c3)[0].status_code == 200


def test_t144_expired_foreign_and_mismatched_challenges_are_refused(mpp):
    wallet = mpp.payer
    # expired: validly signed by us, issued ten minutes ago
    old = M.build_challenge(json.loads(unb64u(challenge(mpp)[1]["request"]))["amount"], R.PROTOCOL_WALLET, now=datetime.now(timezone.utc) - timedelta(minutes=10))
    ch = parse_www(old["header"])
    r, _ = pay(mpp, ch)
    assert_problem(r, "invalid-challenge")
    # forged id, another realm, another method, a header param
    _, good = challenge(mpp)
    for bad in (dict(good, id="A" * 43), dict(good, realm="evil.example"), dict(good, method="tempo"), dict(good, intent="session")):
        assert_problem(pay(mpp, bad)[0], "invalid-challenge")
    # a challenge issued for the standard audit does not pay for the premium one
    _, std = challenge(mpp)
    prem = pay(mpp, std, body=dict(AUDIT, require_consensus=True))[0]
    assert_problem(prem, "invalid-challenge")
    # a different recipient or network in a (validly signed) challenge
    req = json.loads(unb64u(std["request"]))
    for tweak in ({"recipient": Wallet.create().address}, {"currency": "USD"}, {"methodDetails": {"network": "mainnet", "reference": "x"}}):
        built = M.build_challenge(req["amount"], R.PROTOCOL_WALLET)
        forged_req = dict(json.loads(unb64u(built["request_b64"])), **tweak)
        rb = b64u(json.dumps(forged_req, sort_keys=True, separators=(",", ":")).encode())
        forged = {"id": M.challenge_id(M.REALM, M.METHOD, M.INTENT, rb, built["expires"]), "realm": M.REALM, "method": "xrpl",
                  "intent": "charge", "request": rb, "expires": built["expires"]}
        assert_problem(pay(mpp, forged)[0], "invalid-challenge")
    assert mpp.ledger.submitted == [] and len(mpp.gemini_calls) == 0
    assert wallet is mpp.payer


def test_t144_garbage_authorization_headers(mpp):
    for value in ("Payment !!!", "Payment " + b64u(b"not json"), "Payment " + b64u(b"[1,2]"), "Payment " + b64u(b'{"challenge":{}}'),
                  "Payment " + b64u(json.dumps({"challenge": {}, "payload": {}}).encode())):
        r = mpp.client.post("/audit", json=AUDIT, headers={"Authorization": value})
        assert_problem(r, "malformed-credential")
    r = mpp.client.post("/audit", json={}, headers={"Authorization": "Bearer abc"})
    assert r.status_code == 402 and r.headers["www-authenticate"].startswith("Payment ")                            # another scheme is not a credential


# T145 -----------------------------------------------------------------------------------------------------------------
def test_t145_ledger_side_failures_are_mapped_and_never_leak_raw_results(mpp):
    for engine, slug in (("tefPAST_SEQ", "verification-failed"), ("tecUNFUNDED_PAYMENT", "verification-failed"), ("temBAD_AMOUNT", "verification-failed"),
                         ("tefSOMETHING_NEW", "verification-failed")):
        mpp.ledger.engine, mpp.ledger.submitted = engine, []
        _, ch = challenge(mpp)
        r, _ = pay(mpp, ch)
        assert_problem(r, slug)
        # nothing was accepted by the ledger, so the challenge can be used again
        mpp.ledger.engine = "tesSUCCESS"
        assert pay(mpp, ch)[0].status_code == 200
    assert len(mpp.gemini_calls) == 4


def test_t145_a_failed_or_partial_settlement_is_refused_and_the_challenge_stays_spent(mpp):
    _, ch = challenge(mpp)
    mpp.ledger.result = "tecNO_DST"                                                                               # submitted, then failed on ledger
    r, blob = pay(mpp, ch)
    assert_problem(r, "verification-failed")
    assert mpp.ledger.submitted == [blob]
    mpp.ledger.result = "tesSUCCESS"
    assert_problem(pay(mpp, ch, seq=2)[0], "invalid-challenge")                                                   # submitted once: spent
    _, ch2 = challenge(mpp)
    mpp.ledger.delivered = "1"                                                                                    # tesSUCCESS but delivered less (partial)
    assert_problem(pay(mpp, ch2)[0], "verification-failed")
    mpp.ledger.delivered = "unavailable"
    _, ch3 = challenge(mpp)
    assert_problem(pay(mpp, ch3)[0], "verification-failed")
    assert len(mpp.gemini_calls) == 0


def test_t145_a_transaction_that_never_validates_times_out_cleanly(mpp):
    mpp.ledger.validated = False
    _, ch = challenge(mpp)
    r, _ = pay(mpp, ch)
    assert_problem(r, "verification-failed")
    assert "validated ledger" in r.json()["detail"] and len(mpp.gemini_calls) == 0
    assert_problem(pay(mpp, ch, seq=2)[0], "invalid-challenge")


def test_t145_no_secret_or_blob_appears_in_logs_or_responses(mpp, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    _, ch = challenge(mpp)
    r, blob = pay(mpp, ch)
    r2, _ = pay(mpp, ch)
    for text in (caplog.text, r.text, r2.text, json.dumps(dict(r2.headers))):
        assert SECRET not in text and blob not in text


def test_t143_a_ledger_that_reports_amount_as_delivermax_api_v2_is_verified(mpp):
    mpp.ledger.api2 = True                                                                                      # found by the live testnet run
    _, ch = challenge(mpp)
    r, blob = pay(mpp, ch)
    assert r.status_code == 200 and json.loads(unb64u(r.headers["payment-receipt"]))["txHash"] == M.tx_hash_of_blob(blob)


# T146 -----------------------------------------------------------------------------------------------------------------
def test_t146_the_wrong_network_error_names_the_source_format_that_is_expected(mpp):
    other = Wallet.create()
    _, ch = challenge(mpp)
    r, _ = pay(mpp, ch, source=f"did:pkh:xrpl:mainnet:{mpp.payer.address}")                                     # the fixture's network is testnet
    assert_problem(r, "verification-failed")
    assert f"did:pkh:xrpl:{NET}:<address>" in r.json()["detail"] and "different XRPL network" in r.json()["detail"]
    _, ch2 = challenge(mpp)
    r2, _ = pay(mpp, ch2, source="not-a-did")
    assert_problem(r2, "malformed-credential")
    assert f"did:pkh:xrpl:{NET}:<address>" in r2.json()["detail"]
    assert other.address not in r.text                                                                           # nothing echoed beyond the format


# T147 -----------------------------------------------------------------------------------------------------------------
def test_t147_stats_counts_each_paid_standalone_audit_once_and_not_the_claim_rows(mpp, monkeypatch):
    monkeypatch.setattr(R, "_stats_cache", {"value": None, "cached_at": 0})
    assert mpp.client.get("/stats").json()["paid_audits"] == 0
    _, ch = challenge(mpp)
    assert pay(mpp, ch)[0].status_code == 200
    with mpp.SL() as d:
        purposes = sorted(p.purpose for p in d.query(R.PaymentLog).all())
    assert purposes == ["mpp_claim", "mpp_xrpl"]                                                                  # two rows, one paid audit
    monkeypatch.setattr(R, "_stats_cache", {"value": None, "cached_at": 0})
    assert mpp.client.get("/stats").json()["paid_audits"] == 1
    now = datetime.now(timezone.utc)
    with mpp.SL() as d:
        d.add_all([R.PaymentLog(payment_hash="0xaa", purpose="usdc_base", escrow_id="audit-0xaa", created_at=now),          # another rail: counted
                   R.PaymentLog(payment_hash="x402evm:1", purpose="usdc_base_x402_claim", escrow_id="audit-1", created_at=now),   # a claim: not
                   R.PaymentLog(payment_hash="ESC1", purpose="xrp", escrow_id="TN-ABCD-1234", created_at=now)])                  # an escrow fee: not
        d.commit()
    monkeypatch.setattr(R, "_stats_cache", {"value": None, "cached_at": 0})
    s = mpp.client.get("/stats").json()
    assert s["paid_audits"] == 2 and s["total_audits"] == 0                                                       # total_audits keeps its meaning
