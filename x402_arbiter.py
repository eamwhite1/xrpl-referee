"""AgentTrust as an arbiter for the x402 `auth-capture` scheme on XRPL.

Base URL: https://mcp.cryptovault.co.uk/x402/arbiter

Scheme: https://github.com/Meredithhelipigeon/x402-xrpl-auth-capture (specs/scheme_auth_capture_xrpl.md).
The buyer's XRP sits in a native XRPL Escrow guarded by a PREIMAGE-SHA-256 condition and a CancelAfter deadline.
This arbiter holds the preimage, judges the seller's delivery, and on PASS submits EscrowFinish. If it never does,
anyone may EscrowCancel after the deadline and the funds return to the buyer. XRP only. Full capture only.

The feature is OFF unless X402_ARBITER_ENABLED=1 and X402_ARBITER_SEED is set (a dedicated order-signing key, never
the fee wallet). Mainnet (xrpl:0) also needs X402_ARBITER_MAINNET=1. When off, every route answers
503 {"error": "x402 arbiter not enabled"}.

--------------------------------------------------------------------------------------------------------------------
WIRE FORMAT (copied from the spec, packages/auth-capture-xrpl/src/arbiter.ts and apps/arbiter-stub/src/index.ts)
--------------------------------------------------------------------------------------------------------------------
POST /orders                      (HttpArbiterClient.createOrder; the stub answers 201)
  request : {"network": "xrpl:0"|"xrpl:1", "payTo": "r...", "amount": "<drops>", "asset": "XRP",
             "resource": "<optional string>", "terms": <optional, see below>}
  response: {"orderId": "ord_<16 hex>", "condition": "A0258020<64 hex>810120", "captureDeadline": <unix seconds>,
             "captureAuthorizer": "r...", "captureAuthorizerPublicKey": "<hex>", "orderSignature": "<hex>"}

GET /orders/{id}                  -> the order above plus
  {"status": "created|funded|passed|failed|finished|reclaimed", "network", "payTo", "amount", "asset", "resource",
   "escrow": {"owner": "r...", "offerSequence": <int>, "txHash": "<hash>"}}      404 if unknown

POST /orders/{id}/funding         (HttpArbiterClient.recordFunding)
  request : {"owner": "r...", "offerSequence": <int>, "txHash": "<EscrowCreate hash>"}
  response: the order view above (200). The EscrowCreate is fetched from the validated ledger by txHash and every field is
            checked (TransactionType, Account, Destination, Amount, Condition, CancelAfter, FinishAfter absent, Sequence,
            tesSUCCESS). 422 {"error": "...", "field": "<the field that mismatched>"} leaves the order `created`;
            409 if the order is already funded by a different transaction.

POST /orders/{id}/delivery        (HttpArbiterClient.submitDelivery)
  request : {"body": "<exact delivered bytes as a string>", "sellerSignature": "<hex>", "sellerPublicKey": "<hex>",
             "submittedBy": "buyer"|"seller"}
  response: a signed receipt (200). The signed fields are the spec's ArbiterReceipt
            {"orderId", "verdict": "PASS"|"FAIL", "reason"?, "escrow"?: {"owner", "offerSequence"}, "finishTxHash"?,
             "deliveryHash", "issuedAt": <unix seconds>, "signer": "r...", "signerPublicKey": "<hex>", "signature": "<hex>"}
            plus AgentTrust's snake_case fields order_id, gates [{"name", "result"}], delivery_sha256, escrow_tx, finish_tx,
            network, issued_at, note. signature is over sha256 of the canonical JSON of every other field, so a stock
            verifyReceipt still passes. The receipt never contains the delivered body, the fulfillment or any seed.
  errors  : 400 missing fields, 422 delivery signature rejected, 409 order not funded yet. Error bodies: {"error": "..."}.

Seller delivery signature: the seller signs sha256(orderId + "\\n" + body) (uppercase hex, UTF-8) with the key of its
payTo account (master key: the public key must derive to payTo).
Order signature: sign sha256(canonical JSON of {domain: "x402-auth-capture-xrpl-order-v1", network, orderId,
condition (uppercase), captureDeadline (int), captureAuthorizer, payTo, amount, asset}); canonical JSON sorts keys,
has no whitespace, and drops undefined fields. The signature is an XRPL key signature over the 32 digest bytes
(Ed25519, or secp256k1 ECDSA DER over SHA-512Half), as ripple-keypairs `sign(digestHex, privateKey)` produces.

AgentTrust additions (not in the stub): optional `terms` / top-level `requirements` and `ai_criteria` on POST /orders
(see _parse_requirements), optional `lockSeconds`, the mainnet verification fee on POST /orders (existing x402 402 and free
escrows), per-IP and per-seller rate limits, and GET /.well-known for discovery.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("RefereeBot")

ORDER_SIGNATURE_DOMAIN = "x402-auth-capture-xrpl-order-v1"
RIPPLE_EPOCH = 946684800
FINISH_MARGIN_SECONDS = 60          # deliveries are only judged (and finished) before CancelAfter minus this; ledger close time is coarse
FUNDING_MIN_REMAINING_SECONDS = 120  # an escrow must still have at least this long to run when it is recorded
CANCEL_AFTER_TOLERANCE_SECONDS = 5
ORDER_EXPIRY_GRACE_SECONDS = 3600    # an order that never resolved becomes `reclaimed` this long after its deadline
DEFAULT_LOCK_SECONDS = 300           # the stock buyer client accepts at most 600 s; stay well inside it
MIN_LOCK_SECONDS = 300
MAX_LOCK_SECONDS = 7 * 24 * 3600
MAX_BODY_CHARS = 262144
MAX_AI_CRITERIA_CHARS = 1000
NETWORKS = {"xrpl:1": "testnet", "xrpl:0": "mainnet"}
GATES = ("exact_match", "regex", "sha256_of", "json_schema")
_GATE_FIELD = {"exact_match": "expected_value", "regex": "pattern", "sha256_of": "expected_hash", "json_schema": "schema"}
_ADDRESS_RE = re.compile(r"^r[1-9A-HJ-NP-Za-km-z]{24,34}$")

_order_locks: dict = {}
_order_buckets: dict = {}
# The stock seller scheme creates one order per 402 (probes included), so the limits are per hour and generous enough for a
# busy seller, tight enough to stop spam. One key per client IP hash and one per seller address.
ORDERS_PER_HOUR_PER_IP = 120
ORDERS_PER_HOUR_PER_SELLER = 60
FUNDING_LOOKUP_ATTEMPTS = 4          # the facilitator settles, then tells us; the ledger node may need a moment to show the transaction
FUNDING_LOOKUP_DELAY_SECONDS = 2.0
FINISH_ATTEMPTS = 3                  # a public XRPL node sometimes drops a request; retry before telling the caller to resend
FINISH_RETRY_DELAY_SECONDS = 3.0

router = APIRouter(prefix="/x402/arbiter", tags=["x402-arbiter"],
                   include_in_schema=os.getenv("X402_ARBITER_ENABLED", "") == "1")


def _ref():
    import referee
    return referee


class ArbiterError(Exception):
    def __init__(self, status: int, message: str, extra: Optional[dict] = None):
        self.status, self.message, self.extra = status, message, extra or {}


def _err(status: int, message: str, extra: Optional[dict] = None) -> JSONResponse:
    return JSONResponse({"error": message, **(extra or {})}, status_code=status)


# --------------------------------------------------------------------------- keys and signing
def _enabled() -> bool:
    return os.getenv("X402_ARBITER_ENABLED", "") == "1" and bool(os.getenv("X402_ARBITER_SEED"))


def _wallet():
    """The dedicated order-signing wallet. The seed never leaves this function."""
    from xrpl.wallet import Wallet
    seed = os.getenv("X402_ARBITER_SEED") or ""
    try:
        return Wallet.from_seed(seed)
    except Exception:
        raise ArbiterError(503, "x402 arbiter not enabled")


def canonical_json(value: Any) -> str:
    """JSON with keys sorted at every level, no whitespace, None fields dropped (matches the reference canonicalJson)."""
    if value is None or not isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, list):
        return "[" + ",".join(canonical_json(v) for v in value) + "]"
    items = sorted((k, v) for k, v in value.items() if v is not None)
    return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + canonical_json(v) for k, v in items) + "}"


def _digest_hex(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest().upper()


def order_terms(order: dict) -> dict:
    return {"domain": ORDER_SIGNATURE_DOMAIN, "network": order["network"], "orderId": order["orderId"],
            "condition": order["condition"].upper(), "captureDeadline": int(order["captureDeadline"]),
            "captureAuthorizer": order["captureAuthorizer"], "payTo": order["payTo"],
            "amount": order["amount"], "asset": order["asset"]}


def _sign_hex(digest_hex: str, wallet) -> str:
    from xrpl.core import keypairs
    return keypairs.sign(bytes.fromhex(digest_hex), wallet.private_key).upper()


def _verify_hex(digest_hex: str, signature_hex: str, public_key: str) -> bool:
    from xrpl.core import keypairs
    try:
        return bool(keypairs.is_valid_message(bytes.fromhex(digest_hex), bytes.fromhex(signature_hex), public_key))
    except Exception:
        return False


def delivery_hash(order_id: str, body: str) -> str:
    if not order_id or "\n" in order_id:
        raise ValueError("orderId must be non-empty and must not contain a newline")
    return hashlib.sha256(f"{order_id}\n{body}".encode("utf-8")).hexdigest().upper()


def _sign_receipt(wallet, fields: dict) -> dict:
    fields = {**fields, "signer": wallet.address, "signerPublicKey": wallet.public_key}
    return {**fields, "signature": _sign_hex(_digest_hex(fields), wallet)}


# --------------------------------------------------------------------------- request parsing
def _parse_requirements(body: dict) -> tuple:
    """Gates in the existing criteria format: [{"gate": "exact_match", "expected_value": "..."}, ...] plus optional
    ai_criteria (plain text). Read from body.terms first, then the top level. Returns (criteria_list, ai_text)."""
    terms = body.get("terms") if isinstance(body.get("terms"), dict) else {}
    reqs = terms.get("requirements", body.get("requirements"))
    ai = terms.get("ai_criteria", body.get("ai_criteria"))
    if not isinstance(reqs, list) or not reqs:
        raise ArbiterError(422, "order has no checkable requirement: send at least one code gate in terms.requirements "
                                "(exact_match, regex, sha256_of or json_schema)")
    criteria = []
    for i, g in enumerate(reqs):
        if not isinstance(g, dict):
            raise ArbiterError(422, f"requirement {i + 1} must be an object")
        gate = g.get("gate") or g.get("type")
        if gate not in GATES:
            raise ArbiterError(422, f"requirement {i + 1}: gate must be one of {', '.join(GATES)}")
        field = _GATE_FIELD[gate]
        if field not in g:
            raise ArbiterError(422, f"requirement {i + 1}: a {gate} gate needs '{field}'")
        crit = {"id": f"g{i + 1}", "type": "code", "gate": gate, field: g[field],
                "description": str(g.get("description") or f"Delivery {gate.replace('_', ' ')} check")[:200]}
        extra = set(g) - {"gate", "type", field, "description", "id"}
        if extra:
            raise ArbiterError(422, f"requirement {i + 1}: unknown field(s) {sorted(extra)[:3]}")
        criteria.append(crit)
    try:
        _ref()._validate_criteria_v2(criteria)
    except Exception as e:                                           # HTTPException from the shared validator
        raise ArbiterError(422, f"invalid requirements: {getattr(e, 'detail', str(e))}")
    if ai is not None:
        if not isinstance(ai, str) or not ai.strip() or len(ai) > MAX_AI_CRITERIA_CHARS:
            raise ArbiterError(422, f"ai_criteria must be plain text of 1 to {MAX_AI_CRITERIA_CHARS} characters")
        ai = ai.strip()
    return criteria, ai


async def _read_json(request: Request) -> dict:
    try:
        data = json.loads((await request.body()) or b"{}")
    except Exception:
        raise ArbiterError(400, "body must be a JSON object")
    if not isinstance(data, dict):
        raise ArbiterError(400, "body must be a JSON object")
    return data


def _check_enabled(network: Optional[str] = None) -> None:
    if not _enabled():
        raise ArbiterError(503, "x402 arbiter not enabled")
    if network == "xrpl:0" and os.getenv("X402_ARBITER_MAINNET", "") != "1":
        raise ArbiterError(403, "x402 arbiter mainnet (xrpl:0) is not enabled; use xrpl:1")


def _order_view(row) -> dict:
    w = _wallet()
    view = {"orderId": row.id, "condition": row.condition, "captureDeadline": int(row.cancel_after),
            "captureAuthorizer": w.address, "captureAuthorizerPublicKey": w.public_key,
            "orderSignature": None, "status": row.status, "network": row.network, "payTo": row.seller, "amount": row.amount_drops,
            "asset": "XRP", "resource": row.resource}
    meta = json.loads(row.requirements_json or "{}")
    view["orderSignature"] = meta.get("orderSignature")
    if row.buyer and row.escrow_sequence is not None:
        view["escrow"] = {"owner": row.buyer, "offerSequence": int(row.escrow_sequence), "txHash": row.escrow_tx_hash}
    return view


def _rate_ok(checks: list) -> bool:
    """Sliding one-hour windows. `checks` is [(key, limit), ...]. A request is counted against every key only if all are under
    their limit, so a refused request does not eat into the other keys' allowance."""
    now = time.time()
    if len(_order_buckets) > 20000:
        _order_buckets.clear()
    buckets = {}
    for key, limit in checks:
        buckets[key] = [t for t in _order_buckets.get(key, []) if now - t < 3600]
        _order_buckets[key] = buckets[key]
        if len(buckets[key]) >= limit:
            return False
    for key in buckets:
        _order_buckets[key].append(now)
    return True


