# Changelog

All notable changes to the AgentTrust MCP server and REST API.

Protocol version header: `X-AgentTrust-Version: 0.1.0` on all responses since v2.0.0.

---

## [Unreleased]
### Changed
- `/.well-known/mcp/server-card.json` and `/.well-known/mcp.json` now return a short v1 MCP Server Card (name com.agenttrustxrpl/agenttrust-xrpl-escrow, remotes /mcp and /mcp-core, version from APP_VERSION). The old long description and tool list are gone from these two routes.
### Added
- `GET /.well-known/ai-catalog.json`: AI Catalog (specVersion 0.9) with the server card inlined.
- The MCP Registry publish workflow is disabled (manual run only); the com.agenttrustxrpl entry is published by hand.

---

## [7.0.51] - 2026-12-25
### Fixed
- The A2A agent card no longer cuts skill descriptions at 120 characters (32 of 52 ended mid-word). `_get_mcp_tools` takes each tool's full first paragraph, joined on single spaces, with no length cap, in all four code paths (T179)
- The card description, the repo-root `agent.json`, the legacy builder, `/.well-known/marketplace.json`, the ai-plugin fallback and the served `.well-known/ai-plugin.json` file no longer say "AI-verified": they say payment is automatic when every configured check passes (on-ledger proof gates, code gates and an AI check for off-chain work). The marketplace description lost its em dash (T179)
- MCP tool wording, no behaviour change: `get_rlusd_quote` and `get_dex_quote` say "Use it to see what an XRP amount is worth in RLUSD" instead of implying an RLUSD escrow; `submit_escrow_transaction` opens "Relays a transaction the caller already signed locally with its own XRPL key. Send only the signed blob."; `request_escrow` and `recommend_release_conditions` lose their em dashes. Names, parameters and annotations are unchanged; the `tools/list` byte pin (T149) is re-pinned for the reworded text (T149, T179)

---

## [7.0.50] - 2026-12-24
### Fixed
- The MCP `try_testnet_demo` tool ran the demo by calling the public `/testnet/demo` URL from the server, so every caller shared the server's own IP and the "10 demos per IP per day" limit was one budget for all MCP users. It now runs in-process with the caller's IP (set by the `/mcp` and `/mcp-core` dispatch), so the limit is per caller, and the sponsor per-IP limit sees the caller too. `POST /testnet/demo` behaves as before and shares the same counter. No tool name, description, parameter or annotation changed (T178)

---

## [7.0.49] - 2026-12-24
### Added
- Testnet sponsor daily XRP cap, `TESTNET_SPONSOR_DAILY_CAP_XRP` (default 5000; an unparsable, zero or negative value falls back to the default). A payment that would take the day's total over the cap is not made, and the public faucet is not used instead; callers get their usual retryable `funding_failed` 503. The payment-count cap and its faucet fallback are unchanged. The release signer top-up is exempt from the cap (T173)
- Per-IP limit on sponsor-funded testnet payments per UTC day: `TESTNET_SPONSOR_IP_DAILY_MAX` (default 20) on the REST routes and `TESTNET_SPONSOR_IP_DAILY_MAX_MCP` (default 100) on `/mcp` and `/mcp-core`, whose hosted clients share a few egress IPs. Over the limit: HTTP 429 `sponsor_ip_limit` with `Retry-After` set to the seconds until 00:00 UTC, nothing paid, no faucet. A pair (buyer and worker) is checked once before either is paid. Calls with no known IP (the signer top-up) skip it (T174)
- MCP `create_testnet_wallet` now sees the caller's IP (set around each `/mcp` and `/mcp-core` call), so it is limited like the REST route. `POST /testnet/wallet`, `/testnet/try/start` and `/enterprise/testnet/fund` set the IP before funding; the existing route limits are unchanged (T175)
- `GET /health` `testnet_sponsor` now also has `funded_today_xrp`, `funded_today_count`, `daily_cap_xrp`, `cap_hit`, `day` (UTC) and `since` (process start). They come from memory, so they show while `db` is `unavailable`. All counters, the cap and the per-IP counts live in memory and reset on a restart or deploy (T176)

---

## [7.0.48] - 2026-12-19
### Changed
- `GET /jobs/{job_id}` and `GET /marketplace/skills/{skill_id}` are served from an in-memory detail cache and no longer take a database session on a hit, so a poller cannot keep Neon awake. Open jobs and active skills are cached for 60 minutes, completed, cancelled and expired ones for 6 hours, and a 404 for 60 minutes (at most 200 missing IDs held). The cache holds at most 500 entries, least recently used out (T169)
- Every committed change to a job, its bids, its messages, its skill listing or its linked escrow vault drops the affected entry (`_cache_invalidate_job`, `_cache_invalidate_skill`, called from a session listener so every write path is covered, including release and cancel by the sweepers); a rolled-back change does not. A new job replaces a cached 404 (T170)
- If the database is down on a miss, an expired cached copy is served; with nothing cached the answer is a clean 503 `database unavailable` (T172)
- The hourly and post-write job snapshot refresh also warms the detail cache for up to 50 open jobs that are not already cached (T169)
### Added
- `GET /jobs/{job_id}` and `GET /marketplace/skills/{skill_id}` are limited to 60 requests per hour per IP (one shared budget); beyond that, HTTP 429 with `Retry-After: 3600` (T171)

---

## [7.0.47] - 2026-12-17
### Fixed
- `POST /escrow/{id}/submit` decodes the signed blob before submitting and returns 400 (nothing submitted) unless it is an EscrowCreate from the vault's buyer (in XLS-75 delegation the buyer stays the Account) with this vault's Condition and Destination. A malformed blob is also a 400 (T160)
- `POST /escrow/{id}/fund` returns 400 unless the EscrowCreate carries the vault's Condition (case-insensitive) and Destination, or if the ledger result is not tesSUCCESS; the vault stays AWAITING_FUNDING. It now stores `escrow_sequence` and `escrow_owner` from the transaction (T162)
- `POST /escrow/{id}/confirm` requires the on-chain Condition to match even when the field is absent (T161)
- `/confirm` and `/submit` record a lock once: a vault that already has an `escrow_tx_hash` answers 409 for a different transaction and 200 (`already_confirmed`, nothing resubmitted) for the same one. `/submit` uses the blob's own hash when the node omits it (T161)
### Added
- x402 offer-receipt format next to the signed escrow receipt: `x402_receipt` = `{"offer-receipt": {"info": {"receipt": {"format": "jws", "signature": <compact JWS>}}}}` on the evaluate PASS response, `GET /escrow/{id}` and `GET /escrow/{id}/receipt`. Header is exactly `{alg: ES256, kid: did:web:mcp.cryptovault.co.uk#agenttrust-receipt-1}`; the payload is only version, network, resourceUrl, payer, issuedAt and transaction (sorted keys, no spaces) copied from the stored receipt, signed with the same `RECEIPT_SIGNING_KEY`. Present only for a PASS, Success receipt with a release hash (so not on FAIL, cancelled, overturned or before release); the field is left out otherwise. `receipt` and its verification are unchanged (T164, T165, T167, T168)
- `GET /.well-known/did.json`: did:web document with the receipt public key as `did:web:mcp.cryptovault.co.uk#agenttrust-receipt-1` (public key only; 404 while receipt signing is off) (T166)
- `POST /receipts/verify` also accepts `{"x402_receipt": <envelope>}` and reports `format: x402-offer-receipt-jws` (T164)
- Before auto-finish submits EscrowFinish it reads the owner's escrow objects and logs a warning if another live escrow has the same Condition and Destination. Log only; the release is never blocked (T163)

---

## [7.0.46] - 2026-12-15
### Added
- `GET` and `HEAD /logo.png`: the repo-root `logo.png` as `image/png` with `Cache-Control: public, max-age=86400` (not in the schema; a 404 if the file is absent) (T156)
- `GET` and `HEAD /about`: a small brand page with the 128px logo, the name, a link to agenttrustxrpl.com, `og:image` pointing at `/logo.png`, and the sentence that the address is AgentTrust's x402 payout address for `POST /audit`, linked to xrpl-ai.org and the XRP Ledger explorer. The address comes from `PROTOCOL_WALLET` (HTML-escaped), not a second copy. `/brand` redirects to `/about` (301) (T157)
- The MCP server card gets `icons` (the 512x512 logo); the AI catalog reuses the card, so it carries them too (T158)
### Fixed
- Wording that overclaimed: `hire_and_pay`, `prepare_escrow` and `prepare_challenge_escrow` (and the `/mcp-core` `hire_and_pay`) said "Never signs, holds keys or moves funds", but `create_testnet_wallet` and `create_agent_wallet` generate keys on the server. They now say "This tool doesn't sign or move funds; the agent signs with its own wallet." The README line "AgentTrust never holds keys" now says AgentTrust does not sign mainnet escrows or move the buyer's funds. No behaviour changed; the `tools/list` pin test is re-pinned for the reworded sentence (T159)

---

