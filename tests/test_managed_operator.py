from uuid import uuid4

import httpx
import pytest

from blocklog.api.managed import ManagedOperator


def test_operator(monkeypatch):
    calls = []
    uid = uuid4()

    def handle(request):
        assert request.headers["Authorization"] == "Bearer operator"
        assert "X-API-Key" not in request.headers and "Cookie" not in request.headers
        calls.append((request.method, request.url.path, request.content))
        if request.url.path.endswith("/pause"):
            return httpx.Response(307, headers={"Location": "/other"})
        return httpx.Response(
            200,
            json=[] if request.url.query else {"id": str(uid)},
            headers={"Set-Cookie": "blocklog_auth=untrusted"},
        )

    monkeypatch.setattr(
        httpx.HTTPTransport, "handle_request", lambda _, req: handle(req)
    )
    with pytest.raises(ValueError):
        ManagedOperator("http://example.org", "operator")
    admin = ManagedOperator("https://example.org", "operator")
    assert admin.list("workers") == []
    assert admin.start(uid, "managed:user1", 42)["id"] == str(uid)
    assert calls[1][:2] == ("POST", "/api/v1/managed/runs")
    assert b"managed:user1" in calls[1][2]
    with pytest.raises(ValueError):
        admin.run("../foo")
    with pytest.raises(httpx.HTTPStatusError):
        admin.control(uid, "pause")
    assert len(calls) == 3
    event = uuid4()
    assert admin.list("incidents") == []
    admin.incident_decision(uid, event, "withdraw")
    assert calls[-1][:2] == (
        "POST",
        f"/api/v1/managed/incidents/{uid}/{event}/withdraw",
    )
    with pytest.raises(ValueError):
        admin.incident_decision(uid, event, "../execute")
    admin.register_runbook({"name": "test"})
    assert calls[-1][:2] == ("POST", "/api/v1/operations/runbooks")
    admin.runbook_decision("test", 1, event, "preview")
    assert calls[-1][:2] == ("POST", "/api/v1/operations/runbooks/test/decision")
    with pytest.raises(ValueError):
        admin.runbook_decision("../test", 1, event, "execute")
