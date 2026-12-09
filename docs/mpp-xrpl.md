# MPP "xrpl charge" on POST /audit

POST /audit can also be paid with the Machine Payments Protocol (MPP) `xrpl` method, `charge` intent, pull mode (draft-httpauth-payment-01, draft-xrpl-charge-00). x402 is unchanged and stays the default. Off unless the operator turns it on.

## Flow
1. `POST /audit` without a credential answers 402 as before, plus `Cache-Control: no-store` and `WWW-Authenticate: Payment id, realm="mcp.cryptovault.co.uk", method="xrpl", intent="charge", request, expires`. `request` is base64url (no padding) JCS JSON: the live fee in drops, `currency` "XRP", our recipient address, and `methodDetails` with the network and a reference. It expires in 5 minutes. The premium (consensus) audit gets the premium fee.
2. The client signs an XRP Payment to the recipient for exactly that many drops, with `InvoiceID` set to the SHA-512Half of the challenge `id` (uppercase hex), and does not submit it.
3. The client repeats the request with `Authorization: Payment <base64url JSON {challenge, source, payload}>`. `source` is `did:pkh:xrpl:<network>:<address>` and `payload` is `{"type": "transaction", "blob": "<signed blob hex>"}`.
4. We check, before touching the ledger: the challenge id (HMAC-SHA256, constant time) and expiry, that the challenge asks for what this request costs, the source network and address, and the decoded blob (Payment, our recipient, exact drops, no tfPartialPayment, sender equals source, InvoiceID when present). The challenge is then claimed once (a unique row), the blob is submitted, we wait for a validated tesSUCCESS, and check the transaction again as the ledger recorded it (including `delivered_amount`).
5. The audit runs and the response carries `Payment-Receipt` (base64url JSON: status, method, reference and txHash, timestamp, ledgerIndex).

A failure is a 402 with a fresh challenge and an RFC 9457 body typed `https://paymentauth.org/problems/` plus `malformed-credential`, `invalid-challenge` or `verification-failed`. Ledger result codes are never shown. A `hash` payload (push mode) is refused with `verification-failed`.

A challenge pays once. If the blob was never accepted by the ledger the challenge can be used again; once it was submitted, it cannot.

## Operator settings
| Name | Format | Purpose |
| --- | --- | --- |
| `MPP_ENABLED` | `1` | Turns the option on. Default off |
| `MPP_SECRET_KEY` | at least 32 random bytes, e.g. `openssl rand -hex 32` | Signs challenge ids. Kept secret; with a shorter value MPP stays off |
| `MPP_XRPL_NETWORK` | `mainnet` (default), `testnet` or `devnet` | Network named in the challenge and required in `source` |

The ledger connection is the existing `XRPL_URL`.

## Client notes
- **Pass `seed`, not an xrpl.js `Wallet`.** With xrpl-mpp-sdk's `charge()` give it `seed: "s..."`; a plain xrpl.js `Wallet` object fails inside the SDK because it expects its own wrapper.
- **Pass `rpcUrl` on mainnet**, for example `charge({ seed, mode: "pull", network: "mainnet", rpcUrl: "wss://s1.ripple.com" })`. The SDK's default mainnet node (`wss://xrplcluster.com`) fails on `ledger_current`.
- Use `mode: "pull"`. `source` is `did:pkh:xrpl:mainnet:<address>` on mainnet (the network in `MPP_XRPL_NETWORK`); the SDK builds it for you.
- Reference: a mainnet payment made this way settled in ledger 108873290 (tx `94B832D663B80B2BAD1085D250BD03A30D0D666A74935F1A9A0C456C7277770A`).

## Testing
`scripts/mpp_xrpl_testnet_e2e.py` runs this server locally against the XRPL testnet and pays it with Ripple's xrpl-mpp-sdk client (`scripts/mpp-client`, test-only). No mainnet spend.
