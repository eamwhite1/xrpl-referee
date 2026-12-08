// Pays an MPP "xrpl" charge challenge (pull mode) with Ripple's xrpl-mpp-sdk and prints the result as JSON.
// Usage: MPP_E2E_SEED=s... [MPP_E2E_RPC_URL=wss://...] node pay.mjs <server-url> [network]   (testnet only; the seed is read from the environment, never printed)
import { Receipt } from 'mppx'
import { Mppx } from 'mppx/client'
import { challengeSafeFetch, charge } from 'xrpl-mpp-sdk/client'

const [serverUrl, network = 'testnet'] = process.argv.slice(2)
const seed = process.env.MPP_E2E_SEED
if (!serverUrl || !seed) {
  console.error('usage: MPP_E2E_SEED=s... node pay.mjs <server-url> [network]')
  process.exit(2)
}
const events = []
const mppx = Mppx.create({
  fetch: challengeSafeFetch(),
  polyfill: false,
  methods: [charge({ seed, mode: 'pull', network, ...(process.env.MPP_E2E_RPC_URL && { rpcUrl: process.env.MPP_E2E_RPC_URL }), onProgress: (e) => events.push(e.type ?? e.stage ?? 'event') })],
})

const response = await mppx.fetch(`${serverUrl}/audit`, {
  method: 'POST',
  headers: { 'content-type': 'application/json' },
  body: JSON.stringify({
    task: 'Write one sentence that explains what XRPL escrow is.',
    work: 'XRPL escrow locks funds on the ledger until a condition is met, so neither side can walk away with the money.',
  }),
})
const text = await response.text()
let body
try { body = JSON.parse(text) } catch { body = text }
let receipt = null
try { const r = Receipt.fromResponse(response); receipt = { method: r.method, reference: r.reference, status: r.status } } catch {}
console.log(JSON.stringify({ status: response.status, verdict: body?.verdict, receipt, events, body: response.ok ? undefined : body }))
process.exit(response.ok ? 0 : 1)
