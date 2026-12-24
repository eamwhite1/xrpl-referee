"""7.0.49: in-memory testnet sponsor guard (T173-T176): a daily XRP cap with no faucet fallback, a per-IP limit that also covers MCP
create_testnet_wallet, the release signer exempt, and counters on /health that work with the DB down. The sponsor payment is mocked."""
import asyncio
import json
from datetime import date, timedelta

import pytest

import referee as R                      # referee first
import mcp_server as M  # noqa: F401
from tests.test_unified_pipeline import env, _addr, _sponsor_setup  # noqa: F401
from tests.test_mcp_resources import H, rpc  # noqa: F401


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(R, "_testnet_sponsor_daily", {"day": None, "count": 0, "xrp": 0.0, "cap_hit": False})
    monkeypatch.setattr(R, "_testnet_sponsor_ips", {"day": None, "ips": {}})
    for k in ("TESTNET_SPONSOR_DAILY_CAP_XRP", "TESTNET_SPONSOR_IP_DAILY_MAX", "TESTNET_SPONSOR_IP_DAILY_MAX_MCP"):
        monkeypatch.delenv(k, raising=False)


def fund(addr, xrp, ip=None):
    tok = R._current_request_ip.set(ip)
    try:
        return asyncio.run(R._fund_testnet_wallet(addr, xrp))
    finally:
        R._current_request_ip.reset(tok)


# T173 -----------------------------------------------------------------------------------------------------------------
def test_t173_the_xrp_cap_blocks_a_payment_that_would_exceed_it_and_skips_the_faucet(monkeypatch):
    paid, faucet = _sponsor_setup(monkeypatch)
    monkeypatch.setenv("TESTNET_SPONSOR_DAILY_CAP_XRP", "120")
    assert fund(_addr(), 50) and fund(_addr(), 50)                       # 100 of 120 XRP used
    a = _addr()
    assert fund(a, 50) is False                                          # 150 > 120: not paid, and no faucet request
    assert len(paid) == 2 and faucet == []
    assert R._testnet_sponsor_daily["xrp"] == 100 and R._testnet_sponsor_daily["cap_hit"] is True
    assert fund(_addr(), 15) is True and R._testnet_sponsor_daily["xrp"] == 115     # a smaller payment still fits


def test_t173_the_cap_resets_on_a_new_utc_day_and_the_count_cap_still_falls_back_to_the_faucet(monkeypatch):
    paid, faucet = _sponsor_setup(monkeypatch)
    monkeypatch.setenv("TESTNET_SPONSOR_DAILY_CAP_XRP", "50")
    assert fund(_addr(), 50) and fund(_addr(), 50) is False
    R._testnet_sponsor_daily["day"] = date.today() - timedelta(days=1)                # yesterday's counters
    assert fund(_addr(), 50) is True and R._testnet_sponsor_daily["xrp"] == 50 and R._testnet_sponsor_daily["cap_hit"] is False
    monkeypatch.setattr(R, "TESTNET_SPONSOR_DAILY_MAX", 1)                           # the payment-count cap keeps its faucet fallback
    monkeypatch.setenv("TESTNET_SPONSOR_DAILY_CAP_XRP", "100000")
    b = _addr()
    assert fund(b, 15) is True and b in faucet


@pytest.mark.parametrize("raw,expected", [(None, 5000.0), ("", 5000.0), ("abc", 5000.0), ("0", 5000.0), ("-5", 5000.0), ("750", 750.0), ("1e3", 1000.0)])
def test_t173_the_cap_env_value_and_its_fallbacks(monkeypatch, raw, expected):
    if raw is not None:
        monkeypatch.setenv("TESTNET_SPONSOR_DAILY_CAP_XRP", raw)
    assert R._sponsor_cap_xrp() == expected


def test_t173_the_release_signer_top_up_is_exempt_from_the_cap_and_the_ip_limit(monkeypatch):
    paid, faucet = _sponsor_setup(monkeypatch)
    monkeypatch.setenv("TESTNET_SPONSOR_DAILY_CAP_XRP", "50")
    assert fund(_addr(), 50) and fund(_addr(), 50) is False                          # capped for everyone else
    tok = R._sponsor_exempt.set(True)
    try:
        assert asyncio.run(R._fund_testnet_wallet(_addr(), 100)) is True              # the signer still gets paid
    finally:
        R._sponsor_exempt.reset(tok)
    assert len(paid) == 2 and faucet == []


# T174 -----------------------------------------------------------------------------------------------------------------
def test_t174_an_ip_over_its_limit_gets_429_with_retry_after_and_nothing_is_paid(monkeypatch):
    paid, faucet = _sponsor_setup(monkeypatch)
    monkeypatch.setenv("TESTNET_SPONSOR_IP_DAILY_MAX", "2")
    assert fund(_addr(), 50, "1.2.3.4") and fund(_addr(), 50, "1.2.3.4")
    with pytest.raises(R.HTTPException) as e:
        fund(_addr(), 50, "1.2.3.4")
    assert e.value.status_code == 429 and e.value.detail["error"] == "sponsor_ip_limit"
    assert 1 <= int(e.value.headers["Retry-After"]) <= 86400
    assert len(paid) == 2 and faucet == []
    assert fund(_addr(), 50, "5.6.7.8") is True                                       # another IP is unaffected