## [7.0.45] - 2026-12-12
### Added
- Marketplace winners and web sellers can submit work. `POST /evaluate` required the buyer's `evaluate_token` and the worker never had it (a winning bidder posted their work in the bid chat and was never paid). When an escrow is confirmed (`/escrow/{id}/confirm`, `/escrow/{id}/submit`, the funded and privy paths) a worker submit token is issued once, bound to that vault's `worker_address` (only its hash is stored on the vault). It is delivered as a system message in the bid chat, by the bid's `worker_email` and `callback_url` (event `worker_submit_token`), and by the vault's `worker_email` with the Seller form link `?worker=ID&t=TOKEN`. The winning worker can also read it with `GET /bids/{bid_id}?token=<chat_token>` (public bid lookups are unchanged). `POST /evaluate` and the MCP `evaluate_escrow_work` accept the buyer's `evaluate_token` or the worker submit token in `evaluate_token` (T150, T151)
- A worker can also submit with no token by signing `agenttrust-submit:{escrow_id}:{challenge}` with the worker wallet (challenge from `GET /verify/challenge?wallet=...`, single use) and sending `worker_signature`, `worker_public_key`, `worker_challenge`; another wallet's key, another escrow or an unissued challenge is refused. The MCP tool gains the same three optional parameters (T152, T155)
- A vault created with `external_ref` set to a job id links to that job (`job.escrow_id`, shown by `GET /jobs/{id}`) when the job is awarded and the vault's buyer and worker match the job's buyer and the awarded bid; otherwise nothing is linked (T150, T154)
- A worker's message in the bid chat after award is not a submission: the thread gets one system reply with how to submit, or what is still missing (no escrow yet, not funded yet), with the token once issued; the same state does not stack replies (T153)
### Changed
- The `tools/list` pin test (T149) is re-pinned: `evaluate_escrow_work` has three optional parameters and a longer `evaluate_token` description (full list 67,625 to 68,367 characters)

---

## [7.0.44] - 2026-12-11
### Added
- Read-only MCP resources on both the full server (`/mcp`) and the core profile (`/mcp-core`). Between 5 and 8 Dec 2026 clients called `resources/list` 2,602 times and `resources/templates/list` 2,323 times, and both returned empty lists. There are now five resources and one template, with stable URIs (T149):
  - `agenttrust://quickstart/testnet` (text/markdown): how to try the full escrow flow free on XRPL Testnet, taken from llms.txt
  - `agenttrust://fees` (application/json): the live fee schedule, the same JSON as `GET /fees`
  - `agenttrust://llms.txt` (text/markdown): the llms.txt guide served at `GET /llms.txt`, without the line that mentions MPP
  - `agenttrust://verification` (text/markdown): how a submission is checked (proof gates on the XRP Ledger, code gates, the AI referee for off-chain output, challenge windows), taken from llms.txt
  - `agenttrust://receipts/verification` (text/markdown): what a signed escrow receipt proves and how to verify it, from docs/signed-receipts.md without the operator settings
  - template `agenttrust://receipts/{escrow_id}` (application/json): the signed receipt for one escrow, the same as `GET /escrow/{escrow_id}/receipt`; "Resource not found" when the escrow has no receipt yet
- The text is read from the repo files or produced by the same code as the REST endpoints, so there is no second copy to drift. Em dashes in the source text are shown as spaced hyphens. Reading a resource never writes, signs or moves anything
- Not changed: `tools/list` on both endpoints (byte-identical to 7.0.43), and the `resources` capability, which both endpoints already advertised

---

## [7.0.43] - 2026-12-10
### Changed
- `tools/list` is smaller: 97,508 characters before, 67,625 after (`json.dumps` of the tools as served), about 31% less. Tool names, parameter names, types, required lists, defaults, enums and annotations are unchanged (compared against the live 7.0.42 list: no difference). Per-parameter `title`s are no longer sent, the generic `outputSchema` (`{"type":"object","additionalProperties":true}`) is no longer sent on any tool (`output_schema=None`; tool results still carry `structuredContent`), and the long tool and parameter descriptions are shorter, keeping every rule needed to call a tool correctly. Background that used to sit in `evaluate_escrow_work` (response shapes, statuses, attempt rules) moved to `explain_agenttrust_trust_model` as `evaluate_escrow_work_reference` (T148)
- `recommend_release_conditions.job_type` now has a description (T148)
- Not changed: the empty `_meta {"fastmcp":{"tags":[]}}` on each tool, because fastmcp 4 always emits it and has no setting to turn it off

---

## [7.0.42] - 2026-12-09
### Fixed
- The MPP "different XRPL network" and malformed-source errors now say which source format is expected (`did:pkh:xrpl:<network>:<address>` for the configured network) (T146)
- `GET /stats` never counted standalone `POST /audit` calls (they keep no vault row, so `total_audits` only covers escrow audits). It now also returns `paid_audits`: the paid standalone audits on any rail (XRP, RLUSD, USDC on Base, MPP), counted from the payment log without the single-use claim rows. `total_audits` is unchanged (T147)
- README, llms.txt and docs/mpp-xrpl.md tell MPP clients to pass `seed` (not an xrpl.js Wallet) and, on mainnet, `rpcUrl` such as `wss://s1.ripple.com`, because the SDK's default `wss://xrplcluster.com` fails on `ledger_current`

---

## [7.0.41] - 2026-12-08
### Added
- MPP `xrpl` charge option on `POST /audit` (pull mode), behind `MPP_ENABLED` (default off): the audit 402 also sends `Cache-Control: no-store` and a `WWW-Authenticate: Payment` challenge (HMAC-SHA256 id from `MPP_SECRET_KEY`, JCS request with the live fee in drops, 5 minute expiry, network from `MPP_XRPL_NETWORK`). The body and the x402 headers are unchanged, and with MPP off the 402 is identical to before (T141, T142)
- `Authorization: Payment <credential>` is verified per draft-xrpl-charge-00: challenge id, expiry, route terms, source DID, decoded blob (Payment, recipient, exact drops, no partial payment, sender, InvoiceID), a unique single-use claim, submit, validated tesSUCCESS, then the same checks on the ledger's record including `delivered_amount`. The answer carries `Payment-Receipt` (T143, T144, T145)
- Failures are 402 with a fresh challenge and an RFC 9457 body (`malformed-credential`, `invalid-challenge` or `verification-failed`), never a raw ledger result; a `hash` payload is refused (T144, T145)
- Real testnet end to end with Ripple's xrpl-mpp-sdk client: `scripts/mpp_xrpl_testnet_e2e.py` (the run found that rippled API v2 reports `Amount` as `DeliverMax`, now handled, T143)
### Fixed
- The global header filter dropped every `WWW-Authenticate` response header (meant for MCP auth prompts); it now keeps a `Payment` challenge (T141)

---

## [7.0.40] - 2026-12-08
### Fixed
- `verify_wallet_domain` sent the field `domain` but `POST /domain/verify` reads `expected_domain`, so the domain argument was ignored and the call verified whatever Domain the wallet had set. The MCP tool now sends `expected_domain`, and the endpoint also accepts `domain` as an alias; the value is normalised ("HTTPS://Example.com/" becomes "example.com") and a value that is not a hostname is a 400. A wallet whose domain differs from the one asked about no longer verifies, and the MCP tool returns that as `{verified: false, detail}` instead of an HTTP error. With no domain given the behaviour is unchanged (T140)

---

## [7.0.39] - 2026-12-08
### Added
- The Base USDC option in the x402 402 (`POST /audit` and every other paid route, and `/.well-known/payment-required`) is now the standard challenge: `asset` is the USDC contract `0x833589fC...A02913`, with `extra.name` "USD Coin" and `extra.version` "2"; `extra.contractAddress`, `instruction` and `headerName` are kept for older clients, and the v1 body also carries `maxAmountRequired`. The XRP and RLUSD options, prices and payTo addresses are unchanged (T137)
- A standard x402 v2 `exact` EVM payment (an EIP-3009 `transferWithAuthorization`, base64 in the `PAYMENT-SIGNATURE` header) is accepted on Base: the requirement is built from our own configuration, a facilitator verifies the signature and settles on chain (Coinbase CDP for mainnet, x402.org for Base Sepolia), and the request is then served with a `PAYMENT-RESPONSE` header. An authorization works once, the settled hash cannot be replayed through the tx-hash path, and a failed payment can be retried. Driven by the reference x402 Python client in tests (T138, T139)
- Base Sepolia test USDC is offered and accepted only when `X402_BASE_SEPOLIA_ENABLED=1` (T137, T138)
- Mainnet needs `CDP_API_KEY_ID` and `CDP_API_KEY_SECRET` (or a keyless `X402_FACILITATOR_URL`); without them a standard payment answers 503 with a pointer to the hash path (T139). The pay-then-send-the-hash path is unchanged (T139)
- docs/x402-base-usdc.md and scripts/x402_base_sepolia_e2e.py

---

