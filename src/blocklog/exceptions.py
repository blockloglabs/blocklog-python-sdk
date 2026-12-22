"""
blocklog.exceptions
~~~~~~~~~~~~~~~~~~~
Exceptions raised by the Blocklog SDK. All custom exceptions inherit from BlocklogError.
"""


class BlocklogError(Exception):
    """Base exception for all Blocklog SDK errors."""

    status_code: int | None = None
    retry_after: float | None = None


class BlocklogCommitError(BlocklogError):
    """Raised when a decision context fails to commit to the backend."""


class BlocklogAuthError(BlocklogError):
    """Raised when authentication or authorization fails."""


class TransportError(BlocklogError):
    retryable: bool = False


class EventQueueError(BlocklogError):
    """A queued event could not be stored or accessed safely."""


class ValidationError(BlocklogError):
    pass


class AuthenticationError(BlocklogAuthError):
    pass


class AuthorizationError(BlocklogAuthError):
    pass


class NotFoundError(BlocklogError):
    pass


class ConflictError(BlocklogError):
    pass


class RateLimitError(BlocklogError):
    pass


class ServerError(BlocklogError):
    pass


def map_http_error(status_code: int, message: str) -> BlocklogError:
    error_class = {
        400: ValidationError,
        401: AuthenticationError,
        403: AuthorizationError,
        404: NotFoundError,
        409: ConflictError,
        422: ValidationError,
        429: RateLimitError,
    }.get(status_code, ServerError if status_code >= 500 else BlocklogError)
    error = error_class(message)
    error.status_code = status_code
    return error
