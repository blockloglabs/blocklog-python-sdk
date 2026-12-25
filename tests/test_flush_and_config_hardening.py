"""Item 2.3: env fallbacks, timed flush (threads, fork, async), bounded flush
on close, and receipt verification that names unsigned fields."""
from __future__ import annotations

import asyncio
import gc
import logging
import os
import threading
import time
from unittest.mock import Mock

import pytest

from blocklog import AsyncBlocklogClient, BlocklogClient, BlocklogConfig
from blocklog.api.receipt_verifier import ReceiptVerifier
from blocklog.exceptions import EventQueueError, ServerError
from blocklog.signing.canonical import canonical_encode, sha256_hex
from blocklog.signing.ed25519 import generate_keypair, sign_ed25519


def acknowledge(method, path, *, json):
    if path == "/logs/batch":
        return {"ingested": len(json["logs"]), "log_ids": [row["idempotency_key"] for row in json["logs"]]}
    raise AssertionError(path)


def _wait_for(condition, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


# -- environment -----------------------------------------------------------

def test_generic_env_names_are_not_read(monkeypatch):
    for name in ("BLOCKLOG_API_KEY", "BLOCKLOG_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("API_KEY", "some-other-service-key")
    monkeypatch.setenv("BACKEND_URL", "https://other-service.example")
    config = BlocklogConfig()
    assert config.api_key == ""
    assert config.base_url == "https://api.blocklogsecurity.com/api/v1"

    monkeypatch.setenv("BLOCKLOG_API_KEY", "blk_live")
    monkeypatch.setenv("BLOCKLOG_BASE_URL", "https://blocklog.example/api/v1")
    config = BlocklogConfig()
    assert (config.api_key, config.base_url) == ("blk_live", "https://blocklog.example/api/v1")


# -- timed flush (threads) ------------------------------------------------

def test_flush_interval_delivers_without_another_enqueue(monkeypatch):
    client = BlocklogClient(api_key="tenant", batch_size=100, flush_interval=0.05)
    request = Mock(side_effect=acknowledge)
    monkeypatch.setattr(client.transport, "request", request)
    client.enqueue("custom.test", {"n": 1})

    assert _wait_for(lambda: request.call_count == 1)
    assert client.queue_health().pending_events == 0
    timer = client._timer
    assert timer is not None and timer.daemon and timer.name == "blocklog-flush"
    assert client.close()["ok"] is True
    assert not timer.is_alive()


def test_timed_flush_keeps_events_after_a_failure_and_retries(monkeypatch):
    client = BlocklogClient(api_key="tenant", batch_size=100, flush_interval=0.05)
    outcomes = [ServerError("down"), None]

    def flaky(method, path, *, json):
        outcome = outcomes.pop(0) if outcomes else None
        if outcome is not None:
            raise outcome
        return acknowledge(method, path, json=json)

    monkeypatch.setattr(client.transport, "request", Mock(side_effect=flaky))
    client.enqueue("custom.test", {})
    assert _wait_for(lambda: client.queue_health().pending_events == 0)
    client.close()


def test_timer_is_disabled_by_zero_interval(monkeypatch):
    client = BlocklogClient(api_key="tenant", batch_size=100, flush_interval=0)
    monkeypatch.setattr(client.transport, "request", Mock(side_effect=acknowledge))
    client.enqueue("custom.test", {})
    assert client._timer is None
    client.close()


def test_timer_does_not_keep_the_client_alive(monkeypatch):
    client = BlocklogClient(api_key="tenant", batch_size=100, flush_interval=0.02)
    monkeypatch.setattr(client.transport, "request", Mock(side_effect=acknowledge))
    client.enqueue("custom.test", {})
    timer = client._timer
    del client
    gc.collect()
    timer.join(timeout=2)
    assert not timer.is_alive()


def test_concurrent_enqueue_with_timer_sends_each_event_once(monkeypatch):
    client = BlocklogClient(api_key="tenant", batch_size=7, flush_interval=0.01, event_queue_max_events=10_000)
    seen: list[str] = []
    lock = threading.Lock()

    def record(method, path, *, json):
        with lock:
            seen.extend(row["idempotency_key"] for row in json["logs"])
        return acknowledge(method, path, json=json)

    monkeypatch.setattr(client.transport, "request", Mock(side_effect=record))
    threads = [threading.Thread(target=lambda: [client.enqueue("e", {}) for _ in range(50)]) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert client.close()["ok"] is True
    assert len(seen) == 400 and len(set(seen)) == 400


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_forked_child_never_delivers_or_closes_the_parent_queue(monkeypatch):
    client = BlocklogClient(api_key="tenant", batch_size=100, flush_interval=0.05)
    request = Mock(side_effect=acknowledge)
    monkeypatch.setattr(client.transport, "request", request)
    client.enqueue("custom.test", {})
    read_end, write_end = os.pipe()
    pid = os.fork()
    if pid == 0:  # child
        os.close(read_end)
        code = 0
        try:
            time.sleep(0.2)  # several ticks: no timer thread exists in the child
            if request.call_count != 0:
                code = 1
            try:
                client.flush()
                code = 2
            except EventQueueError:
                pass
            result = client.close()
            if result["ok"] is not False or request.call_count != 0:
                code = 3
        except BaseException:  # noqa: BLE001
            code = 4
        os.write(write_end, bytes([code]))
        os._exit(0)
    os.close(write_end)
    os.waitpid(pid, 0)
    assert os.read(read_end, 1) == b"\x00"
    os.close(read_end)
    assert _wait_for(lambda: request.call_count == 1)  # the parent still delivers its event
    client.close()


# -- close ---------------------------------------------------------------

def test_close_delivers_queued_events(monkeypatch):
    client = BlocklogClient(api_key="tenant", batch_size=100, flush_interval=0)
    request = Mock(side_effect=acknowledge)
    monkeypatch.setattr(client.transport, "request", request)
    client.enqueue("custom.test", {})
    assert client.close() == {"ok": True, "pending": 0, "error": None}
    request.assert_called_once()


def test_close_is_bounded_and_reports_undelivered_events(tmp_path, monkeypatch, caplog):
    path = tmp_path / "spool" / "events.sqlite3"
    config = BlocklogConfig(api_key="tenant", batch_size=1, flush_interval=0, event_queue_path=str(path))
    client = BlocklogClient(config)
    monkeypatch.setattr(client.transport, "request", Mock(side_effect=ServerError("unavailable")))
    for _ in range(3):
        try:
            client.enqueue("custom.test", {})
        except ServerError:
            pass

    def slow(method, path, *, json):
        time.sleep(0.15)
        return acknowledge(method, path, json=json)

    monkeypatch.setattr(client.transport, "request", Mock(side_effect=slow))
    started = time.monotonic()
    with caplog.at_level(logging.WARNING, logger="blocklog"):
        result = client.close(timeout=0.1)
    assert time.monotonic() - started < 1.0
    assert result["ok"] is False and result["pending"] >= 1 and "deadline" in result["error"]
    assert "kept in the SQLite spool" in caplog.text

    with BlocklogClient(config) as restarted:  # the spool kept them
        monkeypatch.setattr(restarted.transport, "request", Mock(side_effect=acknowledge))
        assert restarted.flush()["ingested"] == result["pending"]


def test_context_manager_flushes_on_exit(monkeypatch):
    request = Mock(side_effect=acknowledge)
    with BlocklogClient(api_key="tenant", batch_size=100, flush_interval=0) as client:
        monkeypatch.setattr(client.transport, "request", request)
        client.enqueue("custom.test", {})
    request.assert_called_once()


# -- async ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_async_flush_interval_and_bounded_aclose(monkeypatch):
    client = AsyncBlocklogClient(api_key="tenant", batch_size=100, flush_interval=0.05)
    delivered = asyncio.Event()

    async def request(method, path, *, json):
        delivered.set()
        return acknowledge(method, path, json=json)

    monkeypatch.setattr(client.transport, "request", request)
    await client.enqueue("custom.test", {})
    await asyncio.wait_for(delivered.wait(), timeout=3)
    assert (await client.queue_health()).pending_events == 0

    async def hang(method, path, *, json):
        await asyncio.Future()

    monkeypatch.setattr(client.transport, "request", hang)
    await client.enqueue("custom.test", {})
    started = time.monotonic()
    result = await client.aclose(timeout=0.1)
    assert time.monotonic() - started < 1.0
    assert result["ok"] is False and result["pending"] == 1
    assert client._timer_task is None


@pytest.mark.asyncio
async def test_async_aclose_delivers_queued_events(monkeypatch):
    async with AsyncBlocklogClient(api_key="tenant", batch_size=100, flush_interval=0) as client:
        calls = []

        async def request(method, path, *, json):
            calls.append(path)
            return acknowledge(method, path, json=json)

        monkeypatch.setattr(client.transport, "request", request)
        await client.enqueue("custom.test", {})
    assert calls == ["/logs/batch"]


# -- receipts ------------------------------------------------------------

def _signed_receipt(**extra):
    private, public = generate_keypair()
    artifact = {
        "version": "1.0", "receipt_id": "rec_1", "execution_id": "exec_1",
        "outcome": {"status": "succeeded"}, "integrity": {},
        "signing": {"signer_key_id": "blocklog:execution:test", "algorithm": "ed25519"},
    }
    artifact["integrity"]["canonical_serialization_hash"] = sha256_hex(canonical_encode(artifact))
    artifact["signing"]["signature"] = sign_ed25519(artifact, private)
    artifact.update(extra)  # attached after signing, as the backend attaches them
    return artifact, public


def test_receipt_verification_names_fields_the_signature_does_not_cover():
    receipt, public = _signed_receipt(
        metadata={"amount_display": "$1,000,000"}, created_at="2026-12-25T00:00:00Z",
    )
    result = ReceiptVerifier(public_key=public).verify_receipt(receipt)
    assert result.successful is True  # the signed content is intact
    assert result.unsigned_fields == ["created_at", "metadata"]
    assert any("Not covered by the receipt signature: created_at, metadata" in w for w in result.warnings)
    assert result.to_dict()["unsigned_fields"] == ["created_at", "metadata"]


def test_receipt_without_unsigned_fields_has_no_warning():
    receipt, public = _signed_receipt()
    result = ReceiptVerifier(public_key=public).verify_receipt(receipt)
    assert result.successful is True and result.unsigned_fields == [] and result.warnings == []


def test_unchecked_merkle_fields_are_listed_when_merkle_is_skipped():
    receipt, public = _signed_receipt(merkle_root="00" * 32)
    result = ReceiptVerifier(public_key=public).verify_receipt(receipt, verify_merkle=False)
    assert result.unsigned_fields == ["merkle_root"]
