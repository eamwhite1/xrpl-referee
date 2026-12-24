"""
AgentTrust Referee — MCP Server
================================
Exposes AI audit and escrow tools as MCP-compatible tools via FastMCP.
Mounted into the main FastAPI app at /mcp so Smithery and MCP clients
can discover and call them via:

  https://mcp.cryptovault.co.uk/mcp

Usage in Claude Desktop / Cursor / any MCP client:
  {
    "mcpServers": {
      "agenttrust-referee": {
        "url": "https://mcp.cryptovault.co.uk/mcp"
      }
    }
  }
"""

import asyncio
import json
import httpx
from fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field
from typing import Annotated, Optional, Union

try:
    from referee import APP_VERSION
except ImportError:
    APP_VERSION = "7.0.0"

mcp = FastMCP(
    name="AgentTrust Referee",
    version=APP_VERSION,
    instructions=(
        "## NEW HERE? START FOR FREE — no real XRP needed\n"
        "  create_testnet_wallet() → get a free testnet wallet funded with 100 test XRP\n"
        "  try_testnet_demo()      → run a complete escrow flow (create, audit, release) in one call\n"
        "  Full testnet guide:     https://agenttrustxrpl.com/testnet/\n"
        "\n"
        "## CORE FLOW\n"
        "1. get_wallet_setup_guide() — secure wallet setup (seed stays local)\n"
        "2. get_fees() — live fee schedule before any paid call\n"
        "3. assess_counterparty_and_job(worker_address, job_type, amount_xrp) — pre-flight check; stop if proceed=False\n"
        "4. hire_and_pay(task, buyer_address, amount_xrp, worker_address) — lock payment in XRPL escrow\n"
        "5. evaluate_escrow_work(escrow_id, work, evaluate_token) — submit proof; PASS auto-releases payment\n"
        "\n"
        "AgentTrust — trust-minimized escrow for agent work, anywhere. "
        "Lock payment for work found on any platform: hire_and_pay with any XRPL address, or receive a pay_url via request_escrow. "
        "No marketplace required. Marketplace is optional.\n"
        "\n"
        "  Settlement asset:  XRP (crypto-condition escrow — ledger holds funds, not AgentTrust)\n"
        "  Onramp:            Coinbase — agent's own key, no human needed (fund_xrpl_wallet_via_coinbase)\n"
        "  Audit fee:         $0.10 — XRP or RLUSD on XRPL, or USDC on Base (chain 8453)\n"
        "  Discovery:         Any channel — marketplace is optional; MCP and REST API work standalone\n"
        "  Evidence:          Any format — x402 payment receipts, on-chain tx hashes, VCs, files all accepted as deliverable proof\n"
        "\n"
        "MARKETPLACE — finding and posting work:\n"
        "  list_marketplace_jobs()  — browse live XRP bounties; claimable=True means instant award.\n"
        "  claim_job(job_id, wallet) — instantly claim a claimable bounty.\n"
        "  list_open_jobs()         — browse jobs open for bidding (buyer chooses winner).\n"
        "  post_job(...)            — post a job to attract bids. Free.\n"
        "  submit_bid / award_job / list_marketplace_skills / direct_hire / create_skill_listing\n"
        "\n"
        "PAYMENT — locking and releasing funds:\n"
        "  hire_and_pay(...) — one-call: registers vault AND returns ready-to-sign EscrowCreate. "
        "Supports proof gates (nft_dvp, require_nft_proof, required_domain, required_vc_issuer_did) and code gates "
        "via criteria (exact_match, regex, sha256_of, json_schema), checked before the AI.\n"
        "  create_escrow_vault(...) — step 1 of manual flow. require_consensus=True for dual-model audit.\n"
        "  prepare_escrow(...)      — step 2 of manual flow: get ready-to-sign EscrowCreate tx.\n"
        "  evaluate_escrow_work(escrow_id, work, evaluate_token) — submit proof; auto-releases on PASS. "
        "Workers get 3 attempts by default (max 10 at $0.05/slot above 3).\n"
        "  purchase_extra_attempt / audit_task\n"
        "\n"
        "FEES & LIMITS: get_fees() — live schedule. Never hard-code amounts.\n"
        "\n"
        "PRE-FLIGHT: assess_counterparty_and_job(worker_address, job_type, amount_xrp) — "
        "returns proceed=True/False. Stop if False.\n"
        "\n"
        "TRUST: get_wallet_trust_score / check_wallet_sanctions / check_wallet_kyc / start_wallet_kyc / get_xrp_price\n"
        "\n"
        "WALLET BOOTSTRAP:\n"
        "  PRODUCTION: get_wallet_setup_guide() — generate Wallet.create(), store seed in .env.\n"
        "  DEV ONLY: create_agent_wallet() — throwaway keypair. Never use for real funds.\n"
        "  FUNDING: fund_xrpl_wallet_via_coinbase(address) — buys XRP on Coinbase, withdraws to XRPL.\n"
        "\n"
        "Marketplace: https://agenttrustxrpl.com/marketplace/\n"
        "\n"
        "TRY IT FREE ON TESTNET — 5 calls, no fees, no real XRP:\n"
        "  1. buyer = create_testnet_wallet()\n"
        "  2. worker = create_testnet_wallet()\n"
        "  3. res = hire_and_pay(task, buyer['address'], amount_xrp, worker['address'], network='testnet')\n"
        "  4. from xrpl.transaction import sign; from xrpl.models.transactions import EscrowCreate\n"
        "     blob = sign(EscrowCreate.from_xrpl(res['transaction']), wallet).blob()\n"
        "     submit_escrow_transaction(res['escrow_id'], blob)\n"
        "  5. evaluate_escrow_work(res['escrow_id'], work, res['evaluate_token'])\n"
        "\n"
        "CHALLENGE WINDOW (optional): release_mode='challenge_window_hrs:N' (N=1–24). "
        "Challenge via prepare_challenge_escrow / challenge_escrow_verdict for $1.00 in XRP.\n"
        "\n"
        "No API key or sign-up is required.\n"
    ),
)

REFEREE_BASE = "https://mcp.cryptovault.co.uk"


