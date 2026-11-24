from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field


class EventEnvelope(BaseModel):
    event_type: str
    payload: dict
    source: str = "python-sdk"
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    idempotency_key: str | None = None
    trace_id: UUID | None = None
    session_id: UUID | None = None
    workflow_id: UUID | None = None
    parent_event_id: UUID | None = None
    root_event_id: UUID | None = None
    span_id: str | None = None
    attempt_no: int = 1
    causality_type: str | None = None
    schema_version: str = "1.0"
    event_version: str = "1.0"
    agent_type: str | None = None
    agent_id: str | None = None
    agent_metadata: dict = Field(default_factory=dict)


class SessionContext(BaseModel):
    trace_id: UUID = Field(default_factory=uuid4)
    session_id: UUID = Field(default_factory=uuid4)
    workflow_id: UUID | None = None
    agent_id: str | None = None
    source: str = "python-sdk"


class AgentEvent(BaseModel):
    """Canonical AgentEvent model for consequential and lifecycle events.

    Provides cross-language parity with TypeScript SDK's AgentEvent.
    """

    id: str | None = None
    execution_id: str | None = Field(default=None, alias="executionId")
    event_type: str = Field(..., alias="eventType")
    payload: dict[str, Any] = Field(default_factory=dict)
    timestamp: str | None = None
    sequence: int | None = None
    parent_event_id: str | None = Field(default=None, alias="parentEventId")
    status: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    provenance: dict[str, Any] = Field(default_factory=dict)

    model_config = ConfigDict(populate_by_name=True)


class ConsequentialActionRequest(BaseModel):
    """Request specification for executing and evidencing a consequential agent action."""

    action_type: str
    processor: str
    amount_minor: int = 0
    currency: str = "USD"
    destination: str | None = None
    execution_id: str | None = None
    idempotency_key: str | None = None
    subject_reference: str | None = None
    context: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    approval: dict[str, Any] | None = None


class ConsequentialActionOutcome(BaseModel):
    """Result of a consequential action with cryptographic execution receipt."""

    executed: bool
    status: str
    execution_id: str
    output: dict[str, Any] = Field(default_factory=dict)
    receipt: dict[str, Any] | None = None
    receipt_id: str | None = None
    verified: bool = False
    verification_errors: list[str] = Field(default_factory=list)