## [7.0.38] - 2026-12-07
### Fixed
- MCP tools/list annotations now match behaviour: `verify_wallet_domain` is `readOnlyHint=True` (it reads the ledger and the toml and writes nothing), and `create_escrow_vault` is `destructiveHint=False` (it creates a vault record and moves no funds). `batch_wallet_trust_scores` stays not read-only and not idempotent because a mainnet call consumes a single-use fee hash and writes a payment log row. `submit_escrow_transaction`, `evaluate_escrow_work` and `fund_xrpl_wallet_via_coinbase` stay `destructiveHint=True` (T136)
- Descriptions now open with a plain money-safety sentence: `hire_and_pay`, `prepare_escrow` and `prepare_challenge_escrow` say they never sign, hold keys or move funds and return an unsigned transaction for the caller's own wallet to sign; `submit_escrow_transaction` says it relays a transaction the caller already signed locally and receives only the signed blob. The same two sentences are on the `/mcp-core` `hire_and_pay` and `submit_escrow_transaction`. No tool name, parameter or behaviour changed (T136)

---

## [7.0.37] - 2026-12-06
### Fixed
- `llms.txt` still described signed receipts as unreleased. It now says they are live on v7.0.35 and later and names the key set (`/.well-known/jwks.json`), `POST /receipts/verify`, the MCP tool `verify_escrow_receipt`, the offline checker path `examples/receipt-verifier/` and the docs (T135)
- `/stats/testnet` counted AgentTrust's own retest wallets as outside users when `INTERNAL_WALLETS` was unset at vault creation, because it only read the stored `is_internal` flag. A testnet vault is now outside only when `is_internal` is false and neither its buyer nor its worker is in the live `INTERNAL_WALLETS` list; this applies to every outside count including `by_day.outside_vaults`, leaves `tn_vaults_total` and the stored rows alone, and is unchanged when the list is empty (T134)

---

## [7.0.36] - 2026-12-05
### Fixed
- A receipt for an AI-off vault no longer carries a `verdict_hash` claim: the vault stores none (the column is only set when the AI ran or a code gate failed), so `POST /receipts/verify` showed `matches.verdict_hash` as `{receipt: <hash>, live: null}`. It now shows `{receipt: null, live: null, match: null}` with no drift. The stored hash, the on-chain verdict memo and the public vault fields are unchanged; AI-judged and code-gate FAIL receipts still carry and match their stored hash (T133)

---

## [7.0.35] - 2026-12-05
### Added
- Signed, portable escrow receipts (receipts.py): a compact JWS (ES256, typ `escrow-receipt+jwt`, kid `agenttrust-receipt-1`) recording the job terms as a hash (`reference`), the verdict, `verdict_hash`, the gate results (names and results only), payer, payee, amount, asset and the XRPL escrow hashes, with AP2-style and x402-style field names. It is not a full AP2 Payment Receipt and not an x402 offer-receipt. See docs/signed-receipts.md (T123, T131)
- A receipt is issued when evaluate produces a PASS or FAIL (including the code-gate FAIL early return), never on HELD or INCONCLUSIVE; stored on the new `escrow_vault.receipt_jws` column, idempotent with a stable `iat`, and returned as `receipt` on the evaluate responses, `GET /escrow/{id}` and `GET /escrow/{id}/receipt` (T123, T124, T125, T128)
- The receipt is re-signed, keeping the original `iat`, when the release or cancel hash appears (auto-finish, sweepers, the ledger resolver) and when a challenge overturns a PASS (T129)
- `GET /.well-known/jwks.json` (RFC 7517, public key only, `{"keys":[]}` when signing is off) and `POST /receipts/verify`: checks the signature against our key set and `iss` against `RECEIPT_ISS`, returns `{verified, payload, kid, matches}` or `{verified: false, error, message}`, and for our own vaults compares `verdict_hash`, `escrow_tx` and `transaction` with the live row, reporting drift without failing verification (T127, T130)
- New MCP tool `verify_escrow_receipt` on the full server only (52 tools; the 10-tool core profile is unchanged) (T132)
- Receipts are off unless `RECEIPT_SIGNING_KEY` (P-256 PEM) is set; with no or an unusable key evaluate and `GET /escrow/{id}` work as before with no receipt (T130). No receipt or log line holds a secret, fulfillment, token, submission text, reasoning or email (T126)

---

## [7.0.34] - 2026-12-01
### Fixed
- Batch DvP copy in the MCP `get_batch_dvp_payload` description and the capability listings now says Batch DvP is live on XRPL mainnet (vault AT-DVP2-1130 settled through Batch 267A1A81BBF094A4B529510D19197AEDCF0DD09C5B292241D6EF5F4DEEC88E0D) and testnet is free for a rehearsal
- Vaults released before 7.0.33 could show no `batch_tx_hash` (mainnet AT-DVP2-1130) or the hash of an earlier rolled-back Batch (testnet TN-27E0-D1A5). `GET /escrow/{id}` for a released DvP vault now re-derives it from the buyer's account history (the Batch that applied), once per process per vault, and leaves the stored values alone on any ledger error (T121)
- The `POST /audit` 402 now lists RLUSD (XRPL, tx-hash flow) next to XRP and USDC, matching `/fees` and what `fee_hash` verification already accepts. The presigned PAYMENT-SIGNATURE flow stays XRP only (T122)

---

## [7.0.33] - 2026-11-30
### Fixed
- After a rolled-back Batch followed by a settling Batch, `batch_tx_hash` pointed at the earlier rolled-back Batch because the release scan kept the oldest Batch that carried the vault's EscrowFinish. It now picks the Batch that applied: the one named by the inner finish's `ParentBatchID`, else the Batch in the same ledger, else the newest. `release_tx_hash` stays the inner EscrowFinish (T120)

---

## [7.0.32] - 2026-11-30
### Fixed
- `POST /escrow/generate` returned a 500 on mainnet when `escrow_id` was omitted (a null id reached the insert). It now auto-assigns an `AT-XXXX-XXXX` id on mainnet, like the `TN-XXXX-XXXX` ids on testnet, and answers a clear 400 (`escrow_id_unavailable`) if an id cannot be generated. An explicit `escrow_id` works as before. The MCP `hire_and_pay` already sent a blank id; `create_escrow_vault` now takes an optional `escrow_id` and uses the id in the response (T119)
- `GET /escrow/{id}/batch-dvp-payload` (and the MCP `get_batch_dvp_payload`) now checks the buyer's account on the vault's own network first. The buyer needs one free owner reserve (a new NFTokenPage) plus the Batch fee above reserve; if not, it returns a 400 `buyer_reserve_too_low` with `required_xrp`, `current_xrp` and the reserve figures: "Buyer needs at least X XRP free above reserve to receive the NFT (currently Y). Top up and retry." A ledger lookup error never blocks the payload. The payload structure is unchanged (T116)
- A validated Batch whose inner transactions did not apply (for example a buyer below reserve) is now reported by `GET /escrow/{id}/nft-status` and `GET /escrow/{id}` (`nft_dvp_status`) as `batch_inner_failed`, with the Batch hash and a message that payment stays locked; the buyer can top up and resubmit the Batch or accept the offer directly (T117)
- `batch_tx_hash` stayed empty after a successful testnet Batch: the account history scan stopped at the inner EscrowFinish before it reached the outer Batch listed after it. The scan now finishes the page, so both hashes are stored (T118)

---

## [7.0.31] - 2026-11-30
### Fixed
- The Batch DvP payload no longer issues `Sequence: 0` on the two inner transactions (rippled rejects it as `temSEQ_AND_TICKET`). The inner `Sequence` is omitted so xrpl-py's autofill numbers them (outer + 1 and outer + 2), and the instructions now say so and mention `TF_ALL_OR_NOTHING` (65536) (T111)
- After an XLS-56 Batch the vault was marked `RELEASE_FAILED`: the post-accept check looked for the release on mainnet and then tried a second EscrowFinish. It now checks the vault's own network, treats an EscrowFinish inside a validated Batch as the release (`release_tx_hash` is the inner finish, `batch_tx_hash` the outer Batch, also returned by `GET /escrow/{id}`), and does not submit a second finish when the escrow object is already gone. `RELEASE_FAILED` is only set when no finish or cancel is found (T112, T113)
- `GET /escrow/{id}/nft-status` reports `offer_cancelled` when the registered sell offer is no longer on the ledger (payment stays locked, the seller can register a new offer); a ledger error does not change the status (T114, T115)
- Testnet Batch DvP with the issued payload unchanged is still to be retested end to end.