def _lock(order_id: str) -> asyncio.Lock:
    if len(_order_locks) > 5000:
        _order_locks.clear()
    return _order_locks.setdefault(order_id, asyncio.Lock())


# --------------------------------------------------------------------------- ledger helpers
def _xrpl_client(network: str):
    ref = _ref()
    return ref.AsyncJsonRpcClient(ref._xrpl_url_for_network("testnet") if network == "xrpl:1" else ref.XRPL_URL)


async def _fetch_escrow_create(network: str, tx_hash: str):
    """The validated transaction as (tx_json, meta, validated), or None when the ledger does not know it."""
    from xrpl.models.requests import Tx
    res = await _xrpl_client(network).request(Tx(transaction=tx_hash))
    result = getattr(res, "result", {}) or {}
    if result.get("error") == "txnNotFound":
        return None
    if result.get("error"):
        raise RuntimeError(f"tx: {result.get('error')}")
    return (result.get("tx_json") or result), (result.get("meta") or {}), bool(result.get("validated"))


async def _escrow_exists(network: str, owner: str, sequence: int):
    """True while the escrow object is on the ledger, False once it is gone, None if the ledger could not be read."""
    from xrpl.models.requests import LedgerEntry
    from xrpl.models.requests.ledger_entry import Escrow
    try:
        res = await _xrpl_client(network).request(LedgerEntry(escrow=Escrow(owner=owner, seq=sequence), ledger_index="validated"))
    except Exception:
        return None
    result = getattr(res, "result", {}) or {}
    if result.get("node"):
        return True
    return False if result.get("error") == "entryNotFound" else None


