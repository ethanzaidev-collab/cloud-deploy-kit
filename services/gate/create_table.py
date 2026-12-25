"""Create the ledger table in the local DynamoDB:  python -m gate.create_table"""

from __future__ import annotations

import os
import time

from .ledger import create_table, dynamo_client

if __name__ == "__main__":
    endpoint = os.environ.get("GATE_LEDGER_ENDPOINT")
    if not endpoint:
        raise SystemExit("GATE_LEDGER_ENDPOINT is not set: in the cloud, the table comes from the infrastructure code")
    for attempt in range(30):
        try:
            create_table(dynamo_client(endpoint, os.environ["AWS_REGION"]), os.environ["GATE_LEDGER_TABLE"])
            break
        except Exception:
            if attempt == 29:
                raise
            time.sleep(1)
