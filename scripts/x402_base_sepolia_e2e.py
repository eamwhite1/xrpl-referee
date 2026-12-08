#!/usr/bin/env python3
"""Pay AgentTrust $0.10 on Base Sepolia with a standard x402 client and print the verdict. Testnet only: no mainnet spend.

Needs the target server to have X402_BASE_SEPOLIA_ENABLED=1 (and BASE_WALLET_ADDRESS set), and a Base Sepolia wallet that
holds test USDC (https://faucet.circle.com). The key is read from the environment and never printed.

    pip install "x402[evm,httpx]"
    X402_TEST_PRIVATE_KEY=0x... python scripts/x402_base_sepolia_e2e.py [https://mcp.cryptovault.co.uk]
"""
import base64
import json
import os
import sys

import httpx
from eth_account import Account
from x402 import x402ClientSync
from x402.http.utils import decode_payment_required_header, encode_payment_signature_header
from x402.mechanisms.evm.exact.register import register_exact_evm_client

BASE = (sys.argv[1] if len(sys.argv) > 1 else "https://mcp.cryptovault.co.uk").rstrip("/")
key = os.environ.get("X402_TEST_PRIVATE_KEY")
if not key:
    sys.exit("set X402_TEST_PRIVATE_KEY to a Base Sepolia wallet key that holds test USDC")

body = {"task": "Write one sentence that explains what XRPL escrow is.",
        "work": "XRPL escrow locks funds on the ledger until a condition is met, so neither side can walk away with the money."}
r = httpx.post(f"{BASE}/audit", json=body, timeout=60)
assert r.status_code == 402, f"expected a 402 challenge, got {r.status_code}"
required = decode_payment_required_header(r.headers["payment-required"])
if not any(a.network == "eip155:84532" for a in required.accepts):
    sys.exit("this server does not offer Base Sepolia (X402_BASE_SEPOLIA_ENABLED is off)")

client = x402ClientSync()
register_exact_evm_client(client, Account.from_key(key), networks=["eip155:84532"])
payload = client.create_payment_payload(required)
paid = httpx.post(f"{BASE}/audit", json=body, headers={"PAYMENT-SIGNATURE": encode_payment_signature_header(payload)}, timeout=120)
print("status", paid.status_code)
if paid.status_code == 200:
    print("verdict", paid.json().get("verdict"), "score", paid.json().get("score"))
    print("settlement", json.loads(base64.b64decode(paid.headers["payment-response"])))
else:
    print(paid.text[:500])