async def _submit_finish(network: str, owner: str, sequence: int, fulfillment: str, condition: str) -> str:
    """EscrowFinish from the existing release signer for this network. Returns the validated transaction hash."""
    ref = _ref()
    from xrpl.models.transactions import EscrowFinish
    net = "testnet" if network == "xrpl:1" else "mainnet"
    wallet = ref._referee_wallet_for_network(net)
    if wallet is None:
        raise RuntimeError("release signer not configured")
    tx = EscrowFinish(account=wallet.address, owner=owner, offer_sequence=int(sequence), fulfillment=fulfillment.upper(),
                      condition=condition.upper(), fee=ref._calc_finish_fee(fulfillment))
    async with ref._get_submit_lock(net):
        result = await ref.async_submit_and_wait(tx, _xrpl_client(network), wallet)
    return result.result.get("hash") or ""


async def _screen(address: str, order_id: str) -> None:
    sanctioned, _ = await _ref().is_wallet_sanctioned(address, escrow_id=order_id)
    if sanctioned:
        raise ArbiterError(403, "address blocked by OFAC SDN screening")


# --------------------------------------------------------------------------- routes
@router.get("/.well-known")
async def discovery():
    try:
        _check_enabled()
        w = _wallet()
    except ArbiterError as e:
        return _err(e.status, e.message)
    networks = ["xrpl:1"] + (["xrpl:0"] if os.getenv("X402_ARBITER_MAINNET", "") == "1" else [])
    return {
        "name": "AgentTrust arbiter",
        "scheme": "auth-capture",
        "paymentFlow": "escrow",
        "status": "pre-release",
        "networks": networks,
        "assets": ["XRP"],
        "captureAuthorizer": w.address,
        "captureAuthorizerPublicKey": w.public_key,
        "gates": list(GATES),
        "ai_criteria": True,
        "fee": {"xrpl:1": "free",
                "xrpl:0": "$0.10 verification fee paid by the seller through the x402 challenge on POST /orders, unless the seller "
                          "wallet has free escrows left (new agent wallets get 3, including the AI check)"},
        "limits": {"lockSeconds": {"default": DEFAULT_LOCK_SECONDS, "min": MIN_LOCK_SECONDS, "max": MAX_LOCK_SECONDS},
                   "maxBodyChars": MAX_BODY_CHARS, "maxAiCriteriaChars": MAX_AI_CRITERIA_CHARS,
                   "ordersPerHourPerIp": ORDERS_PER_HOUR_PER_IP, "ordersPerHourPerSeller": ORDERS_PER_HOUR_PER_SELLER},
        "refund": "Full capture only. A rejected or undelivered order refunds to the buyer at CancelAfter.",
        "screening": "OFAC SDN screening of seller and buyer",
        "routes": {"createOrder": "POST /x402/arbiter/orders", "getOrder": "GET /x402/arbiter/orders/{id}",
                   "recordFunding": "POST /x402/arbiter/orders/{id}/funding",
                   "submitDelivery": "POST /x402/arbiter/orders/{id}/delivery"},
        "docs": "https://github.com/eamwhite1/xrpl-referee/blob/main/docs/x402-arbiter.md",
    }