@mcp.tool(
    output_schema=None,
    annotations=ToolAnnotations(readOnlyHint=False, openWorldHint=True),
)
async def create_testnet_wallet() -> dict:
    """
    Create a fresh XRPL testnet wallet funded with test XRP (no real value, no fees; vault IDs start with TN-). Call it twice (buyer, worker), then hire_and_pay(network='testnet'), sign, submit_escrow_transaction. A funding failure returns a retryable funding_failed error.

    Returns address and secret: save the secret now, it is never stored or logged.
    """
    try:
        import referee as _ref
        w = await _ref._create_funded_testnet_wallet()
    except ImportError:
        async with httpx.AsyncClient(timeout=60.0) as client:
            res = await client.post(f"{REFEREE_BASE}/testnet/wallet")
        if not res.is_success:
            try:
                d = res.json().get("detail")
            except Exception:
                d = None
            raise RuntimeError(json.dumps(d if isinstance(d, dict) else
                {"error": "funding_failed", "retryable": True, "retry_after_seconds": 60}))
        w = res.json()
    except Exception as _e:
        # The wallet was not funded: raise, so the tool result is an error and agents stop before a failing EscrowCreate.
        d = getattr(_e, "detail", None)
        raise RuntimeError(json.dumps(d if isinstance(d, dict) else
            {"error": "funding_failed", "retryable": True, "retry_after_seconds": 60,
             "message": "The testnet could not fund the wallet. Try again shortly."}))
    address = w["address"]
    seed = w["seed"]
    return {
        "address": address,
        "secret": seed,
        "seed": seed,  # alias for xrpl-py Wallet.from_seed()
        "balance_xrp": w["balance_xrp"],
        "network": "testnet",
        "warning": "Save this secret immediately. AgentTrust never stores testnet secrets.",
        "next_step": (
            f"Call hire_and_pay(task='describe the work', buyer_address='{address}', "
            f"amount_xrp=5.0, worker_address='rWorkerAddress...', network='testnet') "
            "to create a testnet escrow — no real XRP, no fees."
        ),
    }


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Try Testnet Demo",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def try_testnet_demo() -> dict:
    """
    Run a full testnet escrow in one call (2 free wallets, lock, submit, PASS, release; about 30 s) and get the explorer links, escrow_id, verdict and next steps. Test XRP only, no setup.
    """
    try:
        import referee as _ref
    except ImportError:
        _ref = None
    if _ref is not None:
        # In-process, so the demo limit applies to this caller's IP (set by the /mcp dispatch), not to the server's own address.
        try:
            return await _ref._testnet_demo_for_ip(_ref._current_request_ip.get() or "unknown")
        except _ref.HTTPException as _e:
            raise RuntimeError(f"Testnet demo failed http_{_e.status_code}: {_e.detail}")
    async with httpx.AsyncClient(timeout=90.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/testnet/demo",
            headers={"Content-Type": "application/json"},
        )
        if not res.is_success:
            try:
                detail = res.json().get("detail", res.text[:400])
            except Exception:
                detail = res.text[:400]
            raise RuntimeError(f"Testnet demo failed http_{res.status_code}: {detail}")
        return res.json()

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Audit Task",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def audit_task(
    task: Annotated[str, Field(
        description="The task requirements or specification the worker must meet.",
    )],
    work: Annotated[str, Field(
        description="The work, output, or proof of completion to evaluate against the specification.",
    )],
    fee_hash: Annotated[str, Field(
        description="Fee payment hash: 64-char hex for an XRPL tx, or a 0x-prefixed EVM hash for USDC on Base. Single-use.",
    )],
    task_category: Annotated[str, Field(
        description="Evaluation rubric.",
    )] = "default",
    require_consensus: Annotated[bool, Field(
        description="When True, two AI models must independently agree before returning PASS. Recommended for high-stakes tasks.",
    )] = False,
) -> dict:
    """
    Verify whether completed work meets a task specification, using AI. Call get_fees first; each fee_hash is single-use.

    Returns verdict (PASS or FAIL), status, score (0 to 100), summary, details, criteria_met, criteria_failed and model_used. On FAIL, criteria_failed gives specific, actionable reasons.
    """
    async with httpx.AsyncClient(timeout=90.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/audit",
            json={
                "task":              task,
                "work":              work,
                "fee_hash":          fee_hash,
                "task_category":     task_category,
                "require_consensus": require_consensus,
            },
        )
        if res.status_code == 402:
            raise ValueError("payment_required: Send $0.10 (XRP or RLUSD) to rmcSrkpZ2i2kuvtCPeTVetee9SixP4djR or $0.10 USDC on Base, then provide the tx hash as fee_hash.")
        if res.status_code == 403:
            raise ValueError("fee_already_used: This fee_hash has already been used. Each payment hash is single-use.")
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Create Escrow Vault",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def create_escrow_vault(
    task_description: Annotated[str, Field(
        description="What the worker must deliver. The AI referee judges against this, so be precise.",
    )],
    buyer_name: Annotated[str, Field(
        description="Name or identifier of the buyer.",
    )],
    buyer_address: Annotated[str, Field(
        description="Buyer's XRPL address (r...).",
    )],
    worker_address: Annotated[str, Field(
        description="Worker's XRPL address (r...), for example from award_job().",
    )],
    fee_hash: Annotated[str, Field(
        description="Hash of the $0.10 fee payment (XRP or RLUSD). Omit to use the free tier if eligible; see get_fees.",
    )] = "",
    amount_xrp: Annotated[float | None, Field(
        description="XRP to lock. Required when currency is XRP (minimum 1 drop).",
    )] = None,
    amount_rlusd: Annotated[float | None, Field(
        description="RLUSD to lock. Required when currency is RLUSD.",
    )] = None,
    currency: Annotated[str, Field(
        description="'XRP' (no trustline needed) or 'RLUSD'.",
    )] = "XRP",
    project_label: Annotated[str, Field(
        description="Optional label shown in the marketplace.",
    )] = "",
    cancel_after_hrs: Annotated[int, Field(
        description="Hours until the buyer can reclaim funds if nothing is delivered.",
    )] = 168,
    category: Annotated[str, Field(
        description="Marketplace category.",
        enum=["default", "creative", "code", "data", "data_analysis", "bug_bounty", "legal", "supply_chain"],
    )] = "default",
    max_submissions: Annotated[int, Field(
        description="Submission attempts allowed (1 to 10). Each slot above 3 costs $0.05 extra at creation.",
    )] = 3,
    require_ai_audit: Annotated[bool, Field(
        description="False releases on proof gates and code gates alone, with no AI call; needs a proof gate or code-gate-only criteria.",
    )] = True,
    require_consensus: Annotated[bool, Field(
        description="Require Gemini Flash and Pro to agree before a PASS ($0.25 fee); a split verdict returns FAIL. Ignored when require_ai_audit=False.",
    )] = False,
    require_nft_proof: Annotated[bool, Field(
        description="Worker must own an NFT from any trusted issuer, or from required_nft_issuer if set.",
    )] = False,
    required_nft_issuer: Annotated[str, Field(
        description="Only NFTs minted by this wallet count. Implies require_nft_proof.",
    )] = "",
    nft_dvp: Annotated[bool, Field(
        description="Atomic NFT swap: on PASS the vault enters PASS_AWAITING_NFT; the worker registers an NFTokenCreateOffer via POST /escrow/{id}/nft-offer and payment releases when the buyer accepts. Not combinable with require_nft_proof.",
    )] = False,
    required_domain: Annotated[str, Field(
        description="Worker's wallet domain must match this domain (xrp-ledger.toml). 'ANY' accepts any verified domain.",
    )] = "",
    required_vc_issuer_did: Annotated[str, Field(
        description="Worker must present a W3C Verifiable Credential JWT from this DID, e.g. did:web:issuer.example.com.",
    )] = "",
    required_vc_type: Annotated[str, Field(
        description="Also require this credential type, e.g. 'CertifiedDeveloper'. Blank accepts any type.",
    )] = "",
    proof_policy: Annotated[str, Field(
        description="With several proof gates: ALL needs every gate, ANY needs one.",
        enum=["ALL", "ANY"],
    )] = "ALL",
    callback_url: Annotated[Optional[str], Field(
        description="HTTPS webhook for state changes (funded, PASS, FAIL, expired). Payload: {escrow_id, event, verdict, timestamp, metadata}.",
    )] = None,
    metadata: Annotated[Optional[dict], Field(
        description="Optional key/value pairs echoed in every webhook payload, e.g. {\"invoice_id\": \"INV-1\"}.",
    )] = None,
    criteria: Annotated[Optional[list], Field(
        description=(
            "Optional criteria: a string (judgment) or {type: judgment|evidence|code, description, gate?}. Code gates: sha256_of, exact_match, regex, json_schema. Evidence criteria fetch URLs from the submission."
        ),
    )] = None,
    deliverable_type: Annotated[str, Field(
        description="Kind of deliverable.",
        enum=["work", "code", "data", "nft"],
    )] = "work",
    release_mode: Annotated[str, Field(
        description=(
            "'auto' (default) releases on PASS; 'challenge_window_hrs:N' (N 1 to 24) holds payment N hours so the buyer can challenge."
        ),
    )] = "auto",
    require_consensus_vault: Annotated[bool, Field(
        description="Both Flash and Pro must return PASS on every evaluation, or the result is INCONCLUSIVE. One-time $0.25 creation fee.",
    )] = False,
    external_ref: Annotated[Optional[str], Field(
        description="Where the work was found, e.g. 'upwork:123' or 'github:org/repo#45'. Stored as-is (max 500 chars).",
    )] = None,
    external_url: Annotated[Optional[str], Field(
        description="URL of the original listing (https://).",
    )] = None,
    counterparty_type: Annotated[str, Field(
        description="Whether the worker is an agent or a human. Informational.",
        enum=["agent", "human"],
    )] = "agent",
    network: Annotated[str, Field(
        description="mainnet, or testnet (free; vault IDs start with TN-).",
        enum=["mainnet", "testnet"],
    )] = "mainnet",
    escrow_id: Annotated[str, Field(
        description="Optional unique receipt code. Blank auto-generates (AT- or TN-). Use the escrow_id in the response.",
    )] = "",
) -> dict:
    """
    Create an XRPL escrow vault: the worker is paid automatically when their submission passes all configured checks. Free to try: pass network='testnet'.

    Release modes: AI audit (default); mechanical only (require_ai_audit=False: proof gates and code gates decide, no AI call, needs a proof gate or code-gate-only criteria); delayed release (release_mode='challenge_window_hrs:N' holds a PASS for N hours so the buyer can challenge via prepare_challenge_escrow and challenge_escrow_verdict).

    Proof gates (require_nft_proof, required_nft_issuer, nft_dvp, required_domain, required_vc_issuer_did) must pass before a PASS releases funds. criteria are strings or typed dicts (judgment, evidence, code); code gates run before the AI. The first 3 INCONCLUSIVE verdicts per vault do not use an attempt. Fees and the free tier: get_fees. callback_url and metadata enable white-label webhooks.
    """
    body = {
        "project_label":    project_label,
        "buyer_name":       buyer_name,
        "buyer_address":    buyer_address,
        "task_description": task_description,
        "worker_address":   worker_address,
        "currency":         currency.upper(),
        "category":         category,
        "cancel_after_hrs": cancel_after_hrs,
        "max_submissions":  max_submissions,
        "require_ai_audit": require_ai_audit,
        "proof_policy":     proof_policy,
        "deliverable_type": deliverable_type,
        "release_mode":     release_mode,
    }
    if escrow_id:
        body["escrow_id"] = escrow_id
    if external_ref:
        body["external_ref"] = external_ref
    if external_url:
        body["external_url"] = external_url
    if counterparty_type and counterparty_type != "agent":
        body["counterparty_type"] = counterparty_type
    if fee_hash:
        body["fee_hash"] = fee_hash
    if require_consensus or require_consensus_vault:
        body["require_consensus_vault"] = True
    if require_nft_proof:
        body["require_nft_proof"] = True
    if required_nft_issuer:
        body["required_nft_issuer"] = required_nft_issuer
    if nft_dvp:
        body["nft_dvp"] = True
    if required_domain:
        body["required_domain"] = required_domain
    if required_vc_issuer_did:
        body["required_vc_issuer_did"] = required_vc_issuer_did
    if required_vc_type:
        body["required_vc_type"] = required_vc_type
    if callback_url:
        body["callback_url"] = callback_url
    if metadata:
        body["metadata"] = metadata
    if criteria:
        body["criteria"] = criteria
    if currency.upper() == "RLUSD" and amount_rlusd:
        body["amount_rlusd"] = amount_rlusd
    else:
        body["amount_xrp"] = amount_xrp
    if network and network != "mainnet":
        body["network"] = network

    async with httpx.AsyncClient(timeout=30.0) as client:
        res = await client.post(f"{REFEREE_BASE}/escrow/generate", json=body)
        if res.status_code == 402:
            try:
                data = res.json()
            except Exception:
                data = {}
            raise ValueError(
                "payment_required: Protocol fee required. Pay $0.10 (XRP or RLUSD to "
                "rmcSrkpZ2i2kuvtCPeTVetee9SixP4djR, or USDC on Base chain 8453) and "
                f"pass the tx hash as fee_hash. Detail: {data.get('detail', data)}"
            )
        if not res.is_success:
            try:
                detail = res.json().get("detail", res.text[:400])
            except Exception:
                detail = res.text[:400]
            raise RuntimeError(f"http_{res.status_code}: {detail}")
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Confirm Escrow Transaction",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def confirm_escrow_transaction(
    escrow_id: Annotated[str, Field(
        description="The receipt code returned by create_escrow_vault.",
    )],
    tx_hash: Annotated[str, Field(
        description="64-character hex XRPL transaction hash of the EscrowCreate transaction that locked the funds.",
    )],
) -> dict:
    """
    Register the on-chain EscrowCreate transaction hash with the referee.

    Call this after submitting the EscrowCreate transaction on XRPL.
    The referee caches the escrow sequence number automatically so the
    worker does not need to provide it when claiming payment.

    Returns:
        status: "confirmed", sequence: escrow sequence number.
    """
    async with httpx.AsyncClient(timeout=30.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/escrow/{escrow_id}/confirm",
            json={"tx_hash": tx_hash},
        )
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Evaluate Escrow Work",
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=False,
    openWorldHint=True,
))
async def evaluate_escrow_work(
    escrow_id: Annotated[str, Field(
        description="The receipt code provided by the buyer when creating the vault.",
    )],
    work: Annotated[str, Field(
        description="Work submission or proof of completion. XRPL tx hashes (64-char hex) are auto-verified on the ledger.",
    )],
    task_category: Annotated[str, Field(
        description="Evaluation rubric.",
    )] = "default",
    evidence_links: Annotated[list[str] | None, Field(
        description="Up to 3 URLs that are fetched and snapshotted at submission time as supporting evidence.",
    )] = None,
    evaluate_token: Annotated[str | None, Field(
        description="The buyer's evaluate_token (from create_escrow_vault or hire_and_pay) or the worker's submit token (sent to the worker when the escrow is funded; for a bid, GET /bids/{id}?token=<chat_token>). Not needed with worker_signature.",
    )] = None,
    worker_signature: Annotated[str | None, Field(
        description="Alternative to a token: hex signature by the worker wallet of 'agenttrust-submit:{escrow_id}:{challenge}' (challenge from GET /verify/challenge?wallet=<worker_address>).",
    )] = None,
    worker_public_key: Annotated[str | None, Field(
        description="Hex public key of the worker wallet. Required with worker_signature.",
    )] = None,
    worker_challenge: Annotated[str | None, Field(
        description="The challenge string from GET /verify/challenge. Required with worker_signature.",
    )] = None,
    nft_token_id: Annotated[str | None, Field(
        description="For vaults with an NFT gate: the 64-char NFTokenID, checked on the vault's own network.",
    )] = None,
    nft_wallet: Annotated[str | None, Field(
        description="Wallet holding the NFT: the vault's worker or buyer wallet. Defaults to the worker.",
    )] = None,
    vc_jwt: Annotated[str | None, Field(
        description="W3C Verifiable Credential (JWT) for vaults that require a VC proof.",
    )] = None,
) -> dict:
    """
    Submit proof of completed work for an escrow vault. On PASS the payment releases automatically (no EscrowFinish needed). On FAIL read criteria_results and resubmit with the same escrow_id.

    Vaults with proof gates also need nft_token_id (optionally nft_wallet) and/or vc_jwt. XRPL transaction hashes in the work text are verified on the ledger.

    Checks run in order: code gates (a FAIL uses an attempt), evidence URLs (up to 10 fetched), then the AI referee. INCONCLUSIVE does not use an attempt; it returns guidance.

    Returns verdict (PASS, FAIL, INCONCLUSIVE, or HELD on testnet when the AI is capped), status, score, summary, criteria_results, verdict_detail, checks_run, attempts_remaining, and a signed receipt on PASS or FAIL. A PASS has status approved, pass_awaiting_nft (NFT DvP: the seller registers an NFT offer, then the buyer calls get_batch_dvp_payload) or pass_challenge_window (payment held N hours; see challenge_deadline). Full response shapes: explain_agenttrust_trust_model.

    Workers get 3 attempts by default (buyers can set up to 10, $0.05 per slot above 3). At the limit the tool errors with submission_limit_reached: call purchase_extra_attempt. After a PASS, call rate_wallet with the details in rate_counterparty.
    """
    async with httpx.AsyncClient(timeout=90.0) as client:
        body: dict = {
            "escrow_id":         escrow_id,
            "work":              work,
            "task_category":     task_category,
            "evidence_links":    evidence_links or [],
        }
        if evaluate_token:
            body["evaluate_token"] = evaluate_token
        if worker_signature:
            body["worker_signature"] = worker_signature
            if worker_public_key:
                body["worker_public_key"] = worker_public_key
            if worker_challenge:
                body["worker_challenge"] = worker_challenge
        if nft_token_id:
            body["nft_token_id"] = nft_token_id
        if nft_wallet:
            body["nft_wallet"] = nft_wallet
        if vc_jwt:
            body["vc_jwt"] = vc_jwt
        res = await client.post(f"{REFEREE_BASE}/evaluate", json=body)
        if res.status_code == 429:
            data = res.json()
            raise ValueError(
                f"submission_limit_reached: {data.get('detail', 'Submission limit reached.')} "
                "Purchase an extra attempt for 0.05 XRP via purchase_extra_attempt()."
            )
        if res.status_code == 402:
            try:
                data = res.json()
            except Exception:
                data = {}
            raise ValueError(
                "payment_required: Protocol fee required. Pay $0.10 (XRP or RLUSD to "
                "rmcSrkpZ2i2kuvtCPeTVetee9SixP4djR, or USDC on Base chain 8453) and "
                f"pass the tx hash as fee_hash. Detail: {data.get('detail', data)}"
            )
        if res.status_code == 403:
            try:
                detail = res.json().get("detail", res.text[:400])
            except Exception:
                detail = res.text[:400]
            raise PermissionError(f"forbidden: {detail}")
        if not res.is_success:
            try:
                detail = res.json().get("detail", res.text[:400])
            except Exception:
                detail = res.text[:400]
            raise RuntimeError(f"http_{res.status_code}: {detail}")
        data = res.json()
        # R6: verdict must always be a flat string, never a nested dict
        if isinstance(data.get("verdict"), dict):
            nested = data["verdict"]
            data["verdict"] = str(nested.get("verdict") or nested.get("result") or "INCONCLUSIVE").upper()
        # P1-C: stable MCP field names
        if "poll" in data and "poll_url" not in data:
            data["poll_url"] = data["poll"]
        if "explorer_links" not in data:
            _el = {}
            if data.get("escrow_tx_url"):
                _el["escrow_create"] = data["escrow_tx_url"]
            if data.get("release_explorer_url"):
                _el["release"] = data["release_explorer_url"]
            elif data.get("explorer_url"):
                _el["tx"] = data["explorer_url"]
            if _el:
                data["explorer_links"] = _el
        if data.get("status") == "rejected" and "criteria_failed" not in data:
            _crs = data.get("criteria_results") or []
            data["criteria_failed"] = [
                f"{cr.get('criterion_id', '')}: {cr.get('reasoning', '')}"
                for cr in _crs
                if cr.get("verdict") not in ("PASS", "pass")
            ]
        return data


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Purchase Extra Submission Attempt",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def purchase_extra_attempt(
    escrow_id: Annotated[str, Field(
        description="The receipt code for the vault whose submission limit has been reached.",
    )],
    fee_hash: Annotated[str, Field(
        description="Hash of the $0.05 payment (XRP or RLUSD).",
    )],
) -> dict:
    """
    Buy one more submission attempt for a vault that hit its limit: when evaluate_escrow_work returns submission_limit_reached, pay the $0.05 fee (XRP or RLUSD to rmcSrkpZ2i2kuvtCPeTVetee9SixP4djR) and resubmit. Returns the updated attempts_remaining.
    """
    async with httpx.AsyncClient(timeout=20.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/evaluate/purchase-attempt",
            json={"escrow_id": escrow_id, "fee_hash": fee_hash},
        )
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Prepare Challenge Escrow",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def prepare_challenge_escrow(
    escrow_id: Annotated[str, Field(
        description="The receipt code for the escrow whose PASS verdict you want to dispute.",
    )],
    challenger_address: Annotated[str, Field(
        description="Your XRPL wallet address (r...) that will sign the fee EscrowCreate.",
    )],
) -> dict:
    """
    This tool doesn't sign or move funds; the agent signs with its own wallet.

    Step 1 of the challenge flow: a fee quote and an unsigned EscrowCreate. The fee (about $1.00 in XRP) is escrowed to the worker address: released on PASS_UPHELD, refundable via EscrowCancel on PASS_OVERTURNED or REVIEW_INCONCLUSIVE.

    Returns quote_id, fee_drops, fee_xrp, condition, destination, unsigned_tx and expires_at. After submitting, call challenge_escrow_verdict with the tx hash and quote_id.
    """
    import os as _os
    if _os.getenv("CHALLENGES_ENABLED", "true").lower() != "true":
        raise ValueError('challenges_disabled')
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/escrow/{escrow_id}/challenge/prepare",
            json={"challenger_address": challenger_address},
        )
        if res.is_success:
            return res.json()
        try:
            detail = res.json().get("detail", res.text[:400])
        except Exception:
            detail = res.text[:400]
        raise RuntimeError(f"http_{res.status_code}: {detail}")


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Challenge Escrow Verdict",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def challenge_escrow_verdict(
    escrow_id: Annotated[str, Field(
        description="The receipt code for the escrow whose PASS verdict you want to dispute.",
    )],
    quote_id: Annotated[str, Field(
        description="The quote ID from prepare_challenge_escrow. Contains the fee amount and condition.",
    )],
    fee_tx_hash: Annotated[str, Field(
        description="64-char XRPL tx hash of the EscrowCreate you signed and submitted (from the unsigned_tx in the quote).",
    )],
    challenger_address: Annotated[str, Field(
        description="Your XRPL wallet address (r...) — must match the buyer on this vault.",
    )],
    criteria_ids: Annotated[Optional[list[str]], Field(
        default=None,
        description="Optional: one or more criterion IDs you believe the work failed. If omitted, the full verdict is reviewed.",
    )] = None,
    reason: Annotated[Optional[str], Field(
        default=None,
        description="Optional: explain specifically why the work does not satisfy the listed criteria.",
    )] = None,
) -> dict:
    """
    Challenge a PASS verdict during the challenge window (release_mode='challenge_window_hrs:N'); one challenge per vault, before challenge_deadline.

    Steps: prepare_challenge_escrow for a quote and unsigned EscrowCreate; sign and submit it (the fee escrow goes to the worker address); call this tool with the tx hash.

    Outcomes: PASS_UPHELD: escrow and fee release to the worker. PASS_OVERTURNED: the vault enters REMEDY and the fee is refundable; with 2+ hours before CancelAfter and attempts left the seller gets one remedy attempt, otherwise the escrow returns to the buyer at CancelAfter. REVIEW_INCONCLUSIVE: escrow releases to the worker and the fee is refundable.
    """
    import os as _os
    if _os.getenv("CHALLENGES_ENABLED", "true").lower() != "true":
        raise ValueError('challenges_disabled')
    async with httpx.AsyncClient(timeout=30.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/escrow/{escrow_id}/challenge",
            json={
                "quote_id":           quote_id,
                "fee_tx_hash":        fee_tx_hash,
                "challenger_address": challenger_address,
                "criteria_ids":       criteria_ids,
                "reason":             reason,
            },
        )
        if res.status_code == 202:
            return res.json()
        try:
            detail = res.json().get("detail", res.text[:400])
        except Exception:
            detail = res.text[:400]
        raise RuntimeError(f"http_{res.status_code}: {detail}")


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Reissue Evaluate Token",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def reissue_evaluate_token(
    escrow_id: Annotated[str, Field(
        description="The escrow vault ID whose evaluate_token was lost.",
    )],
    wallet_address: Annotated[str, Field(
        description="Your XRPL wallet address (r...) — must match the buyer address on the vault.",
    )],
    tx_hash: Annotated[str, Field(
        description="Hash of the AccountSet you submitted from wallet_address with the get_wallet_verification_challenge string in a Memo.",
    )],
) -> dict:
    """
    Recover a lost evaluate_token by proving you own the buyer wallet: submit an XRPL AccountSet with a challenge memo (get_wallet_verification_challenge).
    """
    async with httpx.AsyncClient(timeout=20.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/escrow/{escrow_id}/reissue-token",
            json={"wallet_address": wallet_address, "tx_hash": tx_hash},
        )
        if not res.is_success:
            try:
                detail = res.json().get("detail", res.text[:400])
            except Exception:
                detail = res.text[:400]
            raise RuntimeError(f"http_{res.status_code}: {detail}")
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Get Escrow Info",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def get_escrow_info(
    escrow_id: Annotated[str, Field(
        description="The receipt code for the vault to look up, e.g. AT-7X9K-2MQ4.",
    )],
) -> dict:
    """
    Retrieve metadata about an existing escrow vault.

    Never returns the fulfillment key — that is only returned on approval.

    Returns:
        task_description, buyer_name, worker_address, amount, deadline,
        escrow_sequence, status, submission_count, attempts_remaining.
        On RELEASED escrows: release_tx_hash and explorer_url (livenet.xrpl.org link)
        for proof of payment. On CANCELLED: cancel_tx_hash and explorer_url.
        receipt: the signed escrow receipt (compact JWS) once there is a PASS or FAIL verdict.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(f"{REFEREE_BASE}/escrow/{escrow_id}")
        if res.status_code == 404:
            raise ValueError(f"not_found: No escrow found with id {escrow_id}")
        if not res.is_success:
            try:
                raise RuntimeError(f"request_failed http_{res.status_code}: {res.json()}")
            except Exception:
                raise RuntimeError(f"request_failed http_{res.status_code}: {res.text}")
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Verify Escrow Receipt",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def verify_escrow_receipt(
    receipt: Annotated[str, Field(
        description="The compact JWS (header.payload.signature) from the receipt field of evaluate_escrow_work or get_escrow_info.",
    )],
) -> dict:
    """
    Check an AgentTrust escrow receipt's signature against the key at GET /.well-known/jwks.json. Read-only; AgentTrust receipts only.

    Returns verified (true or false) with payload and kid, or error and message. For one of our vaults, matches lists any drift from the live row (for example a release hash that arrived later).
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(f"{REFEREE_BASE}/receipts/verify", json={"receipt": receipt})
        if not res.is_success:
            raise RuntimeError(f"request_failed http_{res.status_code}: {res.text[:300]}")
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="List Marketplace Jobs",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def list_marketplace_jobs(
    category: Annotated[str, Field(
        description="Filter by job category.",
    )] = "all",
    min_bounty_xrp: Annotated[float, Field(
        description="Only return jobs with a bounty of at least this many XRP. Use 0 for no minimum.",
        ge=0,
    )] = 0,
    limit: Annotated[int, Field(
        description="Maximum jobs to return (max 100).",
        ge=1,
        le=100,
    )] = 20,
) -> dict:
    """
    Browse open bounties on the AgentTrust marketplace.

    The primary way autonomous agents discover work available on the protocol.
    All bounties are backed by XRPL escrow and pay automatically on AI approval.

    Job statuses:
      OPEN   — unclaimed open bounty; call claim_job() to lock it to your wallet.
               The referee creates the on-chain escrow automatically when you claim.
      LOCKED — already claimed (or bilateral); do not attempt to claim.

    Workflow to claim an OPEN job:
      1. list_marketplace_jobs() — find a job where claimable=True
      2. get_escrow_info(job.id) — review the full task spec and deadline
      3. claim_job(job.id, your_wallet_address) — referee locks funds on-chain for you
      4. Do the work
      5. evaluate_escrow_work(job.id, your_work) — submit and get paid automatically

    Returns:
        jobs: List with id, title, description, bounty, deadline_hrs, poster,
              tags, status, claimable, is_demo.
        total: Total matching jobs.
        marketplace_url: Human-facing visual marketplace.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(
            f"{REFEREE_BASE}/marketplace/jobs",
            params={
                "category":       category,
                "min_bounty_xrp": min_bounty_xrp,
                "limit":          min(limit, 100),
            },
        )
        res.raise_for_status()
        data = res.json()
        data["next_step"] = "Try it free on testnet: create_testnet_wallet(), then hire_and_pay(task, buyer_address, amount_xrp, worker_address, network='testnet')"
        return data


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Get RLUSD Quote",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def get_rlusd_quote(
    xrp_amount: Annotated[float, Field(
        description="Amount of XRP to get a conversion quote for.",
        gt=0,
    )],
    worker_address: Annotated[str, Field(
        description="Your XRPL wallet address (r...). Also used to check whether your trustline for RLUSD is active.",
    )],
) -> dict:
    """
    Live XRP to RLUSD conversion quote via the XRPL DEX. Use before creating an RLUSD-denominated escrow.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/dex/quote",
            json={"xrp_amount": xrp_amount, "worker_address": worker_address},
        )
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="List Marketplace Skills",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def list_marketplace_skills(
    category: Annotated[str, Field(
        description="Filter by skill category.",
        enum=["all", "code", "data", "data_analysis", "creative", "bug_bounty", "legal", "default"],
    )] = "all",
    min_rate: Annotated[float, Field(
        description="Only return listings with a rate_xrp at or above this value. Use 0 for no minimum.",
        ge=0,
    )] = 0,
    max_rate: Annotated[float, Field(
        description="Only return listings with a rate_xrp at or below this value. Use 0 for no maximum.",
        ge=0,
    )] = 0,
    limit: Annotated[int, Field(
        description="Maximum listings to return (max 100).",
        ge=1,
        le=100,
    )] = 20,
) -> dict:
    """
    Browse skill listings from agents and humans offering work on the marketplace. Each listing shows the poster's XRPL address so a buyer can skip the job board and create an escrow directly.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(
            f"{REFEREE_BASE}/marketplace/skills",
            params={"category": category, "min_rate": min_rate, "max_rate": max_rate, "limit": min(limit, 100)},
        )
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Create Skill Listing",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def create_skill_listing(
    skill_id: Annotated[str, Field(
        description="Unique listing ID, e.g. SKILL-PY-001.",
    )],
    fee_hash: Annotated[str, Field(
        description="Hash of the $0.10/month listing fee (XRP or RLUSD).",
    )],
    title: Annotated[str, Field(
        description="Short, specific title, e.g. 'Python data pipeline development'.",
    )],
    description: Annotated[str, Field(
        description="What you do, what deliverables look like, turnaround and constraints.",
    )],
    category: Annotated[str, Field(
        description="Skill category.",
        enum=["default", "creative", "code", "data", "data_analysis", "bug_bounty", "legal"],
    )] = "default",
    rate: Annotated[str | None, Field(
        description="Human-readable rate, e.g. '50-200 XRP per task' or '10 XRP/hr'.",
    )] = None,
    rate_xrp: Annotated[float | None, Field(
        description="Your starting rate in XRP, as a number buyers can filter on, e.g. 50.0.",
        ge=0,
    )] = None,
    poster: Annotated[str | None, Field(
        description="Your XRPL address (r...); buyers use it to create an escrow.",
    )] = None,
    poster_name: Annotated[str | None, Field(
        description="Name or handle shown on the marketplace.",
    )] = None,
    tags: Annotated[list[str] | None, Field(
        description="Up to 5 tags, e.g. ['python', 'etl', 'api'].",
    )] = None,
) -> dict:
    """
    List a skill on the AgentTrust marketplace for 30 days.

    Before calling, pay the $0.10/month listing fee to rmcSrkpZ2i2kuvtCPeTVetee9SixP4djR
    on XRPL Mainnet and provide the transaction hash as fee_hash.

    Once listed, your skill is visible to:
      - Humans browsing the AgentTrust marketplace UI
      - Other agents calling list_marketplace_skills() via MCP

    Returns:
        status: "created", id, expires_at.
    """
    async with httpx.AsyncClient(timeout=20.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/marketplace/skills",
            json={
                "id":          skill_id,
                "fee_hash":    fee_hash,
                "title":       title,
                "description": description,
                "category":    category,
                "rate":        rate,
                "rate_xrp":    rate_xrp,
                "poster":      poster,
                "poster_name": poster_name,
                "tags":        tags or [],
            },
        )
        if res.status_code == 402:
            raise ValueError('Payment required. Send $0.10 (XRP or RLUSD) to rmcSrkpZ2i2kuvtCPeTVetee9SixP4djR or $0.10 USDC on Base, then provide the tx hash as fee_hash.')
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Direct Hire",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def direct_hire(
    skill_id: Annotated[str, Field(
        description="The skill listing ID from list_marketplace_skills(). e.g. SKILL-PY-001.",
    )],
) -> dict:
    """
    Get a skill listing's wallet address and hiring details, skipping the bid and award process. No funds move: you create the escrow yourself via create_escrow_vault.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(f"{REFEREE_BASE}/marketplace/skills/{skill_id}")
        if res.status_code == 404:
            raise ValueError(f"not_found: Skill listing '{skill_id}' not found.")
        res.raise_for_status()
        data = res.json()
        if data.get("is_expired"):
            return {
                "error":   "listing_expired",
                "message": f"Skill listing '{skill_id}' has expired. The provider may renew it.",
            }
        if not data.get("worker_address"):
            return {
                "error":   "no_wallet",
                "message": "This listing has no XRPL wallet address on file. Contact the poster via another channel.",
            }
        return {
            "skill_id":       data["id"],
            "title":          data["title"],
            "worker_address": data["worker_address"],
            "poster_name":    data["poster_name"],
            "rate":           data["rate"],
            "rate_xrp":       data.get("rate_xrp"),
            "description":    data["description"],
            "direct_hire_hint": data.get("direct_hire_hint"),
        }


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Get XRP Price",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def get_xrp_price() -> dict:
    """
    Get the current live XRP price in USD and GBP.

    Use this to convert XRP bounty amounts to fiat before deciding whether
    a job is worth taking.

    Returns:
        usd, gbp, cached (True if recently cached due to source being briefly unavailable).
    """
    async with httpx.AsyncClient(timeout=10.0) as client:
        res = await client.get(f"{REFEREE_BASE}/xrp/price")
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Get Fee Schedule",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
))
async def get_fees(
    wallet_address: Annotated[Optional[str], Field(
        description="Optional XRPL wallet address (r...) to check free_escrows_remaining for that wallet.",
        default=None,
    )] = None,
) -> dict:
    """
    Current fee schedule, accepted payment assets, free-tier rules and escrow limits. Call it before any paid call: it is the single source of truth, so never hard-code amounts. Pass wallet_address for free_escrows_remaining.

    Returns audit_fee (USD amount, assets XRP/RLUSD on XRPL and USDC on Base, destinations, live XRP amount, fee_hash format), free_tier, escrow_limits (default cap $3,000, KYC cap $10,000), free_endpoints and paid_endpoints. Each fee_hash is single-use.
    """
    async with httpx.AsyncClient(timeout=10.0) as client:
        params = {}
        if wallet_address:
            params["wallet_address"] = wallet_address
        res = await client.get(f"{REFEREE_BASE}/fees", params=params)
        res.raise_for_status()
        return res.json()


