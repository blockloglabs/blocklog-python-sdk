"""Optional live-code contract smoke test using the adjacent Backend test fixtures."""

from uuid import uuid4

import httpx
import pytest
from app.api.deps.auth import require_api_key
from app.api.v1.runtime_controls import router
from app.db.get_db import get_db
from app.services.execution_gateway_service import authorize_execution
from fastapi import FastAPI
from test_execution_lifecycle_unified import _auth, _policy, _request

from blocklog import AsyncBlocklogClient

pytest_plugins = ("test_client_event_attestation",)


@pytest.mark.asyncio
async def test_sdk_runtime_control_calls_real_backend_route(lifecycle_db):
    _policy(lifecycle_db)
    auth = _auth()
    grant = authorize_execution(lifecycle_db, auth, _request())
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.dependency_overrides[require_api_key] = lambda: auth
    app.dependency_overrides[get_db] = lambda: lifecycle_db

    async with AsyncBlocklogClient(
        base_url="http://localhost/api/v1",
        api_key="fixture",
        http_transport=httpx.ASGITransport(app=app),
    ) as client:
        status = await client.executions.runtime_status(grant.execution_id)
        assert status["state"] == "active"
        decision = await client.executions.runtime_checkpoint(
            grant.execution_id, operation_id=str(uuid4()), tool="fixture", reserve_tokens=1,
        )
        assert decision["allowed"] is True
        assert decision["reserved_tokens"] == 1
        stopped = await client.executions.request_stop(grant.execution_id, reason="End smoke test")
        assert stopped["state"] in {"stop_requested", "cancelled"}


@pytest.mark.asyncio
async def test_backend_deduplicates_after_committed_acknowledgement_is_lost(
    lifecycle_db, tmp_path, monkeypatch,
):
    from app.api.v1.logs import router as logs_router
    from app.models.company import Company
    from app.models.event_schema import EventSchema
    from app.models.ledger_outbox import LedgerOutbox
    from app.models.log import LogEntry
    from app.services import ingestion_service

    from blocklog import BlocklogConfig, TransportError

    auth = _auth()
    engine = lifecycle_db.get_bind()
    EventSchema.__table__.create(engine)
    LedgerOutbox.__table__.create(engine)
    lifecycle_db.query(Company).filter_by(company_id=auth.company_id).one().tier = "free"
    lifecycle_db.commit()
    monkeypatch.setattr(ingestion_service, "archive_raw_log_request", lambda *_: {"recorded_at": "fixture"})
    monkeypatch.setattr(ingestion_service, "append_debug_event", lambda *_: None)
    monkeypatch.setattr(ingestion_service, "dispatch_webhook_event", lambda *_, **__: {})

    app = FastAPI()
    app.include_router(logs_router, prefix="/api/v1")
    app.dependency_overrides[require_api_key] = lambda: auth
    app.dependency_overrides[get_db] = lambda: lifecycle_db
    original_ids = []

    class InterruptedAcknowledgement(httpx.ASGITransport):
        async def handle_async_request(self, request):
            response = await super().handle_async_request(request)
            assert response.status_code == 200, await response.aread()
            data = await response.aread()
            import json

            original_ids.extend(json.loads(data)["log_ids"])
            await response.aclose()
            raise httpx.ReadError("Test dropped the committed acknowledgement", request=request)

    config = BlocklogConfig(
        base_url="http://localhost/api/v1", api_key="fixture", batch_size=1,
        event_queue_path=str(tmp_path / "pending.sqlite3"),
    )
    async with AsyncBlocklogClient(config, http_transport=InterruptedAcknowledgement(app=app)) as client:
        with pytest.raises(TransportError):
            await client.enqueue("custom.test_delivery", {"fixture": True})
    assert lifecycle_db.query(LogEntry).count() == 1

    async with AsyncBlocklogClient(config, http_transport=httpx.ASGITransport(app=app)) as restarted:
        assert await restarted.flush() == {"ingested": 1, "log_ids": original_ids}
    assert lifecycle_db.query(LogEntry).count() == 1
    assert lifecycle_db.query(LedgerOutbox).count() == 1


