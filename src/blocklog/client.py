from __future__ import annotations

import json
import logging
import os
import weakref
from hashlib import sha256
from threading import Event, RLock, Thread
from time import monotonic
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from typing_extensions import Self

from blocklog.api.agents import AgentsClient
from blocklog.api.approval import ApprovalClient
from blocklog.api.auth import AuthClient
from blocklog.api.compliance import ComplianceClient
from blocklog.api.contextra import ContextraClient
from blocklog.api.decisions import DecisionsClient
from blocklog.api.execution_gateway import ExecutionGatewayClient
from blocklog.api.executions import ExecutionsAPI
from blocklog.api.incidents import IncidentsClient
from blocklog.api.model_gateway import ModelGatewayClient
from blocklog.api.operations import OperationsClient
from blocklog.api.receipt_verification import ReceiptVerificationClient
from blocklog.api.replay import ReplayClient
from blocklog.api.teams import TeamsClient
from blocklog.api.traces import TracesClient
from blocklog.api.verify import VerifyClient
from blocklog.batching.buffer import (
    EventBuffer,
    QueueHealth,
    validate_batch_acknowledgement,
)
from blocklog.config import BlocklogConfig
from blocklog.context.managers import agent_session
from blocklog.context.vars import get_context
from blocklog.exceptions import (
    BlocklogError,
    ConflictError,
    EventQueueError,
    ValidationError,
)
from blocklog.middleware.hooks import apply_hooks
from blocklog.models.events import EventEnvelope
from blocklog.models.responses import (
    CredentialEventScope,
    IngestResponse,
    validate_event_acknowledgement,
)
from blocklog.signing.ed25519 import hash_sign
from blocklog.signing.event_attestation import attest_event
from blocklog.transport.httpx_sync import SyncTransport
from blocklog.transport.retry import RetryPolicy

if TYPE_CHECKING:
    from httpx import BaseTransport

    from blocklog.integrations.langchain import BlocklogLangChainCallbackHandler
    from blocklog.integrations.langgraph import BlocklogLangGraphCallbackHandler
    from blocklog.integrations.litellm import BlocklogLiteLLMCallbackHandler
    from blocklog.integrations.openai_agents import BlocklogOpenAIInstrumentation

logger = logging.getLogger("blocklog")


def _submission_params(
    action_type: str, processor: str, action_fn: Any, amount_minor: int,
    currency: str, destination: str | None, subject_reference: str,
    idempotency_key: str | None,
) -> dict[str, Any]:
    if action_fn is not None:
        from blocklog.exceptions import AuthorizationError

        raise AuthorizationError(
            "Local callbacks are disabled: execute_consequential_action does not run them. To run the action "
            "yourself, set the policy to customer_executed mode and use "
            "client.execute_customer_action(run=..., idempotency_key=...), which runs "
            "it at most once and reports the outcome."
        )
    return {
        "processor": processor, "action_type": action_type, "amount_minor": amount_minor,
        "currency": currency, "destination": destination,
        "idempotency_key": idempotency_key or f"blk_act_{uuid4().hex}",
        "subject_reference": subject_reference,
    }


_REJECTION_STATUSES = frozenset({400, 409, 413, 422})


def _is_rejection(exc: BaseException) -> bool:
    """The backend refused the events themselves; resending the same batch cannot succeed.

    Network, 5xx, 429 and authentication errors are not rejections: the events
    stay queued for the next flush.
    """
    return isinstance(exc, (ConflictError, ValidationError)) or (
        isinstance(exc, BlocklogError) and exc.status_code in _REJECTION_STATUSES
    )


def _rejection_reason(exc: BaseException) -> str:
    status = getattr(exc, "status_code", None)
    return f"{status}: {exc}" if status else str(exc)