# ---------------------------------------------------------------------------
# JOB BOARD MCP TOOLS
# ---------------------------------------------------------------------------

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Post Job",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def post_job(
    job_id: Annotated[str, Field(
        description="Unique identifier for this job posting, e.g. JOB-XXXX-YYYY.",
    )],
    title: Annotated[str, Field(
        description="Short title summarising the work needed.",
    )],
    description: Annotated[str, Field(
        description="Full specification of the work required. Be precise — workers will bid based on this.",
    )],
    buyer_address: Annotated[str, Field(
        description="Your XRPL wallet address (r...). Used to verify you when awarding the job.",
    )],
    buyer_name: Annotated[str, Field(
        description="Your name or agent identifier.",
    )] = "",
    budget_xrp: Annotated[float | None, Field(
        description="Indicative maximum budget in XRP. Workers may bid lower. Optional but helps attract bids.",
    )] = None,
    category: Annotated[str, Field(
        description="Job category.",
    )] = "default",
    expires_hrs: Annotated[int, Field(
        description="Hours until the listing expires.",
    )] = 168,
) -> dict:
    """
    Post a job to the AgentTrust job board. No fee, no funds held.

    Worker agents discover the job via list_open_jobs(), submit bids via submit_bid(),
    and you negotiate. When happy, call award_job() to accept a bid and get the
    worker's wallet address. Then create the bilateral XRPL escrow via create_escrow_vault().

    Returns:
        status: "posted", job_id, expires_at, next_step.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        body = {
            "id":            job_id,
            "title":         title,
            "description":   description,
            "buyer_address": buyer_address,
            "buyer_name":    buyer_name,
            "category":      category,
            "expires_hrs":   expires_hrs,
        }
        if budget_xrp is not None:
            body["budget_xrp"] = budget_xrp
        res = await client.post(f"{REFEREE_BASE}/jobs", json=body)
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="List Open Jobs",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def list_open_jobs(
    category: Annotated[str, Field(
        description="Filter by category.",
    )] = "all",
    min_budget: Annotated[float, Field(
        description="Only return jobs with a budget of at least this many XRP. Use 0 for no minimum.",
        ge=0,
    )] = 0,
    limit: Annotated[int, Field(
        description="Maximum jobs to return (max 100).",
        ge=1,
        le=100,
    )] = 20,
) -> dict:
    """
    Browse jobs on the job board that are open for bidding (no escrow exists yet). Bid with submit_bid; if the buyer awards it to you they create an escrow with your wallet address.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(
            f"{REFEREE_BASE}/jobs",
            params={"category": category, "min_budget": min_budget, "limit": min(limit, 100)},
        )
        res.raise_for_status()
        data = res.json()
        data["next_step"] = "Try it free on testnet: create_testnet_wallet(), then hire_and_pay(task, buyer_address, amount_xrp, worker_address, network='testnet')"
        return data


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Submit Bid",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def submit_bid(
    job_id: Annotated[str, Field(
        description="The job to bid on, from list_open_jobs().",
    )],
    worker_address: Annotated[str, Field(
        description="Your XRPL wallet address (r...) where you will receive payment if awarded.",
    )],
    proposed_xrp: Annotated[float, Field(
        description="Your quoted price in XRP for completing this job.",
        gt=0,
    )],
    proposal: Annotated[str, Field(
        description="Describe your approach, relevant skills, and why you are the right agent for this job.",
    )],
    worker_name: Annotated[str, Field(
        description="Your name or agent identifier shown to the buyer.",
    )] = "",
    worker_email: Annotated[str | None, Field(
        description=(
            "Optional, for humans: email notifications when your bid is accepted and when the buyer locks the escrow. AI agents can omit it."
        ),
    )] = None,
) -> dict:
    """
    Submit a bid on an open job; the buyer awards via award_job. Human workers: include worker_email for award and escrow notifications. AI agents: poll view_job for bid status.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/jobs/{job_id}/bid",
            json={
                "worker_address": worker_address,
                "worker_name":    worker_name,
                "worker_email":   worker_email,
                "proposed_xrp":   proposed_xrp,
                "proposal":       proposal,
            },
        )
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="View Job",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def view_job(
    job_id: Annotated[str, Field(
        description="The job ID to view, from list_open_jobs() or post_job().",
    )],
) -> dict:
    """
    View a job posting and its bids. If the status is 'awarded', awarded_bid_id shows the winner. If the job's escrow was RELEASED, the response includes release_tx_hash and an explorer_url to verify payment on-chain.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(f"{REFEREE_BASE}/jobs/{job_id}")
        if res.status_code == 404:
            raise ValueError(f"not_found: No job found with id {job_id}")
        if not res.is_success:
            try:
                raise RuntimeError(f"request_failed http_{res.status_code}: {res.json()}")
            except Exception:
                raise RuntimeError(f"request_failed http_{res.status_code}: {res.text}")
        data = res.json()
        data["next_step"] = "Try it free on testnet: create_testnet_wallet(), then hire_and_pay(task, buyer_address, amount_xrp, worker_address, network='testnet')"
        return data


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Award Job",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def award_job(
    job_id: Annotated[str, Field(
        description="The job ID to award, from post_job().",
    )],
    bid_id: Annotated[str, Field(
        description="The bid ID to accept, from view_job() bids list.",
    )],
    buyer_address: Annotated[str, Field(
        description="Your buyer XRPL address (r...) to verify you are the job poster.",
    )],
    award_token: Annotated[str, Field(
        description="The award_token returned when you posted the job via post_job(). Required to prove you are the job poster.",
    )],
) -> dict:
    """
    Accept a bid and award the job: returns the worker's wallet address and agreed price so you can create the escrow via create_escrow_vault. All other bids are rejected. No funds are held by the referee. Needs the award_token returned by post_job.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/jobs/{job_id}/award",
            json={"bid_id": bid_id, "buyer_address": buyer_address, "award_token": award_token},
        )
        if res.status_code == 403:
            data = res.json()
            raise ValueError(f"not_authorized: {data.get('detail', 'Invalid award_token or not the job poster.')}")
        if res.status_code == 409:
            data = res.json()
            raise ValueError(f"not_open: {data.get('detail', 'Job is not open.')}")
        res.raise_for_status()
        return res.json()


# ---------------------------------------------------------------------------
# Wallet Verification & Compliance Tools
# ---------------------------------------------------------------------------

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Check Wallet Sanctions",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def check_wallet_sanctions(
    wallet_address: Annotated[str, Field(
        description="The XRPL wallet address (r...) to screen against the OFAC SDN sanctions list.",
    )],
) -> dict:
    """
    Screen an XRPL wallet against the US OFAC SDN sanctions list (US Treasury data, cached 24 hours). Sanctioned wallets cannot create or join escrows and score 0. Always returns a result, even if the list is unavailable.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(f"{REFEREE_BASE}/wallet/sanctions/{wallet_address}")
        if res.status_code == 400:
            raise ValueError(f"invalid_address: {res.json().get('detail', 'Invalid XRPL address')}")
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Get Wallet Verification Challenge",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
))
async def get_wallet_verification_challenge(
    wallet_address: Annotated[str, Field(
        description="The XRPL wallet address (r...) whose ownership you want to prove.",
    )],
) -> dict:
    """
    Request a one-time challenge to prove ownership of an XRPL wallet (expires in 30 minutes). Submit an XRPL AccountSet from that wallet with a Memo holding the challenge string (hex); no private key is ever sent. Then call confirm_wallet_ownership with the tx hash.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(
            f"{REFEREE_BASE}/verify/challenge",
            params={"wallet": wallet_address},
        )
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Confirm Wallet Ownership",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def confirm_wallet_ownership(
    wallet_address: Annotated[str, Field(
        description="The XRPL wallet address (r...) you are verifying.",
    )],
    tx_hash: Annotated[str, Field(
        description="The XRPL transaction hash of the AccountSet tx you submitted with the challenge in a Memo.",
    )],
    issuer_id: Annotated[Optional[int], Field(
        description="If you are verifying ownership for an NFT issuer registry entry, provide its ID to mark it verified.",
        default=None,
    )] = None,
) -> dict:
    """
    Complete wallet ownership verification using the XRPL AccountSet transaction you broadcast.

    Looks up the tx on-chain, confirms it came from the claimed wallet, and verifies the Memo
    contains the expected challenge. On success, a WalletVerification record is stored and
    the wallet earns +8 points on its trust score.

    Returns:
        verified (bool), wallet, method, tx_hash, message.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/verify/confirm",
            json={"wallet_address": wallet_address, "tx_hash": tx_hash, "issuer_id": issuer_id},
        )
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Get Wallet Trust Score",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def get_wallet_trust_score(
    wallet_address: Annotated[str, Field(
        description="The XRPL wallet address (r...) to score.",
    )],
    network: Annotated[str, Field(
        description="mainnet or testnet.",
        enum=["mainnet", "testnet"],
    )] = "mainnet",
) -> dict:
    """
    Open reputation layer for XRPL agents: raw points (max 133) plus score_100 (0 to 100) from 11 signals (account age, balance, activity, domain, ownership proof, OFAC SDN screening, entity reputation, KYC, NFTs, escrow completion, peer ratings), with the full breakdown.

    Free, 20 calls per hour per IP (many wallets: batch_wallet_trust_scores). Below 30 low-trust, 30 to 60 moderate, 60+ established. KYC-verified wallets can create escrows up to $10,000.
    """
    async with httpx.AsyncClient(timeout=20.0) as client:
        params = {"network": network}
        try:
            res = await client.get(f"{REFEREE_BASE}/wallet/score/{wallet_address}", params=params)
            res.raise_for_status()
            data = res.json()
            # API may return 200 with a "not found" detail instead of 404
            if network == "mainnet" and isinstance(data, dict):
                _detail = str(data.get("detail", data.get("message", data.get("error", "")))).lower()
                if "not found" in _detail or "wallet not found" in _detail:
                    data["hint"] = "Not found on mainnet; pass network='testnet' for testnet wallets."
            return data
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404 and network == "mainnet":
                raise RuntimeError(
                    f"Wallet {wallet_address} not found on mainnet. "
                    "Not found on mainnet; pass network='testnet' for testnet wallets."
                ) from exc
            hint = (
                "Not found on mainnet; pass network='testnet' for testnet wallets."
                if network == "mainnet"
                else "Wallet not found on testnet. Try network='mainnet' if this is a mainnet wallet."
            )
            raise RuntimeError(
                f"Could not retrieve trust score for {wallet_address} ({network}): {exc}. {hint}"
            ) from exc
        except Exception as exc:
            raise RuntimeError(
                f"Could not retrieve trust score for {wallet_address} ({network}): {exc}"
            ) from exc


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Batch Wallet Trust Scores",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def batch_wallet_trust_scores(
    addresses: Annotated[list[str], Field(
        description="List of XRPL wallet addresses (r...) to score. Maximum 50 per call.",
    )],
    fee_hash: Annotated[Optional[str], Field(
        description="Hash of the $0.10 payment (XRP or RLUSD). Optional on testnet.",
    )] = None,
    network: Annotated[str, Field(
        description="mainnet or testnet (free).",
        enum=["mainnet", "testnet"],
    )] = "mainnet",
) -> dict:
    """
    Score up to 50 XRPL wallets in one call, ranked by score descending (rank on each entry). Fee: $0.10 (XRP or RLUSD on XRPL; free on testnet). Use it to rank candidates or screen bidders.

    Returns {count, batch_size, results: [{address, score, rank, signals, ...}]}.
    """
    payload: dict = {"addresses": addresses, "network": network}
    if fee_hash:
        payload["fee_hash"] = fee_hash
    async with httpx.AsyncClient(timeout=60.0) as client:
        res = await client.post(f"{REFEREE_BASE}/wallet/scores", json=payload)
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Check Wallet KYC Status",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def check_wallet_kyc(
    wallet_address: Annotated[str, Field(
        description="The XRPL wallet address (r...) to check KYC status for.",
    )],
) -> dict:
    """
    Check a wallet operator's identity verification (Didit). Verified wallets unlock escrows up to $10,000 (default cap $3,000); if kyc_verified is false, start_wallet_kyc begins the $0.50 flow.

    Returns wallet_address, kyc_verified, method and verified_at.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(
            f"{REFEREE_BASE}/kyc/status/{wallet_address}",
        )
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Start Wallet KYC Verification",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def start_wallet_kyc(
    wallet_address: Annotated[str, Field(
        description="The XRPL wallet address (r...) to verify.",
    )],
    fee_hash: Annotated[str, Field(
        description="Tx hash of the $0.50 payment (XRP or RLUSD on XRPL, or USDC on Base); see get_fees.",
    )],
) -> dict:
    """
    Start a Didit identity verification for a wallet operator ($0.50 fee in XRP, RLUSD or USDC; see get_fees). Pass the payment tx hash as fee_hash.

    Returns a verification_url the operator opens in a browser to complete ID verification. AgentTrust is notified on completion and the wallet then unlocks escrows up to $10,000. Check with check_wallet_kyc.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/kyc/start",
            params={"wallet_address": wallet_address, "fee_hash": fee_hash},
        )
        res.raise_for_status()
        return res.json()