## [7.0.30] - 2026-11-30
### Fixed
- NFT delivery-versus-payment on the Testnet: `POST /escrow/{id}/nft-offer` and `GET /escrow/{id}/nft-status` looked the offer and the buyer's NFTs up on mainnet, so a valid testnet offer answered `objectNotFound`. They now use the vault's network (testnet RPC for testnet vaults, with no need for `XRPL_TESTNET_SEED`; mainnet unchanged) (T106)
- `GET /escrow/{id}/nft-status` answered `{"nft_dvp": false}` for a DvP vault that had no offer yet. It now reports `pending_offer` (or `awaiting_pass` before the work has passed) (T107)
- The MCP tool `get_batch_dvp_payload` crashed with `name '_http_get' is not defined`. It now calls the referee like the other tools and raises `request_failed http_<status>` on an error (T109)
- `nft_dvp=true` with `require_ai_audit=false` is accepted without another gate, and such a vault no longer calls the AI at evaluation: the on-chain transfer is the check (T108)
- `GET /escrow/{id}/batch-dvp-payload` also returns `batch_tx_xrpl_json`, the Batch in XRPL JSON (for xrpl.js and Xaman), next to the existing xrpl-py model dict in `batch_tx_json`. Batch DvP on the Testnet is still untested end to end; the route builds the transaction without any ledger call (T110)

## [7.0.29] - 2026-11-29
### Added
- AgentTrust as an arbiter for the x402 `auth-capture` scheme on XRPL, under `/x402/arbiter` (`POST /orders`, `GET /orders/{id}`, `POST /orders/{id}/funding`, `POST /orders/{id}/delivery`, `GET /.well-known`). Pre-release: XRPL Testnet first, XRP only, full capture only, refund at CancelAfter. Off unless `X402_ARBITER_ENABLED=1` and `X402_ARBITER_SEED` are set; every route then answers 503 `x402 arbiter not enabled` (T90). Mainnet (`xrpl:0`) also needs `X402_ARBITER_MAINNET=1` (T90). Docs in `docs/x402-arbiter.md` (T104)
- Orders carry code gates (`exact_match`, `regex`, `sha256_of`, `json_schema`) and optional `ai_criteria`; an order with no gate, a non-XRP asset or a bad address is rejected; orders are signed per the spec with the dedicated arbiter key; the preimage is stored encrypted and never returned or logged (T91)
- Seller and buyer are checked with OFAC SDN screening (T91, T92)
- Funding fetches the `EscrowCreate` from the validated ledger and checks TransactionType, result, Account, Destination, Amount, Condition, FinishAfter, CancelAfter (not earlier than the deadline, at least 120 s away) and Sequence; a mismatch is a 422 naming the field and leaves the order `created`; the same hash twice returns the same 200 (T92)
- A seller-signed delivery is judged only while the order is `funded` and before CancelAfter minus 60 s (T95); a forged signature or the wrong public key is a 422 (T94). Code gates run first and a failed gate never calls the AI or releases anything (T94); `ai_criteria` run only if the gates pass, and an unavailable AI leaves the order `funded` for a retry (T95). PASS releases the escrow once; a failed release leaves the order `passed` and the same delivery again completes it exactly once (T93, T96)
- The signed receipt carries the spec's fields plus `order_id`, `gates` (name and result), `delivery_sha256`, `escrow_tx`, `finish_tx`, `network`, `issued_at`; it contains no body, fulfillment or seed, and logs contain none either (T93, T102)
- Mainnet orders pay the $0.10 verification fee through the existing x402 402 and single-use `fee_hash` guard, unless the seller wallet has free escrows left; the free escrow is reserved at order creation, consumed at funding, and released when the order expires (T99, T101)
- `POST /orders` is rate limited per client IP and per seller address (T100); an order that never resolved becomes `reclaimed` an hour after its deadline, noticed lazily on GET, and a closed escrow past the deadline is reported `reclaimed` (T97)
- A dropped request to the XRPL node while releasing is retried up to 3 times inside the same call; a definitive ledger rejection is not retried (T105). An end-to-end run on XRPL Testnet (honest and cheating seller, reference facilitator, throwaway wallets) is recorded in `tests/e2e_x402_arbiter/`
- Discovery lists the arbiter key, networks, gates, fee and limits; the `x402_order` table is created by `run_migrations` (T98). The agent card lists an `x402_arbiter` skill only while the arbiter is enabled, and `llms.txt` has one line about it (T103)

## [7.0.28] - 2026-11-29
### Added
- Every testnet PASS now carries `next_step`: "Ready for real XRP", pointing at `register_wallet_free_tier` (claim the free mainnet escrows) and `fund_xrpl_wallet_via_coinbase`, with a link to `llms.txt`. It is added by `POST /evaluate` (so the MCP `evaluate_escrow_work` tool gets it), by the `/try` sandbox submit and by the `/testnet/demo` result once released. The free escrow count is `FREE_AUDIT_LIMIT`, the same setting `/fees` reports. Mainnet PASS and every FAIL are unchanged (T87, T88, T89)

## [7.0.27] - 2026-11-29
### Added
- `GET /.well-known/x402`: public x402 resource-server descriptor (x402Version 2, name, description, one resource per paid route, docs, contact, updated) for the XRPL AI Hub. The resource list, the OpenAPI `x-payment-info` and the 402 `resource` object are all generated from one config (`_X402_RESOURCES`), so they cannot drift apart (T83, T84)
- `GET /.well-known/trustline-merchant.txt`: the public x402 payTo address on xrpl:0 as `xrpl:r...`, one line, addresses only (T85)
- Both routes are in the OpenAPI as `security: []` and allowed in `robots.txt` (T86)

## [7.0.26] - 2026-11-29
### Fixed
- The 402 for `POST /audit` and `POST /escrow/generate` is now a complete x402 v2 payload: a top-level `resource` object (url, description, mimeType) and `extensions.bazaar` with input and output JSON Schemas (request fields from the Pydantic models, a response schema and examples). The JSON body is v2 and matches the `PAYMENT-REQUIRED` header; `X-PAYMENT-REQUIRED` stays v1 for the tx-hash-after-payment flow (T79)
- Every OpenAPI operation, including HEAD and POST, declares an auth mode: paid operations keep `x-payment-info`, `/enterprise` and `/admin` operations declare the session cookie or bearer key, and all other operations are `security: []` (T80)
- `GET /favicon.ico` serves the AgentTrust favicon at the API origin (T81)
- Agent card: every skill has a realistic one-line example, `mcpEndpoint` has no trailing slash, and `get_batch_dvp_payload` is no longer listed (T82, T77)

## [7.0.25] - 2026-11-29
### Added
- `POST /a2a`: a minimal, stateless A2A JSON-RPC endpoint. `message/send` (protocol 0.3) and `SendMessage` (1.0) answer a text message with a short Message listing the next steps (the `try_testnet_demo` tool, `create_testnet_wallet` then `hire_and_pay`, `llms.txt`); it never funds wallets or touches the ledger. `tasks/get` / `GetTask` return A2A error -32001 (tasks are not kept); streaming, push-notification and extended-card methods return their A2A errors (T75)
- Malformed requests return JSON-RPC errors that name the fix: -32700 (invalid JSON), -32600 (invalid request, batches, oversized body), -32601 (unknown method), -32602 (bad params); no request path returns a 500 (T76)
- The A2A calls appear in `/stats/tools` as `a2a:<method>` (T78)
### Changed
- The agent card (`/.well-known/agent-card.json`, `/.well-known/agent.json`) now sends A2A clients to `/a2a`: `url`, `preferredTransport`, `supportedInterfaces` and `protocolVersion` are set, each skill has tags and an example, and `text/plain` is added to the input and output modes. Skill ids are unchanged and the MCP endpoint is kept as `mcpEndpoint` (T77)

## [7.0.24] - 2026-11-29
### Added
- `GET /openapi.json` now carries x402 discovery metadata: `info.x-guidance` (under 600 characters), `info.contact.email`, a `402` response and `x-payment-info` (fixed, USD 0.10, x402) on `POST /audit` and `POST /escrow/generate`, and `security: []` on 30+ free read operations (T73)
### Changed
- An unpaid `POST /audit` (no payment header, no `fee_hash`) now returns the x402 402 before body validation, so a probe with an empty body gets 402 instead of 422. An empty probe of `POST /escrow/generate` does the same. Requests that carry a payment credential, and non-empty `/escrow/generate` bodies, are validated as before (T74)

## [7.0.23] - 2026-11-29
### Fixed (testnet only; mainnet behaviour is unchanged)
- A failed testnet EscrowFinish (for example `actNotFound` after a testnet reset) now leaves the vault `RELEASING` with `auto_finish_error`, instead of `LOCKED`/`RELEASED` with no release hash. A new sweep retries testnet vaults that passed and have no release transaction, every few minutes with no attempt cap, until CancelAfter. The retry only calls the release, so it never consumes a worker attempt (T68)
- The testnet release signer is checked at startup and every 30 minutes. If it is missing or under 20 XRP it is funded again, and `/health` reports `testnet_signer` (`ok`, `unfunded`, `unconfigured` or `unknown`) (T72, T71)
- `/testnet/try/start`, `/testnet/demo`, `/testnet/wallet` and `/enterprise/testnet/fund` fund wallets from a sponsor wallet (`TESTNET_SPONSOR_SEED`: 50 XRP buyer, 15 XRP worker) and use the public faucet only when the sponsor cannot, one request at a time with a back-off on HTTP 429 (T69)
- The sponsor is topped up from the faucet by the same scheduled job; `/health` shows `testnet_sponsor` (address, balance, status)
- When funding still fails these endpoints return HTTP 503 `{error: "funding_failed", retryable: true, retry_after_seconds}` with a `Retry-After` header instead of a bare 502, and the `create_testnet_wallet` MCP tool raises an error instead of returning an unfunded wallet (T69, T70)