def _payment_credentials(request: Request, body: dict) -> dict:
    h = request.headers
    return {"fee_hash": (body.get("fee_hash") or h.get("x-payment-hash") or h.get("x-payment") or "").strip(),
            "payment_signature": h.get("payment-signature"), "reviewer_token": h.get("x-reviewer-token")}


@router.post("/orders", status_code=201)
async def create_order(request: Request):
    try:
        _check_enabled()
        body = await _read_json(request)
        network = body.get("network")
        if network not in NETWORKS:
            raise ArbiterError(400, "network must be xrpl:0 or xrpl:1")
        _check_enabled(network)
        if body.get("asset") != "XRP":
            raise ArbiterError(400, "only XRP orders are supported")
        pay_to, amount = body.get("payTo"), body.get("amount")
        ref = _ref()
        if not isinstance(pay_to, str) or not _ADDRESS_RE.match(pay_to) or not ref.is_valid_classic_address(pay_to):
            raise ArbiterError(400, "payTo must be a valid XRPL classic address")
        if not isinstance(amount, str) or not re.fullmatch(r"[1-9]\d{0,17}", amount):
            raise ArbiterError(400, "amount must be a string of drops, for example \"1000000\"")
        resource = body.get("resource")
        if resource is not None and (not isinstance(resource, str) or len(resource) > 300):
            raise ArbiterError(400, "resource must be a string of at most 300 characters")
        lock = body.get("lockSeconds", DEFAULT_LOCK_SECONDS)
        if isinstance(lock, bool) or not isinstance(lock, int) or not MIN_LOCK_SECONDS <= lock <= MAX_LOCK_SECONDS:
            raise ArbiterError(400, f"lockSeconds must be an integer from {MIN_LOCK_SECONDS} to {MAX_LOCK_SECONDS}")
        criteria, ai = _parse_requirements(body)
        order_id = f"ord_{secrets.token_hex(8)}"
        await _screen(pay_to, order_id)
        ip_key = hashlib.sha256(ref._client_ip(request).encode()).hexdigest()[:16]
        if not _rate_ok([(f"ip:{ip_key}", ORDERS_PER_HOUR_PER_IP), (f"seller:{pay_to}", ORDERS_PER_HOUR_PER_SELLER)]):
            raise ArbiterError(429, "too many orders from this address or client; try again later", {"retry_after": 3600})
        fee_result: dict = {}
        if network == "xrpl:0":
            gate = await ref.check_value_threshold(int(amount) / 1_000_000, None, "XRP", buyer_address=None, db=None)
            if not gate.get("ok", True):
                raise ArbiterError(451 if gate.get("level") == "block" else 403, gate.get("message") or "amount not allowed")
            creds = _payment_credentials(request, body)
            with ref.SessionLocal() as fee_db:                       # the existing x402 402, fee_hash single-use guard and free escrows
                fee_result = await ref.verify_fee_payment(
                    fee_hash=creds["fee_hash"], escrow_id=order_id, db=fee_db, resource="/x402/arbiter/orders",
                    reviewer_token=creds["reviewer_token"], payment_signature=creds["payment_signature"], buyer_address=pay_to)
        condition, fulfillment = ref._new_preimage_condition()
        encrypted = ref.encrypt_fulfillment(fulfillment)
        if not encrypted.startswith("enc:v1:"):                     # this arbiter holds other people's money: never store a preimage in the clear
            raise ArbiterError(503, "fulfillment encryption is not configured on this server")
        wallet = _wallet()
        deadline = int(time.time()) + lock
        order = {"network": network, "orderId": order_id, "condition": condition, "captureDeadline": deadline,
                 "captureAuthorizer": wallet.address, "payTo": pay_to, "amount": amount, "asset": "XRP"}
        signature = _sign_hex(_digest_hex(order_terms(order)), wallet)
        with ref.SessionLocal() as db:
            db.add(ref.X402Order(
                id=order_id, network=network, seller=pay_to, amount_drops=amount, condition=condition,
                fulfillment_encrypted=encrypted, cancel_after=deadline,
                requirements_json=json.dumps({"criteria": criteria, "ai_criteria": ai, "orderSignature": signature}),
                status="created", resource=resource))
            if fee_result.get("_free_tier_wallet"):                  # a free escrow is reserved; consumed when funding is recorded
                db.add(ref.FreeAuditUsage(wallet_address=fee_result["_free_tier_wallet"], escrow_id=order_id,
                                          resource="/x402/arbiter/orders", status="reserved"))
            db.commit()
        return JSONResponse({"orderId": order_id, "condition": condition, "captureDeadline": deadline,
                             "captureAuthorizer": wallet.address, "captureAuthorizerPublicKey": wallet.public_key,
                             "orderSignature": signature}, status_code=201)
    except ArbiterError as e:
        return _err(e.status, e.message, e.extra)