def _authorization_failure(authorization: dict[str, Any]) -> dict[str, Any] | None:
    outcome = authorization.get("outcome", {})
    decision = outcome.get("decision")
    if decision == "APPROVED" and authorization.get("token"):
        return None
    return {
        "executed": False,
        "status": "DENIED" if decision == "DENIED" else "WAITING_FOR_APPROVAL",
        "decision": decision, "authorization": authorization,
        "reasons": outcome.get("reasons", []),
    }


def _customer_mode_refusal(authorization: dict[str, Any]) -> dict[str, Any] | None:
    """Do not spend a customer_executed permission on a path that runs nothing."""
    if authorization.get("execution_mode") != "customer_executed":
        return None
    return {
        "executed": False, "status": "CUSTOMER_EXECUTED_MODE", "authorization": authorization,
        "execution_id": authorization.get("execution_id"),
        "reasons": ["This policy is in customer_executed mode: run the action with execute_customer_action."],
    }


def _verified_execution_id(authorization: dict[str, Any], verification: dict[str, Any]) -> str | None:
    original = authorization.get("execution_id")
    verified = verification.get("execution_id")
    if verification.get("authorized") is not True or verification.get("shadow_mode"):
        return None
    if original and verified and original != verified:
        return None
    return verified or original or None


def _submission_result(execution_id: str, consumption: dict[str, Any]) -> dict[str, Any]:
    if consumption.get("newly_consumed") is not True:
        return {
            "executed": False, "status": "CONSUMPTION_NOT_CONFIRMED",
            "execution_id": execution_id, "consumption": consumption,
        }
    return {
        "executed": False, "status": "SUBMITTED", "execution_id": execution_id, "output": None,
        "token_consumed": True, "consumption": consumption, "receipt": None, "receipt_id": None,
        "verified": None, "verification": None,
    }


