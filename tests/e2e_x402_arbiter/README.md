# x402 arbiter: XRPL Testnet end to end

Run on 2026-11-29 on XRPL **Testnet** with throwaway wallets only (no real XRP). The third-party reference
(`x402-auth-capture-xrpl`, repo `Meredithhelipigeon/x402-xrpl-auth-capture`, cloned read-only into /tmp) supplied the facilitator,
the buyer flow and the e2e script, all run locally. The hosted facilitator was not used. The seller is the reference seller with
one change (`seller.ts` here): its `terms` carry an AgentTrust code gate instead of a Misa listing. The arbiter is this repo's
code (`x402_arbiter.py`) running locally on port 4030 with `X402_ARBITER_ENABLED=1` and a freshly generated test
`X402_ARBITER_SEED`; the release signer was a second fresh test wallet. Seeds are not recorded anywhere in this directory.

Files: `honest.txt` and `cheat.txt` (the e2e script output), `arbiter-requests.txt` (request lines our arbiter served),
`facilitator-events.txt` (reference facilitator and reclaim watcher), `seller.ts`, `run_local_arbiter.py` (sqlite launcher),
`proxy-preload.mjs` (sandbox only: routes the xrpl.js WebSocket through the environment's HTTPS proxy).

## Honest seller: PASS, released once
* EscrowCreate: https://testnet.xrpl.org/transactions/614294D660911E57CE03EC5C584C8C5C61289D84E16997707FBD62D431FCB311
* EscrowFinish (arbiter's release signer): https://testnet.xrpl.org/transactions/C9DE3820C97ACFFC65B934FD991C6A304A6EF2E76A7E66B95251EEE801AF5A26

All 8 checks passed: quote delivered, escrow locked, receipt verified by the stock `verifyReceipt` against the arbiter address, verdict
PASS, EscrowFinish validated, seller up by exactly the price (1,000,000 drops), buyer down by price plus the 12-drop fee, escrow closed.

## Cheating seller: FAIL, nothing released, refunded at CancelAfter
The seller delivered `{"price": -1, ...}`, which fails the `json_schema` gate.
* EscrowCreate: https://testnet.xrpl.org/transactions/1E9C223A08F6886E93B52E94C767B5E3DC0323F0044EACEF61FEA34E2D96B7E0
* EscrowCancel (reclaimed by the reference facilitator's watcher): https://testnet.xrpl.org/transactions/A6D273BD0BE286EE0F1D6AFB01304E034B6FF4BDA6AE5F8F39B1A64E779B89FB

Receipt verdict FAIL ("g1 (json_schema): The delivery is not valid JSON that satisfies the required schema."), no EscrowFinish, the
escrow still held after the verdict, the buyer back to its start balance minus the 12-drop fee, the seller received nothing.
**One check in `cheat.txt` is marked FAIL ("watcher reclaimed the escrow") and that is a timing mismatch, not a behaviour fault:**
the reference script stops waiting 300 s after the delivery, because the reference stub locks for 150 s. Our minimum lock is 300 s,
so the watcher's EscrowCancel landed a few seconds after the script gave up. It validated (tesSUCCESS) and the escrow is gone from the ledger.

## A bug this run found and fixed
In an earlier honest run (not kept as a transcript) the arbiter's EscrowFinish failed once with `XRPLRequestFailureException`, a
dropped request to the public node, and the stock buyer does not resend the delivery, so the escrow would have refunded. The
arbiter now retries a dropped request up to 3 times inside the same call before returning PASS without a finish hash (test T105).
The honest run above is the rerun after that fix. For the failed attempt's order, the finish was re-submitted by hand with a script
using the same release signer (outside the arbiter), which validated.