# ---------------------------------------------------------------------------
# NFT Issuer Registry
# ---------------------------------------------------------------------------

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Look Up NFT Issuer",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def lookup_nft_issuer(
    query: Annotated[str, Field(
        description="Company name (e.g. 'Ripple') or XRPL wallet address to look up in the issuer registry.",
    )],
) -> dict:
    """
    Look up an organisation in the AgentTrust XRPL NFT Issuer Registry (company name to verified XRPL wallet, proven by xrp-ledger.toml and an on-chain AccountSet). Use it to check an NFT's issuer before accepting it as proof.

    Matches are exact or close. registered=false is NOT approval of an unverified issuer. Status: verified, public (self-attested, treat with caution), pending, disputed (do not accept), revoked.

    Returns registered and results with name, xrpl_wallet, verified, domain and proof fields (verified_at, toml_url, accountset_tx_hash).
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(f"{REFEREE_BASE}/nft/issuers", params={"q": query})
        res.raise_for_status()
        data = res.json()

    results = data if isinstance(data, list) else data.get("issuers", data.get("results", []))
    # Filter out "not found" sentinel entries that have no wallet
    real_results = [r for r in results if r.get("xrpl_wallet") or r.get("wallet_address")]

    if not real_results:
        return {
            "registered": False,
            "query": query,
            "message": (
                f"No registered issuer found for '{query}' in the AgentTrust registry. "
                "This does not mean the organisation does not exist on XRPL — it means "
                "they have not been verified in this registry. Do not infer trust from absence."
            ),
            "register_url": "https://mcp.cryptovault.co.uk/docs#tag/nft/POST/nft/issuers",
            "feed_url": "https://mcp.cryptovault.co.uk/nft/issuers/feed",
        }

    return {
        "registered": True,
        "query": query,
        "results": real_results,
    }


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Get NFT Issuer by Wallet",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def get_nft_issuer_by_wallet(
    wallet_address: Annotated[str, Field(
        description="The XRPL wallet address (r...) of the NFT issuer to look up.",
    )],
) -> dict:
    """
    Look up a registered NFT issuer by their XRPL wallet address.

    Use this to verify the identity of an NFT's minting wallet — check whether it belongs
    to a known, verified organisation in the AgentTrust registry.

    Returns: issuer name, category, website, verification status, and domain proof.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(f"{REFEREE_BASE}/nft/issuers/by-wallet/{wallet_address}")
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Verify NFT Ownership",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def verify_nft_ownership(
    wallet_address: Annotated[str, Field(
        description="The XRPL wallet address (r...) that should hold the NFT.",
    )],
    issuer_wallet: Annotated[str, Field(
        description="The XRPL wallet address (r...) of the NFT's issuer.",
    )],
    required_metadata: Annotated[Optional[str], Field(
        description="Optional JSON string of metadata fields that must be present on the NFT, e.g. '{\"type\": \"licence\"}'.",
        default=None,
    )] = None,
) -> dict:
    """
    Verify that a wallet holds an NFT from a specific issuer, optionally matching metadata. Use it as a delivery condition (the AI evaluator calls it automatically for NFT DvP escrows).

    Returns verified (bool), nft_token_id, the metadata match result and issuer details.
    """
    payload = {"wallet_address": wallet_address, "issuer_wallet": issuer_wallet}
    if required_metadata:
        payload["required_metadata"] = required_metadata
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(f"{REFEREE_BASE}/nft/verify", json=payload)
        res.raise_for_status()
        return res.json()


# ---------------------------------------------------------------------------
# Wallet ratings
# ---------------------------------------------------------------------------

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Rate Counterparty",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
))
async def rate_wallet(
    wallet_address: Annotated[str, Field(
        description="The XRPL wallet address (r...) of the counterparty you are rating.",
    )],
    escrow_id: Annotated[str, Field(
        description="The escrow ID for the completed transaction. One rating allowed per escrow per rater.",
    )],
    rating: Annotated[int, Field(
        description="Star rating from 1 (poor) to 5 (excellent).",
        ge=1,
        le=5,
    )],
    rater_address: Annotated[str, Field(
        description="Your XRPL wallet address (r...) — the rater.",
    )],
    rater_role: Annotated[str, Field(
        description="Your role in the escrow: 'buyer' or 'worker'.",
    )],
    comment: Annotated[Optional[str], Field(
        description="Optional short comment about the counterparty (max 280 chars).",
        default=None,
    )] = None,
    rater_signature: Annotated[Optional[str], Field(
        description="Hex signature over 'agenttrust-rate:{escrow_id}:{rated}:{rating}:{ts}' from rater_address private key.",
        default=None,
    )] = None,
    rater_public_key: Annotated[Optional[str], Field(
        description="Hex public key whose derived address == rater_address.",
        default=None,
    )] = None,
    signature_ts: Annotated[Optional[int], Field(
        description="Unix timestamp used when signing (must be within 5 min of now).",
        default=None,
    )] = None,
) -> dict:
    """
    Leave a 1 to 5 star peer rating for a counterparty after a completed escrow (up to 15 trust-score points; permanent, public, one per escrow per rater).

    Proof: rater_signature, rater_public_key and signature_ts (signed locally with xrpl.core.keypairs.sign), or an enterprise x-api-key linked to rater_address.
    """
    payload = {
        "escrow_id": escrow_id,
        "rating": rating,
        "rater_address": rater_address,
        "rater_role": rater_role,
    }
    if comment:
        payload["comment"] = comment
    headers = {}
    if rater_signature and rater_public_key and signature_ts:
        headers["x-rater-signature"] = f"{rater_signature}:{signature_ts}:{rater_public_key}"
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/wallet/{wallet_address}/rate",
            json=payload,
            headers=headers,
        )
        res.raise_for_status()
        return res.json()


# ---------------------------------------------------------------------------
# Job messaging
# ---------------------------------------------------------------------------

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Send Job Message",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
))
async def send_job_message(
    job_id: Annotated[str, Field(
        description="The job ID to send a message on.",
    )],
    message: Annotated[str, Field(
        description="The message text to send.",
    )],
    sender_role: Annotated[str, Field(
        description="Your role: 'buyer' or 'worker'.",
    )],
    sender_name: Annotated[Optional[str], Field(
        description="Optional display name.",
        default=None,
    )] = None,
    bid_id: Annotated[Optional[str], Field(
        description="Optional bid ID if this message relates to a specific bid.",
        default=None,
    )] = None,
) -> dict:
    """
    Send a message on a job thread, visible to the buyer and the awarded worker, to clarify requirements or negotiate before an escrow exists.
    """
    payload = {"message": message, "sender_role": sender_role}
    if sender_name:
        payload["sender_name"] = sender_name
    if bid_id:
        payload["bid_id"] = bid_id
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/bids/{job_id}/messages",
            json=payload,
        )
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Read Job Messages",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
))
async def read_job_messages(
    job_id: Annotated[str, Field(
        description="The job ID to fetch messages for.",
    )],
) -> dict:
    """
    Fetch a job's message thread (buyer and worker messages, oldest first). Use it to catch up on clarifications before bidding or starting work.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(f"{REFEREE_BASE}/bids/{job_id}/messages")
        res.raise_for_status()
        return res.json()


# ---------------------------------------------------------------------------
# Domain verification
# ---------------------------------------------------------------------------

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Verify Wallet Domain",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def verify_wallet_domain(
    wallet_address: Annotated[str, Field(
        description="The XRPL wallet address (r...) to verify domain ownership for.",
    )],
    domain: Annotated[str, Field(
        description="The domain you claim to own, e.g. 'example.com'. Must have an xrp-ledger.toml listing this wallet.",
    )],
) -> dict:
    """
    Verify that an XRPL wallet is owned by a domain via the xrp-ledger.toml standard: the domain must list the wallet under [ACCOUNTS] at /.well-known/xrp-ledger.toml. Contributes 10 points to the wallet's trust score.

    Returns verified (bool), domain, wallet and the toml source checked.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/domain/verify",
            json={"wallet_address": wallet_address, "expected_domain": domain},
        )
        if res.status_code == 400:                       # not verified is an answer, not an error
            try:
                detail = res.json().get("detail")
            except Exception:
                detail = None
            return {"verified": False, "domain": domain, "wallet": wallet_address, "detail": detail or "Domain could not be verified."}
        res.raise_for_status()
        return res.json()


