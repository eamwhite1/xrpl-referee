"""MPP "xrpl" payment method, "charge" intent, pull mode (draft-httpauth-payment-01 and draft-xrpl-charge-00).

An HTTP 402 can also carry a `WWW-Authenticate: Payment` challenge. The client signs an XRP Payment, does not submit it, and
sends the signed blob in `Authorization: Payment <base64url JSON>`. We verify the blob, submit it, wait for a validated
ledger, verify the transaction again as the ledger recorded it, and answer with a `Payment-Receipt` header.

Off unless MPP_ENABLED is on and MPP_SECRET_KEY holds at least 32 bytes. Ported from the checks in Ripple's reference
verifier (xrpl-mpp-sdk, sdk/src/server/Charge.ts). Push mode (a transaction hash) is not supported and is refused.

This module is pure: it knows nothing about the database, the ledger connection or referee.py. Never log or return the
secret, a signed blob or a raw XRPL result string.
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

from xrpl.core.addresscodec import is_valid_classic_address
from xrpl.core.binarycodec import decode as xrpl_decode

logger = logging.getLogger("RefereeBot")

REALM = "mcp.cryptovault.co.uk"
METHOD = "xrpl"
INTENT = "charge"
PROBLEM_BASE = "https://paymentauth.org/problems/"
CHALLENGE_TTL_S = 300
TF_PARTIAL_PAYMENT = 0x00020000
NETWORKS = ("mainnet", "testnet", "devnet")
AMOUNT_TOLERANCE = 0.90      # a challenge may carry a fee up to 10% below the current one (XRP price drift in 5 minutes)

_RE_B64URL = re.compile(r"^[A-Za-z0-9_-]+$")
_RE_HEX64 = re.compile(r"^[0-9A-Fa-f]{64}$")
_RE_DROPS = re.compile(r"^[1-9][0-9]{0,18}$")


class MppError(Exception):
    """A credential we refuse. `slug` is one of the paymentauth.org problem types we use: malformed-credential,
    invalid-challenge or verification-failed. `detail` is safe to show: never a raw ledger string."""
    def __init__(self, slug: str, detail: str):
        super().__init__(detail)
        self.slug, self.detail = slug, detail


def problem_body(slug: str, detail: str) -> dict:
    titles = {"malformed-credential": "Malformed Credential", "invalid-challenge": "Invalid Challenge",
              "verification-failed": "Verification Failed", "payment-required": "Payment Required"}
    return {"type": PROBLEM_BASE + slug, "title": titles.get(slug, "Payment Required"), "status": 402, "detail": detail}


def enabled() -> bool:
    if os.getenv("MPP_ENABLED", "").strip().lower() not in ("1", "true", "yes", "on"):
        return False
    return len(_secret()) >= 32


def _secret() -> bytes:
    return os.getenv("MPP_SECRET_KEY", "").encode()


def network() -> str:
    n = os.getenv("MPP_XRPL_NETWORK", "").strip().lower() or "mainnet"
    return n if n in NETWORKS else "mainnet"


def b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def b64u_decode(s: str) -> bytes:
    if not isinstance(s, str) or not s or not _RE_B64URL.match(s.rstrip("=")):
        raise ValueError("not base64url")
    s = s.rstrip("=")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def jcs(obj) -> str:
    """RFC 8785 canonical JSON. Our objects hold only strings and objects with ASCII keys, for which sorted keys with no
    whitespace is the canonical form."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def challenge_id(realm: str, method: str, intent: str, request_b64: str, expires: str) -> str:
    """base64url(HMAC-SHA256(secret, "realm|method|intent|request|expires||")): digest and opaque are always empty."""
    msg = "|".join([realm, method, intent, request_b64, expires or "", "", ""])
    return b64u_encode(hmac.new(_secret(), msg.encode(), hashlib.sha256).digest())


def invoice_id_for(chal_id: str) -> str:
    """SHA-512Half of the challenge id, 64 uppercase hex characters: the InvoiceID that binds a payment to one challenge."""
    return hashlib.sha512(chal_id.encode()).hexdigest()[:64].upper()


