from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from blocklog.api.approval import ApprovalClient
from blocklog.api.auth import AuthClient
from blocklog.api.compliance import ComplianceClient
from blocklog.api.decisions import DecisionsClient
from blocklog.api.execution_gateway import ExecutionGatewayClient
from blocklog.api.executions import ExecutionsAPI
from blocklog.api.incidents import IncidentsClient
from blocklog.api.receipt_verification import ReceiptVerificationClient
from blocklog.api.replay import ReplayClient
from blocklog.api.teams import TeamsClient
from blocklog.api.traces import TracesClient
from blocklog.api.verify import VerifyClient
from blocklog.batching.buffer import EventBuffer
from blocklog.config import BlocklogConfig
from blocklog.context.managers import agent_session
from blocklog.context.vars import get_context
from blocklog.integrations.langchain import instrument_langchain
from blocklog.integrations.langgraph import instrument_langgraph
from blocklog.integrations.litellm import instrument_litellm
from blocklog.integrations.openai_agents import instrument_openai
from blocklog.middleware.hooks import apply_hooks
from blocklog.models.events import EventEnvelope
from blocklog.models.responses import IngestResponse
from blocklog.signing.ed25519 import hash_sign
from blocklog.transport.httpx_sync import SyncTransport
from blocklog.transport.retry import RetryPolicy

if TYPE_CHECKING:
    from blocklog.integrations.langchain import BlocklogLangChainCallbackHandler
    from blocklog.integrations.langgraph import BlocklogLangGraphCallbackHandler
    from blocklog.integrations.litellm import BlocklogLiteLLMCallbackHandler

logger = logging.getLogger("blocklog")


