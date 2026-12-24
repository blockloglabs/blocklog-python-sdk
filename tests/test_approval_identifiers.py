"""Approval calls can carry the identifiers that the API requires."""

from unittest.mock import MagicMock

from blocklog.api.approval import ApprovalClient


def test_approval_calls_send_identifiers_only_when_given():
    client = MagicMock()
    approval = ApprovalClient(client)

    approval.request(decision_id="d", reason="r", execution_id="e")
    approval.reject(reviewer="a@x.test", reason="r", approval_id="a")
    approval.escalate(from_reviewer="a", to_reviewer="b", reason="r", approval_id="a")
    approval.request(decision_id="d", reason="r")

    bodies = [call.kwargs["json"] for call in client.transport.request.call_args_list]
    assert bodies[0]["execution_id"] == "e"
    assert bodies[1]["approval_id"] == "a"
    assert bodies[2]["approval_id"] == "a"
    assert "execution_id" not in bodies[3]
