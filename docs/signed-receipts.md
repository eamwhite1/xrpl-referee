# Signed escrow receipts

Status: live on v7.0.35 (commit 996ee47). Signing is off until the operator sets a signing key; until then evaluate responses carry no `receipt`.

## What a receipt proves

A receipt is a compact JWS (`header.payload.signature`, ES256) that AgentTrust signs when an escrow gets a PASS or FAIL verdict. A buyer's auditor or another agent can keep it and check it offline. If the signature verifies against the key published at `GET /.well-known/jwks.json`, then AgentTrust issued these claims: the job terms (as a hash), the verdict, the gate results, and the XRPL escrow hashes recorded at that moment.

It does not prove the work was good, that the escrow still exists, or that a later event did not change the outcome. A newer receipt replaces it when the release or cancel hash arrives or a challenge overturns a PASS, and `POST /receipts/verify` reports that drift.

## What it is not

It is not a full AP2 Payment Receipt: there is no Checkout or Payment Mandate chain behind it. It is not an x402 offer-receipt, which is for pay-per-call. Field names follow both loosely so those stacks can map it.

## Header

`alg` ES256, `typ` `escrow-receipt+jwt`, `kid` `agenttrust-receipt-1` (or the operator's `RECEIPT_SIGNING_KID`).

## Claims

| Claim | Meaning |
| --- | --- |
| `vct` | `agenttrust.escrow_receipt.1` |
| `status` | `Success` on PASS, `Error` on FAIL, a challenge that overturned a PASS, or a cancelled escrow |
| `iss`, `iat`, `issuedAt` | Issuer (`https://mcp.cryptovault.co.uk` unless `RECEIPT_ISS` is set), issue time in unix seconds. A refresh keeps the original `iat` |
| `reference` | sha256 hex of the canonical JSON (sorted keys) of the job terms: task_description, criteria_v2, require_nft_proof, required_nft_issuer, required_domain, required_vc_issuer_did, nft_dvp, amount_xrp, amount_rlusd, currency, buyer_address, worker_address, network. No emails, callback URL or tokens |
| `payment_id` | The escrow id |
| `psp_confirmation_id` | The EscrowCreate transaction hash (the escrow transaction) |
| `network_confirmation_id`, `transaction` | The release hash on Success, or the cancel hash on Error. Omitted until known |
| `error`, `error_description` | Only when `status` is `Error` (`verdict_fail`, `challenge_overturned`, `escrow_cancelled`) |
| `version`, `network`, `resourceUrl`, `payer` | x402-style: `1`, CAIP-2 network (`xrpl:0` mainnet, `xrpl:1` testnet), `https://mcp.cryptovault.co.uk/escrow/{id}`, buyer address |
| `verdict`, `verdict_hash` | `PASS` or `FAIL`, and the sha256 of the verdict JSON stored on the vault. `verdict_hash` is only present when the vault stored one (the AI ran, or a code gate failed); a receipt for an AI-off PASS has no `verdict_hash` claim. After a challenge overturns a PASS it is the challenge verdict's hash |
| `gates` | List of `{name, result}` only: proof gates, code gates and judgment ids. No reasoning and no submission text |
| `payee`, `amount`, `asset` | Worker address, amount as a string (drops for XRP, or the issued amount), `XRP` or `RLUSD` |

A receipt never contains a fulfillment, evaluate token, seed, key, email, submission text or reasoning.

## Where to get one

`receipt` is on the evaluate PASS and FAIL responses and on `GET /escrow/{id}`, and `GET /escrow/{id}/receipt` returns `{receipt, jwks_url}` (404 if there is none). The MCP tools `evaluate_escrow_work` and `get_escrow_info` pass it through. No receipt is issued for HELD or INCONCLUSIVE results.

## x402 offer-receipt format

The same release facts are also offered in the x402 offer-and-receipt envelope (extension v0.6, optional). Additive: `receipt` and its verification do not change.

- Field `x402_receipt` = `{"offer-receipt": {"info": {"receipt": {"format": "jws", "signature": "<compact JWS>"}}}}`, next to `receipt` on the evaluate PASS response, `GET /escrow/{id}` and `GET /escrow/{id}/receipt`. The MCP tools `evaluate_escrow_work` and `get_escrow_info` pass it through.
- JWS header is exactly `{"alg": "ES256", "kid": "did:web:mcp.cryptovault.co.uk#agenttrust-receipt-1"}`. Payload is exactly six fields, sorted keys, no spaces: `version` (1), `network`, `resourceUrl`, `payer`, `issuedAt`, `transaction` (the release hash), copied from the stored receipt. Same key as the escrow receipt.
- Only for a PASS receipt with status Success and a release hash. It is left out for FAIL, cancelled and overturned outcomes and before release. The signature is stable for a given stored receipt.
- Key: `GET /.well-known/did.json` is the did:web document with the public key as verification method `did:web:mcp.cryptovault.co.uk#agenttrust-receipt-1` (public key only; 404 while signing is off). The same key is in `/.well-known/jwks.json`.
- Verify: `POST /receipts/verify` with `{"x402_receipt": <envelope>}` returns `{verified, format: "x402-offer-receipt-jws", payload, kid, matches}`.
- Not included: signed offers and the x402 arbiter receipt (see `docs/x402-arbiter.md`).

## How to verify

1. Offline: fetch `GET /.well-known/jwks.json` (an RFC 7517 key set; `{"keys":[]}` when signing is off), pick the key whose `kid` matches the JWS header, and verify the ES256 signature with any JWS library. Check `iss` yourself. A zero-dependency Node 18+ example is in `examples/receipt-verifier/`.
2. Online: `POST /receipts/verify` with `{"receipt": "<compact JWS>"}`. It returns `{verified: true, payload, kid, matches}` or `{verified: false, error, message}`. `error` is one of `malformed`, `bad_header`, `no_keys`, `unknown_kid`, `bad_signature`, `bad_issuer`, `bad_vct`. `matches` compares `verdict_hash`, `escrow_tx` and `transaction` with the live vault and lists `drift`; a value the receipt or the vault does not carry gives `match: null`, never drift. A release hash that arrived after the receipt was issued is reported as drift and does not fail verification. Version 1 verifies AgentTrust receipts only and never fetches a third-party key set.
3. MCP: the `verify_escrow_receipt` tool (full server only, read-only) calls the same endpoint.

## Operator settings

`RECEIPT_SIGNING_KEY` (a P-256 private key in PEM), optional `RECEIPT_SIGNING_KID` (default `agenttrust-receipt-1`) and `RECEIPT_ISS` (default `https://mcp.cryptovault.co.uk`). The key is separate from every other secret. With no key, nothing is signed and the rest of the API works as before.
