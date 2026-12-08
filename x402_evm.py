"""x402 v2 "exact" EVM payments (EIP-3009 transferWithAuthorization) on Base, settled through a facilitator.

The caller signs a USDC transferWithAuthorization and sends it base64-encoded in the PAYMENT-SIGNATURE header. We never
trust the caller's own payment requirements: we build the requirements from our configuration (our address, the USDC
contract, the price), ask a facilitator to verify the signature against them, then ask it to settle on chain. The
existing tx-hash path (pay first, send the hash in X-PAYMENT) is untouched and lives in referee.py.

Facilitators:
  Base mainnet (eip155:8453)  Coinbase CDP, https://api.cdp.coinbase.com/platform/v2/x402. It needs a CDP API key pair
                              (CDP_API_KEY_ID, CDP_API_KEY_SECRET). Override with X402_FACILITATOR_URL for a facilitator
                              that needs no key.
  Base Sepolia (eip155:84532) x402.org, https://x402.org/facilitator (no key). Only offered when X402_BASE_SEPOLIA_ENABLED
                              is on, for testing with test USDC. Override with X402_FACILITATOR_URL_TESTNET.

Never log or return the CDP key, a signature or an authorization nonce beyond what the caller sent us.
"""
import base64
import json
import logging
import os
import secrets
import time
from typing import Optional
from urllib.parse import urlparse

import httpx
import jwt

logger = logging.getLogger("RefereeBot")

BASE_MAINNET = "eip155:8453"
BASE_SEPOLIA = "eip155:84532"