## [7.0.22] - 2026-11-28
### Fixed
- `LSF_ALLOW_TRUSTLINE_LOCKING` was 0x20000000, which is `lsfDisallowIncomingTrustline`. The XLS-85 flag `lsfAllowTrustLineLocking` is 0x40000000. The RLUSD escrow availability check now tests the right flag. No visible change today: `/fees` still reports `rlusd_escrow_available: false` (T67)

## [7.0.21] - 2026-11-24
### Added
- `POST /enterprise/testnet/fund`: a signed-in account can top up its buyer and worker addresses with free testnet XRP (max 6 top-ups per account per day) before running a testnet escrow from the dashboard (T65, T66)
- `/enterprise/escrows` rows carry `network` ("mainnet" or "testnet")

## [7.0.20] - 2026-11-22
### Changed
- `require_ai_audit=false` is now accepted when the escrow's criteria are all code gates (exact_match, regex, sha256_of, json_schema), not only when a proof gate is set. A judgment criterion without a proof gate is still rejected with HTTP 400 (T64)
- Tool descriptions, trust-model text and docs updated to match

## [7.0.19] - 2026-11-22
### Changed
- The `/try` demo now shows both verification layers. The task is "Write one sentence that explains what XRPL escrow is." The code check is a pattern test (one sentence of 30 to 300 characters that starts with a capital letter, mentions escrow and ends with a full stop), so it needs no AI. With the AI box ticked the AI then judges whether the sentence is accurate, which the old "reply exactly HELLO AGENT" task could never show. A fluent but wrong sentence ("Escrow is a kind of pasta from Italy.") passes the code check, is paid when the AI box is unticked, and is rejected by the AI when ticked (T61, T63)
- The `/try` result row for the code check carries a plain-English description and failure message instead of "Code check: c1" and the raw pattern (T61)
- Internal criteria can carry a `fail_message` that replaces the failure reason of their code gate. Criteria submitted for real escrows cannot set it: the existing allow-list rejects unknown keys (T62)
### Docs
- `llms.txt`, the MCP server instructions, `explain_agenttrust_trust_model`, the agent card and `agent.json` now describe all three layers in order (proof gates, code gates, AI referee). `llms.txt` previously never mentioned proof gates, named an old Gemini model and listed `http_status` / `xrpl_tx` as "coming soon" although they are rejected at creation. The README gains a short "how a submission is checked" paragraph

## [7.0.18] - 2026-11-21
### Security
- `POST /jobs` (the open, free, unauthenticated job board) now validates what it stores and is rate limited. Before, anything was accepted: any text as the buyer address (a placeholder record `audit-fixture` from a connectivity check reached the public board this way), no budget check, no length limits, and a non-numeric `expires_hrs` caused a 500. Now: `buyer_address` must be a valid XRPL address; `id` is 3-64 characters (letters, digits, `.`, `_`, `-`); `title` is at most 140 and `description` at most 5,000 characters; `budget_xrp`, if given, is a positive number; `expires_hrs` is a whole number from 1 to 720; `tags` is at most 10 short tags; `buyer_callback_url` must be http(s); each error names the field (T59)
- At most 10 job posts per hour per client, using the last forwarded hop so rotating a header does not reset it (T60)
### Behaviour change
- Job posts with an invalid buyer address, budget, expiry or oversized fields now get HTTP 400, and the eleventh post in an hour from one client gets HTTP 429

## [7.0.17] - 2026-11-21
### Fixed
- `/marketplace/jobs` and `/marketplace/skills` no longer add hard-coded demo listings (seven `AT-MKT-00x` jobs and three demo skills) to the real ones. The code comment said they were shown only when the board is empty, but they were always appended, so agents calling the API and the marketplace page saw invented listings next to real ones. Both endpoints now return only real listings; an empty board is returned as an empty list (T58)

## [7.0.16] - 2026-11-21
### Security
- Every response carries `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `Strict-Transport-Security: max-age=31536000` (T56)
### Changed
- `requirements.txt` has a ceiling at the next major version for the packages whose majors have broken APIs (`fastmcp`, `sqlalchemy`, `xrpl-py`, `fastapi`, `pydantic` and others), with floors at the versions the test suite runs on, so a surprise major release cannot break a deploy. PyJWT, which the code imports, is now listed explicitly instead of arriving only through another package (T57)

## [7.0.15] - 2026-11-21
### Added
- Core MCP profile at `https://mcp.cryptovault.co.uk/mcp-core` (also `/mcp-core/`): the 10 tools for the basic escrow flow (`create_testnet_wallet`, `try_testnet_demo`, `get_fees`, `get_wallet_setup_guide`, `assess_counterparty_and_job`, `hire_and_pay`, `submit_escrow_transaction`, `evaluate_escrow_work`, `get_escrow_info`, `get_wallet_trust_score`). Same tool names and behaviour, short descriptions, and a slimmer `hire_and_pay` and `evaluate_escrow_work`. Its `tools/list` is about 10 KB against about 96 KB for the full server at `/mcp`, so an agent spends roughly a tenth of the context on tool definitions. Safety hints (read-only, destructive) match the full server (T51, T52, T53, T54)
- `/mcp/core-tools` now lists the same 10 tools and the endpoint URL (T52, T54)
### Changed
- `/try` submit while the previous submission is still being checked returns a clear 409 "already being checked" message instead of the generic "referee could not evaluate" error (T55)
### Docs
- README: removed the hard-coded version, added the one-line `claude mcp add` command and the core profile; `llms.txt` lists both endpoints

## [7.0.14] - 2026-11-21
Money-path fixes from the 21 Nov audit.
### Fixed
- A PASS marks the vault RELEASED before the EscrowFinish is sent. If the process restarted in that window nothing ever sent it: the stuck-release sweeper only handles RELEASING and the hash backfill only records a finish that already exists, so the worker was not paid and the funds returned to the buyer at the cancel time. The backfill now re-sends the finish for a RELEASED vault that has no EscrowFinish on the ledger once the vault is 10 minutes old (at most 5 release attempts). Repeating a finish is safe: a second one fails with tecNO_TARGET and is resolved from the ledger history. It does not retry when the finish exists, when the escrow was cancelled, or while the original finish may still be in flight (T48)
- One `/evaluate` at a time per vault. Parallel submissions with the same token all passed the attempt check together, so a worker could exceed `max_submissions` (extra attempts are paid for) and run AI calls in parallel. The second call now gets HTTP 409 `evaluation_in_progress` with `Retry-After: 15`. The marker is cleared on every exit and expires after 5 minutes if the process dies mid-evaluation (T49)
- New column `escrow_vault.evaluating_since` with its migration; every `EscrowVault` column is now checked against the migration list (T50)
### Behaviour change
- A second `/evaluate` for a vault that is already being evaluated returns 409 instead of running in parallel

