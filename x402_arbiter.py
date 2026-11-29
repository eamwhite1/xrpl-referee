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
  request : {"owner": "r...", "offerSequence": <int>, "txHash": "<hash>"}
  response: the order view above (200). 422 if the escrow is not on the ledger or does not lock this order's terms,
            409 if the order is already funded by a different escrow.

POST /orders/{id}/delivery        (HttpArbiterClient.submitDelivery)
  request : {"body": "<exact delivered bytes as a string>", "sellerSignature": "<hex>", "sellerPublicKey": "<hex>",
             "submittedBy": "buyer"|"seller"}
  response: a signed receipt (200)
            {"orderId", "verdict": "PASS"|"FAIL", "reason"?, "escrow"?: {"owner", "offerSequence"}, "finishTxHash"?,
             "deliveryHash"?, "issuedAt": <unix seconds>, "signer": "r...", "signerPublicKey": "<hex>",
             "signature": "<hex>"}   signature is over sha256 of the canonical JSON of every other field.
  errors  : 400 missing fields, 422 delivery signature rejected, 409 order not funded yet. Error bodies: {"error": "..."}.

Seller delivery signature: the seller signs sha256(orderId + "\\n" + body) (uppercase hex, UTF-8) with the key of its
payTo account (master key: the public key must derive to payTo).
Order signature: sign sha256(canonical JSON of {domain: "x402-auth-capture-xrpl-order-v1", network, orderId,
condition (uppercase), captureDeadline (int), captureAuthorizer, payTo, amount, asset}); canonical JSON sorts keys,
has no whitespace, and drops undefined fields. The signature is an XRPL key signature over the 32 digest bytes
(Ed25519, or secp256k1 ECDSA DER over SHA-512Half), as ripple-keypairs `sign(digestHex, privateKey)` produces.

AgentTrust additions (not in the stub): optional `terms` / top-level `requirements` and `ai_criteria` on POST /orders
(see _parse_requirements), optional `lockSeconds`, and GET /.well-known for discovery.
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
FINISH_MARGIN_SECONDS = 20          # ledger close time is coarse: do not start a finish this close to the deadline
DEFAULT_LOCK_SECONDS = 600
MIN_LOCK_SECONDS = 90
MAX_LOCK_SECONDS = 7 * 24 * 3600
MAX_BODY_CHARS = 262144
MAX_AI_CRITERIA_CHARS = 1000
NETWORKS = {"xrpl:1": "testnet", "xrpl:0": "mainnet"}
GATES = ("exact_match", "regex", "sha256_of", "json_schema")
_GATE_FIELD = {"exact_match": "expected_value", "regex": "pattern", "sha256_of": "expected_hash", "json_schema": "schema"}
_ADDRESS_RE = re.compile(r"^r[1-9A-HJ-NP-Za-km-z]{24,34}$")

_order_locks: dict = {}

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


def _lock(order_id: str) -> asyncio.Lock:
    if len(_order_locks) > 5000:
        _order_locks.clear()
    return _order_locks.setdefault(order_id, asyncio.Lock())


# --------------------------------------------------------------------------- ledger helpers
def _xrpl_client(network: str):
    ref = _ref()
    return ref.AsyncJsonRpcClient(ref._xrpl_url_for_network("testnet") if network == "xrpl:1" else ref.XRPL_URL)