class _BaseBlocklogClient:
    """Shared configuration, event-building, signing, and offline verification logic."""

    def __init__(self, config: BlocklogConfig | None = None, **kwargs: Any) -> None:
        self.config = config or BlocklogConfig(**kwargs)
        self.retry = RetryPolicy(max_retries=self.config.max_retries)
        self.buffer = EventBuffer(batch_size=self.config.batch_size)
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
        return agent_session(agent_id=agent_id, source=source, workflow_id=workflow_id)

    def _build_event(
        self, *, event_type: str, payload: dict[str, Any], **kwargs: Any
    ) -> EventEnvelope:
        context = get_context()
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
        if self.config.signing_key:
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

    def __init__(self, config: BlocklogConfig | None = None, **kwargs: Any) -> None:
        super().__init__(config, **kwargs)
        self.transport = SyncTransport(
            base_url=self.config.base_url,
            api_key=self.config.api_key,
            access_token=self.config.access_token,
            timeout=self.config.timeout,
            debug=self.config.debug,
        )

        logger.debug("Client initialized")

        # ── Layer 2 domain sub-clients ────────────────────────────────
        self.decisions = DecisionsClient(self)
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
        self.transport.set_access_token(token)
        self.config.access_token = token
        return self

    def add_hook(self, hook) -> BlocklogClient:
        """Register a middleware hook applied to every outbound event payload."""
        self.hooks.append(hook)
        return self

    def session(
        self,
        *,
        agent_id: str | None = None,
        source: str = "python-sdk",
        workflow_id=None,
    ):
        """Open an ``agent_session`` context manager (backward-compatible).

        Prefer the ``@blocklog.agent`` decorator for new code.
        """
        return agent_session(agent_id=agent_id, source=source, workflow_id=workflow_id)

    def instrument_openai_agents(self) -> BlocklogClient:
        """Auto-instrument the OpenAI Agents SDK."""
        return instrument_openai(self)

    def instrument_litellm(self) -> BlocklogLiteLLMCallbackHandler:
        """Auto-instrument LiteLLM."""
        return instrument_litellm(self)

    def instrument_langchain(self) -> BlocklogLangChainCallbackHandler:
        """Auto-instrument LangChain."""
        return instrument_langchain(self)

    def instrument_langgraph(self) -> BlocklogLangGraphCallbackHandler:
        """Auto-instrument LangGraph."""
        return instrument_langgraph(self)

    # ── Low-level event ingest (Layer 3) ─────────────────────────────

    def event(
        self, event_type: str, payload: dict[str, Any], **kwargs
    ) -> IngestResponse:
        """Emit a single event immediately (synchronous)."""
        envelope = self._build_event(event_type=event_type, payload=payload, **kwargs)
        # The backend does not document idempotency for /logs, so do not retry
        # this mutating request client-side.
        result = self.transport.request("POST", "/logs", json=self._serialize(envelope))
        return IngestResponse.model_validate(result)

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

    def enqueue(self, event_type: str, payload: dict[str, Any], **kwargs):
        """Enqueue an event for batched delivery."""
        envelope = self._build_event(event_type=event_type, payload=payload, **kwargs)
        batch = self.buffer.add(envelope)
        if batch:
            return self.flush(batch=batch)
        return None

    def flush(self, *, batch=None):
        """Flush the event buffer, sending all queued events."""
        batch = batch or self.buffer.flush()
        if not batch:
            return {"ingested": 0, "log_ids": []}
        payload = {"logs": [self._serialize(item) for item in batch]}
        return self.transport.request("POST", "/logs/batch", json=payload)

    def _build_event(
        self, *, event_type: str, payload: dict[str, Any], **kwargs
    ) -> EventEnvelope:
        context = get_context()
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
        payload = {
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
        if self.config.signing_key:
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

    @staticmethod
    def _idempotency_key(envelope: EventEnvelope) -> str:
        return f"blk_{uuid4().hex}"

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
        """Execute a consequential agent action through the Blocklog verification gateway.

        Full lifecycle:
        1. Authorize: evaluates policies and risk, issues single-use execution token.
        2. Verify & Consume: atomically marks single-use token as consumed.
        3. Dispatch: executes caller action function (or simulated adapter).
        4. Record Outcome: records the execution output and output hashes.
        5. Issue Receipt: generates the authoritative, Ed25519-signed execution receipt.
        6. Verify Receipt (optional): independently verifies the receipt artifact offline.
        """
        import uuid as _uuid

        idem_key = idempotency_key or f"blk_act_{_uuid.uuid4().hex}"

        # 1. Authorize
        auth_res = self.execution_gateway.authorize(
            processor=processor,
            action_type=action_type,
            amount_minor=amount_minor,
            currency=currency,
            destination=destination,
            idempotency_key=idem_key,
            subject_reference=subject_reference,
            context=context or {},
            approval=approval,
        )

        outcome_info = auth_res.get("outcome", {})
        decision = outcome_info.get("decision")
        if decision != "APPROVED" or not auth_res.get("token"):
            return {
                "executed": False,
                "status": "DENIED" if decision == "DENIED" else "WAITING_FOR_APPROVAL",
                "decision": decision,
                "authorization": auth_res,
                "reasons": outcome_info.get("reasons", []),
            }

        token = auth_res["token"]

        # 2. Verify token
        verified = self.execution_gateway.verify(
            token=token,
            processor=processor,
            action_type=action_type,
            amount_minor=amount_minor,
            currency=currency,
            idempotency_key=idem_key,
            subject_reference=subject_reference,
            destination=destination,
        )
        exec_id = verified.get("execution_id") or auth_res.get("execution_id")
        if (
            verified.get("authorized") is not True
            or verified.get("shadow_mode")
            or not exec_id
        ):
            return {
                "executed": False,
                "status": "VERIFICATION_FAILED",
                "verification": verified,
            }

        # 3. Consume token
        consumed = self.execution_gateway.consume(
            token=token,
            processor=processor,
            action_type=action_type,
        )
        if consumed.get("newly_consumed") is not True:
            return {
                "executed": False,
                "status": "CONSUMPTION_NOT_CONFIRMED",
                "execution_id": exec_id,
                "consumption": consumed,
            }

        # 4. Dispatch action
        action_output: dict[str, Any] = {}
        action_error = None
        status = "SUCCEEDED"

        if action_fn is not None:
            try:
                action_output = action_fn() or {}
            # Intentional exception boundary: user action callbacks may raise any
            # exception, which must be captured to record a FAILED execution outcome.
            except Exception as exc:  # noqa: BLE001
                status = "FAILED"
                action_error = {"message": str(exc), "type": type(exc).__name__}
        else:
            action_output = {
                "dispatched": True,
                "adapter": processor,
                "action": action_type,
                "amount_minor": amount_minor,
                "currency": currency,
                "destination": destination,
                "reference": f"sim_tx_{_uuid.uuid4().hex[:12]}",
            }

        # 5. Record outcome & retrieve authoritative receipt
        outcome = self.execution_gateway.record_outcome(
            execution_id=exec_id,
            status=status,
            output=action_output if status == "SUCCEEDED" else None,
            error=action_error if status == "FAILED" else None,
            outcome_source="TENANT_REPORTED",
            issue_receipt=True,
        )

        receipt = outcome.get("receipt")
        verification_result = None
        if verify_receipt and receipt:
            verification_result = self.verify_receipt(receipt, public_key=public_key)

        return {
            "executed": status == "SUCCEEDED",
            "status": status,
            "execution_id": exec_id,
            "output": action_output,
            "token_consumed": True,
            "consumption": consumed,
            "receipt": receipt,
            "receipt_id": receipt.get("receipt_id")
            if isinstance(receipt, dict)
            else None,
            "verified": verification_result.successful if verification_result else None,
            "verification": verification_result.to_dict()
            if verification_result
            else None,
        }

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

    def issue_receipt(self, execution_id: str) -> dict[str, Any]:
        """Issue or retrieve the authoritative signed receipt for a completed execution."""
        return self.executions.issue_receipt(execution_id)

    def export_receipt(self, receipt_id: str) -> dict[str, Any]:
        """Export an authoritative receipt artifact bundle for offline verification."""
        return self.executions.export_receipt(receipt_id)
