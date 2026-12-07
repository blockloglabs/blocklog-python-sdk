from blocklog.api.executions import ExecutionsAPI


class FixtureTransport:
    def __init__(self):
        self.calls = []

    def _post(self, path, *, json):
        self.calls.append((path, json))
        if path.endswith("/cancel"):
            return {"state": "stop_requested", "handoff_started": True}
        return {"allowed": False, "state": "stop_requested", "code": "RUNTIME_SCOPE_PAUSED"}

    def _get(self, path):
        self.calls.append((path, None))
        return {"state": "stop_requested", "code": "RUNTIME_SCOPE_PAUSED"}


def test_runtime_checkpoint_and_cancellation_contract():
    client = FixtureTransport()
    api = ExecutionsAPI(client)
    operation = "4b5b9cdc-4e65-4345-9b83-1548dea563ba"
    tool_calls = []
    decision = api.runtime_checkpoint("run-1", operation_id=operation, tool="records.read", reserve_resource_units=1)
    if decision["allowed"]:
        tool_calls.append("records.read")
    assert tool_calls == [] and decision["code"] == "RUNTIME_SCOPE_PAUSED"
    assert client.calls[0][0] == "/executions/run-1/runtime/checkpoints"
    assert client.calls[0][1]["operation_id"] == operation
    assert client.calls[0][1]["reserve_resource_units"] == 1
    assert api.runtime_status("run-1")["state"] == "stop_requested"
    assert api.request_stop("run-1", reason="Synthetic stop signal") == {"state": "stop_requested", "handoff_started": True}


def test_record_step_sends_objects_for_omitted_metadata():
    from unittest.mock import Mock

    client = Mock()
    client._post.return_value = {"sequence": 1}
    ExecutionsAPI(client).record_step("run-1", 1, "agent", step_type="tool", action="read")
    body = client._post.call_args.kwargs["json"]
    for field in ("input_metadata", "output_metadata", "evidence_path"):
        assert body[field] == {}