async def _get_row(db, order_id: str):
    return db.query(_ref().X402Order).filter(_ref().X402Order.id == order_id).first()


@router.get("/orders/{order_id}")
async def get_order(order_id: str):
    try:
        _check_enabled()
        ref = _ref()
        with ref.SessionLocal() as db:
            row = await _get_row(db, order_id)
            if not row:
                raise ArbiterError(404, f"no order {order_id}")
            now = time.time()
            # Lazy expiry: an order that never resolved is `reclaimed` once its deadline plus an hour has passed.
            if row.status in ("created", "funded", "failed", "passed") and now > row.cancel_after + ORDER_EXPIRY_GRACE_SECONDS:
                if row.status == "created":
                    ref._release_free_credit(order_id, db)
                row.status = "reclaimed"
                db.commit()
            # Past the deadline, an escrow that closed without our finish went back to the buyer.
            elif row.buyer and row.escrow_sequence is not None and row.status in ("funded", "failed", "passed") and now > row.cancel_after:
                if await _escrow_exists(row.network, row.buyer, int(row.escrow_sequence)) is False:
                    row.status = "reclaimed"
                    db.commit()
            return _order_view(row)
    except ArbiterError as e:
        return _err(e.status, e.message, e.extra)


def _mismatch(field: str, message: str) -> ArbiterError:
    return ArbiterError(422, message, {"field": field})


