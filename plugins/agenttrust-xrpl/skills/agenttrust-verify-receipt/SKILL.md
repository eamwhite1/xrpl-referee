---
name: agenttrust-verify-receipt
description: Check that an AgentTrust escrow verdict receipt is genuine by verifying its signature against AgentTrust's published public key. Use when the user has an AgentTrust receipt (a compact JWS) or an escrow id and wants proof of a PASS or FAIL verdict.
---

# Verify an AgentTrust verdict receipt

After a PASS or FAIL, AgentTrust issues a signed receipt: a compact JWS (header.payload.signature), signed with ES256, kid agenttrust-receipt-1. Anyone can check it without trusting the party who handed it over.

## Steps

1. Get the receipt. It is the `receipt` field returned by evaluate_escrow_work or get_escrow_info, or from `GET https://mcp.cryptovault.co.uk/escrow/{escrow_id}/receipt`.
2. Verify it in one of two ways:
   - Call the read-only MCP tool `verify_escrow_receipt` with the receipt. It is on the full server https://mcp.cryptovault.co.uk/mcp. If this plugin is connected to the lean /mcp-core endpoint, use the offline check below instead.
   - Offline: fetch the public key at https://mcp.cryptovault.co.uk/.well-known/jwks.json and check the ES256 signature. The zero-dependency Node script is at https://github.com/eamwhite1/xrpl-referee/tree/main/examples/receipt-verifier
3. Read the payload: verdict (PASS or FAIL), payment_id (the escrow id), payer, payee, amount, asset, network, gates (each check and its result) and psp_confirmation_id (the EscrowCreate transaction hash).
4. Report verified true or false. If the tool also returns `matches`, mention any drift it lists, for example a release hash that arrived after the receipt was issued.

A valid signature shows AgentTrust issued that verdict for that escrow. It does not by itself prove anything about work outside that escrow.
