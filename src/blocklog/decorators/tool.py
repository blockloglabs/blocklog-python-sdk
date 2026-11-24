"""
blocklog.decorators.tool
~~~~~~~~~~~~~~~~~~~~~~~~
The ``@tool`` decorator — wraps a function so every call is recorded as a
``TOOL_CALL`` event, capturing inputs, outputs, duration, and errors.
Can also execute consequential actions with authoritative receipts via ``consequential=True``.

The decorator inherits the parent ``@agent`` trace context automatically.

Usage::

    import blocklog

    @blocklog.tool
    def fetch_price(ticker: str) -> float:
        return market_api.get_price(ticker)

    # Consequential action with cryptographic receipt:
    @blocklog.tool(consequential=True, processor="financial.simulated.v1", action_type="financial.payment.refund")
    def process_refund(order_id: str, amount_minor: int) -> dict:
        return {"refund_id": "ref_123", "status": "processed"}
"""

from __future__ import annotations

import functools
import inspect
import logging
import traceback as _traceback
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, TypeVar

logger = logging.getLogger("blocklog")

F = TypeVar("F", bound=Callable[..., Any])


def tool(
    func: F | None = None,
    *,
    name: str | None = None,
    schema: dict[str, Any] | None = None,
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
    consequential: bool = False,
    processor: str = "financial.simulated.v1",
    action_type: str | None = None,
) -> F | Callable[[F], F]:
    """Decorator that records a tool call as a Blocklog event.

    Automatically captures:
    - Function name, call arguments
    - Return value
    - Duration in milliseconds
    - Any exception raised
    - Cryptographic execution receipts when ``consequential=True``

    Inherits the trace/session context set by the surrounding ``@agent``.
    """

    def decorator(fn: F) -> F:
        tool_name = name or fn.__name__
        tool_meta = {
            "tool_name": tool_name,
            "tags": tags or [],
            "schema": schema or {},
            "consequential": consequential,
            **(metadata or {}),
        }

        @functools.wraps(fn)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            return _run_sync(
                fn,
                args,
                kwargs,
                tool_name,
                tool_meta,
                consequential=consequential,
                processor=processor,
                action_type=action_type,
            )

        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            return await _run_async(
                fn,
                args,
                kwargs,
                tool_name,
                tool_meta,
                consequential=consequential,
                processor=processor,
                action_type=action_type,
            )

        if inspect.iscoroutinefunction(fn):
            return async_wrapper  # type: ignore[return-value]
        return sync_wrapper  # type: ignore[return-value]

    if func is not None:
        return decorator(func)
    return decorator


def _run_sync(
    fn: Callable,
    args: tuple,
    kwargs: dict,
    tool_name: str,
    meta: dict,
    consequential: bool = False,
    processor: str = "financial.simulated.v1",
    action_type: str | None = None,
) -> Any:
    started_at = _now()
    call_args = _safe_args(fn, args, kwargs)
    logger.debug(
        "Tool call started: tool_name=%s (consequential=%s)", tool_name, consequential
    )

    if consequential:
        from blocklog._global import get_client
        from blocklog.exceptions import AuthorizationError

        try:
            client = get_client()
            act_type = action_type or f"action.{tool_name}"
            amount = kwargs.get("amount_minor") or kwargs.get("amount") or 0
            if isinstance(amount, float):
                amount = int(amount * 100)
            currency = kwargs.get("currency", "USD")
            destination = (
                kwargs.get("destination")
                or kwargs.get("account_id")
                or kwargs.get("recipient")
            )

            outcome = client.execute_consequential_action(
                processor=processor,
                action_type=act_type,
                action_fn=lambda: fn(*args, **kwargs),
                amount_minor=int(amount),
                currency=currency,
                destination=str(destination) if destination else None,
                context={"inputs": call_args, **meta},
            )
        except BaseException as exc:
            _emit(
                "CONSEQUENTIAL_ACTION",
                {
                    **meta,
                    "inputs": call_args,
                    "error_type": type(exc).__name__,
                    "error_message": str(exc),
                    "traceback": _traceback.format_exc(),
                    "duration_ms": _elapsed_ms(started_at),
                    "status": "error",
                },
            )
            logger.debug(
                "Consequential action gateway failed: tool_name=%s, error=%s",
                tool_name,
                exc,
            )
            raise

        receipt = outcome.get("receipt")
        executed = bool(outcome.get("executed"))
        _emit(
            "CONSEQUENTIAL_ACTION",
            {
                **meta,
                "inputs": call_args,
                "output": outcome.get("output"),
                "execution_id": outcome.get("execution_id"),
                "receipt_id": outcome.get("receipt_id"),
                "receipt": receipt,
                "verified": outcome.get("verified"),
                "duration_ms": _elapsed_ms(started_at),
                "status": "ok" if executed else "denied",
            },
        )
        if not executed:
            status = outcome.get("status") or "DENIED"
            raise AuthorizationError(
                f"Consequential action '{tool_name}' did not execute (status={status})"
            )
        return outcome.get("output")

    try:
        result = fn(*args, **kwargs)
        _emit(
            "TOOL_CALL",
            {
                **meta,
                "inputs": call_args,
                "output": _safe_repr(result),
                "duration_ms": _elapsed_ms(started_at),
                "status": "ok",
            },
        )
        logger.debug("Tool call completed: tool_name=%s, status=ok", tool_name)
        return result
    except BaseException as exc:
        _emit(
            "TOOL_CALL",
            {
                **meta,
                "inputs": call_args,
                "error_type": type(exc).__name__,
                "error_message": str(exc),
                "traceback": _traceback.format_exc(),
                "duration_ms": _elapsed_ms(started_at),
                "status": "error",
            },
        )
        logger.debug("Tool call completed: tool_name=%s, status=error", tool_name)
        raise