def _rfc3339(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_challenge(amount_drops: str, recipient: str, now: Optional[datetime] = None) -> dict:
    """The WWW-Authenticate value and the pieces tests need. amount_drops is the live fee, an integer string."""
    now = now or datetime.now(timezone.utc)
    expires = _rfc3339(now + timedelta(seconds=CHALLENGE_TTL_S))
    request = {"amount": str(amount_drops), "currency": "XRP", "recipient": recipient,
               "methodDetails": {"network": network(), "reference": str(uuid.uuid4())}}
    request_b64 = b64u_encode(jcs(request).encode())
    cid = challenge_id(REALM, METHOD, INTENT, request_b64, expires)
    header = (f'Payment id="{cid}", realm="{REALM}", method="{METHOD}", intent="{INTENT}", '
              f'request="{request_b64}", expires="{expires}"')
    return {"header": header, "id": cid, "expires": expires, "request": request, "request_b64": request_b64}


def parse_authorization(header: Optional[str]) -> Optional[dict]:
    """The decoded credential when `Authorization` carries `Payment <base64url JSON>`; None when it is some other scheme
    or absent. Raises MppError(malformed-credential) when it is a Payment credential that cannot be read."""
    if not header or not isinstance(header, str):
        return None
    scheme, _, rest = header.strip().partition(" ")
    if scheme.lower() != "payment":
        return None
    try:
        cred = json.loads(b64u_decode(rest.strip()).decode())
    except Exception:
        raise MppError("malformed-credential", "The credential is not base64url JSON.")
    if not isinstance(cred, dict) or not isinstance(cred.get("challenge"), dict) or not isinstance(cred.get("payload"), dict):
        raise MppError("malformed-credential", "The credential needs challenge and payload objects.")
    if not isinstance(cred.get("source"), str):
        raise MppError("malformed-credential", "The credential needs a source (did:pkh:xrpl:<network>:<address>).")
    return cred


def source_address(source: str, net: str) -> str:
    """The classic address in a `did:pkh:xrpl:<network>:<address>` source, for our network."""
    parts = source.split(":")
    if len(parts) != 5 or parts[:3] != ["did", "pkh", "xrpl"]:
        raise MppError("malformed-credential", f"The source must be did:pkh:xrpl:{net}:<address>.")
    if parts[3] != net:
        raise MppError("verification-failed", f"The credential is for a different XRPL network. This server expects a source of the form did:pkh:xrpl:{net}:<address>.")
    if not is_valid_classic_address(parts[4]):
        raise MppError("malformed-credential", "The source address is not a valid XRPL classic address.")
    return parts[4]


def check_challenge(chal: dict, now: Optional[datetime] = None) -> dict:
    """Verify a presented challenge is one we issued and is still fresh; return the decoded request object.
    Constant-time id comparison. Raises MppError(invalid-challenge)."""
    now = now or datetime.now(timezone.utc)
    if chal.get("method") != METHOD or chal.get("intent") != INTENT or chal.get("realm") != REALM:
        raise MppError("invalid-challenge", "The challenge is not one this server issued.")
    if any(chal.get(k) for k in ("digest", "opaque", "header")):
        raise MppError("invalid-challenge", "The challenge is not one this server issued.")
    cid, request_b64, expires = chal.get("id"), chal.get("request"), chal.get("expires")
    if not all(isinstance(v, str) and v for v in (cid, request_b64, expires)):
        raise MppError("invalid-challenge", "The challenge is incomplete.")
    expected = challenge_id(REALM, METHOD, INTENT, request_b64, expires)
    if not hmac.compare_digest(expected.encode(), cid.encode()):
        raise MppError("invalid-challenge", "The challenge is not one this server issued.")
    try:
        exp = datetime.strptime(expires, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise MppError("invalid-challenge", "The challenge has no valid expiry.")
    if exp <= now:
        raise MppError("invalid-challenge", "The challenge has expired. Request a new one.")
    try:
        request = json.loads(b64u_decode(request_b64).decode())
    except Exception:
        raise MppError("invalid-challenge", "The challenge request could not be read.")
    if not isinstance(request, dict):
        raise MppError("invalid-challenge", "The challenge request could not be read.")
    return request


def check_route_terms(request: dict, recipient: str, required_drops: int) -> str:
    """The challenge must ask for what this request costs, here and now. Returns the amount in drops."""
    md = request.get("methodDetails") if isinstance(request.get("methodDetails"), dict) else {}
    amount = request.get("amount")
    if (request.get("currency") != "XRP" or request.get("recipient") != recipient or md.get("network") != network()
            or not isinstance(amount, str) or not _RE_DROPS.match(amount)
            or int(amount) < int(required_drops * AMOUNT_TOLERANCE)):
        raise MppError("invalid-challenge", "The challenge does not match what this request costs. Request a new one.")
    return amount


def tx_hash_of_blob(blob: str) -> str:
    """The transaction hash of a signed blob: SHA-512Half of the TXN prefix and the blob bytes."""
    return hashlib.sha512(bytes.fromhex("54584E00") + bytes.fromhex(blob)).hexdigest()[:64].upper()


def decode_blob(blob) -> dict:
    if not isinstance(blob, str) or not blob or len(blob) > 20000 or not re.match(r"^[0-9A-Fa-f]+$", blob) or len(blob) % 2:
        raise MppError("malformed-credential", "The payload blob is not a hex-encoded signed transaction.")
    try:
        tx = xrpl_decode(blob)
    except Exception:
        raise MppError("malformed-credential", "The payload blob could not be decoded.")
    if not isinstance(tx, dict):
        raise MppError("malformed-credential", "The payload blob could not be decoded.")
    return tx


def validate_payment(tx: dict, *, recipient: str, amount: str, sender: str, invoice_id: str, delivered=None) -> None:
    """The field checks of the xrpl charge spec, against the decoded blob or the transaction as the ledger recorded it.
    `delivered` is meta.delivered_amount when checking the ledger copy. Raises MppError(verification-failed)."""
    def fail(msg): raise MppError("verification-failed", msg)
    if tx.get("TransactionType") != "Payment":
        fail("The transaction is not a Payment.")
    if tx.get("Destination") != recipient:
        fail("The payment is not to the address the challenge named.")
    sent = tx.get("Amount", tx.get("DeliverMax"))                      # rippled API v2 reports Amount as DeliverMax
    if not isinstance(sent, str) or sent != amount:                       # a string of drops: an issued-currency object is refused
        fail("The payment amount is not exactly the amount the challenge named.")
    if delivered is not None and delivered != amount:
        fail("The ledger delivered a different amount than the challenge named.")
    if int(tx.get("Flags") or 0) & TF_PARTIAL_PAYMENT:
        fail("Partial payments are not accepted.")
    if tx.get("Account") != sender:
        fail("The payment was not sent by the account in the credential source.")
    inv = tx.get("InvoiceID")
    if inv is not None and (not isinstance(inv, str) or inv.upper() != invoice_id):
        fail("The payment is not bound to this challenge.")


# Plain wording for what the ledger can answer. Raw result strings never leave the server.
_RESULT_TEXT = {
    "tefPAST_SEQ": "That signed payment was already used.",
    "tecUNFUNDED_PAYMENT": "The sender cannot cover the amount and the account reserve.",
    "tecNO_DST": "The destination account does not exist.",
    "tecNO_DST_INSUF_XRP": "The destination account does not exist and the payment is too small to create it.",
    "tecINSUFFICIENT_RESERVE": "The reserve requirement is not met.",
    "tecNO_PERMISSION": "The destination does not accept this payment.",
    "temBAD_AMOUNT": "The payment amount is not valid.",
    "tecINSUFF_FEE": "The transaction fee is below the network minimum.",
    "terINSUF_FEE_B": "The sender cannot cover the transaction fee.",
    "tefBAD_AUTH": "The signing key is not valid for the account.",
    "tefMASTER_DISABLED": "The signing key is not valid for the account.",
    "tefMAX_LEDGER": "The signed payment has expired. Sign a new one.",
    "tecPATH_DRY": "The payment could not be delivered.",
    "tecPATH_PARTIAL": "The payment could not be delivered in full.",
}


def result_text(code: Optional[str]) -> str:
    return _RESULT_TEXT.get(code or "", "The ledger did not accept the payment.")


def receipt_header(tx_hash: str, ledger_index: Optional[int] = None) -> str:
    receipt = {"status": "success", "method": METHOD, "reference": tx_hash, "txHash": tx_hash,
               "timestamp": _rfc3339(datetime.now(timezone.utc))}
    if isinstance(ledger_index, int):
        receipt["ledgerIndex"] = ledger_index
    return b64u_encode(json.dumps(receipt, separators=(",", ":")).encode())
