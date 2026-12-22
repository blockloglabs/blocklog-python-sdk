"""Tests for transport layer (sync and async)."""

from unittest.mock import MagicMock, patch

import pytest

from blocklog.transport.auth import build_headers
from blocklog.transport.httpx_sync import SyncTransport
from blocklog.transport.retry import RetryPolicy


def test_build_headers_basic():
    """Test basic header building."""
    headers = build_headers("blk_test_key")

    assert headers["Content-Type"] == "application/json"
    assert headers["X-API-Key"] == "blk_test_key"


def test_build_headers_with_extra():
    """Test header building with extra headers."""
    headers = build_headers("blk_test_key", extra={"Custom-Header": "value"})

    assert headers["Content-Type"] == "application/json"
    assert headers["X-API-Key"] == "blk_test_key"
    assert headers["Custom-Header"] == "value"


def test_sync_transport_initialization():
    """Test SyncTransport initialization."""
    transport = SyncTransport(
        base_url="https://api.test.com", api_key="blk_test_key", timeout=15.0
    )

    assert transport.base_url == "https://api.test.com"
    assert transport.api_key == "blk_test_key"
    assert transport.timeout == 15.0


def test_sync_transport_base_url_trimming():
    """Test that SyncTransport trims trailing slash from base_url."""
    transport = SyncTransport(
        base_url="https://api.test.com/", api_key="blk_test_key", timeout=10.0
    )

    assert transport.base_url == "https://api.test.com"


def test_retry_policy_initialization():
    """Test RetryPolicy initialization."""
    policy = RetryPolicy(max_retries=5, base_delay=0.5)

    assert policy.max_retries == 5
    assert policy.base_delay == 0.5


def test_retry_policy_default_values():
    """Test RetryPolicy default values."""
    policy = RetryPolicy()

    assert policy.max_retries == 3
    assert policy.base_delay == 0.25


def test_retry_policy_uses_first_attempt_even_when_retries_are_disabled():
    assert RetryPolicy(max_retries=0).run(lambda: "response") == "response"


def test_retry_policy_does_not_repeat_permanent_api_errors():
    from blocklog.exceptions import AuthorizationError, map_http_error

    request = MagicMock(side_effect=map_http_error(403, "Forbidden"))
    with pytest.raises(AuthorizationError):
        RetryPolicy().run(request)
    request.assert_called_once_with()


def test_retry_policy_backoff():
    """Test that backoff increases with attempts."""
    policy = RetryPolicy()

    delay1 = policy.backoff(0)
    delay2 = policy.backoff(1)
    delay3 = policy.backoff(2)

    # Backoff should increase exponentially
    assert delay2 > delay1
    assert delay3 > delay2


def test_retry_policy_success():
    """Test that retry policy returns immediately on success."""
    policy = RetryPolicy(max_retries=3)

    def success_fn():
        return "success"

    result = policy.run(success_fn)
    assert result == "success"


def test_retry_policy_failure():
    """Test that retry policy retries on failure."""
    policy = RetryPolicy(max_retries=3)
    call_count = 0

    def failing_fn():
        nonlocal call_count
        call_count += 1
        if call_count < 3:
            raise ValueError("Temporary error")
        return "success"

    result = policy.run(failing_fn)
    assert result == "success"
    assert call_count == 3


def test_retry_policy_exhausted():
    """Test that retry policy raises after max retries."""
    policy = RetryPolicy(max_retries=2)

    def always_failing_fn():
        raise ValueError("Persistent error")

    with pytest.raises(ValueError, match="Persistent error"):
        policy.run(always_failing_fn)


