import asyncio
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import AsyncMock, Mock

import pytest

from blocklog import AsyncBlocklogClient, BlocklogClient, BlocklogConfig
from blocklog.exceptions import EventQueueError, TransportError


def acknowledge(method, path, *, json):
    assert (method, path) == ("POST", "/logs/batch")
    return {"ingested": len(json["logs"]), "log_ids": [row["idempotency_key"] for row in json["logs"]]}


def test_recovery_reuses_serialized_batch_and_redacts_before_persistence(tmp_path, monkeypatch):
    path = tmp_path / "spool.sqlite3"
    config = BlocklogConfig(
        api_key="tenant-one", batch_size=2, event_queue_path=str(path),
        event_redact_fields={"secret"},
    )
    with BlocklogClient(config) as client:
        client.enqueue("custom.test", {"nested": [{"secret": "do-not-persist"}]})
        failing = Mock(side_effect=TransportError("connection interrupted"))
        monkeypatch.setattr(client.transport, "request", failing)
        with pytest.raises(TransportError):
            client.enqueue("custom.test", {"number": 2})

    original_payload = failing.call_args.kwargs["json"]
    assert original_payload["logs"][0]["data"] == {"nested": [{"secret": "[REDACTED]"}]}
    assert b"do-not-persist" not in path.read_bytes()
    assert b"tenant-one" not in path.read_bytes()
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0

    with BlocklogClient(config.model_copy(update={"api_key": "tenant-two"})) as wrong_client:
        request = Mock()
        monkeypatch.setattr(wrong_client.transport, "request", request)
        with pytest.raises(EventQueueError, match="different endpoint or credential"):
            wrong_client.flush()
        request.assert_not_called()

    with BlocklogClient(config) as restarted:
        request = Mock(side_effect=acknowledge)
        monkeypatch.setattr(restarted.transport, "request", request)
        assert restarted.flush()["ingested"] == 2
        request.assert_called_once_with("POST", "/logs/batch", json=original_payload)
        assert restarted.flush() == {"ingested": 0, "log_ids": []}


def test_queue_retains_partial_ack_and_applies_backpressure(monkeypatch):
    with BlocklogClient(api_key="tenant", batch_size=2, event_queue_max_events=2) as client:
        request = Mock(return_value={"ingested": 1, "log_ids": ["one"]})
        monkeypatch.setattr(client.transport, "request", request)
        client.enqueue("custom.test", {})
        with pytest.raises(TransportError, match="entire event batch"):
            client.enqueue("custom.test", {})
        with pytest.raises(EventQueueError, match="full"):
            client.enqueue("custom.test", {})
        request.assert_called_once()
        request.side_effect = acknowledge
        assert client.flush()["ingested"] == 2
        assert request.call_args_list[0].kwargs == request.call_args_list[1].kwargs


@pytest.mark.asyncio
async def test_async_cancellation_retains_in_flight_events(monkeypatch):
    async with AsyncBlocklogClient(api_key="tenant", batch_size=1) as client:
        started = asyncio.Event()

        async def interrupted(*args, **kwargs):
            started.set()
            await asyncio.Future()

        request = AsyncMock(side_effect=interrupted)
        monkeypatch.setattr(client.transport, "request", request)
        enqueue = asyncio.create_task(client.enqueue("custom.test", {}))
        await asyncio.wait_for(started.wait(), timeout=2)
        enqueue.cancel()
        with pytest.raises(asyncio.CancelledError):
            await enqueue
        request.side_effect = acknowledge
        assert (await client.flush())["ingested"] == 1
        assert request.await_args_list[0].kwargs == request.await_args_list[1].kwargs


def test_concurrent_enqueue_sends_distinct_events(monkeypatch):
    with BlocklogClient(api_key="tenant", batch_size=5) as client:
        request = Mock(side_effect=acknowledge)
        monkeypatch.setattr(client.transport, "request", request)
        barrier = Barrier(8)

        def enqueue(index):
            barrier.wait(timeout=5)
            client.enqueue("custom.test", {"index": index})

        with ThreadPoolExecutor(max_workers=8) as workers:
            list(workers.map(enqueue, range(8)))
        assert client.flush()["ingested"] == 3
        sent = [row for call in request.call_args_list for row in call.kwargs["json"]["logs"]]
        assert sorted(row["data"]["index"] for row in sent) == list(range(8))
        assert len({row["idempotency_key"] for row in sent}) == 8


def test_spool_survives_process_exit_without_client_cleanup(tmp_path, monkeypatch):
    path = str(tmp_path / "crash.sqlite3")
    completed = subprocess.run(
        [sys.executable, "-I", "-S", "-c", (
            "import json, os, sys; sys.path[:0] = json.loads(sys.argv[2]); "
            "from blocklog import BlocklogClient; "
            "client = BlocklogClient(api_key='tenant', event_queue_path=sys.argv[1]); "
            "client.enqueue('custom.crash', {'saved': True}); os._exit(23)"
        ), path, json.dumps(sys.path)],
        check=False, timeout=15,
    )
    assert completed.returncode == 23
    with BlocklogClient(api_key="tenant", event_queue_path=path) as client:
        request = Mock(side_effect=acknowledge)
        monkeypatch.setattr(client.transport, "request", request)
        assert client.flush()["ingested"] == 1
        assert request.call_args.kwargs["json"]["logs"][0]["data"] == {"saved": True}


