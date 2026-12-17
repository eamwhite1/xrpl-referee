"""Signed, portable escrow receipts (AP2-style compact JWS, ES256).

A receipt is a compact JWS (header.payload.signature) that a buyer's auditor or another agent can keep and verify
offline against the public key published at /.well-known/jwks.json. It records the job terms (as a hash), the verdict,
the gate results and the XRPL escrow hashes. It is not a full AP2 Payment Receipt (there is no Checkout or Payment
Mandate chain here). The same facts are also offered in the x402 offer-receipt envelope (build_x402_receipt); field names
follow both loosely so those stacks can map it.

This module is pure: it knows nothing about the database or referee.py. Callers pass plain values in, and get a JWS or
None out. If RECEIPT_SIGNING_KEY is unset or unusable nothing is signed and every caller carries on without a receipt.

Never log, return or store: the private key, fulfillments, evaluate tokens, submission text or reasoning.
"""
import hashlib
import json
import logging
import os
import time
from typing import Optional

import jwt
from cryptography.hazmat.primitives import serialization
from fastapi import APIRouter
from fastapi.responses import JSONResponse

logger = logging.getLogger("RefereeBot")

VCT = "agenttrust.escrow_receipt.1"
JWS_TYP = "escrow-receipt+jwt"
ALG = "ES256"
DEFAULT_KID = "agenttrust-receipt-1"
DEFAULT_ISS = "https://mcp.cryptovault.co.uk"
JWKS_URL = "https://mcp.cryptovault.co.uk/.well-known/jwks.json"

# The only job-term fields that go into `reference`. No emails, callback_url, tokens or submissions.
TERMS_FIELDS = (
    "task_description", "criteria_v2", "require_nft_proof", "required_nft_issuer", "required_domain",
    "required_vc_issuer_did", "nft_dvp", "amount_xrp", "amount_rlusd", "currency", "buyer_address",
    "worker_address", "network",
)

_key_cache: dict = {}


def _load_private_key():
    """The ES256 private key from RECEIPT_SIGNING_KEY (PEM), or None. Cached per distinct env value; never logged."""
    pem = os.getenv("RECEIPT_SIGNING_KEY", "").strip()
    if not pem:
        return None
    if pem in _key_cache:
        return _key_cache[pem]
    key = None
    try:
        key = serialization.load_pem_private_key(pem.replace("\\n", "\n").encode(), password=None)
        if getattr(getattr(key, "curve", None), "name", "") != "secp256r1":
            logger.error("Receipt signing key is not a P-256 key; receipts are off")
            key = None
    except Exception:
        logger.error("Receipt signing key could not be loaded; receipts are off")   # no detail: it could echo key material
        key = None
    _key_cache[pem] = key
    return key


def signing_enabled() -> bool:
    return _load_private_key() is not None


def kid() -> str:
    return os.getenv("RECEIPT_SIGNING_KID", "").strip() or DEFAULT_KID


def issuer() -> str:
    return os.getenv("RECEIPT_ISS", "").strip() or DEFAULT_ISS


def public_jwks() -> dict:
    """The JWK Set with the public half of the signing key, or an empty set when signing is off."""
    key = _load_private_key()
    if key is None:
        return {"keys": []}
    jwk = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.public_key()))
    jwk.update({"kid": kid(), "use": "sig", "alg": ALG})
    return {"keys": [jwk]}


