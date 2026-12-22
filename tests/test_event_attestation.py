import json
import os
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from blocklog import BlocklogClient, EventAttestationConfig, TransportError
from blocklog.signing.event_attestation import attest_event


def _config():
    return EventAttestationConfig(
        tenant_id="tenant-fixture", agent_id=UUID("777a41b5-fa42-43eb-8053-96e248a89295"),
        key_id="key-fixture", private_key="00" * 32,
    )


def test_attestation_covers_redacted_event_and_requires_verified_acknowledgement():
    config = _config()
    requests = []

    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        return httpx.Response(200, json={
            "log_id": "fixture", "company_id": config.tenant_id,
            "event_type": body["event_type"], "source": body["source"],
            "idempotency_key": body["idempotency_key"],
        })

    with BlocklogClient(
        event_attestation=config, event_redact_fields={"secret"},
        http_transport=httpx.MockTransport(handler),
    ) as client:
        with pytest.raises(TransportError, match="attestation"):
            client.event("custom.fixture", {"secret": "original-value"})
        assert len(requests) == 1
        assert requests[0]["data"] == {"secret": "[REDACTED]"}
        assert requests[0]["client_attestation"]["agent_id"] == str(config.agent_id)
        with pytest.raises(ValueError, match="agent ID"):
            client.event("custom.fixture", {}, agent_id="different-agent")


def test_shared_client_event_vector():
    file = os.getenv("BLOCKLOG_CLIENT_EVENT_VECTOR")
    if not file:
        pytest.skip("set BLOCKLOG_CLIENT_EVENT_VECTOR to run workspace event vectors")
    fixture = json.loads(Path(file).read_text())
    normalized = fixture["event"].copy()
    config = _config()
    attest_event(normalized, config)
    assert normalized["client_attestation"] == fixture["client_attestation"]
    key = Ed25519PrivateKey.from_private_bytes(bytes(32)).public_key()
    assert key.public_bytes_raw().hex() == fixture["public_key"]
    key.verify(
        bytes.fromhex(normalized["client_attestation"]["signature"]),
        fixture["canonical_message"].encode("utf-8"),
    )
