"""The worker's way in (7.0.45): marketplace winners and web sellers can submit work. XRPL and the Gemini referee are mocked; the
vault uses a deterministic code gate so a PASS needs no AI call, and the env fixture records the auto-finish."""
import asyncio
import json
import re
import secrets
import types

import httpx
import pytest
import xrpl.core.keypairs as kp

import referee as R                      # referee first: it loads the MCP server (the other order breaks the /mcp-core mount)
import mcp_server as M
from tests.test_unified_pipeline import env, vault, _Ledger, _addr  # noqa: F401  (env is a fixture)

CRIT = [{"id": "c1", "type": "code", "gate": "regex", "pattern": "DONE", "description": "says DONE"}]


class _Xrpl:
    """AsyncJsonRpcClient stand-in for POST /escrow/{id}/confirm: every Tx lookup is a validated EscrowCreate for the vault."""
    vault = {}
    def __init__(self, *a, **k): pass
    async def request(self, req):
        if type(req).__name__ == "AccountInfo":                                                                      # the buyer is an active account
            return types.SimpleNamespace(is_successful=lambda: True, result={"account_data": {"Balance": "100000000", "OwnerCount": 1}})
        v = _Xrpl.vault
        result = {"validated": True, "meta": {"TransactionResult": "tesSUCCESS"},
                  "tx_json": {"TransactionType": "EscrowCreate", "Account": v["buyer"], "Destination": v["worker"],
                              "Condition": v["condition"], "Sequence": 4242}}
        return types.SimpleNamespace(is_successful=lambda: True, result=result)


@pytest.fixture
def mp(env, monkeypatch):
    async def paid(*a, **k): return {"paid": True, "method": "test"}
    async def noop(*a, **k): return None
    monkeypatch.setattr(R, "verify_fee_payment", paid)
    monkeypatch.setattr(R, "_score_bid_wallet", noop)
    monkeypatch.setattr(R.httpx, "AsyncClient", _Ledger)
    monkeypatch.setattr(R, "AsyncJsonRpcClient", _Xrpl)
    env.mails, env.hooks = [], []
    async def mail(email, escrow_id, token, task=""): env.mails.append((email, escrow_id, token))
    async def hook(payload, url): env.hooks.append((url, payload))
    monkeypatch.setattr(R, "send_worker_submit_token_email", mail)
    monkeypatch.setattr(R, "_fire_vault_webhook", hook)
    _Ledger.not_activated, _Ledger.balance, _Ledger.owner_count, _Ledger.urls = False, 100_000_000, 1, []   # other tests share this class
    env.buyer, env.worker = _addr(), _addr()
    return env


def _job_and_bid(env, *, email="w@example.com", hook="https://worker.example/hook"):
    job_id = "JOB-" + secrets.token_hex(2).upper() + "-" + secrets.token_hex(2).upper()
    r = env.client.post("/jobs", json={"id": job_id, "title": "Write the thing", "description": "Write the thing and say DONE.",
                                       "buyer_address": env.buyer, "buyer_name": "Buyer"})
    assert r.status_code == 200, r.text
    award_token = r.json()["award_token"]
    b = env.client.post(f"/jobs/{job_id}/bid", json={"worker_address": env.worker, "proposed_xrp": 5, "proposal": "I will do it.",
                                                    "worker_name": "Ertragsagent", "worker_email": email, "callback_url": hook})
    assert b.status_code == 200, b.text
    return job_id, award_token, b.json()["bid_id"], b.json()["chat_token"]


def _award(env, job_id, award_token, bid_id):
    r = env.client.post(f"/jobs/{job_id}/award", json={"award_token": award_token, "bid_id": bid_id})
    assert r.status_code == 200, r.text


def _create_vault(env, job_id=None, **kw):
    body = {"buyer_name": "Buyer", "buyer_address": kw.pop("buyer", env.buyer), "worker_address": kw.pop("worker", env.worker),
            "task_description": "Write the thing and say DONE.", "amount_xrp": 5.0, "cancel_after_hrs": 72,
            "require_ai_audit": False, "criteria": CRIT, "network": "mainnet", **kw}
    if job_id:
        body["external_ref"] = job_id
    r = env.client.post("/escrow/generate", json=body)
    assert r.status_code == 200, r.text
    d = r.json()
    _Xrpl.vault = {"buyer": body["buyer_address"], "worker": body["worker_address"], "condition": d["condition"]}
    return d