def _check_escrow_create(row, tx: dict, meta: dict, validated: bool, owner: str, sequence: int) -> None:
    """Every field of the EscrowCreate against the order. Raises a 422 naming the first field that does not match."""
    if not validated:
        raise _mismatch("validated", "the transaction is not on a validated ledger yet")
    if tx.get("TransactionType") != "EscrowCreate":
        raise _mismatch("TransactionType", "the transaction is not an EscrowCreate")
    if meta.get("TransactionResult") != "tesSUCCESS":
        raise _mismatch("TransactionResult", "the EscrowCreate did not succeed (tesSUCCESS required)")
    if tx.get("Account") != owner:
        raise _mismatch("Account", "the EscrowCreate was not sent by the owner given in this request")
    if tx.get("Destination") != row.seller:
        raise _mismatch("Destination", "the escrow destination is not the order's seller")
    if not isinstance(tx.get("Amount"), str) or tx.get("Amount") != row.amount_drops:
        raise _mismatch("Amount", "the escrow amount does not match the order (XRP drops, as a string)")
    if str(tx.get("Condition", "")).upper() != row.condition.upper():
        raise _mismatch("Condition", "the escrow condition does not match the order")
    if tx.get("FinishAfter") is not None:
        raise _mismatch("FinishAfter", "the escrow must not set FinishAfter")
    cancel_after = tx.get("CancelAfter")
    if not isinstance(cancel_after, int):
        raise _mismatch("CancelAfter", "the escrow has no CancelAfter")
    unix_cancel = cancel_after + RIPPLE_EPOCH
    if unix_cancel < int(row.cancel_after) - CANCEL_AFTER_TOLERANCE_SECONDS:
        raise _mismatch("CancelAfter", "CancelAfter is earlier than the order deadline")
    if unix_cancel < time.time() + FUNDING_MIN_REMAINING_SECONDS:
        raise _mismatch("CancelAfter", f"CancelAfter must be at least {FUNDING_MIN_REMAINING_SECONDS} seconds in the future")
    used = tx.get("Sequence") or 0
    if not used:
        used = tx.get("TicketSequence") or 0
    if used != sequence:
        raise _mismatch("offerSequence", "offerSequence does not match the transaction's Sequence (or TicketSequence)")


@router.post("/orders/{order_id}/funding")
async def record_funding(order_id: str, request: Request):
    try:
        _check_enabled()
        body = await _read_json(request)
        owner, seq, tx_hash = body.get("owner"), body.get("offerSequence"), body.get("txHash")
        if not isinstance(owner, str) or isinstance(seq, bool) or not isinstance(seq, int) or seq < 0 \
                or not isinstance(tx_hash, str) or not re.fullmatch(r"[0-9A-Fa-f]{64}", tx_hash):
            raise ArbiterError(400, "owner, offerSequence (integer) and txHash (64 hex characters) are required")
        tx_hash = tx_hash.upper()
        ref = _ref()
        async with _lock(order_id):
            with ref.SessionLocal() as db:
                row = await _get_row(db, order_id)
                if not row:
                    raise ArbiterError(404, f"no order {order_id}")
                _check_enabled(row.network)
                if row.escrow_tx_hash:
                    if row.escrow_tx_hash == tx_hash and row.buyer == owner:
                        return _order_view(row)                       # the same funding again: the same 200
                    raise ArbiterError(409, "order is already funded by a different transaction")
                if row.status != "created":
                    raise ArbiterError(409, f"order is {row.status}")
                if time.time() >= row.cancel_after:
                    raise ArbiterError(409, "order deadline has passed")
                await _screen(owner, order_id)
                found = None
                for attempt in range(FUNDING_LOOKUP_ATTEMPTS):
                    try:
                        found = await _fetch_escrow_create(row.network, tx_hash)
                    except Exception:
                        raise ArbiterError(503, "could not read the ledger, try again", {"retry_after": 30})
                    if found is not None and found[2]:
                        break
                    if attempt < FUNDING_LOOKUP_ATTEMPTS - 1:
                        await asyncio.sleep(FUNDING_LOOKUP_DELAY_SECONDS)
                if found is None:
                    raise _mismatch("txHash", "transaction not found on the validated ledger")
                tx, meta, validated = found
                _check_escrow_create(row, tx, meta, validated, owner, seq)
                row.buyer, row.escrow_sequence, row.escrow_tx_hash, row.status = owner, seq, tx_hash, "funded"
                db.commit()
                ref._consume_free_credit(order_id, db)
                return _order_view(row)
    except ArbiterError as e:
        return _err(e.status, e.message, e.extra)