async def _run_async(
    fn: Callable,
    args: tuple,
    kwargs: dict,
    tool_name: str,
    meta: dict,
    consequential: bool = False,
    processor: str = "financial.simulated.v1",
    action_type: str | None = None,
) -> Any:
    started_at = _now()
    call_args = _safe_args(fn, args, kwargs)
    logger.debug(
        "Tool call started: tool_name=%s (consequential=%s)", tool_name, consequential
    )

    if consequential:
        from blocklog.exceptions import AuthorizationError

        raise AuthorizationError(
            f"Consequential action '{tool_name}' cannot execute in async @tool without gateway enforcement"
        )

    try:
        result = await fn(*args, **kwargs)
        _emit(
            "TOOL_CALL",
            {
                **meta,
                "inputs": call_args,
                "output": _safe_repr(result),
                "duration_ms": _elapsed_ms(started_at),
                "status": "ok",
            },
        )
        logger.debug("Tool call completed: tool_name=%s, status=ok", tool_name)
        return result
    except BaseException as exc:
        _emit(
            "TOOL_CALL",
            {
                **meta,
                "inputs": call_args,
                "error_type": type(exc).__name__,
                "error_message": str(exc),
                "traceback": _traceback.format_exc(),
                "duration_ms": _elapsed_ms(started_at),
                "status": "error",
            },
        )
        logger.debug("Tool call completed: tool_name=%s, status=error", tool_name)
        raise


def _emit(event_type: str, payload: dict) -> None:
    try:
        from blocklog._global import get_client
        from blocklog.context.vars import get_context

        ctx = get_context()
        client = get_client()
        client.event(
            event_type,
            payload=payload,
            trace_id=str(ctx.trace_id) if ctx else None,
            session_id=str(ctx.session_id) if ctx else None,
            agent_id=ctx.agent_id if ctx else None,
            agent_type="tool",
        )
    except Exception as exc:  # noqa: BLE001
        logger.debug("blocklog: tool emit failed: %s", exc)


def _safe_args(fn: Callable, args: tuple, kwargs: dict) -> dict:
    """Build a safe dict of call arguments, best-effort."""
    try:
        sig = inspect.signature(fn)
        bound = sig.bind(*args, **kwargs)
        bound.apply_defaults()
        return {k: _safe_repr(v) for k, v in bound.arguments.items()}
    except Exception:  # noqa: BLE001
        return {"args": str(args), "kwargs": str(kwargs)}


def _safe_repr(value: Any) -> Any:
    """Truncate large values so they don't bloat the event payload."""
    if isinstance(value, (str, int, float, bool, type(None))):
        return value
    try:
        s = repr(value)
        return s if len(s) <= 512 else s[:509] + "..."
    except Exception:  # noqa: BLE001
        return "<unserializable>"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _elapsed_ms(since_iso: str) -> int:
    start = datetime.fromisoformat(since_iso)
    return int((datetime.now(timezone.utc) - start).total_seconds() * 1000)
