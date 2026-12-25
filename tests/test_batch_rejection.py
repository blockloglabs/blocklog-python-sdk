"""Item 2.2: recover from a batch the backend refuses because of one event.

The backend stores each event of a batch in turn and answers 409 (or 400/422/413)
at the first bad one, so the events before it are already stored. The client
resends one by one with the same idempotency keys, isolates the rejected event
with the reason, and delivers the rest.
"""
from __future__ import annotations

import pytest

from blocklog import AsyncBlocklogClient, BlocklogClient, BlocklogConfig
from blocklog.exceptions import ServerError, map_http_error


class FakeBackend:
    """Mirrors Backend ingest_single_log: dedupe by key, 409 for a refused key."""

    def __init__(self) -> None:
        self.stored: dict[str, str] = {}
        self.refuse: set[str] = set()
        self.status = 409
        self.requests: list[tuple[str, list[str]]] = []
        self.fail_on_request: int | None = None

    def _store(self, event: dict) -> str:
        key = event["idempotency_key"]
        if key in self.stored:
            return self.stored[key]
        if key in self.refuse:
            raise map_http_error(self.status, "Idempotency key already used for another event")
        self.stored[key] = f"log-{len(self.stored) + 1}"
        return self.stored[key]

    def __call__(self, method: str, path: str, *, json: dict) -> dict:
        events = json["logs"] if path == "/logs/batch" else [json]
        self.requests.append((path, [event["idempotency_key"] for event in events]))
        if self.fail_on_request == len(self.requests):
            raise map_http_error(503, "unavailable")
        ids = [self._store(event) for event in events]  # raises part-way, like the backend
        if path == "/logs/batch":
            return {"ingested": len(ids), "log_ids": ids}
        return {"log_id": ids[0], "company_id": "tenant", "event_type": json["event_type"],
                "source": json["source"], "idempotency_key": json["idempotency_key"]}


def _client(tmp_path=None, **overrides) -> BlocklogClient:
    config = {"api_key": "tenant", "batch_size": 100, "flush_interval": 0}
    if tmp_path is not None:
        config["event_queue_path"] = str(tmp_path / "spool" / "events.sqlite3")
    return BlocklogClient(BlocklogConfig(**config, **overrides))


def _keys(client: BlocklogClient) -> list[str]:
    import json

    return [json.loads(body)["idempotency_key"] for _, body in client.buffer.peek(scope=client._event_scope())]


@pytest.mark.parametrize("durable", [False, True], ids=["memory", "sqlite"])
def test_rejected_event_is_isolated_and_the_rest_delivered_once(tmp_path, monkeypatch, durable):
    with _client(tmp_path if durable else None) as client:
        backend = FakeBackend()
        monkeypatch.setattr(client.transport, "request", backend)
        for index in range(5):
            client.buffer.add(client._serialize(client._build_event(event_type="evt", payload={"i": index})),
                              scope=client._event_scope())
        keys = _keys(client)
        backend.refuse.add(keys[2])

        result = client.flush()

        assert result["ingested"] == 4
        assert list(backend.stored) == [keys[0], keys[1], keys[3], keys[4]]  # each stored once
        assert backend.requests[0] == ("/logs/batch", keys)
        assert [r[1][0] for r in backend.requests[1:]] == keys  # resent one by one, same keys
        assert client.queue_health().pending_events == 0
        dead = client.dead_letters()
        assert len(dead) == 1
        (reason,) = dead.values()
        assert reason.startswith("rejected: 409") and "Idempotency key" in reason
        assert client.flush() == {"ingested": 0, "log_ids": []}  # the rejected one is not resent


@pytest.mark.parametrize("status", [400, 422, 413])
def test_other_rejections_are_isolated(monkeypatch, status):
    with _client() as client:
        backend = FakeBackend()
        backend.status = status
        monkeypatch.setattr(client.transport, "request", backend)
        client.buffer.add(client._serialize(client._build_event(event_type="evt", payload={})), scope=client._event_scope())
        client.buffer.add(client._serialize(client._build_event(event_type="evt", payload={})), scope=client._event_scope())
        backend.refuse.add(_keys(client)[0])
        assert client.flush()["ingested"] == 1
        assert len(client.dead_letters()) == 1


def test_outage_during_isolation_keeps_the_rest_queued(monkeypatch):
    with _client() as client:
        backend = FakeBackend()
        monkeypatch.setattr(client.transport, "request", backend)
        for _ in range(3):
            client.buffer.add(client._serialize(client._build_event(event_type="evt", payload={})),
                              scope=client._event_scope())
        keys = _keys(client)
        backend.refuse.add(keys[1])
        backend.fail_on_request = 3  # the second single resend hits an outage

        with pytest.raises(ServerError):
            client.flush()
        assert _keys(client) == [keys[1], keys[2]]
        assert client.dead_letters() == {}

        backend.fail_on_request = None
        assert client.flush()["ingested"] == 1
        assert list(backend.stored) == [keys[0], keys[2]]
        assert len(client.dead_letters()) == 1


def test_authentication_failure_dead_letters_nothing(monkeypatch):
    with _client() as client:
        def refuse(*args, **kwargs):
            raise map_http_error(401, "bad key")

        monkeypatch.setattr(client.transport, "request", refuse)
        client.buffer.add(client._serialize(client._build_event(event_type="evt", payload={})), scope=client._event_scope())
        with pytest.raises(Exception, match="bad key"):
            client.flush()
        assert client.queue_health().pending_events == 1
        assert client.dead_letters() == {}


def test_memory_dead_letter_can_be_requeued_or_discarded(monkeypatch):
    with _client() as client:
        backend = FakeBackend()
        monkeypatch.setattr(client.transport, "request", backend)
        client.buffer.add(client._serialize(client._build_event(event_type="evt", payload={})), scope=client._event_scope())
        backend.refuse.add(_keys(client)[0])
        client.flush()
        (record_id,) = client.dead_letter_ids()
        assert client.requeue_dead_letter(record_id) is True
        backend.refuse.clear()
        assert client.flush()["ingested"] == 1
        assert client.queue_health().dead_letter_events == 0


@pytest.mark.asyncio
async def test_async_client_isolates_rejected_event(monkeypatch):
    async with AsyncBlocklogClient(BlocklogConfig(api_key="tenant", batch_size=100, flush_interval=0)) as client:
        backend = FakeBackend()

        async def request(method, path, *, json):
            return backend(method, path, json=json)

        monkeypatch.setattr(client.transport, "request", request)
        for _ in range(3):
            client.buffer.add(client._serialize(client._build_event(event_type="evt", payload={})),
                              scope=client._event_scope())
        keys = _keys(client)  # type: ignore[arg-type]
        backend.refuse.add(keys[0])
        assert (await client.flush())["ingested"] == 2
        (reason,) = (await client.dead_letters()).values()
        assert reason.startswith("rejected: 409")
