from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeVar

from typing_extensions import Self

from blocklog.api.agents import AsyncAgentsClient
from blocklog.api.approval import AsyncApprovalClient
from blocklog.api.auth import AsyncAuthClient
from blocklog.api.compliance import AsyncComplianceClient
from blocklog.api.contextra import AsyncContextraClient
from blocklog.api.decisions import AsyncDecisionsClient
from blocklog.api.execution_gateway import AsyncExecutionGatewayClient
from blocklog.api.executions import AsyncExecutionsAPI
from blocklog.api.incidents import AsyncIncidentsClient
from blocklog.api.model_gateway import AsyncModelGatewayClient
from blocklog.api.operations import AsyncOperationsClient
from blocklog.api.replay import AsyncReplayClient
from blocklog.api.teams import AsyncTeamsClient
from blocklog.api.traces import AsyncTracesClient
from blocklog.api.verify import AsyncVerifyClient
from blocklog.batching.buffer import QueueHealth, validate_batch_acknowledgement
from blocklog.client import (
    _authorization_failure,
    _BaseBlocklogClient,
    _customer_mode_refusal,
    _is_rejection,
    _rejection_reason,
    _submission_params,
    _submission_result,
    _verified_execution_id,
)
from blocklog.config import BlocklogConfig
from blocklog.exceptions import BlocklogError, EventQueueError
from blocklog.models.events import EventEnvelope
from blocklog.models.responses import (
    CredentialEventScope,
    IngestResponse,
    validate_event_acknowledgement,
)
from blocklog.transport.httpx_async import AsyncTransport

if TYPE_CHECKING:
    from httpx import AsyncBaseTransport

_Result = TypeVar("_Result")
logger = logging.getLogger("blocklog")