_GATE_REASON = {
    "exact_match": "The delivery does not exactly match the required text.",
    "regex": "The delivery does not match the required pattern.",
    "sha256_of": "The delivery's SHA-256 hash does not match the required hash.",
    "json_schema": "The delivery is not valid JSON that satisfies the required schema.",
}


def _receipt_for(wallet, row, verdict: str, d_hash: str, gates: list, reason: Optional[str] = None,
                 note: Optional[str] = None, finish_hash: Optional[str] = None) -> dict:
    """The signed receipt: the spec's ArbiterReceipt fields plus AgentTrust's snake_case ones. No body, no fulfillment."""
    now = int(time.time())
    fields: dict = {"orderId": row.id, "order_id": row.id, "verdict": verdict, "gates": gates, "deliveryHash": d_hash,
                    "delivery_sha256": d_hash, "network": row.network, "issuedAt": now, "issued_at": now}
    if reason:
        fields["reason"] = reason[:500]
    if note:
        fields["note"] = note
    if row.buyer and row.escrow_sequence is not None:
        fields["escrow"] = {"owner": row.buyer, "offerSequence": int(row.escrow_sequence)}
    if row.escrow_tx_hash:
        fields["escrow_tx"] = row.escrow_tx_hash
    if finish_hash:
        fields["finishTxHash"] = finish_hash
        fields["finish_tx"] = finish_hash
    return _sign_receipt(wallet, fields)


def _refund_note(row) -> str:
    return (f"Nothing was released. The escrow refunds to the buyer at CancelAfter "
            f"(unix {int(row.cancel_after)}) under XRPL rules.")


async def _judge(row, meta: dict, body: str) -> tuple:
    """(verdict, reason, gates). Code gates first and deterministic; ai_criteria only if they all pass."""
    ref = _ref()
    criteria = meta.get("criteria") or []
    failures = await asyncio.to_thread(ref._execute_code_gates, body, criteria)
    failed_ids = {f.get("criterion_id") for f in failures}
    gates = [{"name": f"{c['id']}:{c['gate']}", "result": "FAIL" if c["id"] in failed_ids else "PASS"} for c in criteria]
    ai_text = meta.get("ai_criteria")
    if failures:
        reasons = [f"{c['id']} ({c['gate']}): {_GATE_REASON[c['gate']]}" for c in criteria if c["id"] in failed_ids]
        if ai_text:
            gates.append({"name": "ai_criteria", "result": "NOT_RUN"})
        return "FAIL", " ".join(reasons), gates
    if not ai_text:
        return "PASS", None, gates
    testnet = row.network == "xrpl:1"
    reservation = None
    if testnet:
        ok, _status, reservation = await ref._free_ai_reserve("x402_arbiter", None)
        if not ok:
            raise ArbiterError(503, "AI judging is unavailable right now, try again", {"retry_after": 300})
    success, usage = False, {}
    try:
        try:
            result = await ref._run_structured_audit(
                task=ai_text, work=body, criteria=[{"id": "ai1", "type": "judgment", "description": ai_text}],
                evidence_items=[], require_consensus=False, attempt_count=0, allow_pro=False, free_tier=testnet)
        except Exception:
            raise ArbiterError(503, "AI judging is unavailable right now, try again", {"retry_after": 300})
        usage = result.pop("_usage", {}) or {}
        rows = [r for r in result.get("criteria_results", []) if isinstance(r, dict) and r.get("criterion_id") == "ai1"]
        verdict = rows[0].get("verdict") if rows else None
        if verdict not in ("PASS", "FAIL"):
            raise ArbiterError(503, "AI judging was inconclusive, try again", {"retry_after": 300})
        success = True
    finally:
        if testnet:
            await ref._free_ai_complete(reservation, success, usage)
    gates.append({"name": "ai_criteria", "result": verdict})
    if verdict == "FAIL":
        return "FAIL", "ai_criteria: the delivery did not meet the AI criteria.", gates
    return "PASS", None, gates


