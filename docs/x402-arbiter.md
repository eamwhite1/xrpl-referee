# AgentTrust as an arbiter for x402 `auth-capture` on XRPL

Base URL: `https://mcp.cryptovault.co.uk/x402/arbiter`

**Status: pre-release.** XRPL Testnet first, XRP only, full capture only. A rejected or undelivered order refunds to the buyer at
`CancelAfter`, under XRPL rules. Nothing is partially captured, voided or refunded early.

This is the XRPL binding of the x402 `auth-capture` scheme
([spec](https://github.com/Meredithhelipigeon/x402-xrpl-auth-capture/blob/main/specs/scheme_auth_capture_xrpl.md),
package `x402-auth-capture-xrpl`). The buyer's XRP is locked in a native XRPL escrow with a PREIMAGE-SHA-256 condition and a
`CancelAfter` deadline. The arbiter holds the preimage, checks what the seller delivered, and on PASS releases the escrow with
`EscrowFinish`. If it never does, anyone can `EscrowCancel` after the deadline and the funds go back to the buyer.

## What the arbiter checks

* **Code gates** (deterministic, no AI), in AgentTrust's criteria format: `exact_match` (`expected_value`), `regex` (`pattern`),
  `sha256_of` (`expected_hash`), `json_schema` (`schema`). An order needs at least one.
* **`ai_criteria`** (optional plain text, up to 1000 characters). Used only if every code gate passes.
* The delivery must be signed by the key of the order's `payTo` account. The buyer cannot forge a bad delivery.
* Seller and buyer are checked with OFAC SDN screening. Mainnet orders use the existing escrow caps.

## Routes

| Route | Purpose |
| --- | --- |
| `GET /.well-known` | Discovery: arbiter address and public key, networks, gates, fee, limits. |
| `POST /orders` | Create an order: fresh condition and deadline, signed by the arbiter. |
| `GET /orders/{id}` | The order and its status: `created`, `funded`, `passed`, `failed`, `finished`, `reclaimed`. |
| `POST /orders/{id}/funding` | Record the `EscrowCreate`. The transaction is fetched from the validated ledger and checked. |
| `POST /orders/{id}/delivery` | Judge a seller-signed delivery. On PASS, release the escrow and return a signed receipt. |

### `POST /orders`
```json
{"network": "xrpl:1", "payTo": "rSELLER...", "amount": "1000000", "asset": "XRP", "resource": "https://seller.example/quote",
 "lockSeconds": 300,
 "terms": {"requirements": [{"gate": "regex", "pattern": "^OK:[a-z]+$"}], "ai_criteria": "The answer must be polite."}}
```
Response `201`: `orderId`, `condition`, `captureDeadline`, `captureAuthorizer`, `captureAuthorizerPublicKey`, `orderSignature`.
`lockSeconds` is optional: 300 to 604800, default 300. Testnet orders are free. On mainnet the seller pays the $0.10 verification
fee through the same x402 `402` response `/audit` returns (XRP on `xrpl:0`, or USDC on Base), unless the seller wallet still has
free escrows left (new agent wallets get 3, including the AI check). Each fee transaction hash can be used once.
Orders are rate limited per client IP (120 an hour) and per seller address (60 an hour).

### `POST /orders/{id}/funding`
```json
{"owner": "rBUYER...", "offerSequence": 7, "txHash": "<EscrowCreate hash>"}
```
All of these must match, or the route answers `422 {"error": "...", "field": "<field>"}` and the order stays `created`:
`TransactionType` is `EscrowCreate`, the result is `tesSUCCESS` on a validated ledger, `Account` is `owner`, `Destination` is the
seller, `Amount` is the order amount in drops (XRP only), `Condition` is the order condition, no `FinishAfter`, `CancelAfter` is not
earlier than the order deadline and is at least 120 seconds away, and `offerSequence` is the transaction's `Sequence` (or
`TicketSequence`). The same hash twice returns the same `200`.

