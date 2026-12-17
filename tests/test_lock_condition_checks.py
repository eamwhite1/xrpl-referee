"""7.0.47: the lock paths check the on-chain Condition. /submit decodes the blob before submitting, /fund checks Condition and
Destination, a lock is recorded once (409 for a different tx, 200 for the same). XRPL is mocked; blobs are really signed."""
import logging
import types

import pytest
from xrpl.models.transactions import EscrowCreate, Payment
from xrpl.transaction import sign
from xrpl.wallet import Wallet

import referee as R                      # referee first (see test_worker_submit)
import mcp_server as M  # noqa: F401
from tests.test_unified_pipeline import env, vault, _Ledger, _addr  # noqa: F401
from tests.test_worker_submit import _create_vault, _Xrpl

OTHER_COND = "A0258020" + "AB" * 32 + "810120"


class _Net:
    """AsyncJsonRpcClient stand-in: records submitted blobs; every Tx lookup is validated."""
    submitted = []
    def __init__(self, *a, **k): pass
    async def request(self, req):
        n = type(req).__name__
        if n == "SubmitOnly":
            _Net.submitted.append(req.tx_blob)
            return types.SimpleNamespace(is_successful=lambda: True, result={"engine_result": "tesSUCCESS", "engine_result_message": "ok"})
        if n == "AccountInfo":
            return types.SimpleNamespace(is_successful=lambda: True, result={"account_data": {"Balance": "100000000", "OwnerCount": 1}})
        return types.SimpleNamespace(is_successful=lambda: True, result={"validated": True, "meta": {"TransactionResult": "tesSUCCESS"}})


@pytest.fixture
def lk(env, monkeypatch):
    async def paid(*a, **k): return {"paid": True, "method": "test"}
    async def noop(*a, **k): return None
    monkeypatch.setattr(R, "verify_fee_payment", paid)
    monkeypatch.setattr(R, "_score_bid_wallet", noop)
    monkeypatch.setattr(R, "AsyncJsonRpcClient", _Net)
    monkeypatch.setattr(R, "_fire_vault_webhook", noop)
    _Net.submitted = []
    _Ledger.not_activated, _Ledger.balance, _Ledger.owner_count, _Ledger.urls = False, 100_000_000, 1, []
    env.buyer_w = Wallet.create()
    env.buyer, env.worker = env.buyer_w.address, _addr()
    return env


def _blob(env, d, *, condition=None, destination=None, seq=77):
    tx = EscrowCreate(account=env.buyer_w.address, destination=destination or env.worker, amount="5000000",
                      condition=condition or d["condition"], cancel_after=900000000, sequence=seq, fee="12")
    return sign(tx, env.buyer_w).blob()


def _vault(env):
    return _create_vault(env, buyer=env.buyer_w.address, worker=env.worker, network="mainnet")


# T160 -----------------------------------------------------------------------------------------------------------------
def test_t160_submit_rejects_a_blob_with_another_condition_and_submits_nothing(lk):
    d = _vault(lk)
    r = lk.client.post(f"/escrow/{d['escrow_id']}/submit", json={"tx_blob": _blob(lk, d, condition=OTHER_COND)})
    assert r.status_code == 400 and "condition" in r.json()["detail"].lower(), r.text
    assert _Net.submitted == [] and vault(lk, d["escrow_id"]).status != "LOCKED"


def test_t160_submit_rejects_wrong_destination_type_account_and_garbage(lk):
    d = _vault(lk)
    eid = d["escrow_id"]
    assert lk.client.post(f"/escrow/{eid}/submit", json={"tx_blob": _blob(lk, d, destination=_addr())}).status_code == 400
    assert lk.client.post(f"/escrow/{eid}/submit", json={"tx_blob": "ZZ"}).status_code == 400
    pay = sign(Payment(account=lk.buyer_w.address, destination=lk.worker, amount="1", sequence=5, fee="12"), lk.buyer_w).blob()
    assert lk.client.post(f"/escrow/{eid}/submit", json={"tx_blob": pay}).status_code == 400
    other = Wallet.create()
    tx = EscrowCreate(account=other.address, destination=lk.worker, amount="5000000", condition=d["condition"], cancel_after=900000000, sequence=3, fee="12")
    assert lk.client.post(f"/escrow/{eid}/submit", json={"tx_blob": sign(tx, other).blob()}).status_code == 400
    assert _Net.submitted == []


def test_t160_submit_accepts_this_vaults_escrow_create(lk):
    d = _vault(lk)
    r = lk.client.post(f"/escrow/{d['escrow_id']}/submit", json={"tx_blob": _blob(lk, d)})
    assert r.status_code == 200, r.text
    v = vault(lk, d["escrow_id"])
    assert v.status == "LOCKED" and v.escrow_sequence == 77 and len(_Net.submitted) == 1