async def _escrow_node(network: str, owner: str, sequence: int):
    """The escrow ledger entry, or None when it is not on the ledger. Raises on a ledger error."""
    from xrpl.models.requests import LedgerEntry
    from xrpl.models.requests.ledger_entry import Escrow
    res = await _xrpl_client(network).request(LedgerEntry(escrow=Escrow(owner=owner, seq=sequence), ledger_index="validated"))
    result = getattr(res, "result", {}) or {}
    if result.get("node"):
        return result["node"]
    if result.get("error") == "entryNotFound":
        return None
    raise RuntimeError(f"ledger_entry: {result.get('error', 'no result')}")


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
        "networks": networks,
        "assets": ["XRP"],
        "captureAuthorizer": w.address,
        "captureAuthorizerPublicKey": w.public_key,
        "gates": list(GATES),
        "ai_criteria": True,
        "fee": {"amount": "0", "note": "No arbiter fee in this version. The release signer pays the EscrowFinish network fee."},
        "limits": {"lockSeconds": {"default": DEFAULT_LOCK_SECONDS, "min": MIN_LOCK_SECONDS, "max": MAX_LOCK_SECONDS},
                   "maxBodyChars": MAX_BODY_CHARS, "maxAiCriteriaChars": MAX_AI_CRITERIA_CHARS},
        "screening": "OFAC SDN screening of seller and buyer",
        "routes": {"createOrder": "POST /x402/arbiter/orders", "getOrder": "GET /x402/arbiter/orders/{id}",
                   "recordFunding": "POST /x402/arbiter/orders/{id}/funding",
                   "submitDelivery": "POST /x402/arbiter/orders/{id}/delivery"},
        "docs": "https://github.com/eamwhite1/xrpl-referee/blob/main/docs/x402-arbiter.md",
    }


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
        if not isinstance(pay_to, str) or not _ADDRESS_RE.match(pay_to) or not _ref().is_valid_classic_address(pay_to):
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
        ref = _ref()
        if network == "xrpl:0":                                      # existing escrow caps; testnet XRP has no value
            gate = await ref.check_value_threshold(int(amount) / 1_000_000, None, "XRP", buyer_address=None, db=None)
            if not gate.get("ok", True):
                raise ArbiterError(451 if gate.get("level") == "block" else 403, gate.get("message") or "amount not allowed")
        order_id = f"ord_{secrets.token_hex(8)}"
        await _screen(pay_to, order_id)
        condition, fulfillment = ref._new_preimage_condition()
        wallet = _wallet()
        deadline = int(time.time()) + lock
        encrypted = ref.encrypt_fulfillment(fulfillment)
        if not encrypted.startswith("enc:v1:"):                     # this arbiter holds other people's money: never store a preimage in the clear
            raise ArbiterError(503, "fulfillment encryption is not configured on this server")
        order = {"network": network, "orderId": order_id, "condition": condition, "captureDeadline": deadline,
                 "captureAuthorizer": wallet.address, "payTo": pay_to, "amount": amount, "asset": "XRP"}
        signature = _sign_hex(_digest_hex(order_terms(order)), wallet)
        with ref.SessionLocal() as db:
            db.add(ref.X402Order(
                id=order_id, network=network, seller=pay_to, amount_drops=amount, condition=condition,
                fulfillment_encrypted=encrypted, cancel_after=deadline,
                requirements_json=json.dumps({"criteria": criteria, "ai_criteria": ai, "orderSignature": signature}),
                status="created", resource=resource))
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
            # Notice a reclaim lazily: past the deadline, an escrow that closed without our finish went back to the buyer.
            if row.buyer and row.escrow_sequence is not None and row.status in ("funded", "failed", "passed") \
                    and time.time() > row.cancel_after:
                try:
                    if await _escrow_node(row.network, row.buyer, int(row.escrow_sequence)) is None:
                        row.status = "reclaimed"
                        db.commit()
                except Exception:
                    pass
            return _order_view(row)
    except ArbiterError as e:
        return _err(e.status, e.message, e.extra)


@router.post("/orders/{order_id}/funding")
async def record_funding(order_id: str, request: Request):
    try:
        _check_enabled()
        body = await _read_json(request)
        owner, seq, tx_hash = body.get("owner"), body.get("offerSequence"), body.get("txHash")
        if not isinstance(owner, str) or isinstance(seq, bool) or not isinstance(seq, int) or seq < 0 \
                or not isinstance(tx_hash, str) or not tx_hash:
            raise ArbiterError(400, "owner, offerSequence (integer) and txHash are required")
        ref = _ref()
        async with _lock(order_id):
            with ref.SessionLocal() as db:
                row = await _get_row(db, order_id)
                if not row:
                    raise ArbiterError(404, f"no order {order_id}")
                _check_enabled(row.network)
                if row.escrow_sequence is not None:
                    if row.buyer == owner and int(row.escrow_sequence) == seq:
                        return _order_view(row)
                    raise ArbiterError(409, "order is already funded by a different escrow")
                if time.time() >= row.cancel_after:
                    raise ArbiterError(409, "order deadline has passed")
                await _screen(owner, order_id)
                try:
                    node = await _escrow_node(row.network, owner, seq)
                except Exception:
                    raise ArbiterError(503, "could not read the ledger, try again", {"retry_after": 30})
                if node is None:
                    raise ArbiterError(422, "escrow not found on ledger")
                if node.get("Destination") != row.seller:
                    raise ArbiterError(422, "escrow destination is not the order's payTo")
                if str(node.get("Amount")) != row.amount_drops:
                    raise ArbiterError(422, "escrow amount does not match the order")
                if str(node.get("Condition", "")).upper() != row.condition.upper():
                    raise ArbiterError(422, "escrow condition does not match the order")
                if node.get("CancelAfter") != int(row.cancel_after) - RIPPLE_EPOCH:
                    raise ArbiterError(422, "escrow CancelAfter does not match the order")
                row.buyer, row.escrow_sequence, row.escrow_tx_hash, row.status = owner, seq, tx_hash, "funded"
                db.commit()
                return _order_view(row)
    except ArbiterError as e:
        return _err(e.status, e.message, e.extra)


def _receipt_for(wallet, row, verdict: str, reason: Optional[str], d_hash: str, finish_hash: Optional[str] = None) -> dict:
    fields: dict = {"orderId": row.id, "verdict": verdict, "issuedAt": int(time.time()), "deliveryHash": d_hash}
    if reason:
        fields["reason"] = reason[:500]
    if row.buyer and row.escrow_sequence is not None:
        fields["escrow"] = {"owner": row.buyer, "offerSequence": int(row.escrow_sequence)}
    if finish_hash:
        fields["finishTxHash"] = finish_hash
    return _sign_receipt(wallet, fields)


