"""Run the AgentTrust API locally against XRPL Testnet for the x402 arbiter end-to-end test.

Production uses Postgres. This launcher swaps the ARRAY/JSONB column types for JSON so a throwaway SQLite file works, like the
unit-test fixture does. Settings come from the environment (X402_ARBITER_ENABLED, X402_ARBITER_SEED, XRPL_TESTNET_SEED,
FULFILLMENT_ENCRYPTION_KEY, DATABASE_URL); nothing secret is written here.
"""
import os
import sys

import uvicorn
from sqlalchemy import JSON

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
import referee as R  # noqa: E402

for table in R.Base.metadata.tables.values():
    for col in table.columns:
        if type(col.type).__name__ in ("ARRAY", "JSONB"):
            col.type = JSON()
R.Base.metadata.create_all(bind=R.engine)
uvicorn.run(R.app, host="127.0.0.1", port=int(os.getenv("PORT", "4030")), log_level="info")