# The EIP-712 domain name and version are what the token contract signs with. Mainnet USDC is "USD Coin"; the Base
# Sepolia test USDC is "USDC". Both are version "2".
USDC_ASSETS = {
    BASE_MAINNET: {"asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "name": "USD Coin", "version": "2"},
    BASE_SEPOLIA: {"asset": "0x036CbD53842c5426634e7929541eC2318f3dCF7e", "name": "USDC", "version": "2"},
}
CDP_FACILITATOR = "https://api.cdp.coinbase.com/platform/v2/x402"
X402_ORG_FACILITATOR = "https://x402.org/facilitator"
CDP_HOST = "api.cdp.coinbase.com"


class X402EvmError(Exception):
    """A payment we cannot accept. `code` is stable and machine readable; `status` is the HTTP status to answer with
    (402 = the payment is not valid, re-issue the challenge; 503 = we cannot check payments right now)."""
    def __init__(self, code: str, message: str, status: int = 402):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def sepolia_enabled() -> bool:
    return os.getenv("X402_BASE_SEPOLIA_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")


def networks_offered() -> list:
    return [BASE_MAINNET] + ([BASE_SEPOLIA] if sepolia_enabled() else [])


def requirement(network: str, pay_to: str, amount_units: int, timeout_s: int = 300, resource: Optional[str] = None) -> dict:
    """The standard v2 'exact' requirement for USDC on a Base network. `resource` only goes in for the v1 body."""
    usdc = USDC_ASSETS[network]
    req = {
        "scheme": "exact",
        "network": network,
        "asset": usdc["asset"],
        "payTo": pay_to,
        "amount": str(int(amount_units)),
        "maxTimeoutSeconds": timeout_s,
        "extra": {"name": usdc["name"], "version": usdc["version"]},
    }
    if resource is not None:
        req["resource"] = resource
    return req


def accept_entry(network: str, pay_to: str, amount_units: int, resource: Optional[str], instruction: str, v1: bool = False) -> dict:
    """One accepts[] entry. Standard fields first; extra keeps contractAddress, instruction and headerName for the older
    pay-then-send-the-hash path. A v1 body also carries maxAmountRequired."""
    entry = requirement(network, pay_to, amount_units, 300, resource)
    entry["extra"]["contractAddress"] = USDC_ASSETS[network]["asset"]
    entry["extra"]["instruction"] = instruction
    entry["extra"]["headerName"] = "X-PAYMENT"
    if v1:
        entry["maxAmountRequired"] = str(int(amount_units))
    return entry


def facilitator_url(network: str) -> str:
    if network == BASE_SEPOLIA:
        return os.getenv("X402_FACILITATOR_URL_TESTNET", "").strip().rstrip("/") or X402_ORG_FACILITATOR
    return os.getenv("X402_FACILITATOR_URL", "").strip().rstrip("/") or CDP_FACILITATOR


def _cdp_jwt(method: str, url: str) -> str:
    """Bearer JWT for a CDP API call. The key pair comes from CDP_API_KEY_ID and CDP_API_KEY_SECRET (an ES256 PEM or an
    Ed25519 base64 secret). Raises X402EvmError(503) when they are not set."""
    key_id = os.getenv("CDP_API_KEY_ID", "").strip()
    secret = os.getenv("CDP_API_KEY_SECRET", "").strip()
    if not key_id or not secret:
        raise X402EvmError("facilitator_not_configured",
                           "Standard x402 payments on Base are not configured on this server. Pay first and send the "
                           "transaction hash in the X-PAYMENT header instead.", 503)
    parsed = urlparse(url)
    now = int(time.time())
    claims = {"sub": key_id, "iss": "cdp", "nbf": now, "exp": now + 120, "uris": [f"{method} {parsed.netloc}{parsed.path}"]}
    headers = {"kid": key_id, "typ": "JWT", "nonce": secrets.token_hex(16)}
    try:
        if "BEGIN" in secret:
            return jwt.encode(claims, secret.replace("\\n", "\n"), algorithm="ES256", headers=headers)
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        raw = base64.b64decode(secret)
        return jwt.encode(claims, Ed25519PrivateKey.from_private_bytes(raw[:32]), algorithm="EdDSA", headers=headers)
    except Exception:
        raise X402EvmError("facilitator_not_configured", "The facilitator credentials on this server are unusable.", 503)


def _auth_headers(url: str) -> dict:
    headers = {"Content-Type": "application/json"}
    if urlparse(url).netloc == CDP_HOST:
        headers["Authorization"] = "Bearer " + _cdp_jwt("POST", url)
    return headers


def decode_payment(payment_signature: str) -> dict:
    """The decoded x402 v2 payment payload, or X402EvmError. Does not check any signature."""
    try:
        payment = json.loads(base64.b64decode(payment_signature, validate=False).decode())
    except Exception:
        raise X402EvmError("malformed_payment", "The PAYMENT-SIGNATURE header is not base64 JSON.", 400)
    if not isinstance(payment, dict):
        raise X402EvmError("malformed_payment", "The PAYMENT-SIGNATURE header is not an x402 payment.", 400)
    return payment


def evm_network_of(payment: dict) -> Optional[str]:
    """The eip155 network the payment targets, or None when it is not an EVM payment (so the XRPL path handles it)."""
    net = ((payment.get("accepted") or {}).get("network")) or payment.get("network")
    return net if isinstance(net, str) and net.startswith("eip155:") else None


def check_authorization(payment: dict, req: dict, now: Optional[int] = None) -> dict:
    """Cheap local checks of the signed authorization against OUR requirement; the facilitator does the signature and
    balance checks. Returns the authorization dict."""
    now = int(now if now is not None else time.time())
    payload = payment.get("payload") or {}
    auth = payload.get("authorization") or {}
    if not payload.get("signature") or not all(k in auth for k in ("from", "to", "value", "validAfter", "validBefore", "nonce")):
        raise X402EvmError("malformed_payment", "Expected payload.signature and payload.authorization "
                           "(from, to, value, validAfter, validBefore, nonce).", 400)
    if str(auth["to"]).lower() != req["payTo"].lower():
        raise X402EvmError("wrong_recipient", "The authorization pays a different address than the one in the challenge.")
    try:
        value, valid_after, valid_before = int(auth["value"]), int(auth["validAfter"]), int(auth["validBefore"])
    except (TypeError, ValueError):
        raise X402EvmError("malformed_payment", "value, validAfter and validBefore must be integers.", 400)
    if value < int(req["amount"]):
        raise X402EvmError("insufficient_amount", f"The authorization is for {value} units; {req['amount']} are required.")
    if valid_before <= now + 5:
        raise X402EvmError("authorization_expired", "The authorization has expired or is about to.")
    if valid_after > now:
        raise X402EvmError("authorization_not_yet_valid", "The authorization is not valid yet.")
    return auth


async def _facilitator_post(url: str, path: str, body: dict) -> dict:
    full = url + path
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            res = await client.post(full, json=body, headers=_auth_headers(full))
    except X402EvmError:
        raise
    except Exception:
        raise X402EvmError("facilitator_unreachable", "The payment facilitator could not be reached. Try again, or pay first "
                           "and send the transaction hash in the X-PAYMENT header.", 503)
    if res.status_code >= 500 or res.status_code in (401, 403):
        raise X402EvmError("facilitator_unavailable", "The payment facilitator is not available right now.", 503)
    try:
        return res.json()
    except Exception:
        raise X402EvmError("facilitator_bad_response", "The payment facilitator answered with something unreadable.", 503)


async def verify_and_settle(payment: dict, req: dict) -> dict:
    """Ask the facilitator to verify the payment against OUR requirement, then settle it on chain. Returns
    {"success": True, "transaction": <hash>, "network": ..., "payer": ...}. Raises X402EvmError."""
    network = req["network"]
    url = facilitator_url(network)
    body = {"x402Version": 2, "paymentPayload": payment, "paymentRequirements": req}
    ver = await _facilitator_post(url, "/verify", body)
    if not ver.get("isValid"):
        reason = ver.get("invalidReason") or "invalid_payment"
        raise X402EvmError("invalid_payment", f"The payment was not valid: {reason}.")
    st = await _facilitator_post(url, "/settle", body)
    if not st.get("success"):
        reason = st.get("errorReason") or "settlement_failed"
        raise X402EvmError("settlement_failed", f"The payment could not be settled: {reason}.")
    tx = st.get("transaction")
    if not tx:
        raise X402EvmError("settlement_failed", "The facilitator settled without a transaction hash.", 503)
    return {"success": True, "transaction": tx, "network": st.get("network") or network,
            "payer": st.get("payer") or ver.get("payer") or (payment.get("payload") or {}).get("authorization", {}).get("from")}