@patch("blocklog.transport.httpx_sync.httpx")
def test_sync_transport_request_with_httpx(mock_httpx):
    """Test SyncTransport.request with httpx available."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"result": "success"}
    mock_response.raise_for_status = MagicMock()
    mock_client = MagicMock()
    mock_client.request.return_value = mock_response
    mock_httpx.Client.return_value = mock_client
    mock_httpx.Client.timeout = 10.0

    transport = SyncTransport(
        base_url="https://api.test.com", api_key="blk_test_key", timeout=10.0
    )

    result = transport.request("POST", "/test", json={"data": "value"})

    assert result == {"result": "success"}
    mock_client.request.assert_called_once()
    call_args = mock_client.request.call_args
    assert call_args[0][0] == "POST"
    assert call_args[0][1] == "https://api.test.com/test"
    assert call_args[1]["json"] == {"data": "value"}


@patch("blocklog.transport.httpx_sync.httpx", None)
@patch("blocklog.transport.httpx_sync.requests")
def test_sync_transport_request_with_requests_fallback(mock_requests):
    """Test SyncTransport.request falls back to requests when httpx unavailable."""

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {"result": "success"}
    mock_response.raise_for_status.return_value = None

    mock_session = MagicMock()
    mock_session.request.return_value = mock_response
    mock_requests.Session.return_value = mock_session

    transport = SyncTransport(
        base_url="https://api.test.com",
        api_key="blk_test_key",
        timeout=10.0,
    )

    result = transport.request("POST", "/test", json={"data": "value"})

    assert result == {"result": "success"}

    mock_session.request.assert_called_once()


@patch("blocklog.transport.httpx_sync.httpx", None)
@patch("blocklog.transport.httpx_sync.requests", None)
def test_sync_transport_raises_clear_error_when_no_http_library_available():
    """Verify missing both httpx and requests raises an actionable TransportError."""
    from blocklog.exceptions import TransportError

    with pytest.raises(TransportError, match="No HTTP transport available"):
        SyncTransport(
            base_url="https://api.test.com",
            api_key="blk_test_key",
            timeout=10.0,
        )


def test_requests_fallback_disables_redirects():
    with patch("blocklog.transport.httpx_sync.httpx", None), patch(
        "blocklog.transport.httpx_sync.requests"
    ) as requests:
        response = requests.Session.return_value.request.return_value
        response.status_code = 307
        response.headers = {"Location": "https://other.test/"}
        response.text = "reflected-secret"
        from blocklog.exceptions import BlocklogError

        transport = SyncTransport(base_url="https://api.test", api_key="secret", timeout=1)
        with pytest.raises(BlocklogError, match=r"\(307\)") as failure:
            transport.request("POST", "/logs")
        assert "reflected-secret" not in str(failure.value)
        assert requests.Session.return_value.request.call_args.kwargs["allow_redirects"] is False
        transport.close()
        requests.Session.return_value.close.assert_called_once()


def test_retry_after_is_respected_or_declined(monkeypatch):
    from blocklog.exceptions import RateLimitError
    from blocklog.transport.response import response_json

    response = MagicMock(status_code=429, headers={"Retry-After": "5"})
    with pytest.raises(RateLimitError) as failure:
        response_json(response)
    request = MagicMock(side_effect=[failure.value, "accepted"])
    delay = MagicMock()
    monkeypatch.setattr("blocklog.transport.retry.sleep", delay)
    assert RetryPolicy(max_delay=10).run(request) == "accepted"
    delay.assert_called_once_with(5)
    request = MagicMock(side_effect=failure.value)
    with pytest.raises(RateLimitError):
        RetryPolicy(max_delay=4).run(request)
    request.assert_called_once()


def test_incident_write_is_never_retried(monkeypatch):
    from blocklog import BlocklogClient
    from blocklog.exceptions import ServerError

    with BlocklogClient(api_key="local") as client:
        request = MagicMock(side_effect=ServerError("ambiguous response"))
        monkeypatch.setattr(client.transport, "request", request)
        with pytest.raises(ServerError):
            client.incidents.update("incident", title="updated")
        request.assert_called_once()


def test_w3c_context_is_opt_in_without_baggage():
    pytest.importorskip("opentelemetry.trace")
    from opentelemetry import context
    from opentelemetry.trace.propagation.tracecontext import (
        TraceContextTextMapPropagator,
    )

    parent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    current = TraceContextTextMapPropagator().extract({"traceparent": parent})
    token = context.attach(current)
    try:
        assert "traceparent" not in build_headers(api_key="fixture")
        headers = build_headers(api_key="fixture", propagate_trace_context=True)
        assert headers["traceparent"] == parent
        assert "baggage" not in headers
    finally:
        context.detach(token)