def canonical_reference(terms: dict) -> str:
    """sha256 hex of the canonical JSON (sorted keys, no spaces) of the job terms."""
    picked = {f: terms.get(f) for f in TERMS_FIELDS}
    return hashlib.sha256(json.dumps(picked, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def caip2(network: Optional[str]) -> str:
    return "xrpl:1" if (network or "mainnet") == "testnet" else "xrpl:0"


def atomic_amount(currency: Optional[str], amount_xrp, amount_rlusd) -> str:
    """Drops for XRP, the issued amount for RLUSD, as a string."""
    if (currency or "XRP").upper() == "RLUSD":
        return str(amount_rlusd if amount_rlusd is not None else 0)
    return str(int(round(float(amount_xrp or 0) * 1_000_000)))


def build_claims(*, escrow_id: str, terms: dict, verdict: str, verdict_hash: Optional[str], gates: list,
                 escrow_tx_hash: Optional[str], release_hash: Optional[str], cancel_hash: Optional[str],
                 iat: Optional[int] = None, error: Optional[str] = None, error_description: Optional[str] = None) -> dict:
    """The receipt payload. `verdict` is PASS or FAIL. Unknown hashes are omitted rather than set to null."""
    now = int(iat if iat is not None else time.time())
    ok = verdict == "PASS" and not error
    confirmation = release_hash if ok else cancel_hash        # Success: the release; Error: the cancel, when there is one
    claims = {
        "vct": VCT,
        "status": "Success" if ok else "Error",
        "iss": issuer(),
        "iat": now,
        "reference": canonical_reference(terms),
        "payment_id": escrow_id,
        # x402-aligned
        "version": 1,
        "network": caip2(terms.get("network")),
        "resourceUrl": f"{DEFAULT_ISS}/escrow/{escrow_id}",
        "payer": terms.get("buyer_address"),
        "issuedAt": now,
        # AgentTrust
        "verdict": verdict,
        "verdict_hash": verdict_hash,
        "gates": [{"name": str(g.get("name")), "result": str(g.get("result"))} for g in (gates or [])],
        "payee": terms.get("worker_address"),
        "amount": atomic_amount(terms.get("currency"), terms.get("amount_xrp"), terms.get("amount_rlusd")),
        "asset": "RLUSD" if (terms.get("currency") or "XRP").upper() == "RLUSD" else "XRP",
    }
    if escrow_tx_hash:
        claims["psp_confirmation_id"] = escrow_tx_hash
    if confirmation:
        claims["network_confirmation_id"] = confirmation
        claims["transaction"] = confirmation
    if not ok:
        claims["error"] = error or "verdict_fail"
        claims["error_description"] = error_description or "The submitted work did not pass the agreed checks."
    return {k: v for k, v in claims.items() if v is not None}


def sign(claims: dict) -> Optional[str]:
    """Compact JWS for the claims, or None when signing is off or fails. Never raises."""
    key = _load_private_key()
    if key is None:
        return None
    try:
        return jwt.encode(claims, key, algorithm=ALG, headers={"typ": JWS_TYP, "kid": kid()})
    except Exception:
        logger.error("Receipt signing failed")
        return None


def decode_unverified(jws: Optional[str]) -> Optional[dict]:
    """Our own stored receipt's claims, without verifying (used to reuse its iat, gates and verdict on refresh)."""
    if not jws:
        return None
    try:
        return jwt.decode(jws, options={"verify_signature": False})
    except Exception:
        return None


class ReceiptError(Exception):
    """A receipt that does not verify. `code` is a stable machine-readable reason."""
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def verify(jws: str, jwks: Optional[dict] = None, expected_iss: Optional[str] = None) -> dict:
    """Verify an AgentTrust receipt against a JWK Set (default: ours) and return its claims. `iss` must equal
    `expected_iss` (default: RECEIPT_ISS or the default issuer). Raises ReceiptError; v1 never fetches a third-party key set."""
    jwks = jwks if jwks is not None else public_jwks()
    if not isinstance(jws, str) or jws.count(".") != 2:
        raise ReceiptError("malformed", "The receipt is not a compact JWS (header.payload.signature).")
    try:
        header = jwt.get_unverified_header(jws)
    except Exception:
        raise ReceiptError("malformed", "The receipt header could not be read.")
    if header.get("alg") != ALG or header.get("typ") != JWS_TYP or not header.get("kid"):
        raise ReceiptError("bad_header", f"Expected alg {ALG}, typ {JWS_TYP} and a kid.")
    if not jwks.get("keys"):
        raise ReceiptError("no_keys", "This server has no receipt signing key published.")
    jwk = next((k for k in jwks["keys"] if k.get("kid") == header["kid"]), None)
    if jwk is None:
        raise ReceiptError("unknown_kid", "The receipt was signed with a key this server does not publish.")
    try:
        public = jwt.algorithms.ECAlgorithm.from_jwk(json.dumps(jwk))
        claims = jwt.decode(jws, public, algorithms=[ALG], options={"verify_aud": False, "verify_iat": False, "verify_exp": False})
    except jwt.InvalidSignatureError:
        raise ReceiptError("bad_signature", "The signature does not match the published key.")
    except Exception:
        raise ReceiptError("malformed", "The receipt could not be verified.")
    if claims.get("vct") != VCT:
        raise ReceiptError("bad_vct", f"Expected vct {VCT}.")
    if claims.get("iss") != (expected_iss or issuer()):
        raise ReceiptError("bad_issuer", "The receipt issuer is not this server's issuer.")
    return claims


def issue_or_refresh(existing_jws: Optional[str], *, escrow_id: str, terms: dict, verdict: str,
                     verdict_hash: Optional[str], gates: list, escrow_tx_hash: Optional[str],
                     release_hash: Optional[str], cancel_hash: Optional[str],
                     error: Optional[str] = None, error_description: Optional[str] = None) -> Optional[str]:
    """Idempotent: the same verdict_hash and confirmation hashes return `existing_jws` unchanged (stable iat). Otherwise
    sign again, keeping the original iat. None when signing is off (the caller keeps whatever it had)."""
    if not signing_enabled():
        return None
    old = decode_unverified(existing_jws) or {}
    claims = build_claims(escrow_id=escrow_id, terms=terms, verdict=verdict, verdict_hash=verdict_hash, gates=gates,
                          escrow_tx_hash=escrow_tx_hash, release_hash=release_hash, cancel_hash=cancel_hash,
                          iat=old.get("iat"), error=error, error_description=error_description)
    if old and all(old.get(k) == claims.get(k) for k in (
            "status", "verdict", "verdict_hash", "psp_confirmation_id", "network_confirmation_id", "error", "gates", "reference")):
        return existing_jws
    return sign(claims)


router = APIRouter()


@router.get("/.well-known/jwks.json", include_in_schema=False)
async def jwks():
    """Public key for verifying escrow receipts. No secrets; empty key set when receipts are off."""
    return JSONResponse(public_jwks(), headers={"Cache-Control": "public, max-age=300"})


# ---- x402 offer-and-receipt extension (v0.6): {"format": "jws", "signature": <compact JWS>} -------------------------------
DID = "did:web:mcp.cryptovault.co.uk"
X402_FIELDS = ("issuedAt", "network", "payer", "resourceUrl", "transaction", "version")   # sorted; exactly these six, nothing else


def x402_kid() -> str:
    return f"{DID}#{kid()}"


def did_document() -> Optional[dict]:
    """did:web document listing the receipt public key (no private material), or None while receipt signing is off."""
    jwks_ = public_jwks()
    if not jwks_["keys"]:
        return None
    jwk = {k: v for k, v in jwks_["keys"][0].items() if k in ("kty", "crv", "x", "y")}
    return {"@context": ["https://www.w3.org/ns/did/v1", "https://w3id.org/security/suites/jws-2020/v1"],
            "id": DID,
            "verificationMethod": [{"id": x402_kid(), "type": "JsonWebKey2020", "controller": DID, "publicKeyJwk": jwk}],
            "assertionMethod": [x402_kid()]}


def x402_payload(claims: Optional[dict]) -> Optional[dict]:
    """The six x402 fields from a stored receipt's claims, only for a PASS / Success receipt that has a release hash."""
    c = claims or {}
    if c.get("verdict") != "PASS" or c.get("status") != "Success" or not c.get("transaction") or c.get("error"):
        return None
    out = {k: c.get(k) for k in X402_FIELDS}
    return out if all(v is not None for v in out.values()) else None


def build_x402_receipt(claims: Optional[dict]) -> Optional[dict]:
    """{"format": "jws", "signature": JWS} for a released PASS receipt, else None. Same key as the escrow receipt; the header is
    exactly {alg, kid} with the DID URL kid; the payload is the six fields, sorted keys, no spaces. Never raises."""
    key = _load_private_key()
    payload = x402_payload(claims)
    if key is None or payload is None:
        return None
    try:
        from jwt.api_jws import PyJWS
        body = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        jws = PyJWS().encode(body, key, algorithm=ALG, headers={"kid": x402_kid(), "typ": None})
        return {"format": "jws", "signature": jws}
    except Exception:
        logger.error("x402 receipt signing failed")
        return None


_x402_cache: dict = {}


def x402_field(receipt_jws: Optional[str]) -> Optional[dict]:
    """The `x402_receipt` response field for a stored receipt, or None (leave the field out). ECDSA signatures differ on every
    call, so the envelope is cached per stored receipt and key: repeated reads return the same signature."""
    key = _load_private_key()
    ck = (receipt_jws, kid(), id(key))
    if ck not in _x402_cache:
        env = build_x402_receipt(decode_unverified(receipt_jws))
        if len(_x402_cache) > 2000:
            _x402_cache.clear()
        _x402_cache[ck] = {"offer-receipt": {"info": {"receipt": env}}} if env else None
    return _x402_cache[ck]


def verify_x402(envelope, jwks: Optional[dict] = None) -> dict:
    """Verify an x402 receipt envelope (or its bare signature) against our key set; returns the payload."""
    sig = envelope.get("signature") if isinstance(envelope, dict) else envelope
    if isinstance(envelope, dict) and envelope.get("format") != "jws":
        raise ReceiptError("malformed", 'Expected {"format": "jws", "signature": ...}.')
    jwks = jwks if jwks is not None else public_jwks()
    if not isinstance(sig, str) or sig.count(".") != 2:
        raise ReceiptError("malformed", "The signature is not a compact JWS.")
    try:
        header = jwt.get_unverified_header(sig)
    except Exception:
        raise ReceiptError("malformed", "The receipt header could not be read.")
    if header.get("alg") != ALG or not str(header.get("kid", "")).startswith(DID + "#"):
        raise ReceiptError("bad_header", f"Expected alg {ALG} and a kid that is a {DID} DID URL.")
    if not jwks.get("keys"):
        raise ReceiptError("no_keys", "This server has no receipt signing key published.")
    jwk = next((k for k in jwks["keys"] if k.get("kid") == header["kid"].split("#", 1)[1]), None)
    if jwk is None:
        raise ReceiptError("unknown_kid", "The receipt was signed with a key this server does not publish.")
    try:
        public = jwt.algorithms.ECAlgorithm.from_jwk(json.dumps(jwk))
        from jwt.api_jws import PyJWS
        payload = json.loads(PyJWS().decode(sig, public, algorithms=[ALG]))
    except jwt.InvalidSignatureError:
        raise ReceiptError("bad_signature", "The signature does not match the published key.")
    except Exception:
        raise ReceiptError("malformed", "The receipt could not be verified.")
    if not isinstance(payload, dict) or tuple(sorted(payload)) != X402_FIELDS:
        raise ReceiptError("bad_payload", f"The payload must have exactly these fields: {', '.join(X402_FIELDS)}.")
    return payload


@router.get("/.well-known/did.json", include_in_schema=False)
async def did_json():
    """did:web document for the receipt key. 404 while receipt signing is off."""
    doc = did_document()
    if doc is None:
        return JSONResponse({"detail": "Receipt signing is off."}, status_code=404)
    return JSONResponse(doc, headers={"Cache-Control": "public, max-age=300"})
