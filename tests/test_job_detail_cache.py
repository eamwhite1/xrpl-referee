"""7.0.48: GET /jobs/{id} and GET /marketplace/skills/{id} are served from memory (T169-T172). A repeat read opens no DB session
(so a poller cannot keep Neon awake), every committed change drops the entry, and a DB outage serves the stale copy."""
import json
import types

import pytest
from sqlalchemy.exc import OperationalError

import referee as R                      # referee first (see test_worker_submit)
import mcp_server as M  # noqa: F401
from tests.test_unified_pipeline import env, vault, _Ledger, _addr  # noqa: F401
from tests.test_worker_submit import mp, _job_and_bid, _award, _create_vault, _fund, _submit  # noqa: F401


@pytest.fixture
def dc(mp, monkeypatch):
    R._detail_cache.clear(); R._detail_missing.clear(); R._job_detail_rate_buckets.clear()
    real = R.SessionLocal
    mp.opens = 0
    def counting(*a, **k):
        mp.opens += 1
        return real(*a, **k)
    monkeypatch.setattr(R, "SessionLocal", counting)
    yield mp
    R._detail_cache.clear(); R._detail_missing.clear(); R._job_detail_rate_buckets.clear()


def _get(e, jid):
    return e.client.get(f"/jobs/{jid}")


# T169 -----------------------------------------------------------------------------------------------------------------
def test_t169_one_db_read_then_zero_for_repeat_polls_including_missing_ids(dc):
    jid, award, bid, chat = _job_and_bid(dc)
    R._detail_cache.clear(); R._detail_missing.clear()                                           # cold (job creation had warmed it)
    dc.opens = 0
    first = _get(dc, jid)
    assert first.status_code == 200 and dc.opens == 1 and [b["bid_id"] for b in first.json()["bids"]] == [bid]
    for _ in range(5):
        assert _get(dc, jid).json() == first.json()
    assert dc.opens == 1                                                                         # five repeats, no session opened
    assert _get(dc, "JOB-NOPE-0000").status_code == 404 and dc.opens == 2
    for _ in range(5):
        assert _get(dc, "JOB-NOPE-0000").status_code == 404
    assert dc.opens == 2                                                                         # the 404 is cached too
    for i in range(R._DETAIL_MISSING_MAX + 50):                                                  # random IDs cannot bloat memory
        _get(dc, f"JOB-X-{i}")
    assert len(R._detail_missing) <= R._DETAIL_MISSING_MAX and len(R._detail_cache) <= R._DETAIL_CACHE_MAX


def test_t169_a_terminal_job_is_cached_longer_than_an_open_one(dc):
    jid, award, bid, chat = _job_and_bid(dc)
    _get(dc, jid)
    open_exp = R._detail_cache[f"job:{jid}"]["expires"]
    r = dc.client.request("DELETE", f"/jobs/{jid}", json={"award_token": award})
    assert r.status_code == 200
    d = _get(dc, jid).json()
    assert d["status"] == "cancelled"
    assert R._detail_cache[f"job:{jid}"]["expires"] - open_exp > 3600


# T170 -----------------------------------------------------------------------------------------------------------------
def test_t170_every_change_to_a_job_drops_its_cache_entry(dc):
    jid, award, bid, chat = _job_and_bid(dc)
    assert _get(dc, jid).json()["status"] == "open"
    other = dc.client.post(f"/jobs/{jid}/bid", json={"worker_address": _addr(), "proposed_xrp": 4, "proposal": "me too"})
    assert other.status_code == 200 and len(_get(dc, jid).json()["bids"]) == 2                    # bid
    _award(dc, jid, award, bid)
    d = _get(dc, jid).json()
    assert d["status"] != "open" and d["awarded_bid_id"] == bid                                    # award
    assert d["bids"][0]["worker_message_count"] == 0
    dc.client.post(f"/bids/{bid}/messages", json={"token": chat, "message": "hello from the worker"})
    assert _get(dc, jid).json()["bids"][0]["worker_message_count"] == 1                            # job message
    v = _create_vault(dc, jid)                                                                      # a linked vault appears on the job
    assert _get(dc, jid).json()["escrow_id"] == v["escrow_id"] and _get(dc, jid).json()["release_tx_hash"] is None
    with dc.SL() as s:                                                                              # and a release shows up through the vault
        row = s.query(R.EscrowVault).filter(R.EscrowVault.escrow_id == v["escrow_id"]).first()
        row.release_tx_hash = "AB" * 32
        s.commit()
    assert _get(dc, jid).json()["release_tx_hash"] == "AB" * 32