def _fund(env, escrow_id):
    r = env.client.post(f"/escrow/{escrow_id}/confirm", json={"tx_hash": "AB" * 32})
    assert r.status_code == 200, r.text


def _submit(env, escrow_id, **cred):
    return env.client.post("/evaluate", json={"escrow_id": escrow_id, "work": "All DONE, delivered.", **cred})


# T150 -----------------------------------------------------------------------------------------------------------------
def test_t150_award_fund_worker_submits_with_the_worker_token_and_payment_releases(mp):
    job_id, award_token, bid_id, chat = _job_and_bid(mp)
    _award(mp, job_id, award_token, bid_id)
    d = _create_vault(mp, job_id)
    eid = d["escrow_id"]
    assert mp.client.get(f"/jobs/{job_id}").json()["escrow_id"] == eid                                              # job linked to its escrow
    pre = mp.client.get(f"/bids/{bid_id}", params={"token": chat}).json()                                           # not funded yet: no token
    assert pre["escrow_id"] == eid and pre["worker_submit_token"] is None and "No submit token yet" in pre["how_to_submit"]
    assert _submit(mp, eid, evaluate_token="nope").status_code == 409                                               # not funded: no work accepted
    _fund(mp, eid)
    got = mp.client.get(f"/bids/{bid_id}", params={"token": chat}).json()                                           # returned to the worker
    token = got["worker_submit_token"]
    assert token and got["escrow_id"] == eid and f"t={token}" in got["submit_url"] and "?worker=" + eid in got["submit_url"]
    msgs = mp.client.get(f"/bids/{bid_id}/messages", params={"token": chat}).json()["messages"]                      # and in the bid chat
    sysmsg = [m for m in msgs if m["sender_role"] == "system"]
    assert len(sysmsg) == 1 and token in sysmsg[0]["message"] and eid in sysmsg[0]["message"]
    assert mp.mails == [("w@example.com", eid, token)]                                                              # and by email
    assert len(mp.hooks) == 1 and mp.hooks[0][0] == "https://worker.example/hook"                                   # and by webhook
    assert mp.hooks[0][1]["event"] == "worker_submit_token" and mp.hooks[0][1]["evaluate_token"] == token and mp.hooks[0][1]["escrow_id"] == eid
    v = vault(mp, eid)
    assert v.worker_submit_token_hash and token not in json.dumps({"hash": v.worker_submit_token_hash})            # only a hash on the vault
    r = _submit(mp, eid, evaluate_token=token)                                                                      # the worker submits with it
    assert r.status_code == 200 and r.json()["verdict"] == "PASS" and r.json()["status"] == "approved", r.text
    assert mp.finishes == [eid]                                                                                     # PASS released the payment
    assert vault(mp, eid).release_tx_hash == "AB" * 32


def test_t150_the_token_is_issued_once_and_only_a_confirmed_escrow_accepts_work(mp):
    job_id, award_token, bid_id, chat = _job_and_bid(mp)
    _award(mp, job_id, award_token, bid_id)
    eid = _create_vault(mp, job_id)["escrow_id"]
    _fund(mp, eid)
    first = mp.client.get(f"/bids/{bid_id}", params={"token": chat}).json()["worker_submit_token"]
    _fund(mp, eid)                                                                                                  # a second confirm changes nothing
    assert mp.client.get(f"/bids/{bid_id}", params={"token": chat}).json()["worker_submit_token"] == first
    assert len(mp.mails) == 1 and len(mp.hooks) == 1


