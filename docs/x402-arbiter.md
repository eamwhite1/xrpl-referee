# AgentTrust as an arbiter for x402 `auth-capture` on XRPL

Base URL: `https://mcp.cryptovault.co.uk/x402/arbiter`

This is the XRPL binding of the x402 `auth-capture` scheme
([spec](https://github.com/Meredithhelipigeon/x402-xrpl-auth-capture/blob/main/specs/scheme_auth_capture_xrpl.md),
package `x402-auth-capture-xrpl`). The buyer's XRP is locked in a native XRPL escrow with a PREIMAGE-SHA-256 condition and a
`CancelAfter` deadline. The arbiter holds the preimage, judges what the seller delivered, and on PASS releases the escrow with
`EscrowFinish`. If it never does, anyone can `EscrowCancel` after the deadline and the funds return to the buyer.

A seller uses it by setting `captureAuthorizer` to the arbiter address (see discovery) and pointing `HttpArbiterClient` at the base URL.

* XRP only. Full capture only. No refund or void beyond XRPL's native `CancelAfter`.
* Networks: `xrpl:1` (testnet) first. `xrpl:0` (mainnet) only when the operator sets `X402_ARBITER_MAINNET=1`.
* Off by default. Every route answers `503 {"error": "x402 arbiter not enabled"}` unless `X402_ARBITER_ENABLED=1` and
  `X402_ARBITER_SEED` (a dedicated order-signing key, not the fee wallet) are set.
* No arbiter fee in this version. The release signer pays the `EscrowFinish` network fee.
* Screening: seller and buyer are checked with OFAC SDN screening. Mainnet orders use the existing escrow cap.

## Routes

### `GET /.well-known`
Discovery: `captureAuthorizer`, `captureAuthorizerPublicKey`, `networks`, `assets`, `gates`, `fee`, `limits`, `routes`.

### `POST /orders`
```json
{
  "network": "xrpl:1",
  "payTo": "rSELLER...",
  "amount": "1000000",
  "asset": "XRP",
  "resource": "https://seller.example/quote",
  "lockSeconds": 600,
  "terms": {
    "requirements": [
      {"gate": "regex", "pattern": "^OK:[a-z]+$"},
      {"gate": "json_schema", "schema": {"type": "object"}}
    ],
    "ai_criteria": "The answer must be polite."
  }
}
```
Response `201`:
```json
{"orderId": "ord_7f3c...", "condition": "A0258020<64 hex>810120", "captureDeadline": 1761330000,
 "captureAuthorizer": "rARBITER...", "captureAuthorizerPublicKey": "ED...", "orderSignature": "<hex>"}
```
* `requirements` is the list of **code gates** (deterministic, no AI), in AgentTrust's criteria format:
  `exact_match` (`expected_value`), `regex` (`pattern`), `sha256_of` (`expected_hash`), `json_schema` (`schema`).
  At least one is required; an order with no gate is rejected (`422`).
* `ai_criteria` is optional plain text (up to 1000 characters). It is used only if every code gate passes.
* `lockSeconds` is optional: 90 to 604800, default 600. `captureDeadline = now + lockSeconds`.
* `terms` may also be sent as top-level `requirements` / `ai_criteria`.

### `GET /orders/{id}`
The order plus `status` (`created | funded | passed | failed | finished | reclaimed`), `network`, `payTo`, `amount`, `asset`,
`resource`, and once funded `escrow: {owner, offerSequence, txHash}`. `404` if unknown.

### `POST /orders/{id}/funding`
```json
{"owner": "rBUYER...", "offerSequence": 7, "txHash": "<EscrowCreate hash>"}
```
The arbiter reads the escrow from the ledger and checks Destination (`payTo`), Amount, Condition and `CancelAfter` against the
order. `200` with the order view; `422` on a mismatch or if the escrow is not on the ledger; `409` if the order is already
funded by a different escrow.

### `POST /orders/{id}/delivery`
```json
{"body": "<the exact delivered bytes>", "sellerSignature": "<hex>", "sellerPublicKey": "<hex>", "submittedBy": "buyer"}
```
The seller signs `sha256(orderId + "\n" + body)` (uppercase hex, UTF-8) with the master key of its `payTo` account.
Response `200`, a signed receipt:
```json
{"orderId": "ord_...", "verdict": "PASS", "escrow": {"owner": "r...", "offerSequence": 7}, "finishTxHash": "<hash>",
 "deliveryHash": "<hex>", "issuedAt": 1761329900, "signer": "rARBITER...", "signerPublicKey": "ED...", "signature": "<hex>"}
```
`signature` is over sha256 of the canonical JSON of every other field. `FAIL` receipts carry a `reason` (for example
`g1: regex gate failed ...`) and no `finishTxHash`.

* One delivery per order. The same delivery again returns the same receipt. A second, different body signed by the seller is a
  `FAIL` ("seller signed two different deliveries").
* A delivery that passes less than 20 seconds before the deadline is judged `PASS` but not finished ("the escrow will refund");
  after the deadline the route answers `409`.
* If `EscrowFinish` fails after a PASS the receipt is `PASS` without `finishTxHash`; resubmitting the same delivery retries the
  release.
* If AI judging is unavailable the route answers `503 {"retry_after": 300}` and the order stays `funded`.
* Errors: `400` missing fields, `413` body over 262144 characters, `422` signature rejected, `409` not funded or past the deadline.

## Signatures (from the spec)

* **Order signature:** `sha256(canonicalJson({domain: "x402-auth-capture-xrpl-order-v1", network, orderId, condition (uppercase),
  captureDeadline (integer), captureAuthorizer, payTo, amount, asset}))`, signed as an XRPL key signature over the 32 digest bytes
  (Ed25519, or secp256k1 ECDSA over SHA-512Half). Canonical JSON sorts keys and has no whitespace.
* **Receipt signature:** same method over the canonical JSON of the receipt fields (without `signature`).
* **Delivery signature:** as above, by the seller's key over `sha256(orderId + "\n" + body)`.

## Operator settings

| Variable | Meaning |
| --- | --- |
| `X402_ARBITER_ENABLED` | `1` turns the adapter on. Unset: every route returns 503. |
| `X402_ARBITER_SEED` | Dedicated order-signing key (an `sEd...` seed is fine). Never the fee wallet. Not logged or returned. |
| `X402_ARBITER_MAINNET` | `1` also allows `xrpl:0`. Unset: mainnet orders are refused. |
| `FULFILLMENT_ENCRYPTION_KEY` | Required: the preimage is stored encrypted, and orders are refused if encryption is not configured. |

`EscrowFinish` is submitted by the release signer already used for that network. Orders are stored in the `x402_order` table.

## Differences from the reference stub (`apps/arbiter-stub`)

See the pull request description for the list.
