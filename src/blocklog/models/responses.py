from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel

from blocklog.exceptions import TransportError


class CredentialEventScope(BaseModel):
    tenant_id: str
    agent_id: UUID
    environment: str | None


class IngestResponse(BaseModel):
    log_id: str
    company_id: str
    event_type: str
    source: str
    idempotency_key: str | None = None
    timestamp: datetime | None = None
    created_at: datetime | None = None
    trace_id: UUID | None = None
    session_id: UUID | None = None
    workflow_id: UUID | None = None
    parent_event_id: UUID | None = None

    client_attestation_status: Literal[
        "unsigned", "verified", "legacy_unverified", "historical_unknown"
    ] = "historical_unknown"


def validate_event_acknowledgement(result: Any, event: dict[str, Any]) -> IngestResponse:
    response = IngestResponse.model_validate(result)
    if "client_attestation" in event and (
        response.client_attestation_status != "verified"
        or response.idempotency_key != event.get("idempotency_key")
        or response.company_id != event["client_attestation"]["tenant_id"]
    ):
        raise TransportError("Blocklog did not acknowledge the expected client attestation")
    return response
