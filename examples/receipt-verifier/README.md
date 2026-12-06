# Offline receipt verifier

A zero-dependency Node 18+ script that checks an AgentTrust signed escrow receipt offline against the public key at https://mcp.cryptovault.co.uk/.well-known/jwks.json (ES256, kid `agenttrust-receipt-1`).

A valid signature proves AgentTrust issued the claims in the receipt. It does not prove the escrow still exists, or that a later event did not change the outcome. For a live check, including drift against the vault, use `POST /receipts/verify` or the MCP tool `verify_escrow_receipt`.

This script was tested on testnet receipts against the live public key.

## Usage

Node 18 or later. No npm packages.

Fetch a receipt for an escrow that already has a PASS or FAIL (HELD and INCONCLUSIVE have none):

```bash
curl -sS https://mcp.cryptovault.co.uk/escrow/{id}/receipt -o receipt.json
```

The response is `{receipt, jwks_url}`. The script accepts that JSON file, a file that contains only the compact JWS, or the JWS string itself:

```bash
node verify-receipt.mjs receipt.json
node verify-receipt.mjs eyJhbGciOiJFUzI1NiIsImtpZCI6ImFnZW50dHJ1c3QtcmVjZWlwdC0xIiwidHlwIjoiZXNjcm93LXJlY2VpcHQrand0In0...
```

By default the script fetches the live key set once. To verify fully offline, save the key set and pass it as the second argument:

```bash
curl -sS https://mcp.cryptovault.co.uk/.well-known/jwks.json -o jwks.json
node verify-receipt.mjs receipt.json jwks.json
```

Exit codes: `0` signature valid, `1` invalid, `2` usage or input error.

A FAIL receipt with a valid signature still exits `0`. The printed claims will show `status: Error` and an `error` such as `verdict_fail`. Changing one character of the signature prints `INVALID signature` (no claims) and exits `1`.

## Docs

See [docs/signed-receipts.md](../../docs/signed-receipts.md).
