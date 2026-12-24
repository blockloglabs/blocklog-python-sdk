"""
Human Approval Workflow
=======================
Gate an agent action on a human approval.

    1. The agent asks the execution gateway to authorize a large trade.
    2. If a policy requires approval, the gateway returns an approval_id and no token.
    3. A workspace owner or admin approves the request in the dashboard with a passkey.
    4. The agent sends the same action again with the approval_id and receives a token.

Run once to request the action, then again after the approval:
    BLOCKLOG_API_KEY=blk_... python 01_human_approval_workflow.py
    BLOCKLOG_API_KEY=blk_... APPROVAL_ID=<id> python 01_human_approval_workflow.py
"""

import os

from blocklog import BlocklogClient

# Both runs must send the same fields and the same idempotency key.
ACTION = {
    "processor": "internal_ledger",
    "action_type": "write",
    "amount_minor": 1_500_000,
    "currency": "USD",
    "idempotency_key": os.environ.get("IDEMPOTENCY_KEY", "approval-example-1"),
    "subject_reference": "account-7",
}


def main() -> None:
    client = BlocklogClient(api_key=os.environ["BLOCKLOG_API_KEY"])
    result = client.execution_gateway.authorize(
        **ACTION, approval_id=os.environ.get("APPROVAL_ID")
    )

    if result.get("token"):
        print(f"Authorized. Execution: {result['execution_id']}")
    elif result.get("approval_id"):
        print(f"Waiting for a reviewer. Approval ID: {result['approval_id']}")
    else:
        print(f"Not authorized: {result['outcome']['reasons']}")


if __name__ == "__main__":
    main()