class AsyncBlocklogClient(_BaseBlocklogClient):
    """Asynchronous Blocklog client using ``AsyncTransport`` and async API sub-clients."""

    def __init__(
        self,
        config: BlocklogConfig | None = None,
        *,
        http_transport: AsyncBaseTransport | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(config, **kwargs)
        self.transport = AsyncTransport(
            base_url=self.config.base_url,
            api_key=self.config.api_key,
            access_token=self.config.access_token,
            timeout=self.config.timeout,
            debug=self.config.debug,
            propagate_trace_context=self.config.propagate_trace_context,
            http_transport=http_transport,
        )
        self._event_lock = asyncio.Lock()
        self._timer_task: asyncio.Task[None] | None = None
        self._closed = False
        self.executions = AsyncExecutionsAPI(self)
        self.agents = AsyncAgentsClient(self)
        self.teams = AsyncTeamsClient(self)
        self.auth = AsyncAuthClient(self)
        self.approval = AsyncApprovalClient(self)
        self.hitl = self.approval
        self.decisions = AsyncDecisionsClient(self)
        self.contextra = AsyncContextraClient(self)
        self.operations = AsyncOperationsClient(self)
        self.models = AsyncModelGatewayClient(self)
        self.traces = AsyncTracesClient(self)
        self.verify = AsyncVerifyClient(self)
        self.compliance = AsyncComplianceClient(self)
        self.incidents = AsyncIncidentsClient(self)
        self.replay = AsyncReplayClient(self)
        self.forensics = self.replay
        self.execution_gateway = AsyncExecutionGatewayClient(self)

    @classmethod
    def from_env(cls) -> AsyncBlocklogClient:
        """Create an async client configured entirely from environment variables."""
        return cls(BlocklogConfig.from_env())

    def set_access_token(self, token: str) -> AsyncBlocklogClient:
        self.transport.set_access_token(token)
        self.config.access_token = token
        return self

    def add_hook(self, hook: Any) -> AsyncBlocklogClient:
        """Register a middleware hook applied to every outbound event payload."""
        self.hooks.append(hook)
        return self

    async def _get(self, path: str, *, params: dict[str, Any] | None = None) -> Any:
        return await self.retry.run_async(
            lambda: self.transport.request("GET", path, params=params)
        )

    async def _post(
        self, path: str, *, json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        if params is None:
            return await self.transport.request("POST", path, json=json)
        return await self.transport.request("POST", path, json=json, params=params)

    async def event(
        self, event_type: str, payload: dict[str, Any], **kwargs: Any
    ) -> IngestResponse:
        envelope = self._build_event(event_type=event_type, payload=payload, **kwargs)
        body = self._serialize(envelope)
        result = await self.transport.request("POST", "/logs", json=body)
        return validate_event_acknowledgement(result, body)

    async def health(self) -> dict[str, Any]:
        """Get the backend health response for this client's configured endpoint."""
        return await self._get("/health")

    async def record_event(
        self, event_type: str, payload: dict[str, Any], **kwargs: Any
    ) -> IngestResponse:
        """Record one backend-supported log event asynchronously."""
        if not event_type:
            raise ValueError("event_type is required")
        if not isinstance(payload, dict):
            raise TypeError("payload must be a dictionary")
        return await self.event(event_type, payload, **kwargs)

    def _start_timer(self) -> None:
        """Flush every ``flush_interval`` seconds in a task on the running loop."""
        if self.config.flush_interval <= 0 or self._closed:
            return
        if self._timer_task is not None and not self._timer_task.done():
            return
        self._timer_task = asyncio.get_running_loop().create_task(self._flush_periodically())

    async def _flush_periodically(self) -> None:
        while True:
            await asyncio.sleep(self.config.flush_interval)
            try:
                await self.flush()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - events stay queued
                logger.debug("Background flush failed; events stay queued: %s", exc)

    async def enqueue(
        self, event_type: str, payload: dict[str, Any], **kwargs: Any
    ) -> Any:
        """Queue telemetry and flush when the batch threshold is reached."""
        self.buffer.check_process()
        self._start_timer()
        envelope = self._build_event(event_type=event_type, payload=payload, **kwargs)
        body = self._serialize(envelope)
        async with self._event_lock:
            if await self._queue_operation(self.buffer.add, body, scope=self._event_scope()):
                return await self._flush()
        return None

    async def flush(self, *, batch: list[EventEnvelope] | None = None) -> Any:
        """Deliver queued telemetry, retaining each batch until acknowledged."""
        self.buffer.check_process()
        async with self._event_lock:
            if batch:
                payload = {"logs": [self._serialize(item) for item in batch]}
                response = await self.transport.request("POST", "/logs/batch", json=payload)
                validate_batch_acknowledgement(response, payload["logs"])
                return response
            return await self._flush()

    async def _flush(self) -> dict[str, Any]:
        result: dict[str, Any] = {"ingested": 0, "log_ids": []}
        for _ in range((self.buffer.max_events + self.buffer.batch_size - 1) // self.buffer.batch_size):
            scope = self._event_scope()
            pending = await self._queue_operation(self.buffer.peek, scope=scope)
            if not pending:
                break
            payload = {"logs": [json.loads(body) for _, body in pending]}
            if self._event_scope() != scope:
                raise EventQueueError("Credential changed before event delivery")
            try:
                response = await self.transport.request("POST", "/logs/batch", json=payload)
            except BlocklogError as exc:
                if not _is_rejection(exc):
                    raise
                # See BlocklogClient.flush: isolate the event the backend refused.
                log_ids = await self._isolate(pending)
                result["ingested"] += len(log_ids)
                result["log_ids"].extend(log_ids)
                continue
            validate_batch_acknowledgement(response, payload["logs"])
            await self._queue_operation(self.buffer.acknowledge, pending)
            result["ingested"] += response["ingested"]
            result["log_ids"].extend(response["log_ids"])
        return result

    async def _isolate(self, pending: list[tuple[int, str]]) -> list[str]:
        log_ids: list[str] = []
        for record in pending:
            body = json.loads(record[1])
            try:
                acknowledged = validate_event_acknowledgement(
                    await self.transport.request("POST", "/logs", json=body), body,
                )
            except BlocklogError as exc:
                if not _is_rejection(exc):
                    raise
                await self._queue_operation(self.buffer.reject, record, _rejection_reason(exc))
                continue
            await self._queue_operation(self.buffer.acknowledge, [record])
            log_ids.append(acknowledged.log_id)
        return log_ids

    async def _queue_operation(
        self, function: Callable[..., _Result], *args: Any, **kwargs: Any,
    ) -> _Result:
        if self.buffer.path:
            return await asyncio.to_thread(function, *args, **kwargs)
        return function(*args, **kwargs)

    async def bind_event_queue(self) -> CredentialEventScope:
        """Verify the current agent credential and bind it to the durable queue."""
        self.buffer.check_process()
        async with self._event_lock:
            if not self.config.event_queue_agent_scope:
                raise EventQueueError("Agent-scoped event queues are not enabled")
            self._authorized_event_scope = None
            fingerprint = self._credential_fingerprint()
            identity = CredentialEventScope.model_validate(await self._get("/logs/credential-scope"))
            scope = self._resolve_event_scope(identity, fingerprint)
            await self._queue_operation(self.buffer.bind, scope=scope)
            if fingerprint != self._credential_fingerprint():
                raise EventQueueError("Credential changed while binding the event spool")
            self._authorized_event_scope = (fingerprint, scope)
            return identity

    async def queue_health(self) -> QueueHealth:
        """Read pending record counts and configured queue quotas."""
        self.buffer.check_process()
        async with self._event_lock:
            scope = self._event_scope()
            result = await self._queue_operation(self.buffer.health, scope=scope)
            if self._event_scope() != scope:
                raise EventQueueError("Credential changed before reading queue health")
            return result

    async def dead_letter_ids(self) -> list[int]:
        """Return identifiers for retained records removed from normal delivery."""
        self.buffer.check_process()
        async with self._event_lock:
            return await self._queue_operation(self.buffer.dead_letter_ids, scope=self._event_scope())

    async def dead_letters(self) -> dict[int, str]:
        """Dead-letter record ids with the reason each left delivery (rejected or expired)."""
        self.buffer.check_process()
        async with self._event_lock:
            return await self._queue_operation(self.buffer.dead_letters, scope=self._event_scope())

    async def requeue_dead_letter(self, record_id: int) -> bool:
        """Resume delivery of an expired record using its original signed bytes."""
        self.buffer.check_process()
        async with self._event_lock:
            return await self._queue_operation(
                self.buffer.requeue_dead_letter, record_id, scope=self._event_scope(),
            )

    async def discard_dead_letter(self, record_id: int) -> bool:
        """Delete one dead-letter record from the spool's logical queue."""
        self.buffer.check_process()
        async with self._event_lock:
            return await self._queue_operation(
                self.buffer.discard_dead_letter, record_id, scope=self._event_scope(),
            )

    async def execute_consequential_action(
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
        authorization = await self.execution_gateway.authorize(**params, context=context or {}, approval=approval)
        failure = _authorization_failure(authorization) or _customer_mode_refusal(authorization)
        if failure is not None:
            return failure

        token = authorization["token"]
        verification = await self.execution_gateway.verify(token=token, **params, execution_mode="adapter")
        execution_id = _verified_execution_id(authorization, verification)
        if execution_id is None:
            return {"executed": False, "status": "VERIFICATION_FAILED", "verification": verification}

        consumption = await self.execution_gateway.consume(
            token=token, processor=processor, action_type=action_type, execution_mode="adapter",
        )
        return _submission_result(execution_id, consumption)

    async def execute_customer_action(self, *, processor: str, action_type: str, run: Any,
                                      idempotency_key: str, **options: Any) -> Any:
        """Async form of :meth:`BlocklogClient.execute_customer_action`; ``run`` may be sync or async."""
        from blocklog.customer_actions import execute_customer_action_async

        return await execute_customer_action_async(
            self.execution_gateway, processor=processor, action_type=action_type, run=run,
            idempotency_key=idempotency_key, **options,
        )

    async def issue_receipt(self, execution_id: str) -> dict[str, Any]:
        """Issue or retrieve the authoritative signed receipt for a completed execution."""
        return await self.executions.issue_receipt(execution_id)

    async def export_receipt(self, receipt_id: str) -> dict[str, Any]:
        """Download an authoritative receipt artifact for offline verification."""
        return await self.executions.export_receipt(receipt_id)

    async def aclose(self, *, timeout: float | None = None) -> dict[str, Any]:
        """Stop the background flush, deliver queued events within ``timeout``
        (default ``config.close_timeout``), and close the transport.

        Undelivered events are never discarded; see ``BlocklogClient.close``.
        """
        self._closed = True
        if self._timer_task is not None:
            self._timer_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._timer_task  # its errors were already logged
            self._timer_task = None
        limit = self.config.close_timeout if timeout is None else timeout
        error: str | None = None
        try:
            self.buffer.check_process()
            if limit > 0:
                await asyncio.wait_for(self.flush(), timeout=limit)
        except TimeoutError:
            error = f"flush did not finish within {limit} seconds"
        except Exception as exc:  # noqa: BLE001 - reported, events stay queued
            error = str(exc) or type(exc).__name__
        pending: int | None
        try:
            pending = (await self.queue_health()).pending_events
        except Exception:  # noqa: BLE001
            pending = None
        if error or pending:
            logger.warning(
                "Blocklog client closed with %s undelivered event(s)%s%s",
                pending if pending is not None else "unknown",
                " kept in the SQLite spool" if self.buffer.path else "; they are lost when this process exits",
                f": {error}" if error else "",
            )
        await self.transport.aclose()
        return {"ok": not error and pending == 0, "pending": pending, "error": error}

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()