async def _judge(row, meta: dict, body: str) -> tuple:
    """(verdict, reason, detail). Code gates first and deterministic; ai_criteria only if they all pass."""
    ref = _ref()
    criteria = meta.get("criteria") or []
    failures = await asyncio.to_thread(ref._execute_code_gates, body, criteria)
    if failures:
        first = failures[0]
        return "FAIL", f"{first.get('criterion_id', 'gate')}: {first.get('reasoning', 'code gate failed')}", {"code_gates": failures}
    ai_text = meta.get("ai_criteria")
    if not ai_text:
        return "PASS", None, {"code_gates": "all passed"}
    testnet = row.network == "xrpl:1"
    reservation = None
    if testnet:
        ok, status, reservation = await ref._free_ai_reserve("x402_arbiter", None)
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
    if verdict == "FAIL":
        return "FAIL", f"ai_criteria: {str(rows[0].get('reasoning') or 'did not meet the criteria')[:300]}", {"ai": "FAIL"}
    return "PASS", None, {"code_gates": "all passed", "ai": "PASS"}


@router.post("/orders/{order_id}/delivery")
async def submit_delivery(order_id: str, request: Request):
    try:
        _check_enabled()
        data = await _read_json(request)
        body, sig, pub = data.get("body"), data.get("sellerSignature"), data.get("sellerPublicKey")
        if not isinstance(body, str) or not isinstance(sig, str) or not isinstance(pub, str):
            raise ArbiterError(400, "body, sellerSignature and sellerPublicKey are required")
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
                    raise ArbiterError(422, "delivery signature rejected: signer_not_pay_to")
                if not _verify_hex(d_hash, sig, pub):
                    raise ArbiterError(422, "delivery signature rejected: bad_signature")
                meta = json.loads(row.requirements_json or "{}")
                now = time.time()

                if row.delivery_hash:                                 # one delivery per order
                    if row.delivery_hash == d_hash:
                        stored = json.loads(row.receipt_json or "{}")
                        if stored.get("verdict") == "PASS" and not stored.get("finishTxHash") \
                                and row.status == "passed" and now < row.cancel_after - FINISH_MARGIN_SECONDS:
                            return await _finish_and_receipt(db, row, wallet, d_hash, retry=True)
                        return stored
                    if row.status in ("passed", "finished"):          # money is already moving: do not rewrite history
                        return _receipt_for(wallet, row, "FAIL", "seller signed two different deliveries for this order", d_hash)
                    row.status = "failed"
                    r = _receipt_for(wallet, row, "FAIL", "seller signed two different deliveries for this order", d_hash)
                    row.delivery_hash, row.receipt_json = d_hash, json.dumps(r)
                    db.commit()
                    return r
                if row.escrow_sequence is None or row.status != "funded":
                    raise ArbiterError(409, "order is not funded yet")
                if now >= row.cancel_after:
                    raise ArbiterError(409, "order deadline has passed; the escrow can be reclaimed")

                verdict, reason, detail = await _judge(row, meta, body)
                row.delivery_hash = d_hash
                row.verdict_json = json.dumps({"verdict": verdict, "reason": reason, "detail": detail}, default=str)
                if verdict == "FAIL":
                    row.status = "failed"
                    r = _receipt_for(wallet, row, "FAIL", reason, d_hash)
                    row.receipt_json = json.dumps(r)
                    db.commit()
                    return r
                row.status = "passed"
                db.commit()
                return await _finish_and_receipt(db, row, wallet, d_hash, retry=False)
    except ArbiterError as e:
        return _err(e.status, e.message, e.extra)


async def _finish_and_receipt(db, row, wallet, d_hash: str, retry: bool) -> dict:
    """On PASS: release the escrow (unless too close to the deadline) and return the signed receipt."""
    reason, finish_hash = None, None
    if time.time() >= row.cancel_after - FINISH_MARGIN_SECONDS:
        reason = "passed too close to the deadline to finish; the escrow will refund"
    else:
        try:
            fulfillment = _ref().decrypt_fulfillment(row.fulfillment_encrypted)
            finish_hash = await _submit_finish(row.network, row.buyer, int(row.escrow_sequence), fulfillment, row.condition)
            fulfillment = None
        except Exception as e:                                       # never log the fulfillment; the error type is enough
            logger.warning("x402 arbiter EscrowFinish failed for %s: %s", row.id, type(e).__name__)
            reason = f"EscrowFinish did not validate ({type(e).__name__}); resubmit the same delivery to retry"
    if finish_hash:
        row.status, row.finish_tx_hash = "finished", finish_hash
    r = _receipt_for(wallet, row, "PASS", reason, d_hash, finish_hash)
    row.receipt_json = json.dumps(r)
    db.commit()
    return r
