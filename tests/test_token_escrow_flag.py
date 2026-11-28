"""The RLUSD token-escrow check must test lsfAllowTrustLineLocking (0x40000000), not lsfDisallowIncomingTrustline (0x20000000)."""
import asyncio
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import referee as R  # noqa: E402


def _supported_for(monkeypatch, flags):
    class FakeResp:
        def json(self):
            return {"result": {"account_data": {"Flags": flags}}}

    class FakeClient:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None, **k):
            assert json["params"][0]["account"] == R.RLUSD_ISSUER
            return FakeResp()

    monkeypatch.setattr(R.httpx, "AsyncClient", FakeClient)
    R._rlusd_escrow_supported_cache.update({"value": None, "checked_at": 0})
    try:
        return asyncio.run(R.check_rlusd_escrow_supported())
    finally:
        R._rlusd_escrow_supported_cache.update({"value": None, "checked_at": 0})


def test_t67_flag_constant_is_allow_trustline_locking():
    assert R.LSF_ALLOW_TRUSTLINE_LOCKING == 0x40000000


@pytest.mark.parametrize("flags,expected", [
    (0x819A0000, False),   # RLUSD issuer today
    (0x20000000, False),   # lsfDisallowIncomingTrustline only
    (0x40000000, True),    # lsfAllowTrustLineLocking
    (0x40000000 | 0x20000000 | 0x819A0000, True),
])
def test_t67_issuer_flag_check(monkeypatch, flags, expected):
    assert _supported_for(monkeypatch, flags) is expected