def test_encrypted_spool_permissions_and_wrong_key(tmp_path):
    from cryptography.fernet import Fernet

    path = tmp_path / "private" / "queue.sqlite"
    key = Fernet.generate_key().decode()
    config = BlocklogConfig(api_key="fixture", event_queue_path=str(path), event_queue_encryption_key=key)
    with BlocklogClient(config) as client:
        client.enqueue("custom.fixture", {"document": "do-not-write-plaintext"})
        assert client.queue_health().encrypted
        assert client.queue_health().pending_events == 1
    assert b"do-not-write-plaintext" not in path.read_bytes()
    if os.name == "posix":
        assert path.parent.stat().st_mode & 0o077 == 0
        assert path.stat().st_mode & 0o077 == 0
    with pytest.raises(EventQueueError, match="authenticated"):
        BlocklogClient(**{**config.model_dump(), "event_queue_encryption_key": Fernet.generate_key().decode()})


def test_encrypted_spool_preserves_pending_events_when_sqlite_is_full(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet

    config = BlocklogConfig(
        api_key="fixture",
        event_queue_path=str(tmp_path / "queue.sqlite"),
        event_queue_encryption_key=Fernet.generate_key().decode(),
        event_queue_database_max_bytes=64 * 1024,
        event_queue_max_bytes=1024 * 1024,
    )
    with BlocklogClient(config) as client:
        client.enqueue("custom.fixture", {"state": "queued before the storage failure"})
        request = Mock()
        monkeypatch.setattr(client.transport, "request", request)
        with pytest.raises(EventQueueError, match="spool transaction failed"):
            client.enqueue("custom.fixture", {"state": "x" * (128 * 1024)})
        request.assert_not_called()

    with BlocklogClient(config) as restarted:
        assert restarted.queue_health().pending_events == 1
        restarted.enqueue("custom.fixture", {"state": "queued after the storage failure"})
        request = Mock(side_effect=acknowledge)
        monkeypatch.setattr(restarted.transport, "request", request)
        assert restarted.flush()["ingested"] == 2
        assert [row["data"]["state"] for row in request.call_args.kwargs["json"]["logs"]] == [
            "queued before the storage failure",
            "queued after the storage failure",
        ]
        assert restarted.queue_health().pending_events == 0


def test_corrupt_encrypted_row_is_never_transmitted(tmp_path, monkeypatch):
    import sqlite3

    from cryptography.fernet import Fernet

    path = tmp_path / "queue.sqlite"
    with BlocklogClient(
        api_key="fixture", event_queue_path=str(path),
        event_queue_encryption_key=Fernet.generate_key().decode(),
    ) as client:
        client.enqueue("custom.fixture", {"value": "original"})
        with sqlite3.connect(path) as db:
            db.execute("UPDATE events SET body = ?", ("corrupt-row",))
        request = Mock()
        monkeypatch.setattr(client.transport, "request", request)
        with pytest.raises(EventQueueError, match="authenticated"):
            client.flush()
        request.assert_not_called()
        assert client.queue_health().pending_events == 1


def test_retention_quarantines_and_can_requeue_or_discard(tmp_path, monkeypatch):
    from blocklog.batching import buffer

    clock = Mock(return_value=100.0)
    monkeypatch.setattr(buffer, "time", clock)
    with BlocklogClient(
        api_key="tenant", event_queue_path=str(tmp_path / "queue.sqlite"),
        event_queue_retention_seconds=10,
    ) as client:
        client.enqueue("custom.fixture", {"state": "original"})
        clock.return_value = 111.0
        assert client.flush()["ingested"] == 0
        assert client.queue_health().dead_letter_events == 1
        record_id, = client.dead_letter_ids()
        assert client.requeue_dead_letter(record_id)
        assert client.queue_health().pending_events == 1
        assert not client.discard_dead_letter(record_id)
        clock.return_value = 122.0
        assert client.discard_dead_letter(client.dead_letter_ids()[0])
        assert client.queue_health().stored_bytes == 0


def test_failed_scope_renewal_invalidates_previous_binding(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet

    from blocklog import AuthenticationError

    with BlocklogClient(
        api_key="tenant-key", event_queue_path=str(tmp_path / "spool.sqlite"),
        event_queue_agent_scope=True, event_queue_encryption_key=Fernet.generate_key().decode(),
    ) as client:
        request = Mock(side_effect=[
            {"tenant_id": "fixture", "agent_id": "f7b1604f-9aa8-451a-b728-c9d4db3aba0b", "environment": None},
            AuthenticationError("Credential expired"),
        ])
        monkeypatch.setattr(client.transport, "request", request)
        client.bind_event_queue()
        assert client.queue_health().pending_events == 0
        with pytest.raises(AuthenticationError, match="expired"):
            client.bind_event_queue()
        with pytest.raises(EventQueueError, match="Bind the current agent"):
            client.queue_health()
