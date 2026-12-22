import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from blocklog.integrations.openai_agents import BlocklogOpenAIInstrumentation


def test_stream_does_not_escape_its_parent_or_collect_unbounded_chunks():
    client = Mock()

    def create(**kwargs):
        return iter({"sequence": i} for i in range(120))

    provider = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    BlocklogOpenAIInstrumentation(client).instrument_instance(provider)

    first = provider.chat.completions.create(stream=True)
    untouched = provider.chat.completions.create(stream=True)
    assert len(list(first)) == 120
    starts = [call.args[1] for call in client.event.call_args_list if call.args[0].endswith("started")]
    assert [event["parent_run_id"] for event in starts] == [None, None]
    response = client.event.call_args.args[1]["response"]
    assert response["chunk_count"] == 120
    assert response["captured_chunk_count"] == 50
    untouched.close()


@pytest.mark.asyncio
async def test_async_stream_can_be_consumed_in_another_task():
    async def chunks():
        yield {"sequence": 1}

    async def create(**kwargs):
        return chunks()

    async def consume(stream):
        return [chunk async for chunk in stream]

    client = Mock()
    provider = SimpleNamespace(responses=SimpleNamespace(create=create))
    BlocklogOpenAIInstrumentation(client).instrument_instance(provider)
    stream = await provider.responses.create(stream=True)
    assert await asyncio.create_task(consume(stream)) == [{"sequence": 1}]
    assert client.event.call_args.args[0] == "agent.model.completed"


def test_scoped_instrumentation_rejects_different_client_and_can_be_removed():
    class Resource:
        def create(self, **kwargs):
            return {"output": "test"}

    resource = Resource()
    provider = SimpleNamespace(responses=resource)
    first = Mock()
    second = Mock()
    instrumentation = BlocklogOpenAIInstrumentation(first)
    instrumentation.instrument_instance(provider)
    instrumentation.instrument_instance(provider)
    with pytest.raises(RuntimeError, match="another Blocklog client"):
        BlocklogOpenAIInstrumentation(second).instrument_instance(provider)
    assert resource.create()["output"] == "test"
    assert first.event.call_count == 2
    second.event.assert_not_called()

    instrumentation.uninstrument()
    assert "create" not in vars(resource)
    assert resource.create()["output"] == "test"
    assert first.event.call_count == 2


@pytest.mark.asyncio
async def test_concurrent_provider_instances_do_not_share_client_or_trace():
    import json

    import httpx

    from blocklog import BlocklogClient

    observed = {}

    def handler(tenant):
        def receive(request):
            event = json.loads(request.content)
            observed.setdefault(tenant, []).append(event)
            assert request.headers["X-API-Key"] == tenant
            return httpx.Response(200, json={
                "log_id": "test", "company_id": tenant,
                "event_type": event["event_type"], "source": event["source"],
            })
        return receive

    first = BlocklogClient(api_key="tenant-first", http_transport=httpx.MockTransport(handler("tenant-first")))
    second = BlocklogClient(api_key="tenant-second", http_transport=httpx.MockTransport(handler("tenant-second")))

    async def create(**kwargs):
        async def stream():
            await asyncio.sleep(0)
            yield {"chunk": kwargs["model"]}
        return stream()

    providers = [SimpleNamespace(responses=SimpleNamespace(create=create)) for _ in range(2)]
    owners = [first.instrument_openai(providers[0]), second.instrument_openai(providers[1])]

    async def consume(provider, model):
        stream = await provider.responses.create(stream=True, model=model)
        return [chunk async for chunk in stream]

    try:
        with first.session(agent_id="first-agent") as first_session:
            a, b = await asyncio.gather(
                consume(providers[0], "first-model"), consume(providers[1], "second-model"),
            )
        assert a == [{"chunk": "first-model"}] and b == [{"chunk": "second-model"}]
        assert {event["trace_id"] for event in observed["tenant-first"]} == {str(first_session.trace_id)}
        assert {event["agent_id"] for event in observed["tenant-first"]} == {"first-agent"}
        assert {event["trace_id"] for event in observed["tenant-second"]} == {None}
        assert {event["agent_id"] for event in observed["tenant-second"]} == {None}
    finally:
        for instrumentation in owners:
            instrumentation.uninstrument()
        first.close()
        second.close()
