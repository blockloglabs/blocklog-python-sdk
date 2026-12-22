"""Sign event telemetry using a registered, tenant-bound Ed25519 key."""

from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr

from blocklog.signing.canonical import canonical_encode
from blocklog.signing.ed25519 import sign_ed25519

EVENT_ATTESTATION_VERSION = "blocklog.client-event.v1"


class EventAttestationConfig(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=255)
    agent_id: UUID
    key_id: str = Field(min_length=1, max_length=255)
    private_key: SecretStr


def attest_event(event: dict[str, Any], config: EventAttestationConfig) -> None:
    principal = str(config.agent_id)
    if event.get("agent_id") not in (None, principal):
        raise ValueError("Event agent ID does not match the configured attestation principal")
    event["agent_id"] = principal
    event.setdefault("agent_type", None)
    stamp = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00"))
    if stamp.utcoffset() is None:
        raise ValueError("Attested event timestamps require a timezone")
    event["timestamp"] = stamp.astimezone(timezone.utc).isoformat(
        timespec="microseconds"
    ).replace("+00:00", "Z")
    for key in ("trace_id", "session_id", "workflow_id", "parent_event_id", "root_event_id"):
        if event.get(key) is not None:
            event[key] = str(UUID(str(event[key])))
    message = canonical_encode({
        "type": EVENT_ATTESTATION_VERSION,
        "algorithm": "Ed25519",
        "tenant_id": config.tenant_id,
        "agent_id": principal,
        "key_id": config.key_id,
        "event": event,
    })
    event["client_attestation"] = {
        "version": EVENT_ATTESTATION_VERSION,
        "tenant_id": config.tenant_id,
        "agent_id": principal,
        "key_id": config.key_id,
        "signature": sign_ed25519(message, config.private_key.get_secret_value()),
    }
