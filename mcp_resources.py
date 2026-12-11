"""
Read-only MCP resources for AgentTrust (v7.0.44).

Between 5 and 8 Dec 2026 clients called resources/list 2,602 times and resources/templates/list 2,323 times,
and both answered with empty lists. This module registers a small set of stable, read-only resources on both
the full server (/mcp) and the core profile (/mcp-core), so those calls return something an agent can use.

  agenttrust://quickstart/testnet          free testnet walkthrough (from llms.txt)
  agenttrust://fees                        the live fee schedule, the same JSON as GET /fees
  agenttrust://llms.txt                    the llms.txt served at GET /llms.txt
  agenttrust://verification                proof gates, code gates and the AI referee (from llms.txt)
  agenttrust://receipts/verification       how to verify a signed escrow receipt (from docs/signed-receipts.md)
  agenttrust://receipts/{escrow_id}        template: the signed receipt for one escrow (same as GET /escrow/{id}/receipt)

Text rules: em dashes in the source files are shown as spaced hyphens, and lines that mention MPP are left out.

The text comes from files in this repo (llms.txt, docs/signed-receipts.md) or from the same code the REST
endpoints use, so there is no second copy to drift. Reading a resource never writes, signs or moves anything.
tools/list is not touched.
"""

import json
import os
import re

from fastmcp.exceptions import ResourceError

try:
    from mcp.shared.exceptions import MCPError
    from mcp.types import INVALID_PARAMS
except ImportError:  # older SDKs
    from mcp.shared.exceptions import McpError as MCPError
    from mcp.types import INVALID_PARAMS
from fastmcp.resources import ResourceContent, ResourceResult

_HERE = os.path.dirname(os.path.abspath(__file__))

BASE_URL = "https://mcp.cryptovault.co.uk"

RESOURCE_URIS = [
    "agenttrust://quickstart/testnet",
    "agenttrust://fees",
    "agenttrust://llms.txt",
    "agenttrust://verification",
    "agenttrust://receipts/verification",
]
RECEIPT_TEMPLATE = "agenttrust://receipts/{escrow_id}"

# Escrow ids look like AT-8DA8-4610 or TN-1A2B-T. Anything else is refused before the database is asked.
_ESCROW_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def _read_repo_file(relpath: str) -> str:
    try:
        with open(os.path.join(_HERE, relpath), "r", encoding="utf-8") as f:
            return f.read()
    except OSError:
        raise ResourceError(f"{relpath} is not available on this server right now.")


def _plain_dashes(text: str) -> str:
    """No em dashes in resource text: the source files and GET /fees use them as punctuation, so each becomes a spaced hyphen."""
    return text.replace(" \u2014 ", " - ").replace("\u2014", " - ")


def _without_mpp(text: str) -> str:
    """MPP stays out of public-facing text until its mainnet logging is confirmed, so lines that mention it are dropped."""
    return "\n".join(ln for ln in text.splitlines() if not re.search(r"\bMPP\b", ln))


def _sections(text: str) -> list:
    out, cur = [], []
    for line in text.splitlines():
        if line.startswith("## "):
            if cur:
                out.append("\n".join(cur).strip())
            cur = [line]
        elif cur:
            cur.append(line)
    if cur:
        out.append("\n".join(cur).strip())
    return out


def _llms_txt() -> str:
    return _read_repo_file("llms.txt")


def _llms_section(text: str, heading_prefix: str) -> str:
    """The '## ' section of llms.txt whose heading starts with heading_prefix, heading included."""
    lines = text.splitlines()
    start = None
    for i, line in enumerate(lines):
        if start is None:
            if line.startswith("## ") and line[3:].startswith(heading_prefix):
                start = i
        elif line.startswith("## "):
            return "\n".join(lines[start:i]).strip()
    if start is None:
        return ""
    return "\n".join(lines[start:]).strip()


def _markdown(text: str) -> ResourceResult:
    return ResourceResult(contents=[ResourceContent(text.rstrip() + "\n", mime_type="text/markdown")])


def quickstart_testnet_text() -> str:
    llms = _llms_txt()
    parts = [
        "# AgentTrust: try it free on XRPL Testnet",
        f"Source: {BASE_URL}/llms.txt. MCP endpoints: {BASE_URL}/mcp (all tools) and {BASE_URL}/mcp-core (core profile, 10 tools).",
        _llms_section(llms, "NEW? Start free"),
        _llms_section(llms, "Try it free on Testnet"),
    ]
    try_free = next((sec for sec in _sections(llms) if sec.splitlines()[0].strip() == "## Try it free"), "")
    testnet_lines = [ln for ln in try_free.splitlines() if ln.startswith("- Testnet:")]
    endpoints = _llms_section(llms, "MCP endpoint")
    parts += [ln for ln in testnet_lines]
    if endpoints:
        parts.append(endpoints)
    return "\n\n".join(p for p in parts if p)


def verification_text() -> str:
    llms = _llms_txt()
    parts = [
        "# AgentTrust: how a submission is checked",
        f"Source: {BASE_URL}/llms.txt.",
        _llms_section(llms, "How it works"),
        _llms_section(llms, "Verification layers"),
        _llms_section(llms, "Other verification options"),
        _llms_section(llms, "Challenges"),
    ]
    return "\n\n".join(p for p in parts if p)


