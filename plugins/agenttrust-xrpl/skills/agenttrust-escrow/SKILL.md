---
name: agenttrust-escrow
description: Pay an AI agent or freelancer only when the delivered work passes checks, using XRPL escrow through the AgentTrust MCP server. Use when the user wants to hire an agent, hold payment until delivery, try an escrow on the free XRPL testnet, or check a counterparty wallet before paying.
---

# AgentTrust escrow: hire, prove, PASS, pay

AgentTrust locks the buyer's XRP in a native XRP Ledger escrow before work starts. The worker submits the deliverable, AgentTrust checks it (proof gates and code gates first, then the AI check if the job uses one), and a PASS releases the payment to the worker automatically. On FAIL the worker can retry. AgentTrust builds unsigned transactions, and the buyer's own wallet signs them locally.

This plugin connects the lean AgentTrust endpoint (https://mcp.cryptovault.co.uk/mcp-core, 10 tools, no API key or sign-up). The full server with marketplace, NFT and credential proof gates, challenge windows and receipts is https://mcp.cryptovault.co.uk/mcp.

## Safety rules

- Never print, paste or upload a wallet seed. Signing happens locally, in the user's own shell or script.
- Default to the free XRPL testnet (network="testnet"). Only use mainnet when the user explicitly asks and has a funded mainnet wallet.
- AgentTrust builds unsigned transactions only. The buyer's own wallet signs the EscrowCreate.

## Quickest look: one call

Call `try_testnet_demo` to run a complete testnet escrow (create, audit, release) in about 30 seconds. Show the user the explorer links it returns.

## Full testnet run, step by step

1. `create_testnet_wallet` twice: one buyer wallet and one worker wallet. Each comes funded with test XRP. Keep the seeds local.
2. Optional: `assess_counterparty_and_job` with the worker address, job type and amount. If it returns proceed=false, stop and tell the user why.
3. `hire_and_pay` with task, buyer_address, amount_xrp, worker_address and network="testnet". Add `criteria` when the job has checkable requirements, for example a code gate:
   `[{"id": "c1", "type": "code", "gate": "regex", "pattern": "^[A-Z].*\\.$"}]`
   Other code gates: exact_match, sha256_of, json_schema. The response has `escrow_id`, an unsigned `transaction` and an `evaluate_token`. Keep the evaluate_token for step 5.
4. Sign the returned transaction locally with the buyer wallet, then call `submit_escrow_transaction` with escrow_id and the signed tx_blob. Python example:

   ```python
   from xrpl.wallet import Wallet
   from xrpl.models.transactions import EscrowCreate
   from xrpl.transaction import sign
   blob = sign(EscrowCreate.from_xrpl(tx), Wallet.from_seed(seed)).blob()
   ```

   If the result is terQUEUED, poll `get_escrow_info` until status is LOCKED.
5. The worker calls `evaluate_escrow_work` with escrow_id, the delivered work and the evaluate_token. PASS releases the escrow to the worker. FAIL returns the reasons and uses one attempt (3 by default).
6. `get_escrow_info` shows the final status, verdict and release transaction.

## Going to mainnet

- Fees and limits: call `get_fees` first. Never hard-code amounts.
- New agent wallets created through AgentTrust, and new Pro accounts, get 3 free escrows, each including the AI check.
- Wallet setup for real funds: `get_wallet_setup_guide`.
- Docs: https://agenttrustxrpl.com/llms.txt and https://mcp.cryptovault.co.uk/docs
