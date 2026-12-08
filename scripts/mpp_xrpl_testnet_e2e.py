#!/usr/bin/env python3
"""MPP "xrpl" charge, pull mode, end to end on the XRPL TESTNET. No mainnet spend.

Starts this server locally (testnet node, MPP on, the AI verdict stubbed so no Gemini key is needed), funds a payer wallet and the
recipient from the testnet faucet, pays POST /audit with Ripple's xrpl-mpp-sdk client (mppx 0.9.x, xrpl 4.x, in scripts/mpp-client),
then checks the settled transaction on the ledger. The client is a test tool, not a runtime dependency.

    (cd scripts/mpp-client && npm install --legacy-peer-deps)      # --legacy-peer-deps: mppx lists unrelated optional peers
    python scripts/mpp_xrpl_testnet_e2e.py [--client-dir scripts/mpp-client]
"""
import argparse
import hashlib
import json
import os
import secrets
import subprocess
import sys
import threading
import time

ap = argparse.ArgumentParser()
ap.add_argument("--client-dir", default=os.path.join(os.path.dirname(__file__), "mpp-client"))
ap.add_argument("--port", type=int, default=8765)
args = ap.parse_args()

NODE = os.getenv("XRPL_TESTNET_E2E_URL", "https://testnet.xrpl-labs.com")
FAUCET = os.getenv("XRPL_TESTNET_FAUCET", "https://faucet.altnet.rippletest.net/accounts")
os.environ.update({"XRPL_URL": NODE, "MPP_ENABLED": "1", "MPP_SECRET_KEY": secrets.token_hex(32), "MPP_XRPL_NETWORK": "testnet",
                   "GEMINI_API_KEY": "not-used"})
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import httpx  # noqa: E402
import uvicorn  # noqa: E402

import referee as R  # noqa: E402


async def stub_audit(*a, **k):                      # the verdict is not what is under test
    return {"verdict": "PASS", "score": 92, "summary": "Accurate.", "details": "ok", "criteria_met": ["task"], "criteria_failed": []}, "stub"
R.run_ai_audit = stub_audit
_resource = R._x402_resource_object                 # the x402 body names the public URL; mppx insists it matches the URL it called
R._x402_resource_object = lambda resource: {**_resource(resource), "url": f"http://127.0.0.1:{args.port}{resource}"}


def rpc(method, **params):
    return httpx.post(NODE, json={"method": method, "params": [params]}, timeout=30).json()["result"]


def faucet(**body):
    for attempt in range(6):
        r = httpx.post(FAUCET, json=body, timeout=90)
        if r.status_code == 200:
            return r.json()
        if r.status_code != 429:
            break
        time.sleep(30 * (attempt + 1))                  # the public faucet rate-limits
    sys.exit(f"faucet answered {r.status_code}: {r.text[:200]}")


funded = faucet()
payer = {"address": funded["account"]["address"], "secret": funded["seed"]}
print("payer", payer["address"])
if rpc("account_info", account=R.PROTOCOL_WALLET, ledger_index="validated").get("error"):
    faucet(destination=R.PROTOCOL_WALLET)          # the recipient must exist on the testnet
    time.sleep(8)
before = rpc("account_info", account=R.PROTOCOL_WALLET, ledger_index="validated")["account_data"]["Balance"]

server = uvicorn.Server(uvicorn.Config(R.app, host="127.0.0.1", port=args.port, log_level="warning"))
threading.Thread(target=server.run, daemon=True).start()
for _ in range(60):
    try:
        if httpx.get(f"http://127.0.0.1:{args.port}/health", timeout=2).status_code == 200:
            break
    except Exception:
        time.sleep(0.5)

challenge = httpx.post(f"http://127.0.0.1:{args.port}/audit", json={}, timeout=30)
assert challenge.status_code == 402 and challenge.headers["www-authenticate"].startswith("Payment "), "no MPP challenge"
print("challenge:", challenge.headers["www-authenticate"][:90], "...")

out = subprocess.run(["node", os.path.join(args.client_dir, "pay.mjs"), f"http://127.0.0.1:{args.port}", "testnet"],
                     env={**os.environ, "MPP_E2E_SEED": payer["secret"], "MPP_E2E_RPC_URL": os.getenv("MPP_E2E_RPC_URL", NODE.replace("https://", "wss://"))}, capture_output=True, text=True, timeout=180)
print("client:", out.stdout.strip()[:600], out.stderr.strip()[-1500:])
result = json.loads(out.stdout.strip().splitlines()[-1])
assert result["status"] == 200 and result["verdict"] == "PASS" and result["receipt"]["method"] == "xrpl", result
tx_hash = result["receipt"]["reference"]

tx = rpc("tx", transaction=tx_hash)
meta = tx.get("meta") or tx.get("metaData")
fields = tx.get("tx_json") or tx
assert tx["validated"] is True and meta["TransactionResult"] == "tesSUCCESS", "not validated"
assert fields["TransactionType"] == "Payment" and fields["Destination"] == R.PROTOCOL_WALLET and fields["Account"] == payer["address"]
assert not (int(fields.get("Flags", 0)) & 0x00020000), "partial payment flag"
assert len(fields.get("InvoiceID", "")) == 64, "no InvoiceID binding"
after = rpc("account_info", account=R.PROTOCOL_WALLET, ledger_index="validated")["account_data"]["Balance"]
print(f"OK  tx {tx_hash}  ledger {tx['ledger_index']}  delivered {meta['delivered_amount']} drops  recipient +{int(after) - int(before)} drops")
print(f"    https://testnet.xrpl.org/transactions/{tx_hash}")

replay = httpx.post(f"http://127.0.0.1:{args.port}/audit", json={}, timeout=30)       # sanity: still challenges
assert replay.status_code == 402
os._exit(0)
