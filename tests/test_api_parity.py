import inspect
import json
from datetime import datetime, timezone
from uuid import UUID

import httpx
import pytest

from blocklog import AsyncBlocklogClient, BlocklogClient, TransportError

DOC_ID = UUID("11111111-1111-4111-8111-111111111111")
COLLECTION_ID = UUID("22222222-2222-4222-8222-222222222222")


@pytest.mark.asyncio
async def test_paired_resources_expose_the_same_parameters():
    resources = (
        "agents", "approval", "auth", "compliance", "contextra", "decisions", "execution_gateway",
        "executions", "incidents", "replay", "teams", "traces", "verify",
    )
    async with AsyncBlocklogClient(api_key="fixture") as async_client:
        with BlocklogClient(api_key="fixture") as client:
            for name in resources:
                synchronous = getattr(client, name)
                asynchronous = getattr(async_client, name)
                methods = [method for method in dir(synchronous) if not method.startswith("_")]
                for method in methods:
                    sync_call = getattr(synchronous, method)
                    if not callable(sync_call):
                        continue
                    async_call = getattr(asynchronous, method)
                    assert inspect.signature(sync_call).parameters == inspect.signature(async_call).parameters
                    if method != "verify_receipt":
                        assert inspect.iscoroutinefunction(async_call), (name, method)


@pytest.mark.asyncio
async def test_execution_and_contextra_use_equal_wire_requests():
    sync_calls = []
    async_calls = []
    document = {"id": str(DOC_ID), "collection_id": str(COLLECTION_ID), "content": "fixture", "metadata": {}}
    execution = {"execution_id": "job", "status": "PENDING"}

    def response_for(request, calls):
        body = json.loads(request.content) if request.content else None
        assert request.headers["X-API-Key"] == "fixture"
        calls.append((request.method, request.url.raw_path, body))
        path = request.url.path
        if path == "/api/v1/executions/":
            return httpx.Response(200, json=execution if request.method == "POST" else {"executions": [execution]})
        if path.endswith("/steps"):
            return httpx.Response(200, json={"sequence": 1})
        if path.endswith("/usage"):
            return httpx.Response(201, json=body)
        if path.endswith("/contextra/documents"):
            return httpx.Response(
                200, json=document if request.method == "POST" else {
                    "items": [document], "next_cursor": "12", "has_more": True,
                },
            )
        if path.endswith("/execution/authorize"):
            return httpx.Response(200, json={"outcome": {"decision": "DENIED"}})
        if path == "/api/v1/health":
            return httpx.Response(200, json={"status": "ok"})
        raise AssertionError(path)

    with BlocklogClient(
        api_key="fixture", http_transport=httpx.MockTransport(lambda req: response_for(req, sync_calls)),
    ) as client:
        assert client.health()["status"] == "ok"
        assert client.executions.create("job", environment="test").execution_id == "job"
        assert client.executions.list(limit=3)[0].execution_id == "job"
        assert client.executions.record_step("job", 1, "worker").sequence == 1
        stamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        client.executions.record_model_usage("job", call_id="usage", occurred_at=stamp, provider="provider", model="model")
        assert client.contextra.list_documents(collection_id=COLLECTION_ID, cursor="2").next_cursor == "12"
        assert client.contextra.create_document(collection_id=COLLECTION_ID, content="fixture").id == DOC_ID
        client.execution_gateway.authorize("example", "read", idempotency_key="idem-key", subject_reference="worker")

    async with AsyncBlocklogClient(
        api_key="fixture", http_transport=httpx.MockTransport(lambda req: response_for(req, async_calls)),
    ) as client:
        assert (await client.health())["status"] == "ok"
        assert (await client.executions.create("job", environment="test")).execution_id == "job"
        assert (await client.executions.list(limit=3))[0].execution_id == "job"
        assert (await client.executions.record_step("job", 1, "worker")).sequence == 1
        await client.executions.record_model_usage("job", call_id="usage", occurred_at=stamp, provider="provider", model="model")
        assert (await client.contextra.list_documents(collection_id=COLLECTION_ID, cursor="2")).next_cursor == "12"
        assert (await client.contextra.create_document(collection_id=COLLECTION_ID, content="fixture")).id == DOC_ID
        await client.execution_gateway.authorize("example", "read", idempotency_key="idem-key", subject_reference="worker")

    assert sync_calls == async_calls


@pytest.mark.asyncio
async def test_async_mutation_does_not_retry_an_ambiguous_result():
    paths = []

    async def failed_after_dispatch(request):
        paths.append(request.url.path)
        raise httpx.ReadTimeout("test dropped the response", request=request)

    async with AsyncBlocklogClient(
        api_key="fixture", max_retries=3,
        http_transport=httpx.MockTransport(failed_after_dispatch),
    ) as client:
        with pytest.raises(TransportError):
            await client.contextra.create_document(collection_id=COLLECTION_ID, content="fixture")
        with pytest.raises(TransportError):
            await client.execution_gateway.consume("fixture-token", "example", "read")
    assert paths == ["/api/v1/contextra/documents", "/api/v1/execution/consume"]


@pytest.mark.asyncio
async def test_async_consequential_handoff_preserves_submission_semantics():
    paths = []

    def respond(request):
        paths.append(request.url.path)
        if request.url.path.endswith("/authorize"):
            return httpx.Response(200, json={"outcome": {"decision": "APPROVED"}, "token": "fixture", "execution_id": "original"})
        if request.url.path.endswith("/verify"):
            return httpx.Response(200, json={"authorized": True, "execution_id": "other"})
        raise AssertionError("Consumption should not run for a mismatched execution")

    async with AsyncBlocklogClient(api_key="fixture", http_transport=httpx.MockTransport(respond)) as client:
        result = await client.execute_consequential_action(action_type="fixture", processor="example")
    assert result["status"] == "VERIFICATION_FAILED"
    assert result["executed"] is False
    assert paths == ["/api/v1/execution/authorize", "/api/v1/execution/verify"]