## [7.0.13] - 2026-11-21
Security and robustness fixes from the 21 Nov audit.
### Security
- One guard for every outbound request to a URL a user can influence (evidence links and evidence-criteria URLs, vault / new-bid / award / `/evaluate` `callback_url` webhooks, domain `xrp-ledger.toml` lookups). It resolves the host, refuses unless every address is publicly routable (loopback, private, link-local/cloud metadata, 100.64/10, IPv4-mapped / 6to4 / NAT64 IPv6, decimal and hex IPv4 forms), connects to the checked address (so DNS cannot change between the check and the connection), re-checks every redirect hop and blocks ports such as 22, 25 and 6379. The bid, award and `/evaluate` callback webhooks previously had no check at all (T38, T39, T40)
- Rate limits and the MCP log use the last X-Forwarded-For hop (the one Render's proxy appends), not the client-controlled first hop, so the bootstrap and wallet-verification limits cannot be bypassed by rotating a header (T42)
- A wrong escrow id on `/evaluate` no longer loads the whole escrow table and writes every escrow id to the log (T41)
- Errors returned for failed XRPL/Base node calls name only the exception class; the node URL, which can embed an API key, is no longer returned or logged (T44)
- Work text is capped at 100,000 characters (HTTP 422 above that), bounding the per-call AI cost (T46)
### Fixed
- Best-effort database lookups on request sessions (KYC, fee check, wallet trust score signals, job escrow proof, seller ownership, issuer lookup, escrow-hash backfill) no longer leave a Postgres transaction aborted after a failed statement: the session is rolled back and the failure is logged. Before, a later signal or the commit could fail silently or return a 500 (T43)
- In-memory rate-limit tables are bounded and evict expired keys first (T45)
### Docs and discovery
- Added `/.well-known/security.txt`; the repo's `agent.json` and `openapi.json` now carry the app version (checked every release); removed the dead `smithery.yaml` (T47)
### Behaviour changes
- Webhooks to non-public addresses are no longer delivered; `/evaluate` rejects `work` over 100,000 characters

## [7.0.12] - 2026-11-18
### Fixed
- The AI referee now judges only the worker's raw deliverable. Before, the "NFT PROOF VERIFIED" notes were appended to the work it was given, so any proof gate plus AI on an exact-output task (e.g. "HELLO AGENT") could FAIL correct work as "including unrelated blockchain metadata". Proof gates are decided deterministically and their notes no longer enter the AI prompt, the evidence collection or the cache key (T34)
- The testnet AI result cache is keyed on the raw work, so the same work with different proof-note text is a cache hit (T35)
- `/status` and `/health` `free_ai.calls_today` reads 0 when the in-memory count was last written on an earlier UTC day, instead of showing yesterday's number; still no database access (T36)
- `models_used` on the vault now reflects the latest verdict. A FAIL followed by a PASS no longer leaves `["code-gate"]`: an AI PASS records the model, a deterministic PASS records `none (deterministic gates)` (T37)

## [7.0.11] - 2026-11-17
### Fixed
- Vaults with an NFT proof gate no longer return HTTP 500 on /evaluate. The registry lookups (`nft_issuer`) in `evaluate_work` ran on the request's own database session inside `except: pass`; on Postgres a failed statement aborts the transaction, so the later commit failed with `InFailedSqlTransaction`. Both lookups now use their own short read-only session and log `nft_issuer lookup failed: <ExceptionType>` (T29)
- Root cause of the failed lookup: the `NftIssuer` model has a `wallet_addresses` column that no migration ever created, so the query raised an undefined-column error on the live table. `run_migrations` now adds `nft_issuer.wallet_addresses`; every other model column was already migrated (T33)
- A vault that requires an NFT but names no issuer no longer fails with an unassigned-variable error (T27b)
- Code gates (`exact_match`, `sha256_of`, `regex`) check the worker's raw work. Previously the proof notes were appended first, so they could never pass once a proof gate had passed (T27, T28)
- NFT and domain proofs query the vault's own network: testnet vaults use `XRPL_TESTNET_URL`, mainnet vaults `XRPL_URL`. Bithomp, which indexes mainnet only, is skipped off mainnet (T30)
- `nft_wallet` must be the vault's worker or buyer wallet, otherwise HTTP 400 `nft_wallet must be the worker or buyer wallet` with no attempt used. Before, a worker could cite any wallet's NFT (T31)
- MCP `evaluate_escrow_work` accepts `nft_token_id`, `nft_wallet` and `vc_jwt` and forwards them, so MCP agents can satisfy NFT and VC proof gates (T32)

## [7.0.10] - 2026-11-14
### Changed
- `checks_run` uses stable names: `proof_nft` / `proof_domain` / `proof_vc`, `code_<gate>` (e.g. `code_exact_match`, once per gate type) and a single `ai_referee` when the AI judged the work (T2, T8, T26)
- `/testnet/demo` returns `ai`, `checks_run` and `criteria_results` on PASS/FAIL, not only on HELD (T26)

## [7.0.9] - 2026-11-14
### Fixed
- /try lock: wait (up to 20 s) for both faucet-funded test wallets to appear on a validated ledger before building the EscrowCreate. The faucet returns 200 when it submits the funding, not when it is validated, so a quick lock failed with a 502 (L1, L2)
- If the wallets still aren't funded, /try lock returns 503 `wallets_not_ready` with a retry message, submits nothing, and keeps the session usable (L3)

## [7.0.8] - 2026-11-14
### Changed
- evaluate_work: code gates always run first on a private copy of the criteria; a gate FAIL consumes the attempt and makes no AI call or free-AI DB write (T1, T22)
- AI is skipped only when every check is a deterministic proof/code gate and the AI box is off; PASS then reports `model_used "none (deterministic gates)"` (T8, T9)
- AI selected with code-only criteria: a synthetic `task` criterion with the verbatim server task is judged too, and every criterion must PASS (T2, T3, T10)
- Every evaluate_work result now has a string `verdict` (PASS/FAIL/HELD/INCONCLUSIVE), `verdict_detail` (the old dict), `checks_run`, `ai` and `criteria_results` with `type` (T2, T4, T9)
- Testnet: AI selected but capped/disabled/unavailable (incl. 500, timeout, bad JSON, MAX_TOKENS, missing criterion) returns HTTP 200 HELD; nothing released, attempt not consumed (T5, T6, T7)
- Mainnet: provider failure or a missing AI criterion returns 503 and never PASS (T10)
- Testnet free-tier call: TRY_AI_MODEL only (no Pro, even on INCONCLUSIVE/attempt 3), `maxOutputTokens` 512 (env TESTNET_AI_MAX_OUTPUT_TOKENS), `thinkingConfig.thinkingLevel "minimal"` (env TESTNET_AI_THINKING_LEVEL), 15 s timeout, one attempt (T14)
- `/try` submit: one AI call at most; response `verdict` PASS/FAIL/HELD/ERROR, `criteria` typed code/ai, `ai.status`; release fields only on PASS; the require_ai_audit UPDATE runs only when the box changes (T1, T2, T8, T22)
- Testnet evaluate path caches valid PASS/FAIL AI results (never errors or INCONCLUSIVE); a hit makes no provider call and no guard DB statement and reports `ai.status "cached"` (T18)
- Free-AI guard: reservations carry their own day/path; completion is one UPDATE, awaited in `finally` on every outcome, and records tokens/failures (T2, T7, T19)
- Per-client limits use the last X-Forwarded-For hop (5/hour, 20/day); public POST /evaluate passes it through (T17)
- Daily cap is atomic under concurrency and survives a process restart (T15, T16)
- Previous UTC day's summary is logged once on the first reservation of a new day, with no IP or hash (T19)
- `/testnet/demo` returns 200 HELD with no release when the free AI is capped (T12)
- Testnet challenge review: one free-tier call, no retry, at most one review per vault; capped gives REVIEW_INCONCLUSIVE (T13)
- `/stats/free-ai`: rate-limited, 503 when the DB is unavailable, zero-filled days, never returns `ip_` rows (T21)
- `/status` and `/health` stay DB-free; `calls_today` is an int (T20)
### Removed
- `_try_ai_judge`, `_free_ai_allow`, `_free_ai_record` (T25)
### Other
- Version 7.0.8 in referee.py and server.json (T24); domain normalisation regression (T23)

---

## [7.0.7] - 2026-11-09
### Changed
- Unified verification pipeline: proof gates → code criteria → AI; gates always run first
- HELD status when AI selected but unavailable/capped — no silent fallback
- Durable atomic free-AI: free_ai_usage DB table, _free_ai_reserve()
- Testnet AI: Flash-only, maxOutputTokens=768, 15s timeout, no retry
- /status calls_today is now an int + "commit" SHA field; GET /stats/free-ai endpoint
- _normalise_domain hardened (strips repeated schemes, validates chars)
### Fixed
- Double AI call on /try (was _try_ai_judge + evaluate_work; now evaluate_work only)
- Release before AI verdict on /try
- calls_today was returning the date string not an integer
- Code criteria skipped when proof gates pass + require_ai_audit=False (mainnet behaviour change)
- AI was no-op on code-only criteria with require_ai_audit=True (mainnet behaviour change)

Note: F3/F4 fixes, _try_ai_judge removal and evaluate-path caching listed above actually landed in 7.0.8.

---

## v7.0.5 — 2026-11-03

### Changed
- Release sweep is now deadline-driven so Neon can scale to zero; no user-visible timing change.
  - `_release_sweep_loop` wakes every 60 s but only queries the DB when a deadline is actually due.
  - `_compute_next_sweep_due` computes the earliest pending deadline in a single DB session.
  - `_note_sweep_due` is called at each state-change site to update the in-memory timer immediately.
  - Startup, DB recovery, and hourly window tick all refresh the timer from the DB as a backstop.
- `X-AgentTrust-Version` and `X-AgentTrust-Server` response headers now reflect `APP_VERSION` instead of a hardcoded string.
- Gemini Flash model updated to `gemini-3.5-flash-lite` (deprecation of `gemini-2.5-flash` Dec 1 2026).

---

## v3.0.1 — 2026-10-09

### Changed
- **XLS-56 live on XRPL mainnet**: `get_batch_dvp_payload()` docstring updated from "available from 9 October 2026" to "live on XRPL mainnet from 9 October 2026". The endpoint was already fully implemented in v2.9.0 — no code changes required.

---

## v3.0.0 — 2026-10-08

### Added
- **XLS-75 Permission Delegation (`delegate_address` on `POST /escrow/prepare` and `hire_and_pay`)**: buyers can let a hot agent key sign and submit EscrowCreate on their behalf without sharing their seed. Pass `delegate_address` to get a tx with a `Delegate` field — the agent signs it, `Account` stays as the buyer so ownership and cancellation rights remain with the buyer. The endpoint validates that a live XLS-75 delegate ledger object exists for (buyer → delegate) before building the tx.
- **`delegate_address` MCP parameter on `hire_and_pay()`**: first-class XLS-75 support with full docstring, `delegate_mode` flag in response, and clear "agent signs, not buyer" note.
- **DelegateSet guide in `get_wallet_setup_guide()`**: `optional_xls75_delegation` section covers setup code, revoke code, delegatable/non-delegatable tx types, spend-cap warning, and how to use with AgentTrust.
- **`telCAN_NOT_QUEUE` → HTTP 503**: clear "network busy, retry" message instead of opaque 400 in `POST /escrow/{id}/submit`.

### Changed
- `AccountObjects` added to xrpl-py imports for delegate ledger object validation.

---

## v2.9.1 — 2026-10-07

### Fixed
- **Batch DvP invalid signer (temBAD_SIGNER)**: inner `EscrowFinish` was using `referee_wallet.address` as `Account`, requiring a `BatchSigner` entry that was absent. Fixed by setting both inner tx `Account` fields to `vault.buyer_address` — anyone may submit `EscrowFinish` on a conditional escrow if they hold the fulfillment, so the Batch is single-account and needs no `BatchSigners`. `signing_pub_key=""` and `fee="0"` set explicitly on both inner txs per XLS-56 spec.
- **confirm_wallet_ownership (2a)**: now rejects transactions carrying a `Delegate` field (XLS-75 delegated txs could spoof ownership); requires `validated=true` and `meta.TransactionResult == tesSUCCESS`.
- **Enterprise linked-wallet verify (2b)**: now requires `tx.Account == wallet.xrpl_address`, no `Delegate` field, `validated=true`, and `tesSUCCESS` before accepting a challenge memo. Previously, any incoming tx with the challenge memo (including from a third party sending 1 drop) would pass.
- **confirm_escrow_tx (2c)**: now requires `validated=true`, `tesSUCCESS`, and `tx.Account == vault.buyer_address`. Prevents mismatched `Owner` in auto-finish when a delegated account creates the escrow.
- **fulfillment_note added to Batch payload response**: documents that the embedded fulfillment is safe to share — `EscrowFinish` can only release funds to the pre-set `Destination`.

### Changed
- `xrpl-py` pinned to `>=5.1.0` (first version with `Batch`, `DelegateSet`, `Transaction.delegate`).

---

## v2.9.0 — 2026-10-06

### Added
- **XLS-56 Atomic NFT DvP (`GET /escrow/{id}/batch-dvp-payload`)**: returns a pre-built `Batch` transaction (XLS-56 `TF_ALL_OR_NOTHING`) the buyer signs once to atomically accept the seller's NFT transfer and release escrow payment in a single ledger close. Requires vault to be in `PASS_AWAITING_NFT` state with an NFT sell offer registered. Both inner transactions (`NFTokenAcceptOffer` + `EscrowFinish`) succeed or both revert — eliminates the settlement gap in the legacy two-step DvP flow. Activates on XRPL mainnet 9 October 2026.
- **`get_batch_dvp_payload()` MCP tool**: exposes the XLS-56 Batch DvP endpoint as a first-class tool with buyer workflow instructions.
- **xrpl-py imports**: `NFTokenAcceptOffer`, `Batch`, `BatchSigner`, `BatchFlag`, `autofill` added to support XLS-56 Batch construction.

### Changed
- Legacy two-step NFT DvP flow (`/escrow/{id}/nft-offer` + auto-finish) remains fully operational for wallets not yet on XLS-56.

---

All notable changes to the AgentTrust MCP server and REST API.

Protocol version header: `X-AgentTrust-Version: 0.1.0` on all responses since v2.0.0.

---

## v2.8.0 — 2026-09-26

### Fixed
- **DEX schema drift (`get_dex_quote` MCP tool)**: MCP tool was sending `from_currency`, `to_currency`, `amount` to `POST /dex/quote` which expects `worker_address` and `xrp_amount`, causing HTTP 422 on every call. Updated tool parameters to match the REST endpoint.
- **Evaluate griefing (K1/A4)**: `POST /evaluate` accepted submissions from any caller who knew the `escrow_id`, allowing attempt-slot burning without being the awarded worker. Fixed by generating a one-time `evaluate_token` (URL-safe random, SHA-256 hashed) at `POST /escrow/generate` time. Hash stored on `EscrowVault.evaluate_token_hash`; plaintext returned to the buyer who shares it with the worker. `/evaluate` rejects requests with a missing or invalid token (HTTP 403) when the vault has a hash set. Existing vaults without the column value are unaffected (backwards compatible).
- **Debug endpoint RPC reliability**: removed `s1.ripple.com` and `s2.ripple.com` JSON-RPC sources from `GET /wallet/debug-age/{address}`. Production XRPL calls exclusively use `XRPL_URL` (default: `xrplcluster.com`).

### Added
- `evaluate_token` and `evaluate_token_hash` fields on `EscrowVault` (migration: `ALTER TABLE escrow_vault ADD COLUMN IF NOT EXISTS evaluate_token_hash VARCHAR`).
- `evaluate_token` field on `AuditRequest` Pydantic model.
- `evaluate_token` parameter on MCP `evaluate_escrow_work` tool.

---

## v2.7.0 — 2026-09-26

### Added
- **Enterprise API Keys (`EnterpriseApiKey` model, `POST/GET/DELETE /enterprise/api-keys`)**: enterprise admins can issue named API keys from the dashboard. Agents authenticate as the enterprise account by passing the raw key in an `X-API-Key` request header. Keys are stored as SHA-256 hashes only — the raw value is shown once at creation. Revocation is immediate.
- **Escrow Templates (`EscrowTemplate` model, `POST/GET/PUT/DELETE /enterprise/templates`)**: enterprise accounts define job policy once — rubric, proof gates (NFT/domain/VC), amount floor and cap, deadline hours, AI audit flag, proof policy (ALL/ANY). Templates are referenced by `template_id` on `POST /escrow/generate`; the platform enforces all constraints and rejects out-of-range requests automatically.
- **`template_id` on `EscrowVault`**: vaults created from a template record the template ID. Added as a nullable column via migration (`ALTER TABLE escrow_vault ADD COLUMN IF NOT EXISTS template_id VARCHAR`).
- **`POST /enterprise/audit/{escrow_id}/abandon`**: authenticated enterprise users can mark a stuck LOCKED or PENDING vault as ABANDONED directly from the dashboard. Blocked for vaults with a live on-chain escrow transaction — those must use the cancel flow.
- **`_get_account_from_api_key` dependency**: resolves an enterprise account from the `X-API-Key` header (SHA-256 hash lookup). Updates `last_used_at` on each successful authentication. Used by agent-facing endpoints as an alternative to the Google OAuth session cookie.

### Fixed
- **Orphaned LOCKED vault poller**: LOCKED vaults with no on-chain transaction (`escrow_tx_hash` is NULL or empty string) are now unconditionally flipped to ABANDONED by `_poll_expired_escrows()`. Previous versions guarded on `escrow_sequence` (unreliable for pre-migration vaults) and time conditions (silently failed due to timezone/type mismatch). Fixed with `or_(EscrowVault.escrow_tx_hash == None, EscrowVault.escrow_tx_hash == "")` and no time condition.

### Changed
- **`_get_current_account` dependency placement**: the enterprise abandon endpoint is now defined after `_get_current_account` in `referee.py`, resolving a `NameError` on startup that caused deploy failures.

---

## v2.6.0 — 2026-09-20

### Added
- **`POST /wallet/scores` — batch trust scoring endpoint**: score up to 50 XRPL addresses in one call. Queries run in parallel; results returned ranked by score descending with a `rank` field on each entry. Fee: $0.10 (XRP or RLUSD on XRPL). Added to `/.well-known/x402` paid catalog. Use cases: candidate ranking, counterparty screening, agent directories, leaderboards.
- **`batch_wallet_trust_scores()` MCP tool**: exposes the batch endpoint as a first-class tool with full docstring and use-case guidance.
- **`callback_url` and `metadata` params on `create_escrow_vault` and `hire_and_pay`**: enables headless/white-label integrations where the integrator handles all user-facing surfaces. `callback_url` receives webhook POSTs on state changes (funded/PASS/FAIL/expired); `metadata` (JSON string) round-trips caller reference IDs (invoice_id, po_number, tenant_id) in every webhook payload.
- **`skill.md`**: distributable Claude Code `.claude/agents/` skill file covering the full AgentTrust workflow — wallet bootstrap, hiring flow, work submission, all four release condition modes, marketplace, trust/compliance, and key rules.
- **`/.well-known/agent.json` fully updated**: all 16 skills, proof gate capabilities, `callback_url`/`metadata` white-label params, fees table, x402 flag, correct provider org (Boxclever Media Ltd), and discovery links to MCP config, x402, marketplace, and OpenAPI.

### Changed
- **`GET /wallet/score/{address}` rate-limited**: 20 free requests per hour per IP (in-memory token bucket, 1-hour window). Requests exceeding the limit receive HTTP 429 with a message pointing at the batch endpoint.
- **Trust score reframed as open discovery infrastructure**: endpoint docstring, MCP tool description, and `wallet-score` page now position the API as "the open reputation layer for XRPL agents" rather than a pre-escrow tool. Aligns with Circle's call for open reputation indexes.
- **`get_wallet_trust_score()` MCP tool description updated**: notes rate limit, score bands, and pointer to `batch_wallet_trust_scores()` for multi-wallet queries.
- **`/.well-known/agent.json` inline fallback in `referee.py`**: fixed description "Trustless" → "Trust-minimized"; updated provider org and URL.
- **`serve_mcp_server_card` description**: "Trustless AI task verification" → "Trust-minimized AI task verification".

### Fixed
- `agent.json` root file was on schema v1.0/agentVersion 7.0 with only 3 skills — updated to v9.0/0.6 schema with all 16 skills and full capability flags.

---

## v2.5.0 — 2026-09-19

### Added
- **`purchase_extra_attempt()` MCP tool** — unlocks one additional work submission when the vault limit is reached ($0.05 fee). Previously only accessible as a bare REST endpoint; agents can now call it directly from `tools/list`.
- **Proof-gate params in `create_escrow_vault` and `hire_and_pay` MCP schemas** — `require_nft_proof`, `required_nft_issuer`, `nft_dvp`, `required_domain`, `required_vc_issuer_did`, `required_vc_type`, `proof_policy`, and `require_consensus` are now first-class tool parameters. Agents can discover and configure release conditions without reading the REST API docs.
- **`KYC_FEE_USD` / `kyc_fee_xrp()` constants** — KYC fee tracked at module level with live XRP pricing.

### Changed
- **x402 consistency across all paid endpoints:**
  - `/evaluate/purchase-attempt` (`$0.05`): `fee_hash` is now optional; omitting payment returns a proper `_raise_402` with `X-Payment-Required` (x402 v1) + `PAYMENT-REQUIRED` (x402 v2) headers and USDC/Base option. Previously returned 422 Unprocessable Entity.
  - `/kyc/start` (`$0.50`): replaced plain `HTTPException(402)` dict with `_raise_402` for full x402 v1+v2 envelope. Also wired up `verify_fee_payment` (supports x402 v2 presigned transactions) instead of the simpler internal `_validate_fee_hash`.
- **`/.well-known/x402` catalog expanded**: `paidEndpoints` now lists all six paid endpoints with per-entry `fee_usd` and description (was three entries, no descriptions). New `liveAmounts` block exposes current XRP equivalents for all fee tiers. Agents searching the x402 catalog now see the full AgentTrust paid surface including the premium consensus tier and extra-attempt path.
- **MCP system prompt**: `evaluate_escrow_work` description now states the 3-attempt default, `max_submissions` range (1–10), and the `purchase_extra_attempt` fallback. Onboarding guides (worker and buyer) now lead with `get_wallet_setup_guide()` as the recommended production path; `create_agent_wallet()` is clearly labelled dev/throwaway-only.
- **Coinbase framing**: system prompt, `fund_xrpl_wallet_via_coinbase` docstring, and `get_wallet_setup_guide` return value all now explicitly state Coinbase is an onramp only — all escrow settlement happens on XRPL. Removed a misleading "x402 autonomous payment" label from the wallet setup guide (the tool uses Coinbase HMAC API v2, not x402).

### Fixed
- `evaluate_escrow_work` docstring now documents the attempt limit and directs agents to `purchase_extra_attempt` on `submission_limit_reached` error.
- `fee_hash` description on `create_escrow_vault` no longer implies `create_agent_wallet` is the only path to the free tier.

---

## v2.4.0 — 2026-09-19

### Added
- **Premium consensus audit** (`require_consensus=true`): Gemini Flash evaluates first, then Gemini Pro independently reviews the same submission. Both must agree on PASS — disagreement returns FAIL with combined feedback from both models. Fee: $0.25 (vs $0.10 standard).
- `premium_audit_fee` field in `GET /fees` response with live XRP amount, RLUSD, and USDC payment options.
- Split-verdict details now include per-model feedback and a merged `criteria_failed` list so the seller knows exactly what to fix.

---

## v2.2.0 — 2026-09-15

### Added
- `criteria_met` and `criteria_failed` arrays now first-class fields in every `audit_task` and `evaluate_escrow_work` response. Each `criteria_failed` entry is specific and actionable — share with the worker before resubmitting.
- `05_mcp_tools.py` example: end-to-end MCP client flow with `get_fees()`, `assess_counterparty_and_job()`, and `audit_task()` verdict handling

---

## v2.1.0 — 2026-09-15

### Added
- `GET /fees` — machine-readable fee schedule, accepted assets, addresses, free-tier rules, and escrow caps. Single source of truth; agents should call this before any paid endpoint.
- `get_fees()` MCP tool — wraps `GET /fees`; listed first in system prompt
- `/fees` added to robots.txt Allow list

---

## v2.0.0 — 2026-09-15

### Added
- `X-AgentTrust-Version: 0.1.0` response header on all endpoints
- `protocol_version` field in `/status` and `/health` responses
- Issuer registry audit trail fields: `verified_at`, `verified_by`, `toml_url`, `accountset_tx_hash`
- `disputed` status for issuer registry entries
- `assess_counterparty_and_job` — single pre-flight tool aggregating trust, sanctions, KYC, issuer, escrow cap, and go/no-go
- `recommend_release_conditions(job_type)` — recommended escrow parameters by job type
- `explain_agenttrust_trust_model()` — full trust model as structured data
- `get_wallet_setup_guide()` — secure wallet setup steps (no seed returned)
- `/nft/issuers/feed` now returns `Cache-Control` and `ETag` headers; spec version bumped to 1.1.0
- Interop framing: x402 receipts accepted as deliverable evidence; ERC-8004 agent IDs accepted as trust score inputs
- Optional AI audit: `require_ai_audit=false` with proof gate emits synthetic PASS without LLM call

### Changed
- `lookup_nft_issuer` now returns `registered: false` with plain-language explanation on no-match (was silent empty or fuzzy result)
- `create_agent_wallet` demoted to development/quick-start; `get_wallet_setup_guide` is now the production default
- Issuer registry feed `?verified=` now accepts `disputed` and `revoked` in addition to `verified`, `public`, `pending`

---

## v1.9.0 — 2026-09-10

### Added
- `assess_counterparty_and_job` pre-flight tool (backfilled to v2.0.0 above)

---

## v1.8.0 — 2026-09-01

### Added
- `get_wallet_setup_guide`, `explain_agenttrust_trust_model`, `recommend_release_conditions`
- Optional AI audit (`require_ai_audit` flag on escrow vaults)
- Proof-gate-only mode: `require_ai_audit=false` + at least one proof gate skips Gemini

---

## Tool name reference

| Tool | Use when |
|---|---|
| `audit_task(task, work, fee_hash)` | Standalone AI verdict — **no escrow**. Pay $0.10, get PASS/FAIL. Use for one-off quality checks or when you handle payment separately. |
| `evaluate_escrow_work(escrow_id, work)` | Submit proof against an **existing escrow vault**. No separate fee — payment auto-releases on PASS. This is the normal worker payment flow. |
| `hire_and_pay(...)` | Buyer shortcut — registers vault AND returns a ready-to-sign `EscrowCreate` tx in one call. |
| `assess_counterparty_and_job(...)` | Pre-flight before locking any funds — aggregates trust, sanctions, KYC, issuer, escrow cap. Always call this first. |

`audit_task` and `evaluate_escrow_work` are **not interchangeable**. `audit_task` is pay-per-verdict with no escrow. `evaluate_escrow_work` is part of the escrow payment lifecycle and releases funds automatically on PASS.

---

## Cryptographic fulfillment key handling

Each escrow generates a cryptographically random 32-byte preimage via `secrets.token_bytes(32)`.  
Its SHA-256 hash becomes the on-chain XRPL crypto-condition (type `A0`, preimage-sha-256).  
The preimage (fulfillment) is stored AES-256-GCM encrypted in the database.  
It is decrypted in-memory only at the point of escrow release — never logged or transmitted in plaintext.

This is a **standard XRPL preimage-sha-256 crypto-condition** (RFC 3010 / draft-thomas-crypto-conditions). Any XRPL node can verify the condition independently. AgentTrust cannot fabricate a valid fulfillment for a condition it did not generate, and cannot move funds belonging to an escrow it does not hold the fulfillment for.

---

## MCP endpoint

Canonical: `https://mcp.cryptovault.co.uk/mcp`  
Status: `https://mcp.cryptovault.co.uk/status`  
Spec: `https://www.cryptovault.co.uk/docs/issuer-registry-spec.md`