@router.post("/orders/{order_id}/delivery")
async def submit_delivery(order_id: str, request: Request):
    try:
        _check_enabled()
        data = await _read_json(request)
        body, sig, pub = data.get("body"), data.get("sellerSignature"), data.get("sellerPublicKey")
        if not isinstance(body, str) or not isinstance(sig, str) or not isinstance(pub, str):
            raise ArbiterError(400, "body (text), sellerSignature and sellerPublicKey are required")
        if len(body) > MAX_BODY_CHARS:
            raise ArbiterError(413, f"delivery body is larger than {MAX_BODY_CHARS} characters")
        ref = _ref()
        wallet = _wallet()
        async with _lock(order_id):
            with ref.SessionLocal() as db:
                row = await _get_row(db, order_id)
                if not row:
                    raise ArbiterError(404, f"no order {order_id}")
                _check_enabled(row.network)
                from xrpl.core import keypairs
                try:
                    d_hash = delivery_hash(row.id, body)
                    signer = keypairs.derive_classic_address(pub)
                except Exception:
                    raise ArbiterError(422, "delivery signature rejected: malformed")
                if signer != row.seller:
                    raise ArbiterError(422, "delivery signature rejected: the public key does not derive to the order's seller")
                if not _verify_hex(d_hash, sig, pub):
                    raise ArbiterError(422, "delivery signature rejected: the signature does not cover these bytes")
                meta = json.loads(row.requirements_json or "{}")
                now = time.time()
                window_open = now < row.cancel_after - FINISH_MARGIN_SECONDS

                if row.delivery_hash:                                 # one delivery per order
                    stored = json.loads(row.receipt_json or "{}")
                    if row.delivery_hash == d_hash:
                        if stored.get("verdict") == "PASS" and not stored.get("finishTxHash") and row.status == "passed":
                            if not window_open:
                                raise ArbiterError(409, "too close to CancelAfter to finish; the escrow refunds at CancelAfter")
                            return await _finish_and_receipt(db, row, wallet, d_hash, stored.get("gates") or [])
                        return stored                                 # the same delivery again: the same receipt
                    gates = [{"name": "one_delivery_per_order", "result": "FAIL"}]
                    r = _receipt_for(wallet, row, "FAIL", d_hash, gates, "seller signed two different deliveries for this order")
                    if row.status not in ("passed", "finished"):      # money already moving: do not rewrite history
                        row.status, row.receipt_json = "failed", json.dumps(r)
                        db.commit()
                    return r
                if row.status != "funded" or row.escrow_sequence is None:
                    raise ArbiterError(409, f"order is {row.status}; only a funded order can be judged")
                if not window_open:
                    raise ArbiterError(409, "too close to CancelAfter to judge; the escrow refunds at CancelAfter")

                verdict, reason, gates = await _judge(row, meta, body)
                row.delivery_hash = d_hash
                row.verdict_json = json.dumps({"verdict": verdict, "gates": gates})
                if verdict == "FAIL":
                    row.status = "failed"
                    r = _receipt_for(wallet, row, "FAIL", d_hash, gates, reason, _refund_note(row))
                    row.receipt_json = json.dumps(r)
                    db.commit()
                    return r
                row.status = "passed"
                db.commit()
                return await _finish_and_receipt(db, row, wallet, d_hash, gates)
    except ArbiterError as e:
        return _err(e.status, e.message, e.extra)


async def _finish_and_receipt(db, row, wallet, d_hash: str, gates: list) -> dict:
    """On PASS: release the escrow once and return the signed receipt. A failed submit leaves the order `passed` for a retry."""
    reason, finish_hash = None, None
    if row.finish_tx_hash:                                           # never release twice
        finish_hash = row.finish_tx_hash
    else:
        fulfillment = _ref().decrypt_fulfillment(row.fulfillment_encrypted)
        last_error = None
        for attempt in range(FINISH_ATTEMPTS):
            try:
                finish_hash = await _submit_finish(row.network, row.buyer, int(row.escrow_sequence), fulfillment, row.condition)
                break
            except Exception as e:                                   # never log the fulfillment; the error type is enough
                last_error = type(e).__name__
                logger.warning("x402 arbiter EscrowFinish attempt %s failed for %s: %s", attempt + 1, row.id, last_error)
                if last_error == "XRPLReliableSubmissionException" or attempt == FINISH_ATTEMPTS - 1:
                    break                                            # a definitive ledger rejection, or out of attempts
                await asyncio.sleep(FINISH_RETRY_DELAY_SECONDS)
        fulfillment = None
        if not finish_hash:
            reason = f"EscrowFinish did not validate ({last_error}); send the same delivery again to retry the release"
    if finish_hash:
        row.status, row.finish_tx_hash = "finished", finish_hash
    r = _receipt_for(wallet, row, "PASS", d_hash, gates, reason, None, finish_hash)
    row.receipt_json = json.dumps(r)
    db.commit()
    return r