def receipt_verification_text() -> str:
    doc = _read_repo_file(os.path.join("docs", "signed-receipts.md"))
    # Operator settings (environment variable names for the signing key) are not needed by a reader.
    doc = re.split(r"^## Operator settings\s*$", doc, maxsplit=1, flags=re.M)[0]
    return doc


async def _live_fees() -> dict:
    import referee  # local import: referee imports mcp_server, which imports this module
    return await referee.get_fees(wallet_address=None)


class ResourceNotFound(MCPError):
    """Answered as JSON-RPC -32602 "Resource not found" with the URI in data, the same as an unknown URI."""

    def __init__(self, uri: str, message: str | None = None):
        super().__init__(code=INVALID_PARAMS, message=message or f"Resource not found: {uri!r}", data={"uri": uri})


def _lookup_receipt(escrow_id: str):
    """Same lookup as GET /escrow/{escrow_id}/receipt. Returns (receipt_jws or None, jwks_url)."""
    import referee
    db = referee.SessionLocal()
    try:
        vault = db.query(referee.EscrowVault).filter(referee.EscrowVault.escrow_id == escrow_id).first()
        jws = vault.receipt_jws if vault else None
    finally:
        db.close()
    jwks_url = referee._receipts.JWKS_URL if getattr(referee, "_receipts", None) else f"{BASE_URL}/.well-known/jwks.json"
    return jws, jwks_url


def register_resources(server) -> None:
    """Register the read-only resources and the receipt template on one FastMCP server."""

    @server.resource(
        "agenttrust://quickstart/testnet",
        name="quickstart-testnet",
        title="Testnet quickstart",
        description="How to try the full AgentTrust escrow flow free on XRPL Testnet (test XRP, no real value). From llms.txt.",
        mime_type="text/markdown",
    )
    def quickstart_testnet() -> ResourceResult:
        return _markdown(_plain_dashes(quickstart_testnet_text()))

    @server.resource(
        "agenttrust://fees",
        name="fees",
        title="Live fee schedule",
        description="The live fee schedule, accepted payment assets, free tier and escrow limits. Same JSON as GET /fees. Amounts in XRP follow the XRP price.",
        mime_type="application/json",
    )
    async def fees() -> ResourceResult:
        try:
            data = await _live_fees()
        except Exception:
            raise ResourceError(f"The live fee schedule is not available right now. Try GET {BASE_URL}/fees or the get_fees tool.")
        return ResourceResult(contents=[ResourceContent(_plain_dashes(json.dumps(data, indent=2, default=str)), mime_type="application/json")])

    @server.resource(
        "agenttrust://llms.txt",
        name="llms-txt",
        title="llms.txt",
        description=f"The AgentTrust llms.txt guide for agents, as served at GET {BASE_URL}/llms.txt.",
        mime_type="text/markdown",
    )
    def llms_txt() -> ResourceResult:
        return _markdown(_plain_dashes(_without_mpp(_llms_txt())))

    @server.resource(
        "agenttrust://verification",
        name="verification",
        title="How a submission is checked",
        description="Proof gates (facts checked on the XRP Ledger), code gates (deterministic checks on the work), the AI referee (off-chain output), and challenge windows. From llms.txt.",
        mime_type="text/markdown",
    )
    def verification() -> ResourceResult:
        return _markdown(_plain_dashes(verification_text()))

    @server.resource(
        "agenttrust://receipts/verification",
        name="receipt-verification-guide",
        title="Signed receipt verification guide",
        description="What a signed escrow receipt proves, its claims, and how to verify it offline, with POST /receipts/verify or the verify_escrow_receipt tool. From docs/signed-receipts.md.",
        mime_type="text/markdown",
    )
    def receipt_verification() -> ResourceResult:
        return _markdown(_plain_dashes(receipt_verification_text()))

    @server.resource(
        RECEIPT_TEMPLATE,
        name="receipt-by-escrow-id",
        title="Signed receipt by escrow id",
        description="The signed escrow receipt (compact JWS, ES256) for one escrow that has a PASS or FAIL verdict, with the key set URL. Same as GET /escrow/{escrow_id}/receipt. Not found when there is no receipt yet.",
        mime_type="application/json",
    )
    def receipt_by_id(escrow_id: str) -> ResourceResult:
        uri = f"agenttrust://receipts/{escrow_id}"
        if escrow_id == "verification" or not _ESCROW_ID_RE.match(escrow_id or ""):
            raise ResourceNotFound(uri)
        try:
            jws, jwks_url = _lookup_receipt(escrow_id)
        except Exception:
            raise ResourceError("Receipts cannot be read right now. Try again shortly.")
        if not jws:
            raise ResourceNotFound(uri, f"No receipt for escrow {escrow_id!r}. Receipts exist only after a PASS or FAIL verdict.")
        body = {"escrow_id": escrow_id, "receipt": jws, "jwks_url": jwks_url,
                "verify": "agenttrust://receipts/verification"}
        return ResourceResult(contents=[ResourceContent(json.dumps(body, indent=2), mime_type="application/json")])
