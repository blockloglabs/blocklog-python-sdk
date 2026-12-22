from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from blocklog.exceptions import TransportError, map_http_error


def response_json(response: Any) -> Any:
    status = response.status_code
    if not 200 <= status < 300:
        # Error bodies can contain echoed credentials, payloads or private URLs.
        error = map_http_error(status, f"Blocklog HTTP error ({status})")
        retry_after = response.headers.get("Retry-After")
        if isinstance(retry_after, str):
            try:
                error.retry_after = float(int(retry_after))
            except (ValueError, OverflowError):
                try:
                    when = parsedate_to_datetime(retry_after)
                    if when.tzinfo is None:
                        when = when.replace(tzinfo=timezone.utc)
                    error.retry_after = (when - datetime.now(timezone.utc)).total_seconds()
                except (TypeError, ValueError, OverflowError):
                    pass
        raise error
    if status == 204:
        return None
    try:
        return response.json()
    except ValueError:
        raise TransportError("Response was not valid JSON") from None