# T151 -----------------------------------------------------------------------------------------------------------------
def test_t151_the_buyer_evaluate_token_still_works_and_nobody_else_can_submit(mp):
    d = _create_vault(mp)                                                                                           # a vault with no job at all
    eid = d["escrow_id"]
    _fund(mp, eid)
    assert _submit(mp, eid).status_code == 403                                                                       # no credential
    r = _submit(mp, eid, evaluate_token="not-a-token")
    assert r.status_code == 403 and "Invalid evaluate_token" in r.json()["detail"]
    other = _create_vault(mp, worker=_addr(), worker_email="other@example.com")                                      # another vault's worker token
    _fund(mp, other["escrow_id"])
    other_tok = next(t for (_e, i, t) in mp.mails if i == other["escrow_id"])
    assert _submit(mp, eid, evaluate_token=other_tok).status_code == 403                                             # not valid on this vault
    assert _submit(mp, other["escrow_id"], evaluate_token=other_tok).status_code == 200                              # valid on its own
    assert _submit(mp, eid, evaluate_token=d["evaluate_token"]).status_code == 200                                   # the buyer's token still works
    assert sorted(mp.finishes) == sorted([eid, other["escrow_id"]])


def test_t151_a_web_seller_with_a_worker_email_gets_a_link_that_carries_the_token(mp):
    d = _create_vault(mp, worker_email="seller@example.com")
    _fund(mp, d["escrow_id"])
    assert len(mp.mails) == 1 and mp.mails[0][0] == "seller@example.com"
    token = mp.mails[0][2]
    assert R._worker_submit_url(d["escrow_id"], token) == f"{R.SITE_URL}/?worker={d['escrow_id']}&t={token}"
    assert _submit(mp, d["escrow_id"], evaluate_token=token).status_code == 200


# T152 -----------------------------------------------------------------------------------------------------------------
def test_t152_the_worker_can_submit_with_a_wallet_signature_instead_of_a_token(mp):
    seed = kp.generate_seed()
    pub, priv = kp.derive_keypair(seed)
    worker = kp.derive_classic_address(pub)
    d = _create_vault(mp, worker=worker)
    eid = d["escrow_id"]
    _fund(mp, eid)

    def sign(escrow, challenge, key=priv):
        return kp.sign(f"agenttrust-submit:{escrow}:{challenge}".encode(), key)

    ch = mp.client.get("/verify/challenge", params={"wallet": worker}).json()["challenge"]
    r = _submit(mp, eid, worker_signature=sign(eid, ch), worker_public_key=pub, worker_challenge=ch)
    assert r.status_code == 200 and r.json()["verdict"] == "PASS", r.text
    assert mp.finishes == [eid]
    again = _submit(mp, eid, worker_signature=sign(eid, ch), worker_public_key=pub, worker_challenge=ch)              # the challenge is single use
    assert again.status_code in (403, 409)
    d2 = _create_vault(mp, worker=worker)
    _fund(mp, d2["escrow_id"])
    ch2 = mp.client.get("/verify/challenge", params={"wallet": worker}).json()["challenge"]
    stranger_pub, stranger_priv = kp.derive_keypair(kp.generate_seed())
    bad = _submit(mp, d2["escrow_id"], worker_signature=sign(d2["escrow_id"], ch2, stranger_priv), worker_public_key=stranger_pub, worker_challenge=ch2)
    assert bad.status_code == 403                                                                                    # an unrelated wallet
    wrong_escrow = _submit(mp, d2["escrow_id"], worker_signature=sign(eid, ch2), worker_public_key=pub, worker_challenge=ch2)
    assert wrong_escrow.status_code == 403                                                                           # signed for another escrow
    guessed = _submit(mp, d2["escrow_id"], worker_signature=sign(d2["escrow_id"], "made-up"), worker_public_key=pub, worker_challenge="made-up")
    assert guessed.status_code == 403                                                                                # a challenge we never issued
    assert mp.finishes == [eid]


