#!/usr/bin/env node
// verify-receipt.mjs: check an AgentTrust signed escrow receipt offline.
// Zero dependencies (Node 18+ WebCrypto). Usage:
//   node verify-receipt.mjs <receipt.jws | file containing it> [jwks.json]
// With no jwks file it fetches https://mcp.cryptovault.co.uk/.well-known/jwks.json once.
// Exit code 0 = signature valid, 1 = invalid, 2 = usage or input error.
import { readFileSync, existsSync } from "node:fs";

const [arg, jwksPath] = process.argv.slice(2);
if (!arg) { console.error("usage: node verify-receipt.mjs <receipt|file> [jwks.json]"); process.exit(2); }
const raw = existsSync(arg) ? readFileSync(arg, "utf8") : arg;
const jws = (raw.match(/eyJ[\w-]+\.[\w-]+\.[\w-]+/) || [])[0];
if (!jws) { console.error("no compact JWS found in input"); process.exit(2); }

const b64u = (s) => Buffer.from(s.replace(/-/g, "+").replace(/_/g, "/"), "base64");
const [h64, p64, s64] = jws.split(".");
const header = JSON.parse(b64u(h64).toString("utf8"));
const claims = JSON.parse(b64u(p64).toString("utf8"));
if (header.alg !== "ES256") { console.error("unexpected alg " + header.alg); process.exit(1); }

const jwks = jwksPath
  ? JSON.parse(readFileSync(jwksPath, "utf8"))
  : await (await fetch("https://mcp.cryptovault.co.uk/.well-known/jwks.json")).json();
const jwk = jwks.keys.find((k) => k.kid === header.kid);
if (!jwk) { console.error("no key with kid " + header.kid); process.exit(1); }

const key = await crypto.subtle.importKey("jwk", jwk, { name: "ECDSA", namedCurve: "P-256" }, false, ["verify"]);
const ok = await crypto.subtle.verify({ name: "ECDSA", hash: "SHA-256" }, key, b64u(s64), new TextEncoder().encode(h64 + "." + p64));

const pick = ["vct", "status", "verdict", "payment_id", "network", "payer", "psp_confirmation_id", "network_confirmation_id", "reference", "error"];
console.log(ok ? "VALID signature from " + (claims.iss || "?") + " (kid " + header.kid + ")" : "INVALID signature");
if (!ok) process.exit(1);   // never print claims that did not verify
for (const k of pick) if (claims[k] !== undefined) console.log("  " + k + ": " + (typeof claims[k] === "object" ? JSON.stringify(claims[k]) : claims[k]));
if (claims.iat) console.log("  issued: " + new Date(claims.iat * 1000).toISOString());
console.log("Note: a valid signature proves AgentTrust issued these claims. It does not prove the escrow still exists; POST /receipts/verify checks live drift.");
process.exit(ok ? 0 : 1);
