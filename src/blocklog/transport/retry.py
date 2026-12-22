from __future__ import annotations

import asyncio
from dataclasses import dataclass
from random import random
from time import sleep

from blocklog.exceptions import (
    BlocklogAuthError,
    ConflictError,
    NotFoundError,
    TransportError,
    ValidationError,
)


@dataclass(slots=True)
class RetryPolicy:
    max_retries: int = 3
    base_delay: float = 0.25
    max_delay: float = 30.0

    def backoff(self, attempt: int) -> float:
        return min(self.max_delay, self.base_delay * (2**min(attempt, 30)) + random() * 0.1)

    @staticmethod
    def _retryable(exc: Exception) -> bool:
        if isinstance(
            exc, (BlocklogAuthError, ConflictError, NotFoundError, ValidationError)
        ):
            return False
        if isinstance(exc, TransportError):
            return exc.retryable
        status = getattr(exc, "status_code", None)
        if status is None:
            status = getattr(getattr(exc, "response", None), "status_code", None)
        return status is None or status == 429 or status >= 500

    def read_delay(self, exc: Exception, attempt: int) -> float | None:
        retry_after = getattr(exc, "retry_after", None)
        if not self._retryable(exc) or (retry_after is not None and retry_after > self.max_delay):
            return None
        return max(self.backoff(attempt), retry_after or 0.0)

    def run(self, fn):
        attempts = max(1, self.max_retries)
        for attempt in range(attempts):
            try:
                return fn()
            except Exception as exc:
                delay = self.read_delay(exc, attempt)
                if attempt == attempts - 1 or delay is None:
                    raise
                sleep(delay)

    async def run_async(self, fn):
        attempts = max(1, self.max_retries)
        for attempt in range(attempts):
            try:
                return await fn()
            except Exception as exc:
                delay = self.read_delay(exc, attempt)
                if attempt == attempts - 1 or delay is None:
                    raise
                await asyncio.sleep(delay)
