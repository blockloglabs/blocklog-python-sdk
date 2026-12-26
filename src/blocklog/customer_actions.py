"""Run a customer-executed action under Blocklog authorization and report what happened.

For policies in ``customer_executed`` mode, you carry out the action and tell
Blocklog the outcome. :func:`execute_customer_action` does the whole round:

1. authorize (or return the pending approval, optionally waiting for it),
2. verify and consume the one-time token,
3. run your callback **at most once**, and only when this call consumed the token,
4. report the outcome, retrying only the report, never the callback.

Blocklog then issues a signed *self-reported record*. It proves what Blocklog
authorized and what you reported; it does not prove the action happened.

Outcomes:

* the callback returns normally: ``SUCCEEDED`` (return a
  :class:`CustomerActionOutcome` to say more);
* it raises :class:`ActionNotPerformed`: ``FAILED`` (or ``CANCELLED``), because
  you said the action definitely did not happen;
* it raises anything else, or times out: ``OUTCOME_UNKNOWN``. Blocklog never
  assumes failure, and you should not run the action again blindly.

Reruns are safe. Use a stable ``idempotency_key`` for the action: if the
process stops after the token was consumed, calling again with the same key
returns ``ALREADY_CONSUMED`` and does not run the callback.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from blocklog.exceptions import (
    BlocklogError,
    ConflictError,
    RateLimitError,
    ServerError,
    TransportError,
    ValidationError,
)

CUSTOMER_EXECUTED = "customer_executed"
REPORTABLE = ("SUCCEEDED", "FAILED", "CANCELLED", "OUTCOME_UNKNOWN")

# Result states
APPROVAL_PENDING = "APPROVAL_PENDING"
DENIED = "DENIED"
NOT_CUSTOMER_EXECUTED = "NOT_CUSTOMER_EXECUTED"
VERIFICATION_FAILED = "VERIFICATION_FAILED"
ALREADY_CONSUMED = "ALREADY_CONSUMED"
REPORTED = "REPORTED"
REPORT_PENDING = "REPORT_PENDING"
REPORT_CONFLICT = "REPORT_CONFLICT"
REPORT_REJECTED = "REPORT_REJECTED"

_RETRYABLE = (TransportError, ServerError, RateLimitError)


class ActionNotPerformed(Exception):
    """Raise from the callback only when the action definitely did not happen.

    Blocklog records ``FAILED`` (or ``CANCELLED`` with ``cancelled=True``). For
    anything you are not sure about, raise an ordinary exception instead:
    Blocklog then records ``OUTCOME_UNKNOWN``.
    """

    def __init__(self, reason: str = "", *, cancelled: bool = False,
                 external_reference: str | None = None, evidence_hash: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.cancelled = cancelled
        self.external_reference = external_reference
        self.evidence_hash = evidence_hash


@dataclass
class CustomerActionOutcome:
    """Return from the callback to report more than plain success."""

    status: str = "SUCCEEDED"
    result: Any = None
    external_reference: str | None = None
    evidence_hash: str | None = None
    output: dict[str, Any] | list[Any] | None = None

    def __post_init__(self) -> None:
        if self.status not in REPORTABLE:
            raise ValueError(f"status must be one of {', '.join(REPORTABLE)}")


@dataclass(frozen=True)
class CustomerActionContext:
    """What the callback gets: pass ``idempotency_key`` on to your provider too."""

    execution_id: str
    idempotency_key: str
    token_id: str | None
    consumed_at: str | None
    report_deadline: str | None


@dataclass
class CustomerActionResult:
    state: str
    callback_ran: bool = False
    execution_id: str | None = None
    outcome: str | None = None
    result: Any = None
    error: BaseException | None = None
    report_error: str | None = None
    self_reported_record_id: str | None = None
    approval_id: str | None = None
    authorization: dict[str, Any] | None = None
    consumption: dict[str, Any] | None = None
    report: dict[str, Any] | None = None
    pending_report: dict[str, Any] | None = field(default=None, repr=False)

    @property
    def report_pending(self) -> bool:
        return self.state == REPORT_PENDING


def _action_params(processor, action_type, amount_minor, currency, destination, idempotency_key, subject_reference):
    return {
        "processor": processor, "action_type": action_type, "amount_minor": amount_minor, "currency": currency,
        "destination": destination, "idempotency_key": idempotency_key, "subject_reference": subject_reference,
    }


def _decision(authorization: dict[str, Any]) -> str | None:
    return (authorization.get("outcome") or {}).get("decision")


def _authorize(gateway, params, context, approval, wait_for_approval, poll_interval, sleep):
    deadline = time.monotonic() + max(wait_for_approval, 0)
    authorization = gateway.authorize(**params, context=context, approval=approval)
    while True:
        status = authorization.get("status")
        if status == "WAITING_FOR_APPROVAL":
            if time.monotonic() >= deadline:
                return authorization
            sleep(min(poll_interval, max(deadline - time.monotonic(), 0)))
            authorization = gateway.authorize(**params, context=context, approval=approval)
            continue
        if status == "AUTHORIZED" and not authorization.get("token") and authorization.get("approval_id"):
            # Approved: resume with the approval to receive the token.
            authorization = gateway.authorize(**params, context=context, approval=approval,
                                              approval_id=authorization["approval_id"])
            continue
        return authorization


def _run(callback, context, timeout):
    if timeout is None:
        return callback(context)
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="blocklog-customer-action")
    try:
        return pool.submit(callback, context).result(timeout=timeout)
    finally:
        pool.shutdown(wait=False)  # a timed-out callback may still be running; it is never started again


def _outcome_of(callback, context, timeout):
    """Run the callback once and turn what happened into a reportable outcome."""
    try:
        value = _run(callback, context, timeout)
    except ActionNotPerformed as exc:
        return {"status": "CANCELLED" if exc.cancelled else "FAILED", "external_reference": exc.external_reference,
                "evidence_hash": exc.evidence_hash, "error": {"reason": exc.reason or "action not performed"}}, None, exc
    except concurrent.futures.TimeoutError as exc:
        return {"status": "OUTCOME_UNKNOWN", "error": {"reason": f"callback did not finish within {timeout}s"}}, None, exc
    except Exception as exc:  # noqa: BLE001 - any other failure: we do not know whether the action happened
        return {"status": "OUTCOME_UNKNOWN", "error": {"reason": type(exc).__name__}}, None, exc
    if isinstance(value, CustomerActionOutcome):
        return {"status": value.status, "external_reference": value.external_reference,
                "evidence_hash": value.evidence_hash, "output": value.output}, value.result, None
    return {"status": "SUCCEEDED"}, value, None


def report_customer_outcome(gateway, execution_id: str, outcome: dict[str, Any], *, retries: int = 3,
                            backoff: float = 1.0, sleep: Callable[[float], None] = time.sleep) -> tuple[str, dict | None, str | None]:
    """Report an outcome, retrying transient failures. Returns (state, response, error)."""
    fields = {k: v for k, v in outcome.items() if v is not None}
    status = fields.pop("status")
    last_error: str | None = None
    for attempt in range(retries + 1):
        try:
            return REPORTED, gateway.report_customer_outcome(execution_id, status, **fields), None
        except ConflictError as exc:
            return REPORT_CONFLICT, None, str(exc)
        except ValidationError as exc:
            return REPORT_REJECTED, None, str(exc)
        except _RETRYABLE as exc:
            last_error = str(exc) or type(exc).__name__
        except BlocklogError as exc:
            return REPORT_REJECTED, None, str(exc)
        if attempt < retries:
            sleep(backoff * (2 ** attempt))
    return REPORT_PENDING, None, last_error


def execute_customer_action(
    gateway,
    *,
    processor: str,
    action_type: str,
    run: Callable[[CustomerActionContext], Any],
    idempotency_key: str,
    amount_minor: int = 0,
    currency: str = "USD",
    destination: str | None = None,
    subject_reference: str = "agent-runtime",
    context: dict[str, Any] | None = None,
    approval: dict[str, Any] | None = None,
    wait_for_approval: float = 0,
    poll_interval: float = 2.0,
    timeout: float | None = None,
    report_retries: int = 3,
    report_backoff: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
) -> CustomerActionResult:
    """Authorize, consume, run ``run`` at most once, and report the outcome.

    ``idempotency_key`` must be stable for this one action: reruns with the
    same key never run the callback a second time.
    """
    if not idempotency_key:
        raise ValueError("idempotency_key is required: it is what makes a rerun safe")
    params = _action_params(processor, action_type, amount_minor, currency, destination, idempotency_key,
                            subject_reference)
    authorization = _authorize(gateway, params, context or {}, approval, wait_for_approval, poll_interval, sleep)
    execution_id = authorization.get("execution_id")
    base = {"execution_id": execution_id, "authorization": authorization, "approval_id": authorization.get("approval_id")}

    early = _stop_before_verify(authorization, base)
    if early is not None:
        return early
    token = authorization["token"]
    verification = gateway.verify(token=token, **params, execution_mode=CUSTOMER_EXECUTED)
    early = _stop_before_consume(verification, execution_id, base)
    if early is not None:
        return early
    consumption = gateway.consume(token=token, processor=processor, action_type=action_type,
                                  execution_mode=CUSTOMER_EXECUTED)
    base["consumption"] = consumption
    if consumption.get("newly_consumed") is not True:
        # An earlier run (or a concurrent one) spent this permission. Never act again.
        return CustomerActionResult(ALREADY_CONSUMED, **base)

    outcome, result, error = _outcome_of(run, _context_for(execution_id, idempotency_key, consumption), timeout)
    state, report, report_error = report_customer_outcome(
        gateway, execution_id, outcome, retries=report_retries, backoff=report_backoff, sleep=sleep,
    )
    return _finished(state, outcome, result, error, report, report_error, base)


def _stop_before_verify(authorization: dict[str, Any], base: dict[str, Any]) -> CustomerActionResult | None:
    if authorization.get("status") == "WAITING_FOR_APPROVAL":
        return CustomerActionResult(APPROVAL_PENDING, **base)
    if authorization.get("execution_mode") != CUSTOMER_EXECUTED:
        # Never run the callback for an adapter-mode action: Blocklog dispatches those.
        return CustomerActionResult(NOT_CUSTOMER_EXECUTED, **base)
    if authorization.get("status") == "CONSUMED":
        return CustomerActionResult(ALREADY_CONSUMED, **base)
    if _decision(authorization) != "APPROVED" or not authorization.get("token"):
        return CustomerActionResult(DENIED, **base)
    return None


def _stop_before_consume(verification: dict[str, Any], execution_id: str | None,
                         base: dict[str, Any]) -> CustomerActionResult | None:
    if verification.get("status") == "CONSUMED":
        return CustomerActionResult(ALREADY_CONSUMED, **base)
    verified = verification.get("execution_id") or execution_id
    if verification.get("authorized") is not True or verification.get("shadow_mode") or verified != execution_id:
        return CustomerActionResult(VERIFICATION_FAILED, **base)
    return None


def _context_for(execution_id: str, idempotency_key: str, consumption: dict[str, Any]) -> CustomerActionContext:
    return CustomerActionContext(
        execution_id=execution_id, idempotency_key=idempotency_key, token_id=consumption.get("token_id"),
        consumed_at=consumption.get("consumed_at"), report_deadline=consumption.get("report_deadline"),
    )


def _finished(state, outcome, result, error, report, report_error, base) -> CustomerActionResult:
    return CustomerActionResult(
        state, callback_ran=True, outcome=outcome["status"], result=result, error=error, report_error=report_error,
        self_reported_record_id=(report or {}).get("self_reported_record_id"), report=report,
        pending_report=outcome if state == REPORT_PENDING else None, **base,
    )


# ── Async ────────────────────────────────────────────────────────────────────

async def _authorize_async(gateway, params, context, approval, wait_for_approval, poll_interval, sleep):
    deadline = time.monotonic() + max(wait_for_approval, 0)
    authorization = await gateway.authorize(**params, context=context, approval=approval)
    while True:
        status = authorization.get("status")
        if status == "WAITING_FOR_APPROVAL":
            if time.monotonic() >= deadline:
                return authorization
            await sleep(min(poll_interval, max(deadline - time.monotonic(), 0)))
            authorization = await gateway.authorize(**params, context=context, approval=approval)
            continue
        if status == "AUTHORIZED" and not authorization.get("token") and authorization.get("approval_id"):
            authorization = await gateway.authorize(**params, context=context, approval=approval,
                                                    approval_id=authorization["approval_id"])
            continue
        return authorization


async def _outcome_of_async(callback, context, timeout):
    async def call():
        value = callback(context)
        return await value if inspect.isawaitable(value) else value

    try:
        value = await asyncio.wait_for(call(), timeout) if timeout is not None else await call()
    except ActionNotPerformed as exc:
        return {"status": "CANCELLED" if exc.cancelled else "FAILED", "external_reference": exc.external_reference,
                "evidence_hash": exc.evidence_hash, "error": {"reason": exc.reason or "action not performed"}}, None, exc
    except asyncio.TimeoutError as exc:
        return {"status": "OUTCOME_UNKNOWN", "error": {"reason": f"callback did not finish within {timeout}s"}}, None, exc
    except Exception as exc:  # noqa: BLE001 - we do not know whether the action happened
        return {"status": "OUTCOME_UNKNOWN", "error": {"reason": type(exc).__name__}}, None, exc
    if isinstance(value, CustomerActionOutcome):
        return {"status": value.status, "external_reference": value.external_reference,
                "evidence_hash": value.evidence_hash, "output": value.output}, value.result, None
    return {"status": "SUCCEEDED"}, value, None


async def report_customer_outcome_async(gateway, execution_id, outcome, *, retries=3, backoff=1.0,
                                        sleep=asyncio.sleep):
    """Async form of :func:`report_customer_outcome`."""
    fields = {k: v for k, v in outcome.items() if v is not None}
    status = fields.pop("status")
    last_error: str | None = None
    for attempt in range(retries + 1):
        try:
            return REPORTED, await gateway.report_customer_outcome(execution_id, status, **fields), None
        except ConflictError as exc:
            return REPORT_CONFLICT, None, str(exc)
        except ValidationError as exc:
            return REPORT_REJECTED, None, str(exc)
        except _RETRYABLE as exc:
            last_error = str(exc) or type(exc).__name__
        except BlocklogError as exc:
            return REPORT_REJECTED, None, str(exc)
        if attempt < retries:
            await sleep(backoff * (2 ** attempt))
    return REPORT_PENDING, None, last_error


async def execute_customer_action_async(
    gateway, *, processor: str, action_type: str, run: Callable[[CustomerActionContext], Any],
    idempotency_key: str, amount_minor: int = 0, currency: str = "USD", destination: str | None = None,
    subject_reference: str = "agent-runtime", context: dict[str, Any] | None = None,
    approval: dict[str, Any] | None = None, wait_for_approval: float = 0, poll_interval: float = 2.0,
    timeout: float | None = None, report_retries: int = 3, report_backoff: float = 1.0, sleep=asyncio.sleep,
) -> CustomerActionResult:
    """Async form of :func:`execute_customer_action`. ``run`` may be sync or async."""
    if not idempotency_key:
        raise ValueError("idempotency_key is required: it is what makes a rerun safe")
    params = _action_params(processor, action_type, amount_minor, currency, destination, idempotency_key,
                            subject_reference)
    authorization = await _authorize_async(gateway, params, context or {}, approval, wait_for_approval,
                                           poll_interval, sleep)
    execution_id = authorization.get("execution_id")
    base = {"execution_id": execution_id, "authorization": authorization, "approval_id": authorization.get("approval_id")}
    early = _stop_before_verify(authorization, base)
    if early is not None:
        return early
    token = authorization["token"]
    verification = await gateway.verify(token=token, **params, execution_mode=CUSTOMER_EXECUTED)
    early = _stop_before_consume(verification, execution_id, base)
    if early is not None:
        return early
    consumption = await gateway.consume(token=token, processor=processor, action_type=action_type,
                                        execution_mode=CUSTOMER_EXECUTED)
    base["consumption"] = consumption
    if consumption.get("newly_consumed") is not True:
        return CustomerActionResult(ALREADY_CONSUMED, **base)

    outcome, result, error = await _outcome_of_async(run, _context_for(execution_id, idempotency_key, consumption),
                                                     timeout)
    state, report, report_error = await report_customer_outcome_async(
        gateway, execution_id, outcome, retries=report_retries, backoff=report_backoff, sleep=sleep,
    )
    return _finished(state, outcome, result, error, report, report_error, base)
