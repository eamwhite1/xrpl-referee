"""7.0.50: the MCP try_testnet_demo tool runs in-process, so the 10-a-day demo limit applies to each caller's IP and not to the
server's own address (T178). The demo flow itself is mocked."""
import json

import pytest
from fastapi.testclient import TestClient

import referee as R                      # referee first
import mcp_server as M  # noqa: F401
from tests.test_unified_pipeline import env  # noqa: F401
from tests.test_mcp_resources import H


@pytest.fixture
def demo(env, monkeypatch):
    calls = []
    async def flow(auto_submit=True, source="demo"):
        calls.append(R._current_request_ip.get())
        return {"escrow_id": "TN-TEST", "verdict": "PASS"}
    monkeypatch.setattr(R, "run_testnet_flow", flow)
    monkeypatch.setattr(R, "XRPL_TESTNET_SEED", "sEdTestSeedForTests")
    R._testnet_demo_counter.clear(); R._testnet_demo_idempotency.clear()
    yield calls
    R._testnet_demo_counter.clear(); R._testnet_demo_idempotency.clear()


def tool(c, ip):
    r = c.post("/mcp/", headers=dict(H, **{"X-Forwarded-For": ip}),
               json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "try_testnet_demo", "arguments": {}}})
    text = r.text
    for line in text.splitlines():
        if line.startswith("data: "):
            text = line[6:]
    return json.loads(text)["result"]


def test_t178_the_demo_limit_is_per_caller_ip_through_the_mcp_tool(demo, monkeypatch):
    with TestClient(R.app) as c:
        for i in range(10):
            R._testnet_demo_idempotency.clear()                                      # the 10 s repeat cache is not under test
            assert not tool(c, "1.1.1.1").get("isError"), i
        R._testnet_demo_idempotency.clear()
        r = tool(c, "1.1.1.1")
        assert r["isError"] is True and "demo_limit_reached" in json.dumps(r["content"])          # the 11th from this caller
        R._testnet_demo_idempotency.clear()
        assert not tool(c, "2.2.2.2").get("isError")                                  # another caller is unaffected
    assert demo.count("1.1.1.1") == 10 and demo.count("2.2.2.2") == 1 and "unknown" not in demo
    assert R._current_request_ip.get() is None


def test_t178_the_rest_route_is_unchanged_and_shares_the_same_counter(demo):
    r = TestClient(R.app).post("/testnet/demo", headers={"X-Forwarded-For": "3.3.3.3"})
    assert r.status_code == 200 and r.json()["escrow_id"] == "TN-TEST" and demo == ["3.3.3.3"]
    for _ in range(9):
        R._testnet_demo_idempotency.clear()
        assert TestClient(R.app).post("/testnet/demo", headers={"X-Forwarded-For": "3.3.3.3"}).status_code == 200
    R._testnet_demo_idempotency.clear()
    r = TestClient(R.app).post("/testnet/demo", headers={"X-Forwarded-For": "3.3.3.3"})
    assert r.status_code == 429 and r.json()["detail"]["error"] == "demo_limit_reached"
