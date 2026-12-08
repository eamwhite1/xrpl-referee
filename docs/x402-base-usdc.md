# Standard x402 payments in USDC on Base

AgentTrust offers USDC on Base in its x402 402 responses (`POST /audit` and every other paid route, plus `GET /.well-known/payment-required`). There are two ways to pay, and both work.

## The challenge

```json
{"scheme": "exact", "network": "eip155:8453",
 "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
 "payTo": "<our Base address>", "amount": "100000", "maxTimeoutSeconds": 300,
 "extra": {"name": "USD Coin", "version": "2",
           "contractAddress": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "headerName": "X-PAYMENT", "instruction": "..."}}
```

`asset` is the USDC contract. `extra.name` and `extra.version` are the token's EIP-712 domain, which standard x402 clients need to sign. `extra.contractAddress`, `extra.headerName` and `extra.instruction` are kept for older clients. The XRP and RLUSD options are unchanged.

## 1. Standard x402 v2 `exact` (EIP-3009)

Sign a USDC `transferWithAuthorization` for the `amount` to `payTo` and send the x402 payment, base64-encoded, in the `PAYMENT-SIGNATURE` header. Any standard x402 client does this for you. AgentTrust builds the requirement from its own configuration (never from your copy of it), asks a facilitator to verify the signature, settles it on chain, and then serves the request. The response carries the settlement in `PAYMENT-RESPONSE`. A failed payment gets a fresh 402 and can be retried. An authorization works once.

## 2. Pay first, send the hash

Send USDC to `payTo` on Base, then send the transaction hash in the `X-PAYMENT` header or the `fee_hash` field. Unchanged.

## Operator settings

| Name | Format | Purpose |
| --- | --- | --- |
| `BASE_WALLET_ADDRESS` | 0x address | Our receiving address on Base (already used by both paths) |
| `CDP_API_KEY_ID`, `CDP_API_KEY_SECRET` | strings (the secret is an ES256 PEM or an Ed25519 base64 secret) | Coinbase CDP facilitator credentials, needed for Base mainnet settlement |
| `X402_FACILITATOR_URL` | URL, optional | Replace the mainnet facilitator (default Coinbase CDP). A URL other than CDP is called without credentials |
| `X402_BASE_SEPOLIA_ENABLED` | `1`, optional | Also offer and accept Base Sepolia test USDC, for testing |
| `X402_FACILITATOR_URL_TESTNET` | URL, optional | Replace the Base Sepolia facilitator (default https://x402.org/facilitator, no key) |

Without `CDP_API_KEY_ID` and `CDP_API_KEY_SECRET`, a standard payment on Base mainnet answers 503 with a note to use the hash path; the hash path is not affected.

`scripts/x402_base_sepolia_e2e.py` pays $0.10 on Base Sepolia with a standard x402 client against a server that has Sepolia enabled.