### `POST /orders/{id}/delivery`
```json
{"body": "<the exact delivered text>", "sellerSignature": "<hex>", "sellerPublicKey": "<hex>", "submittedBy": "buyer"}
```
The seller signs `sha256(orderId + "\n" + body)` (uppercase hex, UTF-8) with the master key of its `payTo` account. A public key that
does not derive to the seller, or a signature that does not cover the bytes, is `422` and changes nothing. Only a `funded` order
before `CancelAfter` minus 60 seconds is judged; otherwise `409`. If the code gates fail the order is `failed`, the AI is not
called and nothing is released. If AI judging is unavailable the route answers `503` and the order stays `funded` for a retry.
On PASS the escrow is released once. If the release fails the order stays `passed`, and sending the same delivery again completes it.

The signed receipt has the spec's fields (`orderId`, `verdict`, `reason`, `escrow`, `finishTxHash`, `deliveryHash`, `issuedAt`,
`signer`, `signerPublicKey`, `signature`) plus `order_id`, `gates` (name and result only), `delivery_sha256`, `escrow_tx`,
`finish_tx`, `network`, `issued_at` and `note`. It never contains the delivered body, the fulfillment or any seed.

## A seller, in 15 lines
Adapted from `apps/seller` in the reference repository. Set `captureAuthorizer` to `captureAuthorizer` from `GET /.well-known`.
```ts
import { x402ResourceServer, HTTPFacilitatorClient } from "@x402/core/server";
import { paymentMiddleware } from "@x402/express";
import { AuthCaptureXrplServerScheme, HttpArbiterClient } from "x402-auth-capture-xrpl";

const scheme = new AuthCaptureXrplServerScheme({
  arbiter: new HttpArbiterClient("https://mcp.cryptovault.co.uk/x402/arbiter"),
  captureAuthorizer: "rARBITER...", // GET https://mcp.cryptovault.co.uk/x402/arbiter/.well-known
  terms: () => ({ requirements: [{ gate: "json_schema", schema: { type: "object", required: ["price"] } }] }),
});
const server = new x402ResourceServer(new HTTPFacilitatorClient({ url: FACILITATOR_URL })).register("xrpl:1", scheme);
app.use(paymentMiddleware({ "GET /quote": { accepts: { scheme: "auth-capture", network: "xrpl:1",
  payTo: SELLER_ADDRESS, price: { asset: "XRP", amount: "1000000" }, maxTimeoutSeconds: 60 } } }, server));
// Sign each paid response: signDelivery(sellerKeys, orderId, body) -> X-DELIVERY-SIGNATURE and X-DELIVERY-PUBLIC-KEY headers.
// The buyer (or the seller) then posts { body, sellerSignature, sellerPublicKey } to /orders/{orderId}/delivery.
```
The stock scheme creates an order on every `402`, so keep an eye on the hourly limits above.

## Signatures (from the spec)
* **Order signature:** `sha256(canonicalJson({domain: "x402-auth-capture-xrpl-order-v1", network, orderId, condition (uppercase),
  captureDeadline (integer), captureAuthorizer, payTo, amount, asset}))`, signed as an XRPL key signature over the 32 digest bytes
  (Ed25519, or secp256k1 ECDSA over SHA-512Half). Canonical JSON sorts keys and has no whitespace.
* **Receipt signature:** the same method over the canonical JSON of every receipt field except `signature`.

## Operator settings

| Variable | Meaning |
| --- | --- |
| `X402_ARBITER_ENABLED` | `1` turns the adapter on. Unset: every route answers `503 {"error": "x402 arbiter not enabled"}`. |
| `X402_ARBITER_SEED` | Dedicated order-signing key (an `sEd...` seed is fine). Never the fee wallet. Not logged or returned. |
| `X402_ARBITER_MAINNET` | `1` also allows `xrpl:0`. Unset: mainnet orders are refused. |
| `FULFILLMENT_ENCRYPTION_KEY` | Required: the preimage is stored encrypted, and orders are refused if encryption is not configured. |

`EscrowFinish` is submitted by the release signer already used for that network. Orders live in the `x402_order` table.