# T161 -----------------------------------------------------------------------------------------------------------------
def test_t161_a_lock_is_recorded_once_409_for_another_tx_200_for_the_same(lk):
    d = _vault(lk)
    eid = d["escrow_id"]
    blob = _blob(lk, d)
    assert lk.client.post(f"/escrow/{eid}/submit", json={"tx_blob": blob}).status_code == 200
    locked_hash = vault(lk, eid).escrow_tx_hash
    again = lk.client.post(f"/escrow/{eid}/submit", json={"tx_blob": blob})
    assert again.status_code == 200 and again.json()["already_confirmed"] is True and len(_Net.submitted) == 1
    other = lk.client.post(f"/escrow/{eid}/submit", json={"tx_blob": _blob(lk, d, seq=78)})
    assert other.status_code == 409 and len(_Net.submitted) == 1
    assert vault(lk, eid).escrow_tx_hash == locked_hash


def test_t161_confirm_twice_same_hash_200_different_hash_409(lk, monkeypatch):
    monkeypatch.setattr(R, "AsyncJsonRpcClient", _Xrpl)
    d = _vault(lk)
    eid = d["escrow_id"]
    _Xrpl.vault = {"buyer": lk.buyer_w.address, "worker": lk.worker, "condition": d["condition"]}
    assert lk.client.post(f"/escrow/{eid}/confirm", json={"tx_hash": "AB" * 32}).status_code == 200
    assert lk.client.post(f"/escrow/{eid}/confirm", json={"tx_hash": "ab" * 32}).status_code == 200
    assert lk.client.post(f"/escrow/{eid}/confirm", json={"tx_hash": "CD" * 32}).status_code == 409
    assert vault(lk, eid).escrow_tx_hash == "AB" * 32


def test_t161_confirm_rejects_a_different_condition(lk, monkeypatch):
    monkeypatch.setattr(R, "AsyncJsonRpcClient", _Xrpl)
    d = _vault(lk)
    _Xrpl.vault = {"buyer": lk.buyer_w.address, "worker": lk.worker, "condition": OTHER_COND}
    assert lk.client.post(f"/escrow/{d['escrow_id']}/confirm", json={"tx_hash": "AB" * 32}).status_code == 400
    assert vault(lk, d["escrow_id"]).status != "LOCKED"


# T162 -----------------------------------------------------------------------------------------------------------------
class _FundNode:
    tx = {}
    def __init__(self, *a, **k): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def post(self, url, json=None, **k):
        return types.SimpleNamespace(json=lambda: {"result": {"validated": True, "meta": {"TransactionResult": "tesSUCCESS"}, "tx_json": _FundNode.tx}})


def _awaiting(lk):
    d = _vault(lk)
    with lk.SL() as s:
        row = s.query(R.EscrowVault).filter(R.EscrowVault.escrow_id == d["escrow_id"]).first()
        row.status, row.initiated_by, row.funding_deadline = "AWAITING_FUNDING", "seller", None
        s.commit()
    return d


def _fund_tx(lk, d, **over):
    tx = {"TransactionType": "EscrowCreate", "Account": lk.buyer_w.address, "Destination": lk.worker, "Condition": d["condition"], "Sequence": 91}
    tx.update(over)
    _FundNode.tx = tx


def _fund_call(lk, d):
    return lk.client.post(f"/escrow/{d['escrow_id']}/fund", json={"wallet_address": lk.buyer_w.address, "tx_hash": "EF" * 32})


def test_t162_fund_rejects_another_condition_or_destination_and_stays_awaiting(lk, monkeypatch):
    monkeypatch.setattr(R.httpx, "AsyncClient", _FundNode)
    d = _awaiting(lk)
    _fund_tx(lk, d, Condition=OTHER_COND)
    assert _fund_call(lk, d).status_code == 400
    _fund_tx(lk, d, Destination=_addr())
    assert _fund_call(lk, d).status_code == 400
    _fund_tx(lk, d); _FundNode.tx.pop("Condition")
    assert _fund_call(lk, d).status_code == 400
    assert vault(lk, d["escrow_id"]).status == "AWAITING_FUNDING"


def test_t162_fund_accepts_this_vaults_escrow_and_stores_the_sequence(lk, monkeypatch):
    monkeypatch.setattr(R.httpx, "AsyncClient", _FundNode)
    d = _awaiting(lk)
    _fund_tx(lk, d, Condition=d["condition"].lower())
    r = _fund_call(lk, d)
    assert r.status_code == 200, r.text
    v = vault(lk, d["escrow_id"])
    assert v.status == "LOCKED" and v.escrow_sequence == 91 and v.escrow_owner == lk.buyer_w.address


# T163 -----------------------------------------------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_t163_duplicate_condition_only_warns_and_never_raises(caplog):
    cond = "A0" + "11" * 10
    class C:
        def __init__(self, objs): self.objs = objs
        async def request(self, req): return types.SimpleNamespace(result={"account_objects": self.objs})
    class Boom:
        async def request(self, req): raise RuntimeError("node down")
    dup = [{"Condition": cond, "Destination": "rW"}, {"Condition": cond.lower(), "Destination": "rW"}]
    with caplog.at_level(logging.WARNING):
        await R._warn_if_condition_shared(C(dup), "rO", cond, "rW", "AT-1")
    assert "share the Condition" in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        await R._warn_if_condition_shared(C(dup[:1]), "rO", cond, "rW", "AT-1")
        await R._warn_if_condition_shared(Boom(), "rO", cond, "rW", "AT-1")
    assert "share the Condition" not in caplog.text
