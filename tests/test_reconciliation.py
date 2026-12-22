import httpx
import pytest

from blocklog import AsyncBlocklogClient, BlocklogClient, TransportError
from blocklog.exceptions import AuthorizationError


@pytest.mark.asyncio
async def test_operator_lookup_preserves_unknown_outcome_and_rejects_wrong_execution():
    state = {
        "execution_id": "job?1",
        "execution_status": "OUTCOME_UNKNOWN",
        "dispatch_state": "RECONCILIATION_REQUIRED",
        "reconciliation_state": "manual_review",
        "attempts": 8,
        "max_attempts": 8,
        "next_attempt_at": None,
        "reconciled_at": None,
        "dispatch_error": "TIMEOUT",
        "reconciliation_error": "ATTEMPTS_EXHAUSTED",
        "provider_handoff_started": True,
        "provider_reference_available": False,
    }

    def lookup(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.raw_path == b"/api/v1/executions/job%3F1/reconciliation"
        return httpx.Response(200, json=state)

    with BlocklogClient(
        api_key="fixture", http_transport=httpx.MockTransport(lookup)
    ) as sync:
        async with AsyncBlocklogClient(
            api_key="fixture", http_transport=httpx.MockTransport(lookup)
        ) as client:
            assert sync.executions.reconciliation("job?1") == state
            assert await client.executions.reconciliation("job?1") == state
            state["execution_id"] = "other"
            with pytest.raises(TransportError):
                sync.executions.reconciliation("job?1")
            with pytest.raises(TransportError):
                await client.executions.reconciliation("job?1")


def test_lookup_propagates_operator_permission_error():
    transport = httpx.MockTransport(lambda _: httpx.Response(403))
    with (
        BlocklogClient(api_key="fixture", http_transport=transport) as client,
        pytest.raises(AuthorizationError),
    ):
        client.executions.reconciliation("job")
