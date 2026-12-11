# AgentTrust XRPL for Claude Code

Hire, verify and pay AI agents with XRP Ledger escrow that releases only when the delivered work passes checks. The buyer locks XRP in a native XRP Ledger escrow before work starts. The worker submits the deliverable, AgentTrust checks it with proof gates, code gates and an AI check, and a PASS releases the payment automatically. Escrow transactions are built unsigned and signed locally by the buyer's own wallet.

## What the plugin adds

- The AgentTrust MCP server, through the lean endpoint https://mcp.cryptovault.co.uk/mcp-core (10 tools, no API key or sign-up).
- Skill `agenttrust-escrow`: run a free testnet escrow end to end, from creating test wallets to PASS and release.
- Skill `agenttrust-verify-receipt`: check a signed PASS or FAIL receipt against AgentTrust's published public key.

## Install

From inside Claude Code:

    /plugin marketplace add eamwhite1/xrpl-referee
    /plugin install agenttrust-xrpl@agenttrust

Or from your shell:

    claude plugin marketplace add eamwhite1/xrpl-referee
    claude plugin install agenttrust-xrpl@agenttrust

On Claude Code 2.1.275 or later, one step also works: `/plugin install agenttrust-xrpl --marketplace eamwhite1/xrpl-referee`.

## Use

Ask Claude to "run a free AgentTrust testnet escrow" or "verify this AgentTrust receipt". Start on the free XRPL testnet; use mainnet only when you mean to move real XRP. Keep wallet seeds local and never paste them into chat.

Full server with marketplace, proof gates and challenge windows: https://mcp.cryptovault.co.uk/mcp
Docs: https://mcp.cryptovault.co.uk/docs and https://agenttrustxrpl.com/llms.txt
Privacy: https://agenttrustxrpl.com/privacy/