# T153 -----------------------------------------------------------------------------------------------------------------
def test_t153_worker_chat_after_award_is_not_a_submission_and_gets_instructions(mp):
    job_id, award_token, bid_id, chat = _job_and_bid(mp, email=None, hook=None)
    def say(token, text): return mp.client.post(f"/bids/{bid_id}/messages", json={"token": token, "message": text})
    assert say(chat, "Hello before award").status_code == 200
    thread = lambda: mp.client.get(f"/bids/{bid_id}/messages", params={"token": chat}).json()["messages"]
    assert [m["sender_role"] for m in thread()] == ["worker"]                                                         # no reply before the award
    _award(mp, job_id, award_token, bid_id)
    assert say(chat, "Here is my work: DONE").status_code == 200
    msgs = thread()
    assert [m["sender_role"] for m in msgs] == ["worker", "worker", "system"]
    assert "not a submission" in msgs[-1]["message"] and "not created the escrow" in msgs[-1]["message"]
    assert say(chat, "Hello?").status_code == 200 and [m["sender_role"] for m in thread()] == ["worker", "worker", "system", "worker"]   # same state: no second reply
    assert say(award_token, "Buyer here").status_code == 200 and len(thread()) == 5                                  # buyer messages get no auto-reply
    eid = _create_vault(mp, job_id)["escrow_id"]
    assert say(chat, "Any update?").status_code == 200
    assert "not funded yet" in thread()[-1]["message"] and eid in thread()[-1]["message"]
    _fund(mp, eid)
    token = mp.client.get(f"/bids/{bid_id}", params={"token": chat}).json()["worker_submit_token"]
    assert say(chat, "Funded now, submitting here: DONE").status_code == 200
    last = thread()[-1]
    assert last["sender_role"] == "system" and "not a submission" in last["message"] and token in last["message"]
    v = vault(mp, eid)
    assert v.submission_count == 0 and v.status == "LOCKED" and mp.finishes == []                                    # chat never evaluated anything


# T154 -----------------------------------------------------------------------------------------------------------------
def test_t154_a_vault_only_links_to_the_job_it_belongs_to(mp):
    job_id, award_token, bid_id, chat = _job_and_bid(mp)
    other_buyer = _addr()
    open_vault = _create_vault(mp, job_id)                                                                            # not awarded yet: no link
    assert mp.client.get(f"/jobs/{job_id}").json()["escrow_id"] is None
    _award(mp, job_id, award_token, bid_id)
    assert _create_vault(mp, job_id, buyer=other_buyer)["escrow_id"] and mp.client.get(f"/jobs/{job_id}").json()["escrow_id"] is None   # another buyer
    assert _create_vault(mp, job_id, worker=_addr())["escrow_id"] and mp.client.get(f"/jobs/{job_id}").json()["escrow_id"] is None       # another worker
    good = _create_vault(mp, job_id)["escrow_id"]
    assert mp.client.get(f"/jobs/{job_id}").json()["escrow_id"] == good
    later = _create_vault(mp, job_id)["escrow_id"]                                                                    # the first link stays
    assert later != good and mp.client.get(f"/jobs/{job_id}").json()["escrow_id"] == good
    assert open_vault["escrow_id"] not in (good, later)


def test_t154_bid_lookup_is_public_without_a_token_and_private_with_one(mp):
    job_id, award_token, bid_id, chat = _job_and_bid(mp)
    _award(mp, job_id, award_token, bid_id)
    eid = _create_vault(mp, job_id)["escrow_id"]
    _fund(mp, eid)
    public = mp.client.get(f"/bids/{bid_id}").json()
    assert set(public) == {"bid_id", "job_id", "status"}                                                              # unchanged for anyone without the token
    assert mp.client.get(f"/bids/{bid_id}", params={"token": "wrong"}).status_code == 403
    assert mp.client.get(f"/bids/{bid_id}", params={"token": award_token}).status_code == 403                         # the buyer's award token is not the worker's


# T155 -----------------------------------------------------------------------------------------------------------------
def test_t155_the_mcp_tool_passes_the_worker_token_and_signature_fields_through(mp, monkeypatch):
    seen = []
    class Http:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None, **k):
            seen.append(json)
            return types.SimpleNamespace(status_code=200, json=lambda: {"verdict": "PASS"}, is_success=True, text="")
    monkeypatch.setattr(M.httpx, "AsyncClient", Http)
    asyncio.run(M.evaluate_escrow_work("AT-1", "DONE", evaluate_token="tok"))
    asyncio.run(M.evaluate_escrow_work("AT-1", "DONE", worker_signature="ab", worker_public_key="ED00", worker_challenge="agenttrust-verify-x"))
    assert seen[0]["evaluate_token"] == "tok" and "worker_signature" not in seen[0]
    assert seen[1]["worker_signature"] == "ab" and seen[1]["worker_public_key"] == "ED00" and seen[1]["worker_challenge"] == "agenttrust-verify-x"
    assert "evaluate_token" not in seen[1]