class _BaseBlocklogClient:
    """Shared configuration, event-building, signing, and offline verification logic."""

    def __init__(self, config: BlocklogConfig | None = None, **kwargs: Any) -> None:
        self.config = config or BlocklogConfig(**kwargs)
        if self.config.event_queue_agent_scope and (
            not self.config.event_queue_path or self.config.event_queue_encryption_key is None
        ):
            raise EventQueueError("Agent-scoped event queues require an encrypted SQLite spool")
        self._authorized_event_scope: tuple[str, str] | None = None
        self.retry = RetryPolicy(max_retries=self.config.max_retries)
        self.buffer = EventBuffer(
            batch_size=self.config.batch_size,
            max_events=self.config.event_queue_max_events,
            max_bytes=self.config.event_queue_max_bytes,
            path=self.config.event_queue_path,
            encryption_key=(
                self.config.event_queue_encryption_key.get_secret_value()
                if self.config.event_queue_encryption_key is not None else None
            ),
            database_max_bytes=self.config.event_queue_database_max_bytes,
            retention_seconds=self.config.event_queue_retention_seconds,
        )
        self.hooks: list[Any] = []
        self.trust = ReceiptVerificationClient()

    def session(
        self,
        *,
        agent_id: str | None = None,
        source: str = "python-sdk",
        workflow_id: Any = None,
    ):
        """Open an ``agent_session`` context manager (backward-compatible).

        Prefer the ``@blocklog.agent`` decorator for new code.
        """
        return agent_session(agent_id=agent_id, source=source, workflow_id=workflow_id, owner=self)

    def _build_event(
        self, *, event_type: str, payload: dict[str, Any], **kwargs: Any
    ) -> EventEnvelope:
        context = get_context(owner=self)
        event = EventEnvelope(
            event_type=event_type,
            payload=payload,
            source=kwargs.get("source")
            or (context.source if context else "python-sdk"),
            trace_id=kwargs.get("trace_id") or (context.trace_id if context else None),
            session_id=kwargs.get("session_id")
            or (context.session_id if context else None),
            workflow_id=kwargs.get("workflow_id")
            or (context.workflow_id if context else None),
            agent_id=kwargs.get("agent_id") or (context.agent_id if context else None),
            parent_event_id=kwargs.get("parent_event_id"),
            root_event_id=kwargs.get("root_event_id"),
            span_id=kwargs.get("span_id"),
            attempt_no=kwargs.get("attempt_no", 1),
            causality_type=kwargs.get("causality_type"),
            agent_metadata=kwargs.get("agent_metadata", {}),
        )
        if not event.idempotency_key:
            event.idempotency_key = self._idempotency_key(event)
        return event

    def _serialize(self, envelope: EventEnvelope) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "event_type": envelope.event_type,
            "timestamp": envelope.timestamp.isoformat(),
            "data": envelope.payload,
            "source": envelope.source,
            "idempotency_key": envelope.idempotency_key,
            "trace_id": str(envelope.trace_id) if envelope.trace_id else None,
            "session_id": str(envelope.session_id) if envelope.session_id else None,
            "workflow_id": str(envelope.workflow_id) if envelope.workflow_id else None,
            "parent_event_id": str(envelope.parent_event_id)
            if envelope.parent_event_id
            else None,
            "root_event_id": str(envelope.root_event_id)
            if envelope.root_event_id
            else None,
            "span_id": envelope.span_id,
            "attempt_no": envelope.attempt_no,
            "causality_type": envelope.causality_type,
            "schema_version": envelope.schema_version,
            "event_version": envelope.event_version,
            "agent_id": envelope.agent_id,
            "agent_metadata": envelope.agent_metadata,
        }
        payload = apply_hooks(payload, self.hooks)
        if self.config.event_redact_fields:
            for field in ("data", "agent_metadata"):
                payload[field] = self._redact_event_value(payload.get(field))
        if self.config.event_attestation is not None:
            attest_event(payload, self.config.event_attestation)
        elif self.config.signing_key:
            alg = getattr(self.config, "signing_algorithm", "ed25519")
            payload["log_signature"] = hash_sign(
                payload,
                private_key=self.config.signing_key,
                algorithm=alg,
                key_id=getattr(self.config, "key_id", None),
            )
            if getattr(self.config, "key_id", None):
                payload["key_id"] = self.config.key_id
        return payload

    def _redact_event_value(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: "[REDACTED]" if key in self.config.event_redact_fields
                else self._redact_event_value(item)
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [self._redact_event_value(item) for item in value]
        return value

    def _credential_fingerprint(self) -> str:
        transport = self.transport
        value = json.dumps([transport.base_url, transport.api_key, transport.access_token])
        return sha256(value.encode()).hexdigest()

    def _event_scope(self) -> str:
        fingerprint = self._credential_fingerprint()
        if not self.config.event_queue_agent_scope:
            return fingerprint
        binding = self._authorized_event_scope
        if binding is None or binding[0] != fingerprint:
            raise EventQueueError("Bind the current agent credential before accessing this event spool")
        return binding[1]

    def _resolve_event_scope(self, identity: CredentialEventScope, fingerprint: str) -> str:
        if fingerprint != self._credential_fingerprint():
            raise EventQueueError("Credential changed while resolving the event spool scope")
        attestation = self.config.event_attestation
        if attestation and (identity.tenant_id, identity.agent_id) != (
            attestation.tenant_id, attestation.agent_id,
        ):
            raise EventQueueError("Authenticated agent does not match the configured event attestation")
        value = json.dumps([
            "blocklog.agent-event-spool.v1", self.transport.base_url,
            identity.tenant_id, str(identity.agent_id), identity.environment,
        ])
        return sha256(value.encode()).hexdigest()

    @staticmethod
    def _idempotency_key(envelope: EventEnvelope) -> str:
        return f"blk_{uuid4().hex}"

    def verify_receipt(
        self,
        receipt: dict[str, Any] | str,
        public_key: str | None = None,
    ):
        """Independently verify an authoritative Blocklog execution receipt offline."""
        from blocklog.api.receipt_verifier import ReceiptVerifier

        verifier = ReceiptVerifier()
        if isinstance(receipt, str):
            return verifier.verify_receipt_json(receipt, public_key=public_key)
        artifact = (
            receipt.get("receipt", receipt) if isinstance(receipt, dict) else receipt
        )
        return verifier.verify_receipt(artifact, public_key=public_key)


class BlocklogClient(_BaseBlocklogClient):
    """The Blocklog client.

    Most users should call ``blocklog.init(api_key=...)`` instead of
    instantiating this class directly.  The global client is then
    accessible to all module-level helpers (``decision``, ``approval``,
    ``incident``, ``replay``, ``verify``, ``compliance``).

    For advanced control, instantiate this class directly::

        from blocklog import BlocklogClient, BlocklogConfig

        client = BlocklogClient(BlocklogConfig(api_key="blk_..."))

    Attributes
    ----------
    decisions : DecisionsClient
        Layer 2 client for AI Decision records.
    incidents : IncidentsClient
        Layer 2 client for the incident lifecycle.
    approval : ApprovalClient
        Layer 2 client for HITL approval workflows.
    replay : ReplayClient
        Layer 2 client for forensic replay sessions.
    compliance : ComplianceClient
        Layer 2 client for compliance report generation.
    verify : VerifyClient
        Layer 2 client for cryptographic verification.
    trust : ReceiptVerificationClient
        Layer 2 client for cryptographic receipt verification.
    traces : TracesClient
        Layer 2 client for trace/session queries.
    executions : ExecutionsAPI
        Layer 2 client for agent execution lifecycle.
    execution_gateway : ExecutionGatewayClient
        Layer 2 client for gateway features (risk, auth, consumption).
    """

    def __init__(
        self,
        config: BlocklogConfig | None = None,
        *,
        http_transport: BaseTransport | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(config, **kwargs)
        self.transport = SyncTransport(
            base_url=self.config.base_url,
            api_key=self.config.api_key,
            access_token=self.config.access_token,
            timeout=self.config.timeout,
            debug=self.config.debug,
            propagate_trace_context=self.config.propagate_trace_context,
            http_transport=http_transport,
        )

        self._event_lock = RLock()
        self._pid = os.getpid()
        self._timer: Thread | None = None
        self._timer_stop = Event()

        logger.debug("Client initialized")

        # ── Layer 2 domain sub-clients ────────────────────────────────
        self.agents = AgentsClient(self)
        self.decisions = DecisionsClient(self)
        self.contextra = ContextraClient(self)
        self.operations = OperationsClient(self)
        self.models = ModelGatewayClient(self)
        self.incidents = IncidentsClient(self)
        self.approval = ApprovalClient(self)
        self.replay = ReplayClient(self)
        self.compliance = ComplianceClient(self)
        self.verify = VerifyClient(self)
        self.traces = TracesClient(self)
        self.executions = ExecutionsAPI(self)
        self.teams = TeamsClient(self)
        self.auth = AuthClient(self)
        self.execution_gateway = ExecutionGatewayClient(self)

        # ── Legacy aliases (backward compatibility) ───────────────────
        # These point to the same new clients so old code keeps working.
        self.forensics = self.replay  # client.forensics.compare(...) still works
        self.hitl = self.approval  # client.hitl.reject(...) still works

    @classmethod
    def from_env(cls) -> BlocklogClient:
        """Create a client configured entirely from environment variables."""
        return cls(BlocklogConfig.from_env())

    def set_access_token(self, token: str) -> BlocklogClient:
        with self._event_lock:
            self.transport.set_access_token(token)
            self.config.access_token = token
        return self

    def add_hook(self, hook) -> BlocklogClient:
        """Register a middleware hook applied to every outbound event payload."""
        self.hooks.append(hook)
        return self

    def instrument_openai(self, provider_client: Any) -> BlocklogOpenAIInstrumentation:
        """Instrument one explicitly owned OpenAI client and return its teardown handle."""
        from blocklog.integrations.openai_agents import BlocklogOpenAIInstrumentation

        instrumentation = BlocklogOpenAIInstrumentation(self)
        instrumentation.instrument_instance(provider_client)
        return instrumentation

    def instrument_openai_agents(self, *, single_tenant: bool = False) -> None:
        """Legacy OpenAI Python adapter for explicitly single-tenant processes."""
        from blocklog.integrations.openai_agents import instrument_openai

        instrument_openai(self, single_tenant=single_tenant)

    def instrument_litellm(self) -> BlocklogLiteLLMCallbackHandler:
        """Auto-instrument LiteLLM."""
        from blocklog.integrations.litellm import instrument_litellm

        return instrument_litellm(self)

    def instrument_langchain(self) -> BlocklogLangChainCallbackHandler:
        """Auto-instrument LangChain."""
        from blocklog.integrations.langchain import instrument_langchain

        return instrument_langchain(self)

    def instrument_langgraph(self) -> BlocklogLangGraphCallbackHandler:
        """Auto-instrument LangGraph."""
        from blocklog.integrations.langgraph import instrument_langgraph

        return instrument_langgraph(self)

    # ── Low-level event ingest (Layer 3) ─────────────────────────────

    def event(
        self, event_type: str, payload: dict[str, Any], **kwargs
    ) -> IngestResponse:
        """Emit a single event immediately (synchronous)."""
        envelope = self._build_event(event_type=event_type, payload=payload, **kwargs)
        # The backend does not document idempotency for /logs, so do not retry
        # this mutating request client-side.
        body = self._serialize(envelope)
        result = self.transport.request("POST", "/logs", json=body)
        return validate_event_acknowledgement(result, body)

    def health(self) -> dict[str, Any]:
        """Get the backend health response for this client's configured endpoint."""
        return self._get("/health")

    def record_event(
        self, event_type: str, payload: dict[str, Any], **kwargs
    ) -> IngestResponse:
        """Record one backend-supported log event immediately.

        This is the explicit counterpart to Go's ``RecordEvent``; event data is
        sent to ``POST /api/v1/logs`` using the backend's ingestion schema.
        """
        if not event_type:
            raise ValueError("event_type is required")
        if not isinstance(payload, dict):
            raise TypeError("payload must be a dictionary")
        return self.event(event_type, payload, **kwargs)

    def _get(self, path: str, *, params: dict | None = None):
        """Issue a retry-safe read request."""
        return self.retry.run(
            lambda: self.transport.request("GET", path, params=params)
        )

    def _post(self, path: str, *, json: dict | None = None, params: dict | None = None):
        """Issue a mutation without implicit retry."""
        return self.transport.request("POST", path, json=json, params=params)

    def _start_timer(self) -> None:
        """Flush every ``flush_interval`` seconds from a daemon thread.

        The thread holds only a weak reference, so it ends with the client; it
        exits in a forked child (threads do not survive fork, and the child must
        create its own client). Errors leave the events queued for the next tick.
        """
        if self.config.flush_interval <= 0 or self._timer is not None or self._timer_stop.is_set():
            return
        reference = weakref.ref(self)
        interval, stop, pid = self.config.flush_interval, self._timer_stop, self._pid

        def run() -> None:
            while not stop.wait(interval):
                client = reference()
                if client is None or os.getpid() != pid:
                    return
                try:
                    client.flush()
                except Exception as exc:  # noqa: BLE001 - events stay queued
                    logger.debug("Background flush failed; events stay queued: %s", exc)
                del client

        self._timer = Thread(target=run, name="blocklog-flush", daemon=True)
        self._timer.start()

    def enqueue(self, event_type: str, payload: dict[str, Any], **kwargs: Any) -> Any:
        """Queue telemetry and flush when the batch threshold is reached."""
        self.buffer.check_process()
        self._start_timer()
        envelope = self._build_event(event_type=event_type, payload=payload, **kwargs)
        body = self._serialize(envelope)
        with self._event_lock:
            if self.buffer.add(body, scope=self._event_scope()):
                return self.flush()
        return None

    def flush(self, *, batch: list[EventEnvelope] | None = None, _deadline: float | None = None) -> Any:
        """Deliver queued telemetry, retaining each batch until acknowledged."""
        self.buffer.check_process()
        with self._event_lock:
            if batch:
                payload = {"logs": [self._serialize(item) for item in batch]}
                response = self.transport.request("POST", "/logs/batch", json=payload)
                validate_batch_acknowledgement(response, payload["logs"])
                return response
            result: dict[str, Any] = {"ingested": 0, "log_ids": []}
            scope = self._event_scope()
            # Bound work even if another process continuously feeds this spool.
            for _ in range((self.buffer.max_events + self.buffer.batch_size - 1) // self.buffer.batch_size):
                if _deadline is not None and monotonic() >= _deadline:
                    raise TimeoutError("Flush deadline reached; remaining events stay queued")
                pending = self.buffer.peek(scope=scope)
                if not pending:
                    break
                payload = {"logs": [json.loads(body) for _, body in pending]}
                try:
                    response = self.transport.request("POST", "/logs/batch", json=payload)
                except BlocklogError as exc:
                    if not _is_rejection(exc):
                        raise
                    # The backend stores batch events in turn and stops at the bad
                    # one. Resend one by one with the same keys: stored events
                    # deduplicate and the rejected one is isolated.
                    log_ids = self._isolate(pending)
                    result["ingested"] += len(log_ids)
                    result["log_ids"].extend(log_ids)
                    continue
                validate_batch_acknowledgement(response, payload["logs"])
                self.buffer.acknowledge(pending)
                result["ingested"] += response["ingested"]
                result["log_ids"].extend(response["log_ids"])
            return result

    def _isolate(self, pending: list[tuple[int, str]]) -> list[str]:
        log_ids: list[str] = []
        for record in pending:
            body = json.loads(record[1])
            try:
                acknowledged = validate_event_acknowledgement(
                    self.transport.request("POST", "/logs", json=body), body,
                )
            except BlocklogError as exc:
                if not _is_rejection(exc):
                    raise
                logger.warning("Blocklog rejected queued event %s: %s", body.get("idempotency_key"), exc)
                self.buffer.reject(record, _rejection_reason(exc))
                continue
            self.buffer.acknowledge([record])
            log_ids.append(acknowledged.log_id)
        return log_ids

    def bind_event_queue(self) -> CredentialEventScope:
        """Verify the current agent credential and bind it to the durable queue."""
        self.buffer.check_process()
        with self._event_lock:
            if not self.config.event_queue_agent_scope:
                raise EventQueueError("Agent-scoped event queues are not enabled")
            self._authorized_event_scope = None
            fingerprint = self._credential_fingerprint()
            identity = CredentialEventScope.model_validate(self._get("/logs/credential-scope"))
            scope = self._resolve_event_scope(identity, fingerprint)
            self.buffer.bind(scope=scope)
            self._authorized_event_scope = (fingerprint, scope)
            return identity

    def queue_health(self) -> QueueHealth:
        """Read pending record counts and configured queue quotas."""
        self.buffer.check_process()
        with self._event_lock:
            return self.buffer.health(scope=self._event_scope())

    def dead_letter_ids(self) -> list[int]:
        """Return identifiers for retained records removed from normal delivery."""
        self.buffer.check_process()
        with self._event_lock:
            return self.buffer.dead_letter_ids(scope=self._event_scope())

    def dead_letters(self) -> dict[int, str]:
        """Dead-letter record ids with the reason each left delivery (rejected or expired)."""
        self.buffer.check_process()
        with self._event_lock:
            return self.buffer.dead_letters(scope=self._event_scope())

    def requeue_dead_letter(self, record_id: int) -> bool:
        """Resume delivery of an expired record using its original signed bytes."""
        self.buffer.check_process()
        with self._event_lock:
            return self.buffer.requeue_dead_letter(record_id, scope=self._event_scope())

    def discard_dead_letter(self, record_id: int) -> bool:
        """Delete one dead-letter record from the spool's logical queue."""
        self.buffer.check_process()
        with self._event_lock:
            return self.buffer.discard_dead_letter(record_id, scope=self._event_scope())

    def close(self, *, timeout: float | None = None) -> dict[str, Any]:
        """Stop the background flush, deliver queued events, and close the HTTP pool.

        Delivery stops starting new batches after ``timeout`` (default
        ``config.close_timeout``) seconds; one request in flight may take up to
        ``config.timeout`` more. Undelivered events are never discarded: a SQLite
        spool keeps them for the next client; an in-memory queue loses them with
        the process, and a warning says how many.
        """
        self._timer_stop.set()
        if self._timer is not None and self._timer.is_alive():
            self._timer.join(timeout=1.0)
        if os.getpid() != self._pid:
            # A forked child must not deliver or close the parent's queue and pool.
            return {"ok": False, "pending": None, "error": "closed in a forked child"}
        limit = self.config.close_timeout if timeout is None else timeout
        error: str | None = None
        try:
            if limit > 0:
                self.flush(_deadline=monotonic() + limit)
        except Exception as exc:  # noqa: BLE001 - reported, events stay queued
            error = str(exc) or type(exc).__name__
        pending: int | None
        try:
            pending = self.queue_health().pending_events
        except Exception:  # noqa: BLE001
            pending = None
        if error or pending:
            logger.warning(
                "Blocklog client closed with %s undelivered event(s)%s%s",
                pending if pending is not None else "unknown",
                " kept in the SQLite spool" if self.buffer.path else "; they are lost when this process exits",
                f": {error}" if error else "",
            )
        self.transport.close()
        return {"ok": not error and pending == 0, "pending": pending, "error": error}

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def execute_consequential_action(
        self,
        *,
        action_type: str,
        processor: str,
        action_fn: Any | None = None,
        amount_minor: int = 0,
        currency: str = "USD",
        destination: str | None = None,
        subject_reference: str = "agent-runtime",
        idempotency_key: str | None = None,
        context: dict[str, Any] | None = None,
        approval: dict[str, Any] | None = None,
        verify_receipt: bool = True,
        public_key: str | None = None,
    ) -> dict[str, Any]:
        """Submit once to the gateway and return the worker handoff state."""
        params = _submission_params(
            action_type, processor, action_fn, amount_minor, currency, destination,
            subject_reference, idempotency_key,
        )
        authorization = self.execution_gateway.authorize(**params, context=context or {}, approval=approval)
        failure = _authorization_failure(authorization) or _customer_mode_refusal(authorization)
        if failure is not None:
            return failure

        token = authorization["token"]
        verification = self.execution_gateway.verify(token=token, **params, execution_mode="adapter")
        execution_id = _verified_execution_id(authorization, verification)
        if execution_id is None:
            return {"executed": False, "status": "VERIFICATION_FAILED", "verification": verification}

        consumption = self.execution_gateway.consume(
            token=token, processor=processor, action_type=action_type, execution_mode="adapter",
        )
        return _submission_result(execution_id, consumption)

    def execute_customer_action(self, *, processor: str, action_type: str, run: Any, idempotency_key: str,
                                **options: Any) -> Any:
        """Authorize, consume, run ``run`` at most once, then report the outcome.

        For policies in ``customer_executed`` mode. See
        :func:`blocklog.customer_actions.execute_customer_action` for the options
        and the outcome rules.
        """
        from blocklog.customer_actions import execute_customer_action

        return execute_customer_action(
            self.execution_gateway, processor=processor, action_type=action_type, run=run,
            idempotency_key=idempotency_key, **options,
        )

    def issue_receipt(self, execution_id: str) -> dict[str, Any]:
        """Issue or retrieve the authoritative signed receipt for a completed execution."""
        return self.executions.issue_receipt(execution_id)

    def export_receipt(self, receipt_id: str) -> dict[str, Any]:
        """Export an authoritative receipt artifact bundle for offline verification."""
        return self.executions.export_receipt(receipt_id)