def test_t170_a_new_job_replaces_a_cached_404_and_a_rolled_back_change_keeps_the_entry(dc):
    jid = "JOB-LATE-0001"
    assert _get(dc, jid).status_code == 404
    r = dc.client.post("/jobs", json={"id": jid, "title": "Late job", "description": "Appears after a 404.", "buyer_address": dc.buyer, "buyer_name": "B"})
    assert r.status_code == 200 and _get(dc, jid).status_code == 200
    with dc.SL() as s:
        s.query(R.JobPosting).filter(R.JobPosting.id == jid).first().title = "Rolled back"
        s.flush(); s.rollback()
    assert _get(dc, jid).json()["title"] == "Late job" and f"job:{jid}" in R._detail_cache


def test_t170_a_skill_listing_is_cached_and_invalidated(dc):
    from datetime import datetime, timedelta
    with dc.SL() as s:
        s.add(R.SkillListing(id="SKL-T1", title="Writer", description="Writes", category="default", poster="rPoster", poster_name="P",
                             status="active", fee_hash="FEE", expires_at=datetime.utcnow() + timedelta(days=5)))
        s.commit()
    dc.opens = 0
    assert dc.client.get("/marketplace/skills/SKL-T1").json()["title"] == "Writer" and dc.opens == 1
    for _ in range(3):
        dc.client.get("/marketplace/skills/SKL-T1")
    assert dc.opens == 1
    with dc.SL() as s:
        s.query(R.SkillListing).filter(R.SkillListing.id == "SKL-T1").first().title = "Editor"
        s.commit()
    assert dc.client.get("/marketplace/skills/SKL-T1").json()["title"] == "Editor"
    assert dc.client.get("/marketplace/skills/NOPE").status_code == 404
    opens = dc.opens
    assert dc.client.get("/marketplace/skills/NOPE").status_code == 404 and dc.opens == opens


# T171 -----------------------------------------------------------------------------------------------------------------
def test_t171_the_per_ip_limit_returns_429_with_retry_after(dc, monkeypatch):
    monkeypatch.setattr(R, "JOB_DETAIL_RATE_LIMIT", 5)
    jid, *_ = _job_and_bid(dc)
    assert all(_get(dc, jid).status_code == 200 for _ in range(5))
    r = _get(dc, jid)
    assert r.status_code == 429 and r.headers["Retry-After"] == "3600" and r.json()["detail"]["error"] == "Rate limit exceeded"
    assert dc.client.get("/marketplace/skills/SKL-T1").status_code == 429                          # one budget for both routes
    assert dc.client.get("/jobs").status_code == 200                                                # the list is not limited


# T172 -----------------------------------------------------------------------------------------------------------------
def test_t172_a_db_outage_serves_the_stale_copy_and_503s_with_nothing_cached(dc, monkeypatch):
    jid, *_ = _job_and_bid(dc)
    ok = _get(dc, jid).json()
    R._detail_cache[f"job:{jid}"]["expires"] = 0                                                    # expired, but still held
    def down(*a, **k):
        raise OperationalError("select", {}, Exception("neon quota exceeded"))
    monkeypatch.setattr(R, "SessionLocal", down)
    r = _get(dc, jid)
    assert r.status_code == 200 and r.json() == ok                                                  # stale beats a 500
    r = _get(dc, "JOB-UNSEEN-0001")
    assert r.status_code == 503 and r.json()["detail"]["error"] == "database unavailable"
    monkeypatch.setattr(R, "_db_available", False)
    assert _get(dc, jid).status_code == 200 and _get(dc, "JOB-UNSEEN-0002").status_code == 503      # no attempt while it is known down
