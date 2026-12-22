def build_headers(
    api_key: str = "",
    *,
    access_token: str = "",
    extra: dict[str, str] | None = None,
    skip_auth: bool = False,
    propagate_trace_context: bool = False,
) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
    }
    if propagate_trace_context:
        from opentelemetry.trace.propagation.tracecontext import (
            TraceContextTextMapPropagator,
        )

        explicit = {name.lower() for name in extra or {}}
        if "traceparent" not in explicit and "tracestate" not in explicit:
            TraceContextTextMapPropagator().inject(headers)
    if not skip_auth:
        if access_token:
            headers["Authorization"] = f"Bearer {access_token}"
        elif api_key:
            headers["X-API-Key"] = api_key
    if extra:
        headers.update(extra)
    return headers
