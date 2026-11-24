from __future__ import annotations

import asyncio
from dataclasses import dataclass
from random import random
from time import sleep

from blocklog.exceptions import (
    BlocklogAuthError,
    ConflictError,
    NotFoundError,
    ValidationError,
)


@dataclass(slots=True)
class RetryPolicy:
    max_retries: int = 3
    base_delay: float = 0.25

    def backoff(self, attempt: int) -> float:
        return self.base_delay * (2**attempt) + random() * 0.1

    @staticmethod
    def _retryable(exc: Exception) -> bool:
        if isinstance(
            exc, (BlocklogAuthError, ConflictError, NotFoundError, ValidationError)
        ):
            return False
        status = getattr(exc, "status_code", None)
        if status is None:
            status = getattr(getattr(exc, "response", None), "status_code", None)
        return status is None or status == 429 or status >= 500

    def run(self, fn):
        attempts = max(1, self.max_retries)
        for attempt in range(attempts):
            try:
                return fn()
            except Exception as exc:
                if attempt == attempts - 1 or not self._retryable(exc):
                    raise
                sleep(self.backoff(attempt))

    async def run_async(self, fn):
        attempts = max(1, self.max_retries)
        for attempt in range(attempts):
            try:
                return await fn()
            except Exception as exc:
                if attempt == attempts - 1 or not self._retryable(exc):
                    raise
                await asyncio.sleep(self.backoff(attempt))
