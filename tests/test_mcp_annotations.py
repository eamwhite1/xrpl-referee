"""tools/list annotations and the money-safety first sentences (7.0.38). Reads the registered tools, not the source text."""
import asyncio

import mcp_server as M

UNSIGNED = "Never signs, holds keys or moves funds: returns an unsigned XRPL transaction for the caller's own wallet to sign."
RELAY = "Relays a transaction the caller already signed locally. This call receives only the signed blob, never a private key."


def _tools(server):
    return {t.name: t for t in asyncio.run(server.list_tools())}


def test_t136_tools_list_annotations_match_what_each_tool_does():
    t = _tools(M.mcp)
    a = lambda n: t[n].annotations
    assert a("verify_wallet_domain").readOnlyHint is True and a("verify_wallet_domain").idempotentHint is True      # reads the ledger and the toml
    assert a("verify_wallet_domain").destructiveHint is False
    assert a("create_escrow_vault").destructiveHint is False and a("create_escrow_vault").readOnlyHint is False     # a record, no funds move
    for n in ("submit_escrow_transaction", "evaluate_escrow_work", "fund_xrpl_wallet_via_coinbase"):
        assert a(n).destructiveHint is True, n                                                                       # unchanged
    # batch_wallet_trust_scores consumes a single-use fee hash on mainnet (a PaymentLog row), so it is not read-only
    assert a("batch_wallet_trust_scores").readOnlyHint is False and a("batch_wallet_trust_scores").idempotentHint is False
    assert a("get_wallet_trust_score").readOnlyHint is True and a("get_wallet_trust_score").idempotentHint is True   # unchanged
    assert len(t) == 52


def test_t136_the_money_safety_sentences_open_the_right_descriptions_and_only_those():
    t = _tools(M.mcp)
    for n in ("hire_and_pay", "prepare_escrow", "prepare_challenge_escrow"):
        assert t[n].description.strip().startswith(UNSIGNED), n
    assert t["submit_escrow_transaction"].description.strip().startswith(RELAY)
    for n, tool in t.items():
        if n not in ("hire_and_pay", "prepare_escrow", "prepare_challenge_escrow", "submit_escrow_transaction"):
            assert UNSIGNED not in (tool.description or "") and RELAY not in (tool.description or ""), n
    assert chr(8212) not in UNSIGNED + RELAY


def test_t136_the_core_profile_carries_the_same_sentences_and_is_otherwise_unchanged():
    c = _tools(M.core_mcp)
    assert len(c) == 10
    assert c["hire_and_pay"].description.startswith(UNSIGNED) and c["submit_escrow_transaction"].description.startswith(RELAY)
    assert c["submit_escrow_transaction"].annotations.destructiveHint is True and c["hire_and_pay"].annotations.destructiveHint is False
    assert "verify_wallet_domain" not in c and "create_escrow_vault" not in c


def test_t136_tool_names_and_parameters_are_unchanged():
    t = _tools(M.mcp)
    assert set(t["hire_and_pay"].parameters["required"]) == {"task", "buyer_address", "amount_xrp", "worker_address"}
    assert set(t["submit_escrow_transaction"].parameters["required"]) == {"escrow_id", "tx_blob"}
    assert set(t["verify_wallet_domain"].parameters["required"]) == {"wallet_address", "domain"}
    assert "escrow_id" not in t["create_escrow_vault"].parameters["required"]
