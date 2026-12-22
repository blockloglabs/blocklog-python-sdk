"""An action held for human approval resumes with the approval_id the gateway returned."""

from unittest.mock import MagicMock

from blocklog.api.execution_gateway import ExecutionGatewayClient

ACTION = dict(processor="review", action_type="write", amount_minor=60, currency="USD",
              idempotency_key="key-1", subject_reference="case-1")
APPROVAL_ID = "6f0c5a52-3b1e-4f4b-9d1c-5b7f2c1e9a10"


def test_authorize_sends_approval_id_only_when_resuming():
    client = MagicMock()
    client._post.return_value = {"token": "t"}
    gateway = ExecutionGatewayClient(client)

    gateway.authorize(**ACTION)
    gateway.authorize(**ACTION, approval_id=APPROVAL_ID)

    first, resumed = (call.kwargs["json"] for call in client._post.call_args_list)
    assert [call.args[0] for call in client._post.call_args_list] == ["/execution/authorize"] * 2
    assert "approval_id" not in first
    assert resumed == {**first, "approval_id": APPROVAL_ID}