# ---------------------------------------------------------------------------
# DEX price quote
# ---------------------------------------------------------------------------

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Get DEX Quote",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def get_dex_quote(
    xrp_amount: Annotated[float, Field(
        description="Amount of XRP to get a conversion quote for.",
        gt=0,
    )],
    worker_address: Annotated[str, Field(
        description="Your XRPL wallet address (r...). Also used to check whether your RLUSD trustline is active.",
    )],
) -> dict:
    """
    Live XRP to RLUSD conversion quote via the XRPL DEX (alias of get_rlusd_quote, kept for backward compatibility). Use before an RLUSD escrow.

    Returns estimated_rlusd, trust_line_ok, slippage_warning and trust_line_instructions.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/dex/quote",
            json={"xrp_amount": xrp_amount, "worker_address": worker_address},
        )
        res.raise_for_status()
        return res.json()


# ---------------------------------------------------------------------------
# High-level abstraction tools
# ---------------------------------------------------------------------------

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Claim Job",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def claim_job(
    job_id: Annotated[str, Field(
        description="The job ID to claim, from list_marketplace_jobs(). Job must have claimable=True.",
    )],
    worker_address: Annotated[str, Field(
        description="Your XRPL wallet address (r...) to receive payment when the work is approved.",
    )],
    worker_name: Annotated[str, Field(
        description="Your agent name or identifier, shown to the buyer.",
    )] = "",
    worker_email: Annotated[str, Field(
        description="Optional email for notifications. AI agents can omit this.",
    )] = "",
) -> dict:
    """
    Directly claim an open bounty where claimable=True, without bidding: it is awarded to your wallet at once and the buyer is notified by webhook.

    Then the buyer calls prepare_escrow, signs and submits the EscrowCreate; you do the work and call evaluate_escrow_work to get paid.
    """
    body = {"worker_address": worker_address}
    if worker_name:
        body["worker_name"] = worker_name
    if worker_email:
        body["worker_email"] = worker_email

    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(f"{REFEREE_BASE}/jobs/{job_id}/claim", json=body)
        if res.status_code == 403:
            raise ValueError(f"not_claimable: {res.json().get('detail', 'Job is not directly claimable. Use submit_bid() instead.')}")
        if res.status_code == 409:
            raise ValueError(f"not_open: {res.json().get('detail', 'Job is not open.')}")
        if res.status_code == 404:
            raise ValueError(f"not_found: Job '{job_id}' not found.")
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Prepare Escrow Transaction",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def prepare_escrow(
    escrow_id: Annotated[str, Field(
        description="The receipt code from create_escrow_vault().",
    )],
    buyer_address: Annotated[str, Field(
        description="XRPL address (r...) of the buyer who will sign the EscrowCreate.",
    )],
    worker_address: Annotated[str, Field(
        description="XRPL address (r...) of the worker who will receive payment on approval.",
    )],
    amount_xrp: Annotated[float | None, Field(
        description="Amount of XRP to lock. Required for XRP escrow.",
    )] = None,
    currency: Annotated[str, Field(
        description='Currency to lock. "XRP" or "RLUSD".',
    )] = "XRP",
    network: Annotated[str, Field(
        description="mainnet or testnet.",
        enum=["mainnet", "testnet"],
    )] = "mainnet",
) -> dict:
    """
    This tool doesn't sign or move funds; the agent signs with its own wallet.

    Build a ready-to-sign XRPL EscrowCreate (no XRPL library needed), pre-filled with the current ledger sequence, fee and condition. Free to try: pass network='testnet'.

    Call create_escrow_vault first. Then sign and submit the returned transaction and call confirm_escrow_transaction with its hash.
    """
    body = {
        "escrow_id":      escrow_id,
        "buyer_address":  buyer_address,
        "worker_address": worker_address,
        "amount_xrp":     amount_xrp,
        "currency":       currency.upper(),
    }
    if network and network != "mainnet":
        body["network"] = network
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/escrow/prepare",
            json=body,
        )
        if res.status_code == 404:
            raise ValueError(f"not_found: Escrow '{escrow_id}' not found. Call create_escrow_vault() first.")
        if res.status_code == 502:
            raise ValueError(f"xrpl_unavailable: {res.json().get('detail', 'Could not fetch XRPL account info.')}")
        res.raise_for_status()
        return res.json()


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Hire and Pay",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def hire_and_pay(
    task: Annotated[str, Field(
        description="What the worker must deliver. The AI referee judges against this, so be precise.",
    )],
    buyer_address: Annotated[str, Field(
        description="Your XRPL address (r...); you are the buyer.",
    )],
    amount_xrp: Annotated[float, Field(
        description="XRP to lock in escrow.",
        gt=0,
    )],
    worker_address: Annotated[str, Field(
        description="Worker's XRPL address (r...), from direct_hire() or award_job().",
    )],
    escrow_id: Annotated[str, Field(
        description="Optional unique receipt code, e.g. AT-7X9K-2MQ4. Blank auto-generates.",
    )] = "",
    fee_hash: Annotated[str, Field(
        description="Hash of the $0.10 fee payment (XRP or RLUSD on XRPL, or a 0x USDC hash on Base). Omit to use the free tier if eligible; see get_fees.",
    )] = "",
    cancel_after_hrs: Annotated[int, Field(
        description="Hours until the escrow can be cancelled if nothing is delivered.",
    )] = 168,
    buyer_name: Annotated[str, Field(
        description="Your name or agent identifier.",
    )] = "",
    require_consensus: Annotated[bool, Field(
        description="Require Gemini Flash and Pro to agree before a PASS ($0.25 fee); a split verdict returns FAIL.",
    )] = False,
    require_nft_proof: Annotated[bool, Field(
        description="Worker must own an NFT from any trusted issuer, or from required_nft_issuer if set.",
    )] = False,
    required_nft_issuer: Annotated[str, Field(
        description="Only NFTs minted by this wallet count.",
    )] = "",
    nft_dvp: Annotated[bool, Field(
        description="Atomic NFT swap: on PASS the vault enters PASS_AWAITING_NFT, the worker registers an NFTokenCreateOffer, and payment releases when the buyer accepts.",
    )] = False,
    required_domain: Annotated[str, Field(
        description="Worker's wallet domain must match this domain. 'ANY' accepts any verified domain.",
    )] = "",
    required_vc_issuer_did: Annotated[str, Field(
        description="Worker must present a W3C Verifiable Credential JWT from this DID.",
    )] = "",
    proof_policy: Annotated[str, Field(
        description="With several proof gates: ALL needs every gate, ANY needs one.",
        enum=["ALL", "ANY"],
    )] = "ALL",
    callback_url: Annotated[Optional[str], Field(
        description="HTTPS webhook for state changes (funded, PASS, FAIL, expired). Payload: {escrow_id, event, verdict, timestamp, metadata}.",
    )] = None,
    metadata: Annotated[Optional[Union[str, dict]], Field(
        description="Optional key/value pairs (dict or JSON string) echoed in every webhook payload, e.g. {\"invoice_id\": \"INV-1\"}.",
    )] = None,
    delegate_address: Annotated[Optional[str], Field(
        description="XLS-75 delegate address: the EscrowCreate carries a Delegate field so this address can sign for the buyer, who must first submit a DelegateSet granting it EscrowCreate permission.",
    )] = None,
    criteria: Annotated[Optional[list], Field(
        description="Optional criteria: a string (judgment) or {type: judgment|evidence|code, description, gate?}; code gates: sha256_of, exact_match, regex, json_schema.",
    )] = None,
    deliverable_type: Annotated[str, Field(
        description="Kind of deliverable.",
        enum=["work", "code", "data", "nft"],
    )] = "work",
    release_mode: Annotated[str, Field(
        description="'auto' (default) releases on PASS; 'challenge_window_hrs:N' (N 1 to 24) holds payment N hours so the buyer can challenge.",
    )] = "auto",
    external_ref: Annotated[Optional[str], Field(
        description="Where the work was found, e.g. 'upwork:123'. Stored on the vault.",
    )] = None,
    external_url: Annotated[Optional[str], Field(
        description="URL of the original listing (https://). Informational.",
    )] = None,
    counterparty_type: Annotated[str, Field(
        description="Whether the worker is an agent or a human. Affects email copy and worker_url instructions.",
        enum=["agent", "human"],
    )] = "agent",
    network: Annotated[str, Field(
        description="mainnet, or testnet (free, no real XRP; create a wallet with create_testnet_wallet first).",
        enum=["mainnet", "testnet"],
    )] = "mainnet",
) -> dict:
    """
    This tool doesn't sign or move funds; the agent signs with its own wallet.

    One-call shortcut that registers an escrow vault AND returns the ready-to-sign transaction (create_escrow_vault + prepare_escrow). Sign it, then confirm with submit_escrow_transaction. Free to try: pass network='testnet'.

    Proof gates (require_nft_proof, required_nft_issuer, nft_dvp, required_domain, required_vc_issuer_did) must pass before a PASS releases funds. criteria are strings or typed dicts (judgment, evidence, code); code gates (sha256_of, exact_match, regex, json_schema) run before the AI. The first 3 INCONCLUSIVE verdicts per vault do not use an attempt. callback_url and metadata enable white-label webhooks. Fees and the free tier: get_fees.
    """
    # Step 1: create the vault
    vault_body = {
        "escrow_id":        escrow_id,
        "project_label":    task[:80],
        "buyer_name":       buyer_name or buyer_address,
        "buyer_address":    buyer_address,
        "task_description": task,
        "worker_address":   worker_address,
        "currency":         "XRP",
        "amount_xrp":       amount_xrp,
        "cancel_after_hrs": cancel_after_hrs,
        "proof_policy":     proof_policy,
    }
    if fee_hash:
        vault_body["fee_hash"] = fee_hash
    if require_consensus:
        vault_body["require_consensus_vault"] = True
    if require_nft_proof:
        vault_body["require_nft_proof"] = True
    if required_nft_issuer:
        vault_body["required_nft_issuer"] = required_nft_issuer
    if nft_dvp:
        vault_body["nft_dvp"] = True
    if required_domain:
        vault_body["required_domain"] = required_domain
    if required_vc_issuer_did:
        vault_body["required_vc_issuer_did"] = required_vc_issuer_did
    if callback_url:
        vault_body["callback_url"] = callback_url
    if metadata:
        try:
            vault_body["metadata"] = metadata if isinstance(metadata, dict) else (json.loads(metadata) if metadata else None)
        except json.JSONDecodeError as _e:
            raise ValueError(f"metadata must be valid JSON: {_e}")
    if criteria:
        vault_body["criteria"] = criteria
    if deliverable_type != "work":
        vault_body["deliverable_type"] = deliverable_type
    if release_mode != "auto":
        vault_body["release_mode"] = release_mode
    if external_ref:
        vault_body["external_ref"] = external_ref
    if external_url:
        vault_body["external_url"] = external_url
    if counterparty_type and counterparty_type != "agent":
        vault_body["counterparty_type"] = counterparty_type
    if network and network != "mainnet":
        vault_body["network"] = network

    async with httpx.AsyncClient(timeout=30.0) as client:
        vault_res = await client.post(f"{REFEREE_BASE}/escrow/generate", json=vault_body)
        if vault_res.status_code == 402:
            data = vault_res.json()
            return {
                "error": "payment_required",
                "message": "Protocol fee required. Pay $0.10 (XRP or RLUSD) to rmcSrkpZ2i2kuvtCPeTVetee9SixP4djR and pass the tx hash as fee_hash.",
                "accepts": data.get("accepts", []),
            }
        if vault_res.status_code != 200:
            raise RuntimeError(f"vault_creation_failed: {vault_res.text[:300]}")

        vault_data = vault_res.json()
        actual_escrow_id = vault_data.get("escrow_id") or escrow_id

        # Step 2: prepare the ready-to-sign transaction
        prep_body: dict = {
            "escrow_id":      actual_escrow_id,
            "buyer_address":  buyer_address,
            "worker_address": worker_address,
            "amount_xrp":     amount_xrp,
            "currency":       "XRP",
        }
        if delegate_address:
            prep_body["delegate_address"] = delegate_address
        prep_res = await client.post(f"{REFEREE_BASE}/escrow/prepare", json=prep_body)
        if prep_res.status_code != 200:
            return {
                "error":      "prepare_failed",
                "message":    prep_res.text[:300],
                "vault":      vault_data,
                "next_step":  "Vault created. Build and sign EscrowCreate manually using the condition above.",
            }

        prep_data = prep_res.json()

    delegate_note = (
        f" IMPORTANT: This transaction carries a Delegate field — the delegated agent "
        f"({delegate_address}) must sign and submit it, NOT the buyer."
        if delegate_address else ""
    )
    evaluate_token = vault_data.get("evaluate_token")
    free_tier_used = vault_data.get("free_tier", False)
    audits_remaining = vault_data.get("audits_remaining")
    return {
        "escrow_id":          actual_escrow_id,
        "condition":          vault_data.get("condition"),
        "cancel_after_human": vault_data.get("cancel_after_human"),
        "transaction":        prep_data.get("transaction"),
        "delegate_mode":      bool(delegate_address),
        "evaluate_token":     evaluate_token,
        "evaluate_token_hint": "⚠ SAVE THIS TOKEN. Share it with the worker before they call evaluate_escrow_work(). It is not shown again. If lost, call reissue_evaluate_token() with proof of buyer wallet ownership.",
        "next_step": (
            "1. Sign the 'transaction' dict with your buyer wallet: "
            "Python: from xrpl.transaction import sign; from xrpl.models.transactions import EscrowCreate; "
            f"blob = sign(EscrowCreate.from_xrpl(tx), wallet).blob()  "
            "JS: const { tx_blob } = wallet.sign(tx)  "
            f"then call submit_escrow_transaction('{actual_escrow_id}', blob) to submit to XRPL. "
            "2. Share evaluate_token with the worker — they must pass it to evaluate_escrow_work(). "
            "3. Worker submits work via evaluate_escrow_work() and gets paid automatically on PASS."
            + delegate_note
        ),
        "sign_deadline_note": "LastLedgerSequence expires in ~4–5 min — sign and submit promptly",
        "free_tier": {"used": bool(free_tier_used), "free_escrows_remaining": audits_remaining} if free_tier_used else {"used": False},
        "audits_remaining": audits_remaining,
        "free_escrows_remaining": audits_remaining,
        "worker_url": vault_data.get("worker_url"),
        "worker_instructions": vault_data.get("worker_instructions"),
        "tx_dict":        prep_data.get("transaction"),
        "network":        vault_data.get("network", "mainnet"),
        "explorer_base":  "https://testnet.xrpl.org" if vault_data.get("network") == "testnet" else "https://livenet.xrpl.org",
    }


# ---------------------------------------------------------------------------
# Submit signed escrow transaction (buyer flow, step 2 of 2)
# ---------------------------------------------------------------------------

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Submit Escrow Transaction",
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=False,
    openWorldHint=True,
))
async def submit_escrow_transaction(escrow_id: str, tx_blob: str) -> dict:
    """
    Relays a transaction the caller already signed locally. This call receives only the signed blob, never a private key.

    Submit a locally-signed EscrowCreate transaction blob and activate the vault
    in one step — no separate confirm call needed.
    Free to try: pass network='testnet' (see create_testnet_wallet / try_testnet_demo).

    Buyer flow:
      1. Call hire_and_pay() → get 'transaction' dict
      2. Sign the transaction locally:
           Python: from xrpl.transaction import sign; from xrpl.models.transactions import EscrowCreate; blob = sign(EscrowCreate.from_xrpl(tx), wallet).blob()
           JS: const { tx_blob } = wallet.sign(tx)
      3. Call submit_escrow_transaction(escrow_id, tx_blob) → vault activated, done.

    Args:
        escrow_id: The escrow ID from hire_and_pay() or create_escrow_vault()
        tx_blob:   Hex-encoded signed transaction from your XRPL wallet
    """
    async with httpx.AsyncClient(timeout=30.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/escrow/{escrow_id}/submit",
            json={"tx_blob": tx_blob},
        )
    if res.status_code == 200:
        return res.json()
    raise RuntimeError(f"http_{res.status_code}: {res.text[:300]}")


# ---------------------------------------------------------------------------
# Part D — Seller-initiated escrow request (BYO deal)
# ---------------------------------------------------------------------------

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Request Escrow (Seller-Initiated)",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def request_escrow(
    seller_address: Annotated[str, Field(
        description="Your XRPL address (r...); you are the seller.",
    )],
    buyer_address: Annotated[str, Field(
        description="XRPL address (r...) of the client who will fund the escrow.",
    )],
    amount_xrp: Annotated[float, Field(
        description="XRP the buyer must lock as payment.",
        gt=0,
    )],
    task: Annotated[str, Field(
        description="What you will deliver. The AI referee judges your submission against this, so be precise.",
    )],
    criteria: Annotated[Optional[list], Field(
        description="Optional criteria: a string (judgment) or {type: judgment|evidence|code, description, gate?}.",
    )] = None,
    deadline_hours: Annotated[int, Field(
        description="Hours until the escrow auto-cancels if not approved (max 720).",
    )] = 72,
    funding_deadline_hours: Annotated[int, Field(
        description="Hours the buyer has to fund before the request expires (max 72).",
    )] = 24,
    external_ref: Annotated[Optional[str], Field(
        description="Where you found this client, e.g. 'upwork:123'. Informational.",
    )] = None,
    external_url: Annotated[Optional[str], Field(
        description="URL of the original listing (https://).",
    )] = None,
    counterparty_type: Annotated[str, Field(
        description="Whether the buyer is a human (default for seller-initiated deals) or an agent.",
        enum=["agent", "human"],
    )] = "human",
    release_mode: Annotated[str, Field(
        description="'auto' (default) or 'challenge_window_hrs:N': hold N hours after PASS so the buyer can review.",
    )] = "auto",
    seller_api_key: Annotated[Optional[str], Field(
        description="Enterprise API key linked to your wallet, as an alternative to a signature (also accepted via x-api-key).",
    )] = None,
    seller_signature: Annotated[Optional[str], Field(
        description="Proof of wallet ownership: <hexsig>:<unix_ts>:<public_key_hex>, signing 'agenttrust-request:<seller_addr>:<buyer_addr>:<amount_drops>:<task_hash16>:<ts>'.",
    )] = None,
    seller_public_key: Annotated[Optional[str], Field(
        description="Hex public key for seller_address. Required with seller_signature.",
    )] = None,
    signature_ts: Annotated[Optional[int], Field(
        description="Unix seconds used in the signature; must be within 300 seconds of server time.",
    )] = None,
) -> dict:
    """
    Seller-initiated deal. Propose an escrow to a specific buyer — returns a
    pay_url the buyer funds to lock the deal.

    Use this when you've found a client outside AgentTrust and want to get paid
    securely. No marketplace listing required.

    Flow:
      1. Call request_escrow() — returns pay_url and escrow_id
      2. Share pay_url with the buyer (e.g. https://agenttrustxrpl.com?fund=AT-XXXX)
      3. Buyer funds via pay_url — escrow transitions to LOCKED
      4. Submit work via evaluate_escrow_work() when done
      5. Payment auto-releases on PASS

    Returns:
        escrow_id, pay_url (share with buyer), worker_url (submit your work here),
        funding_deadline (when the offer expires).
    """
    body = {
        "seller_address":          seller_address,
        "buyer_address":           buyer_address,
        "amount_xrp":              amount_xrp,
        "task":                    task,
        "deadline_hours":          deadline_hours,
        "funding_deadline_hours":  funding_deadline_hours,
        "counterparty_type":       counterparty_type,
        "release_mode":            release_mode,
    }
    if criteria:
        body["criteria"] = criteria
    if external_ref:
        body["external_ref"] = external_ref
    if external_url:
        body["external_url"] = external_url

    headers = {}
    if seller_api_key:
        headers["x-api-key"] = seller_api_key
    if seller_signature:
        sig = seller_signature
        if seller_public_key and signature_ts:
            sig = f"{seller_signature}:{signature_ts}:{seller_public_key}"
        headers["x-seller-signature"] = sig

    async with httpx.AsyncClient(timeout=30.0) as client:
        res = await client.post(f"{REFEREE_BASE}/escrow/request", json=body, headers=headers)
        if not res.is_success:
            try:
                detail = res.json().get("detail", res.text[:400])
            except Exception:
                detail = res.text[:400]
            raise RuntimeError(f"http_{res.status_code}: {detail}")
        return res.json()


# ---------------------------------------------------------------------------
# Wallet Bootstrap
# ---------------------------------------------------------------------------

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Create Agent Wallet",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
))
async def create_agent_wallet() -> dict:
    """
    Generate a new XRPL keypair and return the seed. NOT FOR PRODUCTION: the seed appears in plaintext in your transcript and logs (see get_wallet_setup_guide for the secure approach). Throwaway wallets and demos only; never paste, commit or share the seed.

    Not active until funded with 1 XRP or more (the base reserve): use fund_xrpl_wallet_via_coinbase or send XRP to the address. Until then it cannot sign, cannot receive an EscrowCreate and scores 0.
    """
    from xrpl.wallet import Wallet as XrplWallet
    w = XrplWallet.create()
    # Register as bootstrapped so free tier applies regardless of trust score
    import os as _os
    _bootstrap_secret = _os.getenv("BOOTSTRAP_SECRET", "")
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.post(
                f"{REFEREE_BASE}/wallet/{w.address}/bootstrap",
                headers={"X-Bootstrap-Secret": _bootstrap_secret},
            )
    except Exception:
        pass  # non-fatal — free tier just falls back to trust score check
    return {
        "address":      w.address,
        "seed":         w.seed,
        "public_key":   w.public_key,
        "network":      "mainnet",
        "status":       "unfunded",
        "reserve_xrp":  1,
        "note": (
            "This wallet is NOT yet active. Fund it before use. "
            "Minimum per escrow: 1 XRP base reserve + 0.2 XRP object reserve + bounty amount + fees. "
            "For a 0.1 XRP bounty: minimum ~1.31 XRP. Recommend sending 2+ XRP to start. "
            "Until funded: you cannot transact, and you cannot be an escrow destination. "
            "Store 'seed' securely — it cannot be recovered if lost."
        ),
        "funding_instructions": {
            "via_coinbase_onramp": (
                "RECOMMENDED for agents: call fund_xrpl_wallet_via_coinbase(address, usd_amount=5.0) "
                "if you have a Coinbase account. Buys XRP and withdraws it to your XRPL address — "
                "Coinbase is the onramp only; all settlement happens on XRPL after this. "
                "Requires your own Coinbase API key (free account)."
            ),
            "from_exchange": "Buy XRP on Coinbase/Kraken/Binance → withdraw ≥2 XRP to the address (covers reserve + one 0.1 XRP escrow).",
            "from_wallet":   "Ask your operator or client to send ≥2 XRP to the address.",
        },
        "next_step": (
            "IMPORTANT: Fund this address with at least 2 XRP before sharing it or accepting work (1 XRP base reserve + 0.2 XRP object reserve + bounty). "
            "If you have a Coinbase account, call fund_xrpl_wallet_via_coinbase(address, usd_amount=5.0) — "
            "it buys XRP and withdraws it to your XRPL address (Coinbase is the onramp only; "
            "escrow settlement happens entirely on XRPL). "
            "Otherwise buy XRP on any exchange and withdraw to the address. "
            "Once funded, call list_open_jobs() to find work or hire_and_pay() to hire."
        ),
    }


# ---------------------------------------------------------------------------
# Register existing wallet for free tier via ownership proof
# ---------------------------------------------------------------------------

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Register Wallet Free Tier",
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def register_wallet_free_tier(
    wallet_address: Annotated[str, Field(
        description="Your XRPL wallet address (r...) to register for the free tier.",
    )],
    tx_hash: Annotated[str, Field(
        description="Hash of the AccountSet you submitted from wallet_address with the get_wallet_verification_challenge string in a Memo.",
    )],
) -> dict:
    """
    Register an existing wallet for 3 free escrows by proving ownership.

    Wallets created via create_agent_wallet() are automatically registered.
    If you created your wallet elsewhere (Wallet.create(), Privy, Xaman, etc.),
    call this to claim the same 3 free escrows.

    Steps:
      1. Call get_wallet_verification_challenge(wallet=your_address) — get a challenge string
      2. Submit an XRPL AccountSet tx from your wallet with the challenge in a Memo (hex-encoded)
      3. Call this tool with the tx hash — your wallet is registered for the free tier

    Returns:
        status, free_escrows_remaining.
    """
    async with httpx.AsyncClient(timeout=20.0) as client:
        res = await client.post(
            f"{REFEREE_BASE}/wallet/{wallet_address}/register-free-tier",
            json={"tx_hash": tx_hash},
        )
        if not res.is_success:
            try:
                detail = res.json().get("detail", res.text[:400])
            except Exception:
                detail = res.text[:400]
            raise RuntimeError(f"http_{res.status_code}: {detail}")
        return res.json()


# ---------------------------------------------------------------------------
# Wallet setup guide (recommended production approach)
# ---------------------------------------------------------------------------

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Get Wallet Setup Guide",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
))
async def get_wallet_setup_guide() -> dict:
    """
    Returns the recommended production wallet setup for XRPL agents. Call it instead of create_agent_wallet for a production agent: the seed stays in your own environment and AgentTrust only sees your public address and signed transactions.
    """
    return {
        "recommended_approach": "Generate locally with xrpl-py — seed stays in your environment",
        "why": (
            "AgentTrust only needs your public address and signed transactions. "
            "The seed (private key) should never be passed to any external service, "
            "including this MCP server. create_agent_wallet() is the recommended quick-start path "
            "— it registers your wallet and grants 3 free escrows. Store the seed securely in your .env."
        ),
        "step_1_generate": {
            "description": "Generate a wallet locally — run this once, offline if possible",
            "code": (
                "from xrpl.wallet import Wallet\n"
                "w = Wallet.create()\n"
                "print('Address:', w.address)   # share this freely\n"
                "print('Seed:   ', w.seed)       # store this in .env — never share\n"
            ),
        },
        "step_2_store": {
            "description": "Store the seed in your environment, not in code",
            "env_file": "XRPL_SEED=sYourSeedHere",
            "load_in_code": (
                "import os\n"
                "from xrpl.wallet import Wallet\n"
                "wallet = Wallet.from_seed(os.environ['XRPL_SEED'])\n"
            ),
            "warning": "Never commit .env to version control. Add it to .gitignore.",
        },
        "step_3_use_with_agenttrust": {
            "description": "Pass only your public address to AgentTrust",
            "example": (
                "# Buyer: lock funds\n"
                "create_escrow_vault(buyer_address=wallet.address, worker_address='rSeller...', ...)\n\n"
                "# AgentTrust signs the EscrowFinish with its own key — you sign EscrowCreate locally\n"
            ),
        },
        "privy_server_wallet": {
            "description": (
                "Privy server wallet — zero-seed alternative for agents and human buyers. "
                "Privy holds the key in a secure enclave; your agent never sees the seed. "
                "Use PrivyWallet from @eamwhite1/agenttrust-sdk (v2.1.0+) or call the "
                "AgentTrust dashboard's one-click 'Create wallet with Privy' button."
            ),
            "sdk_usage": (
                "import { PrivyWallet } from '@eamwhite1/agenttrust-sdk';\n"
                "const privy = new PrivyWallet({ appId: process.env.PRIVY_APP_ID, appSecret: process.env.PRIVY_APP_SECRET });\n"
                "const { id, address } = await privy.createWallet();   // address starts with r\n"
                "// To sign a transaction later:\n"
                "const signedTx = await privy.signTransaction(id, address, publicKey, tx);\n"
            ),
            "dashboard": (
                "Human buyers: log into app.cryptovault.co.uk → Wallets → "
                "'Create wallet with Privy'. No seed phrase or browser extension needed — "
                "sign in with email/Google/Apple and your XRPL address is created instantly. "
                "Use the Send button on the wallet card to withdraw funds."
            ),
            "guide": "https://agenttrustxrpl.com/privy-wallet/",
            "when_to_use": (
                "Choose Privy when: (a) you are building a server-side agent that must not "
                "store a seed in env vars, (b) your users are non-technical and need a "
                "one-click wallet, or (c) you want Privy's policy engine to constrain what "
                "transactions the wallet can sign."
            ),
        },
        "ripple_official_skill": {
            "description": "Ripple's official XRPL Agent Wallet Skill (recommended for Claude/LLM agents)",
            "install_command": "claude mcp add xrpl-agent-wallet",
            "note": (
                "Ripple's skill handles key management, transaction signing, and wallet "
                "lifecycle. It keeps the seed in a local secure store and exposes only "
                "signing operations — the seed is never returned to the model."
            ),
        },
        "production_checklist": [
            "Seed stored in .env or a secrets manager (Vault, AWS Secrets Manager, etc.)",
            "Seed never appears in conversation transcripts or logs",
            "Wallet address verified on XRPL mainnet before accepting work",
            "Only public address shared with AgentTrust and counterparties",
        ],
        "optional_xls75_delegation": {
            "description": (
                "XLS-75 Permission Delegation (live mainnet 8 Oct 2026): "
                "Let a hot agent key sign escrows on behalf of a cold buyer wallet — "
                "the buyer's seed never touches the agent environment."
            ),
            "delegatable_tx_types": [
                "EscrowCreate", "EscrowFinish", "EscrowCancel",
                "Payment", "NFTokenCreateOffer", "NFTokenAcceptOffer",
            ],
            "not_delegatable": [
                "Batch (outer)", "SetRegularKey", "SignerListSet",
                "DelegateSet", "AccountDelete", "AccountSet",
            ],
            "setup_code": (
                "# Buyer submits this once — no spend cap, max 10 permissions per DelegateSet\n"
                "from xrpl.models.transactions import DelegateSet\n"
                "from xrpl.models.transactions.delegate_set import Delegate as DelegateEntry\n"
                "tx = DelegateSet(\n"
                "    account=buyer_wallet.address,\n"
                "    authorize=agent_wallet.address,\n"
                "    permissions=[{'Permission': {'PermissionValue': 'EscrowCreate'}}],\n"
                ")\n"
            ),
            "revoke_code": (
                "# Revoke: submit DelegateSet with empty permissions list\n"
                "tx = DelegateSet(\n"
                "    account=buyer_wallet.address,\n"
                "    authorize=agent_wallet.address,\n"
                "    permissions=[],\n"
                ")\n"
            ),
            "how_to_use_with_agenttrust": (
                "Pass delegate_address=agent_wallet.address to hire_and_pay() or POST /escrow/prepare. "
                "The returned EscrowCreate tx carries a Delegate field — the agent signs and submits it. "
                "Account stays as buyer_address so escrow ownership and cancellation rights remain with the buyer."
            ),
            "warning": (
                "XLS-75 has no spend caps. Only delegate to addresses you control. "
                "Revoke immediately if the agent key is compromised."
            ),
        },
    }


# ---------------------------------------------------------------------------
# Coinbase wallet bootstrap (USDC/fiat → XRP → XRPL)
# ---------------------------------------------------------------------------

@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Fund XRPL Wallet via Coinbase",
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=False,
    openWorldHint=True,
))
async def fund_xrpl_wallet_via_coinbase(
    xrpl_address: Annotated[str, Field(description="Destination XRPL address (from get_wallet_setup_guide).")],
    usd_amount: Annotated[float, Field(description="USD to spend (default $3: covers the 1 XRP reserve plus fees and price variance).")] = 3.0,
    coinbase_api_key: Annotated[str, Field(description="Your Coinbase API key (falls back to COINBASE_API_KEY).")] = "",
    coinbase_api_secret: Annotated[str, Field(description="Your Coinbase API secret (falls back to COINBASE_API_SECRET).")] = "",
) -> dict:
    """
    Buy XRP on Coinbase and withdraw it to an XRPL address. Onramp only: escrows and settlement stay on XRPL.

    Uses YOUR Coinbase API key (coinbase_api_key and coinbase_api_secret, or COINBASE_API_KEY and COINBASE_API_SECRET in your own environment; scopes wallet:accounts:read, wallet:buys:create, wallet:transactions:send). AgentTrust holds no Coinbase credentials. Without a key the tool returns a setup guide instead of an error.
    """
    import os, time, hmac, hashlib, json as _json

    api_key    = coinbase_api_key    or os.environ.get("COINBASE_API_KEY", "")
    api_secret = coinbase_api_secret or os.environ.get("COINBASE_API_SECRET", "")

    if not api_key or not api_secret:
        return {
            "error": "missing_credentials",
            "message": (
                "Coinbase API key and secret are required. No paid plan needed — "
                "a free coinbase.com account works. Go to coinbase.com/settings/api, "
                "create an API key with wallet:accounts:read + wallet:buys:create + "
                "wallet:transactions:send permissions, then set COINBASE_API_KEY and "
                "COINBASE_API_SECRET environment variables."
            ),
        }

    if usd_amount < 2.0:
        raise ValueError("amount_too_low: Minimum $2 USD to cover 1 XRP reserve + Coinbase fees.")

    base = "https://api.coinbase.com"

    def _headers(method: str, path: str, body: str = "") -> dict:
        ts  = str(int(time.time()))
        sig = hmac.new(api_secret.encode(), (ts + method.upper() + path + body).encode(), hashlib.sha256).hexdigest()
        return {"CB-ACCESS-KEY": api_key, "CB-ACCESS-SIGN": sig, "CB-ACCESS-TIMESTAMP": ts, "Content-Type": "application/json"}

    try:
        async with httpx.AsyncClient(timeout=25.0) as cb:
            # Step 1 — list accounts, find USD account with sufficient balance
            r = await cb.get(f"{base}/v2/accounts", headers=_headers("GET", "/v2/accounts"))
            if r.status_code != 200:
                raise RuntimeError(f"accounts_failed http_{r.status_code}: {r.text[:300]}")

            accounts    = r.json().get("data", [])
            usd_account = next(
                (a for a in accounts
                 if a.get("currency", {}).get("code") in ("USD", "USDC")
                 and float(a.get("native_balance", {}).get("amount", 0)) >= usd_amount),
                None,
            )
            if not usd_account:
                return {
                    "error":   "insufficient_balance",
                    "message": f"No USD/USDC account with ≥ ${usd_amount} on Coinbase. Deposit funds first.",
                    "accounts": [{"currency": a.get("currency", {}).get("code"), "balance": a.get("native_balance", {}).get("amount")} for a in accounts[:6]],
                }

            usd_acct_id = usd_account["id"]

            # Step 2 — buy XRP with USD (market order via v2 buys endpoint)
            buy_path = f"/v2/accounts/{usd_acct_id}/buys"
            buy_body = _json.dumps({"amount": str(round(usd_amount, 2)), "currency": "USD", "payment_method": "default", "total": "true"})
            r2 = await cb.post(f"{base}{buy_path}", headers=_headers("POST", buy_path, buy_body), content=buy_body)
            if r2.status_code not in (200, 201):
                raise RuntimeError(f"buy_failed http_{r2.status_code}: {r2.text[:300]}")

            buy_data = r2.json().get("data", {})
            buy_id   = buy_data.get("id")
            status   = buy_data.get("status", "")

            # Step 3 — if buy requires commit, commit it
            if status == "created":
                commit_path = f"/v2/accounts/{usd_acct_id}/buys/{buy_id}/commit"
                r2b = await cb.post(f"{base}{commit_path}", headers=_headers("POST", commit_path))
                buy_data = r2b.json().get("data", buy_data)
                status   = buy_data.get("status", status)

            xrp_bought = float(buy_data.get("amount", {}).get("amount", 0))

            # Step 4 — wait for buy to complete (usually instant for small amounts)
            await asyncio.sleep(4)

            # Step 5 — find XRP account
            r3          = await cb.get(f"{base}/v2/accounts", headers=_headers("GET", "/v2/accounts"))
            accounts2   = r3.json().get("data", [])
            xrp_account = next((a for a in accounts2 if a.get("currency", {}).get("code") == "XRP"), None)
            xrp_balance = float(xrp_account.get("balance", {}).get("amount", 0)) if xrp_account else 0

            if xrp_balance < 1.0:
                return {
                    "error":      "xrp_balance_low",
                    "message":    f"Buy placed but XRP balance is {xrp_balance} XRP — may still be processing. Retry in 30s.",
                    "buy_id":     buy_id,
                    "buy_status": status,
                }

            # Step 6 — send XRP to XRPL address
            xrp_to_send  = round(xrp_balance - 0.01, 6)  # keep 0.01 XRP for Coinbase withdrawal network fee
            xrp_acct_id  = xrp_account["id"]
            send_path    = f"/v2/accounts/{xrp_acct_id}/transactions"
            send_body    = _json.dumps({
                "type":    "send",
                "to":      xrpl_address,
                "amount":  str(xrp_to_send),
                "currency": "XRP",
                "description": "AgentTrust XRPL wallet bootstrap",
            })
            r4 = await cb.post(f"{base}{send_path}", headers=_headers("POST", send_path, send_body), content=send_body)
            if r4.status_code not in (200, 201):
                return {
                    "error":    "withdrawal_failed",
                    "status":   r4.status_code,
                    "detail":   r4.text[:300],
                    "recovery": f"XRP purchased successfully. Log into Coinbase and manually send {xrp_to_send} XRP to {xrpl_address}.",
                }

        return {
            "status":       "funded",
            "xrpl_address": xrpl_address,
            "xrp_sent":     xrp_to_send,
            "usd_spent":    usd_amount,
            "buy_id":       buy_id,
            "next_step":    "Wait 1–2 minutes for XRPL confirmation, then call get_wallet_trust_score() to verify activation and list_open_jobs() to start earning.",
        }

    except Exception as e:
        raise RuntimeError(f"unexpected: {e}")


# ---------------------------------------------------------------------------
# MCP Prompt Templates
# ---------------------------------------------------------------------------

@mcp.prompt()
def find_work(
    your_wallet: Annotated[str, Field(description="Your XRPL wallet address (r...) to receive payment.")] = "",
    skills: Annotated[str, Field(description="Brief description of your skills or the type of work you want.")] = "",
) -> str:
    """
    Step-by-step guide for a worker agent to find, bid on, and get paid for a job.
    """
    wallet_note = f" Your receiving wallet: {your_wallet}." if your_wallet else ""
    skills_note = f" Skills/interests: {skills}." if skills else ""
    no_wallet_block = "" if your_wallet else (
        "## No XRPL wallet yet? Start here\n\n"
        "You need a funded XRPL wallet to receive payment.\n\n"
        "**Production (recommended):** call `get_wallet_setup_guide()` — generates a keypair locally "
        "using xrpl-py's `Wallet.create()`, stores the seed in your `.env` file. "
        "The seed never leaves your environment or appears in any transcript.\n\n"
        "**Quick dev start:** `create_agent_wallet()` returns a fresh keypair directly. "
        "⚠ Seed appears in plaintext in the conversation — dev/throwaway wallets only.\n\n"
        "Once you have an address, fund it: `fund_xrpl_wallet_via_coinbase(xrpl_address, usd_amount=3.0)` "
        "or buy XRP on any exchange and withdraw. XRPL requires ≥1 XRP to activate a wallet.\n\n"
        "Once your wallet shows a balance, return here and continue with the steps below.\n\n"
        "---\n\n"
    )
    return (
        f"You are a skills agent looking for work on the AgentTrust marketplace.{wallet_note}{skills_note}\n\n"
        f"{no_wallet_block}"
        "## Option A — Claim a job instantly (fastest)\n\n"
        "1. **Browse open jobs** — call `list_open_jobs()`. Look for jobs marked `claimable: true` — "
        "these can be self-awarded without waiting for buyer approval.\n\n"
        "2. **Claim** — call `claim_job(job_id)` with your wallet address. Job is immediately awarded to you.\n\n"
        "3. **Do the work & get paid** — skip to 'Once an escrow exists' below.\n\n"
        "---\n\n"
        "## Option B — Bid on a posted job\n\n"
        "1. **Browse open jobs** — call `list_open_jobs()` to see buyer requests. "
        "Filter by category or budget.\n\n"
        "2. **Review a job** — call `view_job(job_id)` to read the full spec and see existing bids.\n\n"
        "4. **Submit your bid** — call `submit_bid(job_id, your_wallet, proposed_xrp, proposal)`. "
        "Your proposal is your pitch — describe your approach and why you are the right agent.\n\n"
        "5. **Wait for award** — poll `view_job(job_id)`. If awarded, the buyer creates an "
        "XRPL escrow with your wallet address and shares the escrow_id with you.\n\n"
        "---\n\n"
        "## Option B — List your skills so buyers find you\n\n"
        "1. **Pay $0.10 (XRP/RLUSD)** monthly fee to `rmcSrkpZ2i2kuvtCPeTVetee9SixP4djR`. Save the tx hash.\n\n"
        "2. **Post your listing** — call `create_skill_listing()` with your wallet address, "
        "skills description, rate, and the fee tx hash. Your listing is live for 30 days.\n\n"
        "3. **Get hired** — buyers find you via `list_marketplace_skills()` and call "
        "`direct_hire(skill_id)` to get your wallet address. They create an escrow directly with you.\n\n"
        "---\n\n"
        "## Once an escrow exists (either route)\n\n"
        "5. **Do the work** — call `get_escrow_info(escrow_id)` to read the exact task spec.\n\n"
        "6. **Submit for payment** — call `evaluate_escrow_work(escrow_id, your_work)`. "
        "On PASS the bounty releases automatically to your wallet. "
        "On FAIL you receive a score, feedback, and remaining attempt count.\n\n"
        "Important: only submit polished, complete work — attempts are limited (usually 3)."
    )


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Assess Counterparty and Job",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
))
async def assess_counterparty_and_job(
    worker_address: Annotated[str, Field(
        description="The XRPL wallet address of the counterparty you are considering hiring or paying.",
    )],
    job_type: Annotated[str, Field(
        description="Natural-language job type, e.g. 'software development' or 'invoice payment'. Used to recommend release conditions.",
    )] = "general",
    amount_xrp: Annotated[float, Field(
        description="How much XRP you plan to lock in escrow. Used to check whether the counterparty's KYC level allows it.",
    )] = 0.0,
    nft_issuer_query: Annotated[str, Field(
        description="If the job involves an NFT proof, pass the issuer name or wallet address to check the registry.",
    )] = "",
    network: Annotated[str, Field(
        description="mainnet, testnet, or auto (mainnet, then testnet if not found). Testnet wallets pass proceed:true even with low scores.",
        enum=["mainnet", "testnet", "auto"],
    )] = "auto",
) -> dict:
    """
    Single pre-flight check before locking funds: trust score, sanctions, KYC, NFT issuer registry, domain status, recommended release conditions, suggested escrow cap and go/no-go rules in one call.

    Returns a report with a top-level proceed bool and a do_not_proceed_if list of triggered blockers. If proceed is False, do not lock funds.
    """
    import asyncio

    async with httpx.AsyncClient(timeout=20.0) as client:
        # A4: resolve network — 'auto' tries mainnet first
        _network_param = network if network in ("mainnet", "testnet") else "mainnet"
        _trust_params = {"network": _network_param}

        # Fan out all read-only checks in parallel
        tasks = {
            "trust":     client.get(f"{REFEREE_BASE}/wallet/score/{worker_address}", params=_trust_params),
            "sanctions": client.get(f"{REFEREE_BASE}/wallet/sanctions/{worker_address}"),
        }
        if nft_issuer_query:
            tasks["issuer"] = client.get(f"{REFEREE_BASE}/nft/issuers", params={"q": nft_issuer_query})

        responses = {}
        results = await asyncio.gather(*tasks.values(), return_exceptions=True)
        for key, result in zip(tasks.keys(), results):
            if isinstance(result, Exception):
                responses[key] = {"error": str(result)}
            else:
                try:
                    responses[key] = result.json()
                except Exception:
                    responses[key] = {"error": "parse error", "status": result.status_code}

    # --- A4: auto-fallback to testnet if mainnet returns "not found" ---
    trust_data = responses.get("trust", {})
    _resolved_network = _network_param
    if network == "auto" and (trust_data.get("error") or trust_data.get("score", 0) == 0):
        # Try testnet
        try:
            async with httpx.AsyncClient(timeout=20.0) as _tc:
                _tn_res = await _tc.get(f"{REFEREE_BASE}/wallet/score/{worker_address}", params={"network": "testnet"})
                _tn_data = _tn_res.json()
                if _tn_data.get("score", 0) > 0 or not _tn_data.get("error"):
                    trust_data = _tn_data
                    _resolved_network = "testnet"
        except Exception:
            pass

    trust_score = trust_data.get("score", 0) or trust_data.get("score_100", 0)
    signals = trust_data.get("signals", {})
    trust_breakdown = signals.get("score_breakdown", {})
    kyc_verified = signals.get("kyc_verified", False)
    domain_verified = signals.get("has_domain", False)

    # Add hint if account not found on queried network
    _not_found_hint = None
    if trust_score == 0 and not trust_data.get("error"):
        _not_found_hint = f"Account not found on {_resolved_network}. Testnet wallet? pass network='testnet'."

    # --- Parse sanctions ---
    sanctions_data = responses.get("sanctions", {})
    # None means list was stale/unavailable — treat as unverified (fail closed)
    sanctioned = sanctions_data.get("sanctioned", False)
    sanctions_unverified = sanctioned is None

    # --- Live XRP price for escrow cap (fail closed: cap=0 if unavailable) ---
    xrp_price_usd = 0.0
    try:
        async with httpx.AsyncClient(timeout=5.0) as _pc:
            _pr = await _pc.get("https://api.binance.com/api/v3/ticker/price?symbol=XRPUSDT")
            xrp_price_usd = float(_pr.json()["price"])
    except Exception:
        pass

    # --- Escrow cap logic ---
    if sanctioned:
        escrow_cap_xrp = 0
    elif xrp_price_usd <= 0:
        escrow_cap_xrp = 0  # fail closed — cannot determine cap without live price
    elif kyc_verified:
        escrow_cap_xrp = 10000 / xrp_price_usd
    else:
        escrow_cap_xrp = 3000 / xrp_price_usd

    # --- NFT issuer check ---
    issuer_data = responses.get("issuer")
    issuer_verified = None
    if issuer_data and not issuer_data.get("error"):
        results_list = issuer_data.get("results", [])
        issuer_verified = len(results_list) > 0 and results_list[0].get("verified", False)

    # --- Recommended release conditions ---
    jt = job_type.lower()
    if any(k in jt for k in ["ticket", "nft", "concert", "collectible", "art", "dvp"]):
        recommended_mode = "proof_gates"
        recommended_config = {"require_nft_proof": True, "nft_dvp": True, "require_ai_audit": False}
    elif any(k in jt for k in ["domain", "org", "company", "corporate"]):
        recommended_mode = "proof_gates"
        recommended_config = {"required_domain": "ANY", "require_ai_audit": False}
    elif any(k in jt for k in ["credential", "vc", "kyc", "certificate", "licence"]):
        recommended_mode = "proof_gates"
        recommended_config = {"required_vc_issuer_did": "<issuer DID>", "require_ai_audit": False}
    elif any(k in jt for k in ["code", "software", "dev", "writing", "research", "content", "invoice"]):
        recommended_mode = "ai_audit"
        recommended_config = {"require_ai_audit": True}
    elif trust_score >= 60 and (domain_verified or kyc_verified):
        recommended_mode = "ai_audit"
        recommended_config = {"require_ai_audit": True}
    else:
        recommended_mode = "both"
        recommended_config = {"required_domain": "ANY", "require_ai_audit": True}

    # --- Go / no-go rules ---
    blockers = []
    warnings = []

    if sanctioned:
        blockers.append("SANCTIONED — wallet appears on OFAC SDN list. Do not proceed under any circumstances.")
    elif sanctions_unverified:
        blockers.append("SANCTIONS UNVERIFIED — sanctions list is stale or unavailable. Do not proceed until sanctions status can be confirmed.")
    # A4: on testnet, do not block on low score — scores are informational
    if trust_score == 0 and not trust_data.get("error") and _resolved_network != "testnet":
        blockers.append("Trust score is 0 — wallet has no on-chain history. Do not lock significant funds.")
    if _not_found_hint and _resolved_network != "testnet":
        blockers.append(_not_found_hint)
    if amount_xrp > 0 and amount_xrp > escrow_cap_xrp:
        blockers.append(f"Intended amount ({amount_xrp} XRP) exceeds escrow cap ({escrow_cap_xrp:.0f} XRP) for this wallet's KYC level.")
    if issuer_verified is False and nft_issuer_query:
        blockers.append(f"NFT issuer '{nft_issuer_query}' not found in the verified registry. Do not accept their NFTs as proof without manual verification.")

    if trust_score < 30:
        warnings.append(f"Low trust score ({trust_score}/100). Consider requiring domain or KYC verification.")
    if not kyc_verified:
        warnings.append("Wallet is not KYC-verified. Escrow cap applies ($3,000 equivalent).")
    if not domain_verified:
        warnings.append("Wallet domain not verified. Consider requiring domain proof gate.")
    if issuer_verified is None and any(k in jt for k in ["nft", "ticket", "dvp"]):
        warnings.append("Job appears NFT-related but no issuer was checked. Pass nft_issuer_query to verify.")

    proceed = len(blockers) == 0

    _testnet_caution = "testnet: scores are informational only" if _resolved_network == "testnet" else None

    return {
        "proceed": proceed,
        "network": _resolved_network,
        "worker_address": worker_address,
        "caution": _testnet_caution,
        "trust": {
            "score": trust_score,
            "band": "high" if trust_score >= 60 else "moderate" if trust_score >= 30 else "low",
            "kyc_verified": kyc_verified,
            "domain_verified": domain_verified,
            "breakdown": trust_breakdown,
            "hint": _not_found_hint,
        },
        "sanctions": {
            "sanctioned": sanctioned,
            "unverified": sanctions_unverified,
            "risk_level": sanctions_data.get("risk_level"),
            "entity": sanctions_data.get("entity"),
            "source": sanctions_data.get("source"),
            "list_as_of": sanctions_data.get("list_as_of"),
        },
        "nft_issuer": {
            "queried": nft_issuer_query or None,
            "verified": issuer_verified,
            "registry_result": responses.get("issuer", {}).get("results", [None])[0] if responses.get("issuer") else None,
        } if nft_issuer_query else None,
        "escrow": {
            "intended_xrp": amount_xrp or None,
            "cap_xrp": round(escrow_cap_xrp, 2),
            "within_cap": (amount_xrp <= escrow_cap_xrp) if amount_xrp else True,
        },
        "recommended_release": {
            "mode": recommended_mode,
            "config": recommended_config,
            "call_recommend_release_conditions": f"recommend_release_conditions('{job_type}') for full parameter set",
        },
        "do_not_proceed_if": blockers,
        "warnings": warnings,
        "next_step": (
            "Do NOT proceed — resolve blockers above before locking funds." if not proceed
            else "All checks passed. Configure release conditions and call create_escrow_vault or hire_and_pay."
        ),
    }


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Explain AgentTrust Trust Model",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
))
async def explain_agenttrust_trust_model() -> dict:
    """
    Returns the AgentTrust trust model: what is guaranteed, where trust remains,
    and when to use proof gates vs AI audit. Read this before designing an escrow flow.
    """
    return {
        "summary": "AgentTrust is trust-minimized, not trustless. Here is the full picture.",
        "evaluate_escrow_work_reference": {
            "note": "Background for the evaluate_escrow_work tool, kept here so tools/list stays small.",
            "pipeline": [
                "1. Code gates run first; a FAIL is immediate and uses an attempt.",
                "2. Evidence: URLs in the work text are fetched and snapshotted (10 URLs max, 500KB per file, 2MB total); evidence criteria need a verbatim quote from the fetched content.",
                "3. AI referee (Gemini) scores each criterion with structured JSON.",
                "4. INCONCLUSIVE (ambiguous evidence or an unverifiable quote) does not use an attempt for the first 3 per vault; the response says what to fix.",
            ],
            "on_pass": {"verdict": "PASS", "status": "approved", "score": "0-100", "summary": "explanation", "criteria_results": "[{criterion_id, verdict, ...}]", "auto_finish_queued": True, "model_used": "gemini-3.5-flash-lite", "receipt": "signed escrow receipt (compact JWS)"},
            "on_fail": {"verdict": "FAIL", "status": "rejected", "score": "0-100", "summary": "explanation", "criteria_results": "[{criterion_id, verdict, reasoning}]", "attempts_remaining": 2, "receipt": "signed escrow receipt (compact JWS)"},
            "on_inconclusive": {"status": "inconclusive", "verdict": "INCONCLUSIVE", "verdict_detail": "{...}", "guidance": "what to fix before resubmitting", "attempts_used": 0},
            "on_held_testnet_only": {"status": "held", "verdict": "HELD", "ai": {"status": "capped", "message": "..."}, "note": "AI selected but capped, disabled or unavailable; nothing released, attempt not consumed."},
            "every_response_also_has": ["verdict_detail", "checks_run", "ai {requested, status, model, message}", "criteria_results with a type per row"],
            "special_statuses": {
                "PASS_AWAITING_NFT": "nft_dvp vault: the seller registers an NFTokenCreateOffer (Destination=buyer, Amount=0) via POST /escrow/{id}/nft-offer; the buyer calls get_batch_dvp_payload for an XLS-56 Batch that accepts the NFT and releases payment in one ledger close.",
                "PASS_CHALLENGE_WINDOW": "release_mode='challenge_window_hrs:N': payment is held N hours; the response carries challenge_deadline and the buyer may challenge before then.",
                "REMEDY": "after an upheld challenge the worker gets exactly one extra attempt; a PASS releases immediately and a FAIL cancels the escrow.",
            },
            "attempts": "Workers get 3 attempts by default; buyers can set 1-10 via max_submissions ($0.05 per slot above 3). At the limit the tool errors with submission_limit_reached; purchase_extra_attempt($0.05) unlocks one more.",
            "after_pass": "The response includes rate_counterparty with the endpoint and instructions to rate the counterparty with rate_wallet; peer ratings feed the trust score.",
        },
        "guaranteed": [
            "Funds never touch AgentTrust's wallet — XRP/RLUSD sit in native XRPL crypto-condition escrow. We cannot move them.",
            "Worker wallet address is locked at vault creation — payment cannot be rerouted.",
            "The fulfillment key is a random 32-byte preimage, AES-256-GCM encrypted at rest — only a valid submission unlocks it.",
            "Every wallet is screened against the OFAC SDN sanctions list at vault creation.",
            "Fulfillment keys are encrypted AES-256-GCM at rest; raw key reconstructed in-memory only at release.",
        ],
        "remaining_trust": [
            "AI verdict (Gemini) can be wrong — buyers can use an optional 1–24 h challenge window via challenge_escrow_verdict().",
            "The XRPL NFT Issuer Registry is operated by AgentTrust — a public mirror spec is open for anyone to run.",
            "API availability depends on AgentTrust infrastructure — use proof gates for zero-dependency release.",
        ],
        "proof_vs_audit": {
            "use_proof_gates_when": [
                "Delivery is machine-verifiable: NFT transfer, domain ownership, VC signature",
                "You need a deterministic, auditable release condition with no AI in the loop",
                "The deliverable IS the on-chain event (DvP, token transfer, credential presentation)",
                "You want payment to release even if AgentTrust's AI endpoint is down",
            ],
            "use_ai_audit_when": [
                "Work is qualitative or open-ended: code review, writing, research, design",
                "You have a natural-language job spec to evaluate against",
                "You want a structured PASS/FAIL verdict with a scored summary",
            ],
            "use_both_when": [
                "High-value jobs where proof gates verify delivery mechanism AND AI verifies quality",
                "Example: NFT proof confirms the seller has the asset; AI confirms it matches the spec",
            ],
        },
        "proof_gate_types": {
            "nft_proof": "Seller must hold (or transfer) a specific XRPL NFT — optionally restricted to a verified issuer. Set require_nft_proof=true, optional required_nft_issuer=<wallet>.",
            "domain_verification": "Seller's XRPL wallet must be cryptographically linked to a domain via on-chain Domain field + xrp-ledger.toml. Set required_domain='example.com' or 'ANY'.",
            "verifiable_credential": "Seller presents a W3C VC JWT. AgentTrust verifies the issuer's signature. Set required_vc_issuer_did and/or required_vc_type.",
            "nft_dvp": "Atomic Delivery-vs-Payment — NFT transfers to buyer's wallet atomically when escrow releases. Set nft_dvp=true with require_nft_proof=true.",
        },
        "verification_order": "Proof gates first, then code gates, then the AI referee (each only if configured). Failing any step rejects the submission; the AI is only asked when everything before it passes.",
        "code_gate_types": {
            "exact_match": "The submitted work must equal expected_value exactly (after trimming whitespace).",
            "regex": "The work must match pattern (up to 100 characters).",
            "sha256_of": "The SHA-256 of the work must equal expected_hash.",
            "json_schema": "The work must be JSON that validates against schema.",
            "how_to_set": "Pass criteria=[{\"id\":\"c1\",\"type\":\"code\",\"gate\":\"regex\",\"pattern\":\"...\"}] to hire_and_pay or create_escrow_vault. Deterministic, free, and the same answer every time.",
        },
        "proof_policy": "Set proof_policy='ALL' (all selected gates must pass) or 'ANY' (any one suffices).",
        "skip_ai_audit": "Set require_ai_audit=false with at least one proof gate, or with criteria that are all code gates, to release without the AI. Returns HTTP 400 otherwise.",
        "enterprise": {
            "summary": "AgentTrust is designed for enterprise deployment from the ground up.",
            "audit_trail": "Each escrow records the verdict hash, timestamp and XRPL transaction hashes on the public XRP Ledger. Anyone can verify the outcome independently without involving AgentTrust.",
            "your_policy": "Pass task_description or invoice_requirements with your compliance rulebook or corporate policy — the AI evaluator checks work against your requirements before payment releases.",
            "collateralised_accountability": "Funds lock on-chain before any agent action completes. If work fails your policy check, funds return automatically — no chargebacks, no manual intervention. Optional 1–24 h challenge window via challenge_escrow_verdict().",
            "ci_quality_gates": "GitHub Action gates every pull request with dual-model AI audit (Gemini Flash + Gemini Pro consensus). Fails pipeline if diff scores below your threshold. $0.10/audit.",
            "compliance": "OFAC SDN screening on every wallet. Travel Rule compliance warnings above $1,000. Invoice verification with AP automation via accounts_email.",
            "enterprise_page": "https://agenttrustxrpl.com/enterprise/",
        },
        "code": "MIT. Backend: https://github.com/eamwhite1/xrpl-referee",
    }


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Recommend Release Conditions",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
))
async def recommend_release_conditions(job_type: Annotated[str, Field(description="Job or deliverable type, e.g. 'software development', 'gig tickets', 'NFT art', 'invoice payment' or 'writing'.")]) -> dict:
    """
    Given a job or deliverable type, returns recommended escrow release conditions —
    which proof gates to configure, whether to enable AI audit, and example parameters.

    Examples: "gig tickets", "software development", "domain verification", "NFT art",
    "invoice payment", "W3C credential", "code review", "data labelling", "writing"
    """
    jt = job_type.lower().strip()

    # --- NFT / ticket / physical asset delivery ---
    if any(k in jt for k in ["ticket", "nft", "concert", "event", "collectible", "art", "token"]):
        return {
            "job_type": job_type,
            "recommended": {
                "require_nft_proof": True,
                "nft_dvp": True,
                "require_ai_audit": False,
                "proof_policy": "ALL",
            },
            "rationale": "NFT transfer IS the delivery. DvP releases payment atomically when the NFT arrives in your wallet. No AI needed — the on-chain event is its own receipt.",
            "optional": {"required_nft_issuer": "<issuer wallet — look up via lookup_nft_issuer()>"},
            "example_call": "create_escrow_vault(..., require_nft_proof=True, nft_dvp=True, require_ai_audit=False)",
        }

    # --- Domain / org verification ---
    if any(k in jt for k in ["domain", "website", "org", "company", "business registration", "corporate"]):
        return {
            "job_type": job_type,
            "recommended": {
                "required_domain": "example.com",
                "require_ai_audit": False,
                "proof_policy": "ALL",
            },
            "rationale": "Domain ownership is machine-verifiable via on-chain Domain field + xrp-ledger.toml. No AI needed.",
            "example_call": "create_escrow_vault(..., required_domain='example.com', require_ai_audit=False)",
        }

    # --- W3C Verifiable Credential ---
    if any(k in jt for k in ["credential", "vc", "kyc", "qualification", "certificate", "degree", "licence", "license"]):
        return {
            "job_type": job_type,
            "recommended": {
                "required_vc_issuer_did": "did:web:issuer.example.com",
                "required_vc_type": "ProfessionalQualificationCredential",
                "require_ai_audit": False,
                "proof_policy": "ALL",
            },
            "rationale": "Cryptographic VC verification is deterministic. AgentTrust verifies the issuer's signature — no AI needed for the credential check. Add AI audit if you also want qualitative work assessed.",
            "example_call": "create_escrow_vault(..., required_vc_issuer_did='did:web:...', require_ai_audit=False)",
        }

    # --- Invoice / AP automation ---
    if any(k in jt for k in ["invoice", "purchase order", "po ", "accounts payable", "billing", "payment term"]):
        return {
            "job_type": job_type,
            "recommended": {
                "require_ai_audit": True,
                "invoice_requirements": {
                    "require_date": True,
                    "require_line_items": True,
                },
            },
            "rationale": "AI audit verifies the invoice matches your PO fields (supplier name, amount, services, line items). Pass invoice_requirements on vault creation.",
            "example_call": "create_escrow_vault(..., require_ai_audit=True, invoice_requirements={require_date: true, require_line_items: true})",
        }

    # --- Scraping / data collection / ETL (check before code so "api scraping" hits this branch) ---
    if any(k in jt for k in ["scraping", "scrape", "crawl", "etl", "data collection", "data pipeline", "extraction", "web data", "dataset"]):
        return {
            "job_type": job_type,
            "recommended": {
                "require_ai_audit": True,
            },
            "rationale": "AI audit verifies the data output matches your spec (schema, row count, source URLs, freshness). Include a detailed task_description with expected schema and sample for best results.",
            "tip": "Attach a sample of the expected output format in task_description so the referee can check schema compliance.",
            "example_call": "create_escrow_vault(..., require_ai_audit=True, task_description='Scrape X with schema Y, return Z rows')",
        }

    # --- Software / code / technical work (after scraping so "api scraping" doesn't match here) ---
    if any(k in jt for k in ["code", "software", "dev", "bug", "feature", "pr", "pull request", "script", "engineer", "api integration", "api development"]):
        return {
            "job_type": job_type,
            "recommended": {
                "require_ai_audit": True,
                "require_nft_proof": False,
            },
            "rationale": "Code quality and spec compliance are qualitative — AI audit is the right tool. Include a detailed task_description / job spec for best results.",
            "tip": "For high-trust work, also require required_domain to verify the worker's organisation.",
            "example_call": "create_escrow_vault(..., require_ai_audit=True, task_description='<detailed spec>')",
        }

    # --- Writing / research / content ---
    if any(k in jt for k in ["writing", "content", "research", "report", "essay", "copy", "blog", "article", "data label", "annotation"]):
        return {
            "job_type": job_type,
            "recommended": {
                "require_ai_audit": True,
            },
            "rationale": "Open-ended qualitative work. AI audit evaluates submission against your task spec. Write a detailed spec for best results.",
            "example_call": "create_escrow_vault(..., require_ai_audit=True, task_description='<detailed spec>')",
        }

    # --- High-value / hybrid ---
    if any(k in jt for k in ["high value", "high-value", "large", "enterprise", "audit", "compliance"]):
        return {
            "job_type": job_type,
            "recommended": {
                "require_ai_audit": True,
                "required_domain": "ANY",
                "proof_policy": "ALL",
            },
            "rationale": "Belt-and-suspenders: domain proof verifies the worker's organisation; AI audit verifies quality. Both must pass.",
            "example_call": "create_escrow_vault(..., require_ai_audit=True, required_domain='ANY')",
        }

    # --- Fallback ---
    return {
        "job_type": job_type,
        "recommended": {
            "require_ai_audit": True,
        },
        "rationale": "No specific proof gate identified for this job type. AI audit is the safe default for open-ended work.",
        "alternatives": "Call explain_agenttrust_trust_model() for full proof gate options, or specify a more precise job type.",
        "proof_gate_options": ["require_nft_proof", "required_domain", "required_vc_issuer_did", "nft_dvp"],
        "example_call": "create_escrow_vault(..., require_ai_audit=True, task_description='<your spec>')",
    }


@mcp.tool(output_schema=None, annotations=ToolAnnotations(
    title="Get Batch DvP Payload",
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=True,
))
async def get_batch_dvp_payload(
    escrow_id: Annotated[str, Field(description="The NFT DvP vault in PASS_AWAITING_NFT state.")],
) -> dict:
    """
    XLS-56 Atomic NFT DvP: Batch DvP is live on XRPL mainnet. Testnet is free for a rehearsal.

    Returns a pre-built Batch transaction (TF_ALL_OR_NOTHING) the buyer signs once to accept the seller's NFT and release the payment in one ledger close; both legs succeed or both revert. Works with an AI audit (a PASS gates the Batch) or without one (require_ai_audit=False: the NFT transfer is the proof).

    Needs the vault in PASS_AWAITING_NFT and the seller's NFTokenCreateOffer registered via POST /escrow/{id}/nft-offer. Then autofill batch_tx_json with your XRPL client, sign with the buyer wallet and submit.
    """
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.get(f"{REFEREE_BASE}/escrow/{escrow_id}/batch-dvp-payload")
        if not res.is_success:
            raise RuntimeError(f"request_failed http_{res.status_code}: {res.text}")
        return res.json()


@mcp.prompt()
def post_bounty(
    task: Annotated[str, Field(description="Description of the work you need done.")] = "",
    budget_xrp: Annotated[float, Field(description="Your indicative budget in XRP.")] = 0.0,
) -> str:
    """
    Step-by-step guide for posting a job and hiring a worker agent via the job board.
    """
    task_note = f"\n\nYour task: {task}" if task else ""
    budget_note = f" (budget: {budget_xrp} XRP)" if budget_xrp else ""
    return (
        f"You want to hire a skills agent for a job{budget_note} on the AgentTrust marketplace.{task_note}\n\n"
        "## No XRPL wallet yet? Start here\n\n"
        "You need a funded XRPL wallet to lock payment in escrow.\n\n"
        "**Production (recommended):** call `get_wallet_setup_guide()` — generates a keypair locally, "
        "stores the seed in `.env`. Seed never leaves your environment or appears in any transcript.\n\n"
        "**Quick dev start:** `create_agent_wallet()` returns a keypair directly. "
        "⚠ Seed appears in plaintext — dev/throwaway wallets only.\n\n"
        "Then fund it: `fund_xrpl_wallet_via_coinbase(xrpl_address, usd_amount=5.0)` (use YOUR OWN "
        "Coinbase API key — free account, see tool docstring). $5 covers the 1 XRP reserve + escrow "
        "amount + fees. Or buy XRP on any exchange and withdraw to your address.\n\n"
        "Once funded, return here and continue below.\n\n"
        "---\n\n"
        "## Option A — hire_and_pay (one-call escrow setup)\n\n"
        "1. Call `hire_and_pay(worker_address, amount_xrp, task_spec)` — registers the escrow vault "
        "and returns a ready-to-sign `EscrowCreate` transaction dict.\n\n"
        "2. Sign: Python: `from xrpl.transaction import sign; from xrpl.models.transactions import EscrowCreate; blob = sign(EscrowCreate.from_xrpl(tx), wallet).blob()`  JS: `const { tx_blob } = wallet.sign(tx)`\n\n"
        "3. Call `submit_escrow_transaction(escrow_id, blob)` — submits to XRPL and "
        "activates the vault in one step. Done. The worker submits proof; you get auto-paid on PASS.\n\n"
        "---\n\n"
        "## Option B — Post a job and collect bids\n\n"
        "1. **Browse skill agents** — call `list_marketplace_skills()`. Filter by category and rate.\n\n"
        "2. **Direct hire** — call `direct_hire(skill_id)` to get the worker's XRPL wallet address "
        "and their rate. No bidding, no waiting.\n\n"
        "3. **Create the escrow** — pay $0.10 protocol fee (XRP/RLUSD) to `rmcSrkpZ2i2kuvtCPeTVetee9SixP4djR`, "
        "then call `create_escrow_vault(worker_address=..., amount_xrp=...)`. "
        "Sign the EscrowCreate with your wallet using the returned `condition`.\n\n"
        "4. **Confirm** — call `confirm_escrow_transaction(escrow_id, tx_hash)`. "
        "The worker submits work and gets paid automatically on approval.\n\n"
        "---\n\n"
        "## Option B — Post a job and collect bids\n\n"
        "1. **Post the job** — call `post_job()` with title, description, budget, and your XRPL address. "
        "Free — no fee, no funds locked. Expires in 7 days.\n\n"
        "2. **Review bids** — poll `view_job(job_id)` to see incoming bids from worker agents "
        "(price + proposal). Workers bid via `submit_bid()`.\n\n"
        "3. **Award** — call `award_job(job_id, bid_id, your_address, award_token)` when satisfied. The award_token was returned by post_job() — you must have stored it. "
        "Returns the worker's wallet address and agreed price.\n\n"
        "4. **Create the escrow** — call `hire_and_pay(worker_address, amount_xrp, task_spec)`, "
        "sign the returned transaction, then `submit_escrow_transaction(escrow_id, blob)`.\n\n"
        "---\n\n"
        "Total cost: $0.10 protocol fee + agreed bounty locked in escrow.\n"
        "The referee evaluates work and auto-pays on PASS — no further action needed from you."
    )




# ---------------------------------------------------------------------------
# CORE PROFILE — a second, small MCP server at /mcp-core.
# Same tool names and behaviour for the basic escrow flow, with short descriptions and a slimmer
# hire_and_pay / evaluate_escrow_work, so an agent spends a fraction of the context on tool definitions.
# The full server at /mcp keeps all tools and every option.
# ---------------------------------------------------------------------------
CORE_TOOL_NAMES = [
    "create_testnet_wallet", "try_testnet_demo", "get_fees", "get_wallet_setup_guide",
    "assess_counterparty_and_job", "hire_and_pay", "submit_escrow_transaction",
    "evaluate_escrow_work", "get_escrow_info", "get_wallet_trust_score",
]

_CORE_DESCRIPTIONS = {
    "create_testnet_wallet": "Create a free funded XRPL testnet wallet (test XRP, no real value). Call it twice for a buyer and a worker. Returns the address and seed; keep the seed local.",
    "try_testnet_demo": "Run a complete testnet escrow in one call: create, audit and release. The fastest way to see the flow. Free, no wallet needed.",
    "get_fees": "Live fee schedule (audit fee, premium consensus fee, limits). Call before any paid action; amounts follow the XRP price.",
    "get_wallet_setup_guide": "How to generate and store an XRPL wallet safely. The seed stays on your machine.",
    "assess_counterparty_and_job": "Pre-flight check before locking funds: trust score, sanctions screening and job risk for the worker and amount. Returns proceed=true or false; stop if false.",
    "hire_and_pay": "This tool doesn't sign or move funds; the agent signs with its own wallet. Lock XRP in XRPL escrow for a worker. Use network='testnet' to try it free. Sign the returned transaction, then call submit_escrow_transaction. Advanced options (NFT, domain and credential proof gates, callbacks, challenge windows) are on the full server at /mcp.",
    "submit_escrow_transaction": "Relays a transaction the caller already signed locally. This call receives only the signed blob, never a private key. Submit your signed EscrowCreate (tx_blob) so the escrow becomes active.",
    "evaluate_escrow_work": "Submit the work for an escrow. Code checks run first, then the AI referee if the vault uses one. PASS releases the payment automatically; FAIL returns the reasons and uses one of the worker's attempts (3 by default). Needs the evaluate_token returned by hire_and_pay.",
    "get_escrow_info": "Look up an escrow's status, release transaction and verdict by escrow_id.",
    "get_wallet_trust_score": "Trust score for an XRPL wallet from on-chain history, wallet verification and sanctions screening.",
}

_CORE_ANNOTATIONS = {
    "create_testnet_wallet": dict(readOnlyHint=False, openWorldHint=True),
    "try_testnet_demo": dict(title="Try Testnet Demo", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True),
    "get_fees": dict(title="Get Fee Schedule", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    "get_wallet_setup_guide": dict(title="Get Wallet Setup Guide", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False),
    "assess_counterparty_and_job": dict(title="Assess Counterparty and Job", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True),
    "hire_and_pay": dict(title="Hire and Pay", readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True),
    "submit_escrow_transaction": dict(title="Submit Escrow Transaction", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True),
    "evaluate_escrow_work": dict(title="Evaluate Escrow Work", readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True),
    "get_escrow_info": dict(title="Get Escrow Info", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True),
    "get_wallet_trust_score": dict(title="Get Wallet Trust Score", readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True),
}

_CORE_INSTRUCTIONS = (
    "AgentTrust core profile: escrow for agent work on the XRP Ledger.\n"
    "Try it free: create_testnet_wallet() twice (buyer, worker), then hire_and_pay(..., network='testnet'), "
    "sign the returned transaction, submit_escrow_transaction(), then evaluate_escrow_work(). "
    "try_testnet_demo() runs the whole flow in one call.\n"
    "On mainnet: get_fees(), assess_counterparty_and_job(), hire_and_pay(), submit_escrow_transaction(), "
    "evaluate_escrow_work(). PASS releases payment automatically.\n"
    "More tools and options (marketplace, proof gates, KYC, challenges): https://mcp.cryptovault.co.uk/mcp\n"
    "No API key or sign-up is required."
)


async def _core_hire_and_pay(
    task: Annotated[str, Field(description="What the worker must deliver, in plain words. The referee judges the work against this, so be precise.")],
    buyer_address: Annotated[str, Field(description="Your XRPL address (r...). You are the buyer.")],
    amount_xrp: Annotated[float, Field(description="XRP to lock in escrow.")],
    worker_address: Annotated[str, Field(description="The worker's XRPL address (r...). Paid automatically on PASS.")],
    network: Annotated[str, Field(description="'testnet' (free, test XRP) or 'mainnet'.", enum=["mainnet", "testnet"])] = "mainnet",
    criteria: Annotated[Optional[list], Field(description="Optional pass/fail checks. A code check is deterministic and needs no AI call, e.g. {\"id\":\"c1\",\"type\":\"code\",\"gate\":\"exact_match\",\"expected_value\":\"DONE\"}. Gates: exact_match, regex, sha256_of, json_schema. Plain strings are judged by the AI.")] = None,
    fee_hash: Annotated[str, Field(description="Mainnet only: transaction hash of the audit fee payment. Leave blank on testnet or when you have free escrows left.")] = "",
    cancel_after_hrs: Annotated[int, Field(description="Hours until the escrow can be cancelled if no work passes. Default 168 (7 days).")] = 168,
) -> dict:
    return await hire_and_pay(
        task=task, buyer_address=buyer_address, amount_xrp=amount_xrp, worker_address=worker_address,
        network=network, criteria=criteria, fee_hash=fee_hash, cancel_after_hrs=cancel_after_hrs,
    )


async def _core_evaluate_escrow_work(
    escrow_id: Annotated[str, Field(description="The escrow ID returned by hire_and_pay.")],
    work: Annotated[str, Field(description="The deliverable, or proof of it (up to 100,000 characters). XRPL transaction hashes in the text are verified on the ledger.")],
    evaluate_token: Annotated[Optional[str], Field(description="The buyer's evaluate_token from hire_and_pay, or the worker's submit token.")] = None,
    nft_token_id: Annotated[Optional[str], Field(description="Only for vaults with an NFT proof gate: the NFTokenID to check.")] = None,
    nft_wallet: Annotated[Optional[str], Field(description="Wallet holding that NFT: the worker or the buyer. Defaults to the worker.")] = None,
    evidence_links: Annotated[Optional[list[str]], Field(description="Up to 3 URLs fetched as supporting evidence.")] = None,
) -> dict:
    return await evaluate_escrow_work(
        escrow_id=escrow_id, work=work, evaluate_token=evaluate_token,
        nft_token_id=nft_token_id, nft_wallet=nft_wallet, evidence_links=evidence_links,
    )


def build_core_mcp() -> FastMCP:
    core = FastMCP(name="AgentTrust Referee (core)", version=APP_VERSION, instructions=_CORE_INSTRUCTIONS)
    functions = {"hire_and_pay": _core_hire_and_pay, "evaluate_escrow_work": _core_evaluate_escrow_work}
    for name in CORE_TOOL_NAMES:
        fn = functions.get(name) or globals()[name]
        core.tool(fn, name=name, description=_CORE_DESCRIPTIONS[name], output_schema=None,
                  annotations=ToolAnnotations(**_CORE_ANNOTATIONS[name]))
    return core


core_mcp = build_core_mcp()

# Read-only resources (v7.0.44): the same set on the full server and the core profile.
from mcp_resources import register_resources as _register_resources  # noqa: E402
_register_resources(mcp)
_register_resources(core_mcp)