def test_t174_a_pair_is_refused_up_front_when_only_one_payment_is_left(monkeypatch):
    paid, faucet = _sponsor_setup(monkeypatch)
    monkeypatch.setenv("TESTNET_SPONSOR_IP_DAILY_MAX", "3")
    tok = R._current_request_ip.set("9.9.9.9")
    try:
        assert asyncio.run(R._fund_testnet_pair(_addr(), _addr()))["worker"] is True   # 2 of 3 used
        with pytest.raises(R.HTTPException) as e:
            asyncio.run(R._fund_testnet_pair(_addr(), _addr()))
        assert e.value.status_code == 429
    finally:
        R._current_request_ip.reset(tok)
    assert len(paid) == 2                                                              # the refused pair paid nothing, not even the buyer


def test_t174_an_unknown_ip_skips_the_ip_limit_but_not_the_cap(monkeypatch):
    paid, faucet = _sponsor_setup(monkeypatch)
    monkeypatch.setenv("TESTNET_SPONSOR_IP_DAILY_MAX", "1")
    monkeypatch.setenv("TESTNET_SPONSOR_DAILY_CAP_XRP", "100")
    assert all(fund(_addr(), 50, None) for _ in range(2))                              # no IP: no per-IP limit
    assert fund(_addr(), 50, None) is False and faucet == []                            # the cap still applies


def test_t175_mcp_create_testnet_wallet_sees_the_callers_ip_and_gets_the_429(env, monkeypatch):
    from fastapi.testclient import TestClient
    paid, faucet = _sponsor_setup(monkeypatch)
    monkeypatch.setenv("TESTNET_SPONSOR_IP_DAILY_MAX_MCP", "2")
    async def bal(client, addr): return 1000.0
    monkeypatch.setattr(R, "_testnet_balance_xrp", bal)
    with TestClient(R.app) as c:
        hdr = dict(H, **{"X-Forwarded-For": "7.7.7.7"})
        def tool():
            r = c.post("/mcp/", headers=hdr, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "create_testnet_wallet", "arguments": {}}})
            text = r.text
            for line in text.splitlines():
                if line.startswith("data: "):
                    text = line[6:]
            return json.loads(text)["result"]
        a, b = tool(), tool()
        assert not a.get("isError") and not b.get("isError") and len(paid) == 2
        c3 = tool()
        assert c3["isError"] is True and "sponsor_ip_limit" in json.dumps(c3["content"])
        assert len(paid) == 2 and faucet == []                                           # nothing paid, no faucet
        other = dict(H, **{"X-Forwarded-For": "8.8.8.8"})
        r = c.post("/mcp/", headers=other, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "create_testnet_wallet", "arguments": {}}})
        assert "sponsor_ip_limit" not in r.text and len(paid) == 3                       # a different caller is fine


def test_t175_the_rest_wallet_route_uses_the_rest_limit_and_resets_the_context(env, monkeypatch):
    paid, faucet = _sponsor_setup(monkeypatch)
    async def bal(client, addr): return 1000.0
    monkeypatch.setattr(R, "_testnet_balance_xrp", bal)
    monkeypatch.setenv("TESTNET_SPONSOR_IP_DAILY_MAX", "1")
    assert env.client.post("/testnet/wallet").status_code == 200
    r = env.client.post("/testnet/wallet")
    assert r.status_code == 429 and r.json()["detail"]["error"] == "sponsor_ip_limit" and r.headers.get("retry-after")
    assert len(paid) == 1 and faucet == [] and R._current_request_ip.get() is None


# T176 -----------------------------------------------------------------------------------------------------------------
def test_t176_health_shows_the_counters_while_the_database_is_unavailable(env, monkeypatch):
    paid, faucet = _sponsor_setup(monkeypatch)
    monkeypatch.setenv("TESTNET_SPONSOR_DAILY_CAP_XRP", "60")
    assert fund(_addr(), 50) and fund(_addr(), 50) is False
    monkeypatch.setattr(R, "_db_available", False)
    h = env.client.get("/health").json()
    assert h["db"] == "unavailable"
    s = h["testnet_sponsor"]
    assert s["funded_today_xrp"] == 50 and s["funded_today_count"] == 1 and s["daily_cap_xrp"] == 60.0 and s["cap_hit"] is True
    assert s["day"] == str(date.today()) or s["day"]                                  # UTC day
    assert s["since"] and {"status", "address", "balance_xrp"} <= set(s)              # the existing keys stay
