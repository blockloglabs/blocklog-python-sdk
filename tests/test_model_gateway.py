import json
from uuid import uuid4

import httpx
import pytest

from blocklog import AsyncBlocklogClient, BlocklogClient, TransportError
from blocklog.api.model_gateway import InferenceRequest


@pytest.mark.asyncio
async def test_model_gateway_sync_async_contract():
    request = InferenceRequest(
        request_id=uuid4(), execution_id="run", profile="local", operation="embed", input="synthetic"
    )
    attempt = {
        "request_id": str(request.request_id),
        "attempt": 0,
        "profile": "local",
        "model": "small",
        "operation": "embed",
        "provider": "ollama",
        "state": "completed",
        "reserved_microusd": 0,
    }
    profile = {
        "profile": "local",
        "provider": "ollama",
        "model": "small",
        "region": "here",
        "data_class": "private",
        "operations": ["embed"],
        "streaming": False,
        "max_output_tokens": 1,
        "health": "healthy",
    }
    calls = []

    def respond(req):
        calls.append(req.url.path)
        if req.url.path == "/api/v1/models":
            return httpx.Response(200, json=[profile])
        if req.url.path == "/api/v1/models/inference":
            assert req.method == "POST" and json.loads(req.content) == request.model_dump(
                mode="json", exclude_none=True
            )
            return httpx.Response(200, json={"type": "completed", "attempt": attempt, "output": [0.1, 0.8]})
        return httpx.Response(200, json=[attempt])

    with BlocklogClient(api_key="fixture", http_transport=httpx.MockTransport(respond)) as client:
        assert client.models.list()[0].profile == "local"
        assert client.models.infer(request).output == [0.1, 0.8]
        assert client.models.history(request.request_id)[0].state == "completed"
        with pytest.raises(TransportError):
            client.models.history(uuid4())
    async with AsyncBlocklogClient(
        api_key="fixture", http_transport=httpx.MockTransport(respond)
    ) as async_client:
        assert (await async_client.models.list())[0].profile == "local"
        assert (await async_client.models.infer(request)).output == [0.1, 0.8]
        assert (await async_client.models.history(request.request_id))[0].state == "completed"
        attempt["state"] = "unknown"
        with pytest.raises(TransportError):
            await async_client.models.infer(request)
    assert calls.count("/api/v1/models/inference") == 3
