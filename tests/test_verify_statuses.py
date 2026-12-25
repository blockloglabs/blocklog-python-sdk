"""GET /verify/log and /verify/batch: 404 means no such id, 409 means the check ran and failed."""
import httpx
import pytest

from blocklog import AsyncBlocklogClient, BlocklogClient
from blocklog.exceptions import ConflictError, NotFoundError

FAILED = {"detail": {"verified": False, "failure": {"reason": "PAYLOAD_HASH_MISMATCH", "log_ids": ["tampered"]}}}


def _respond(calls):
    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/tampered"):
            return httpx.Response(409, json=FAILED)
        return httpx.Response(404, json={"detail": "Log not found"})
    return handler


def test_failed_verification_raises_conflict_not_not_found():
    calls = []
    with BlocklogClient(api_key="fixture", max_retries=3, http_transport=httpx.MockTransport(_respond(calls))) as client:
        for method in (client.verify.log, client.verify.batch):
            with pytest.raises(ConflictError):
                method("tampered")
            with pytest.raises(NotFoundError):
                method("missing")
    # A failed check is final: it is not retried.
    assert calls == ["/api/v1/verify/log/tampered", "/api/v1/verify/log/missing",
                     "/api/v1/verify/batch/tampered", "/api/v1/verify/batch/missing"]


@pytest.mark.asyncio
async def test_async_failed_verification_raises_conflict_not_not_found():
    calls = []
    async with AsyncBlocklogClient(api_key="fixture", max_retries=3, http_transport=httpx.MockTransport(_respond(calls))) as client:
        for method in (client.verify.log, client.verify.batch):
            with pytest.raises(ConflictError):
                await method("tampered")
            with pytest.raises(NotFoundError):
                await method("missing")
    assert len(calls) == 4