def test_signed_spool_recovers_after_agent_credential_rotation(attestation_harness, tmp_path):
    from app.models.log import LogEntry
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from blocklog import (
        BlocklogClient,
        BlocklogConfig,
        EventAttestationConfig,
        EventQueueError,
    )

    backend, db, _, tokens, credentials, signing_identity = attestation_harness
    private_key = Ed25519PrivateKey.generate()
    signing_identity.public_key_hex = private_key.public_key().public_bytes_raw().hex()
    db.commit()
    scope = signing_identity.company_id
    agent_id = signing_identity.agent_id
    config = BlocklogConfig(
        base_url="http://localhost/api/v1",
        api_key=tokens[0], access_token="", event_queue_agent_scope=True,
        event_queue_path=str(tmp_path / "spool.sqlite3"),
        event_queue_encryption_key=Fernet.generate_key().decode(),
        event_attestation=EventAttestationConfig(
            tenant_id=scope, agent_id=agent_id, key_id=signing_identity.key_id,
            private_key=private_key.private_bytes_raw().hex(),
        ),
    )

    def request(http_request):
        result = backend.request(
            http_request.method, http_request.url.path,
            content=http_request.content, headers=dict(http_request.headers),
        )
        return httpx.Response(result.status_code, content=result.content)

    with BlocklogClient(config, http_transport=httpx.MockTransport(request)) as client:
        with pytest.raises(EventQueueError, match="Bind the current agent"):
            client.enqueue("custom.spool", {})
        assert client.bind_event_queue().agent_id == agent_id
        client.enqueue("custom.spool", {"replay": True})
        assert client.queue_health().pending_events == 1

    authorized = backend.post(f"/api/v1/auth/api_keys/{credentials[0].id}/rotate")
    assert authorized.status_code == 200, authorized.text
    replacement = authorized.json()["api_key"]
    revoked = backend.get("/api/v1/logs/credential-scope", headers={"X-API-Key": tokens[0]})
    assert revoked.status_code == 401
    with BlocklogClient(
        config.model_copy(update={"api_key": tokens[1]}),
        http_transport=httpx.MockTransport(request),
    ) as other, pytest.raises(EventQueueError, match="does not match"):
        other.bind_event_queue()
    with BlocklogClient(
        config.model_copy(update={"api_key": replacement}),
        http_transport=httpx.MockTransport(request),
    ) as restarted:
        assert restarted.bind_event_queue().tenant_id == scope
        assert restarted.flush()["ingested"] == 1
        assert restarted.queue_health().pending_events == 0
    stored = db.query(LogEntry).one()
    assert stored.integrity_flags["client_attestation"]["status"] == "verified"
    assert stored.payload["data"] == {"replay": True}


@pytest.mark.asyncio
async def test_async_execution_lifecycle_with_backend_route(lifecycle_db):
    from app.api.v1.executions import router as execution_routes

    app = FastAPI()
    app.include_router(execution_routes, prefix="/api/v1")
    app.dependency_overrides[require_api_key] = _auth
    app.dependency_overrides[get_db] = lambda: lifecycle_db
    async with AsyncBlocklogClient(
        base_url="http://localhost/api/v1", api_key="fixture",
        http_transport=httpx.ASGITransport(app=app),
    ) as client:
        execution = await client.executions.create("async-lifecycle-fixture")
        assert (await client.executions.get(execution.execution_id)).execution_id == execution.execution_id
        assert [entry.execution_id for entry in await client.executions.list()] == [execution.execution_id]
        step = await client.executions.record_step(
            execution.execution_id, sequence=1, actor_id="fixture", step_type="tool", action="read",
        )
        assert step.sequence == 1
        assert (await client.executions.get_steps(execution.execution_id))[0].sequence == 1
        assert (await client.executions.timeline(execution.execution_id))["step_count"] == 1
