"""execute_customer_action: run the customer's action at most once and report what happened.

The fake gateway below keeps the server-side rules the helper depends on: a
token is spent once, a rerun of a consumed action authorizes as CONSUMED, and
an identical outcome report is idempotent while a different one conflicts.
"""
import asyncio
import time
from unittest.mock import MagicMock

import pytest

from blocklog.api.execution_gateway import ExecutionGatewayClient
from blocklog.client import BlocklogClient
from blocklog.customer_actions import (
    ALREADY_CONSUMED,
    APPROVAL_PENDING,
    DENIED,
    NOT_CUSTOMER_EXECUTED,
    REPORT_CONFLICT,
    REPORT_PENDING,
    REPORTED,
    VERIFICATION_FAILED,
    ActionNotPerformed,
    CustomerActionOutcome,
    execute_customer_action,
    execute_customer_action_async,
)
from blocklog.exceptions import ConflictError, ServerError, TransportError

EXECUTION_ID = "exe_customer_1"
ACTION = {"processor": "payments", "action_type": "refund", "amount_minor": 1250, "currency": "USD",
          "destination": "acct_42", "idempotency_key": "refund-order-42"}


class FakeGateway:
    def __init__(self, *, mode="customer_executed", waits=0, needs_resume=False, decision="APPROVED",
                 report_failures=0, report_exception=TransportError, newly_consumed=True, authorized=True):
        self.mode, self.waits, self.needs_resume, self.decision = mode, waits, needs_resume, decision
        self.report_failures, self.report_exception = report_failures, report_exception
        self.newly_consumed, self.authorized = newly_consumed, authorized
        self.consumed = False
        self.report = None
        self.calls = []

    def authorize(self, **kw):
        self.calls.append(("authorize", kw))
        base = {"execution_id": EXECUTION_ID, "execution_mode": self.mode}
        if self.consumed:
            return {**base, "status": "CONSUMED", "token": None, "outcome": {"decision": "APPROVED"}}
        if self.waits:
            self.waits -= 1
            return {**base, "status": "WAITING_FOR_APPROVAL", "token": None, "approval_id": "apr_1",
                    "outcome": {"decision": None}}
        if self.decision != "APPROVED":
            return {**base, "status": "DENIED", "token": None, "outcome": {"decision": "DENIED"}}
        if self.needs_resume and kw.get("approval_id") != "apr_1":
            return {**base, "status": "AUTHORIZED", "token": None, "approval_id": "apr_1",
                    "outcome": {"decision": "APPROVED"}}
        return {**base, "status": "ISSUED", "token": "BLX.token", "outcome": {"decision": "APPROVED"}}

    def verify(self, **kw):
        self.calls.append(("verify", kw))
        return {"authorized": self.authorized, "execution_id": EXECUTION_ID, "status": "VERIFIED"}

    def consume(self, **kw):
        self.calls.append(("consume", kw))
        first = not self.consumed and self.newly_consumed
        self.consumed = True
        return {"newly_consumed": first, "execution_id": EXECUTION_ID, "token_id": "tok_1",
                "consumed_at": "2026-12-26T10:00:00Z", "report_deadline": "2026-12-26T11:00:00Z",
                "execution_mode": self.mode}

    def report_customer_outcome(self, execution_id, status, **fields):
        self.calls.append(("report", {"execution_id": execution_id, "status": status, **fields}))
        if self.report_failures:
            self.report_failures -= 1
            raise self.report_exception("report failed")
        content = (status, tuple(sorted(fields.items(), key=lambda item: item[0])))
        if self.report is not None and self.report != content:
            raise ConflictError("a different outcome was already reported")
        self.report = content
        return {"execution_id": execution_id, "status": status, "outcome_source": "SELF_REPORTED",
                "self_reported_record_id": "srr_1"}

    def names(self):
        return [name for name, _ in self.calls]


def no_sleep(_seconds):
    return None


def run_helper(gateway, run, **options):
    return execute_customer_action(gateway, run=run, sleep=no_sleep, **ACTION, **options)


class Counter:
    def __init__(self, behaviour=lambda context: "provider-ok"):
        self.count, self.contexts, self.behaviour = 0, [], behaviour

    def __call__(self, context):
        self.count += 1
        self.contexts.append(context)
        return self.behaviour(context)


def test_success_runs_once_reports_succeeded_and_returns_the_record():
    gateway, run = FakeGateway(), Counter()
    result = run_helper(gateway, run)
    assert result.state == REPORTED and result.outcome == "SUCCEEDED"
    assert run.count == 1 and result.result == "provider-ok" and result.callback_ran
    assert result.self_reported_record_id == "srr_1"
    assert gateway.names() == ["authorize", "verify", "consume", "report"]
    # Both the token checks name the mode, so the server refuses a token issued for the other one.
    assert gateway.calls[1][1]["execution_mode"] == gateway.calls[2][1]["execution_mode"] == "customer_executed"
    assert run.contexts[0].idempotency_key == "refund-order-42"
    assert run.contexts[0].report_deadline == "2026-12-26T11:00:00Z"


def test_a_returned_outcome_carries_the_provider_reference():
    gateway = FakeGateway()
    result = run_helper(gateway, Counter(lambda c: CustomerActionOutcome(
        result={"id": "re_1"}, external_reference="re_1", evidence_hash="a" * 64)))
    assert result.result == {"id": "re_1"}
    report = gateway.calls[-1][1]
    assert report["status"] == "SUCCEEDED" and report["external_reference"] == "re_1"
    assert report["evidence_hash"] == "a" * 64


def test_idempotency_key_is_required():
    with pytest.raises(ValueError, match="idempotency_key"):
        execute_customer_action(FakeGateway(), run=Counter(), **{**ACTION, "idempotency_key": ""})


def test_pending_approval_is_returned_without_consuming():
    gateway, run = FakeGateway(waits=5), Counter()
    result = run_helper(gateway, run)
    assert result.state == APPROVAL_PENDING and result.approval_id == "apr_1"
    assert run.count == 0 and "consume" not in gateway.names()


def test_waiting_for_approval_polls_then_resumes_with_the_approval_id():
    gateway, run = FakeGateway(waits=2, needs_resume=True), Counter()
    result = run_helper(gateway, run, wait_for_approval=60, poll_interval=0.01)
    assert result.state == REPORTED and run.count == 1
    authorizations = [kw for name, kw in gateway.calls if name == "authorize"]
    assert len(authorizations) == 4
    assert authorizations[-1]["approval_id"] == "apr_1"
    assert all("approval_id" not in kw for kw in authorizations[:-1])


def test_denied_never_runs_the_callback():
    gateway, run = FakeGateway(decision="DENIED"), Counter()
    result = run_helper(gateway, run)
    assert result.state == DENIED and run.count == 0 and gateway.names() == ["authorize"]


def test_an_adapter_mode_policy_never_runs_the_callback():
    gateway, run = FakeGateway(mode="adapter"), Counter()
    result = run_helper(gateway, run)
    assert result.state == NOT_CUSTOMER_EXECUTED and run.count == 0 and gateway.names() == ["authorize"]


def test_failed_verification_does_not_consume():
    gateway, run = FakeGateway(authorized=False), Counter()
    result = run_helper(gateway, run)
    assert result.state == VERIFICATION_FAILED and run.count == 0 and "consume" not in gateway.names()


def test_a_replayed_consumption_never_runs_the_callback():
    gateway, run = FakeGateway(newly_consumed=False), Counter()
    result = run_helper(gateway, run)
    assert result.state == ALREADY_CONSUMED and run.count == 0 and "report" not in gateway.names()


def test_an_ordinary_error_is_reported_as_outcome_unknown():
    def boom(context):
        raise RuntimeError("provider connection reset")

    gateway, run = FakeGateway(), Counter(boom)
    result = run_helper(gateway, run)
    assert result.outcome == "OUTCOME_UNKNOWN" and result.state == REPORTED
    assert isinstance(result.error, RuntimeError) and run.count == 1
    assert gateway.calls[-1][1]["status"] == "OUTCOME_UNKNOWN"


def test_a_timeout_is_reported_as_outcome_unknown():
    gateway, run = FakeGateway(), Counter(lambda c: time.sleep(0.5))
    result = run_helper(gateway, run, timeout=0.05)
    assert result.outcome == "OUTCOME_UNKNOWN" and run.count == 1
    assert "did not finish" in gateway.calls[-1][1]["error"]["reason"]


def test_failed_only_when_the_caller_says_it_definitely_did_not_happen():
    def declined(context):
        raise ActionNotPerformed("card declined before any charge", external_reference="dec_1")

    gateway = FakeGateway()
    result = run_helper(gateway, Counter(declined))
    assert result.outcome == "FAILED"
    assert gateway.calls[-1][1]["external_reference"] == "dec_1"

    def cancelled(context):
        raise ActionNotPerformed("operator cancelled", cancelled=True)

    assert run_helper(FakeGateway(), Counter(cancelled)).outcome == "CANCELLED"


def test_report_failures_retry_only_the_report():
    gateway, run = FakeGateway(report_failures=2, report_exception=ServerError), Counter()
    result = run_helper(gateway, run, report_retries=3)
    assert result.state == REPORTED and run.count == 1
    assert gateway.names() == ["authorize", "verify", "consume", "report", "report", "report"]


def test_exhausted_report_retries_return_the_result_with_the_report_pending():
    gateway, run = FakeGateway(report_failures=99), Counter()
    result = run_helper(gateway, run, report_retries=2)
    assert result.state == REPORT_PENDING and result.report_pending
    assert result.result == "provider-ok" and run.count == 1
    assert result.pending_report == {"status": "SUCCEEDED"}
    assert gateway.names().count("report") == 3


def test_a_conflicting_report_is_surfaced_not_retried():
    gateway = FakeGateway()
    gateway.report = ("FAILED", ())
    result = run_helper(gateway, Counter())
    assert result.state == REPORT_CONFLICT and gateway.names().count("report") == 1


def test_a_rerun_after_a_crash_following_consumption_never_runs_the_callback_again():
    gateway = FakeGateway()

    def crash(context):
        raise KeyboardInterrupt  # the process dies mid-action: nothing is reported

    with pytest.raises(KeyboardInterrupt):
        run_helper(gateway, Counter(crash))
    assert gateway.consumed and gateway.report is None

    rerun = Counter()
    result = run_helper(gateway, rerun)
    assert result.state == ALREADY_CONSUMED and rerun.count == 0
    assert gateway.names()[-1] == "authorize"


class AsyncFake(FakeGateway):
    async def authorize(self, **kw):
        return FakeGateway.authorize(self, **kw)

    async def verify(self, **kw):
        return FakeGateway.verify(self, **kw)

    async def consume(self, **kw):
        return FakeGateway.consume(self, **kw)

    async def report_customer_outcome(self, execution_id, status, **fields):
        return FakeGateway.report_customer_outcome(self, execution_id, status, **fields)


async def _no_async_sleep(_seconds):
    return None


def test_async_helper_runs_an_async_callback_once_and_reruns_safely():
    gateway, count = AsyncFake(report_failures=1), []

    async def run(context):
        count.append(context.execution_id)
        return "ok"

    async def scenario():
        first = await execute_customer_action_async(gateway, run=run, sleep=_no_async_sleep, **ACTION)
        second = await execute_customer_action_async(gateway, run=run, sleep=_no_async_sleep, **ACTION)
        return first, second

    first, second = asyncio.run(scenario())
    assert (first.state, first.outcome, first.result) == (REPORTED, "SUCCEEDED", "ok")
    assert second.state == ALREADY_CONSUMED and count == [EXECUTION_ID]


def test_async_timeout_is_outcome_unknown():
    gateway = AsyncFake()

    async def slow(context):
        await asyncio.sleep(1)

    result = asyncio.run(execute_customer_action_async(gateway, run=slow, timeout=0.01, sleep=_no_async_sleep,
                                                       **ACTION))
    assert result.outcome == "OUTCOME_UNKNOWN"


# ── Gateway client wire format ───────────────────────────────────────────────

def test_report_customer_outcome_sends_self_reported_and_checks_the_status():
    transport = MagicMock()
    transport._post.return_value = {}
    gateway = ExecutionGatewayClient(transport)
    gateway.report_customer_outcome(EXECUTION_ID, "SUCCEEDED", external_reference="re_1", evidence_hash="b" * 64)
    path, body = transport._post.call_args.args[0], transport._post.call_args.kwargs["json"]
    assert path == f"/execution/executions/{EXECUTION_ID}/outcome"
    assert body == {"status": "SUCCEEDED", "outcome_source": "SELF_REPORTED", "external_reference": "re_1",
                    "evidence_hash": "b" * 64}
    with pytest.raises(ValueError):
        gateway.report_customer_outcome(EXECUTION_ID, "COMPLETED")


def test_self_reported_record_routes():
    transport = MagicMock()
    gateway = ExecutionGatewayClient(transport)
    gateway.issue_self_reported_record(EXECUTION_ID, "LATE_OUTCOME")
    assert transport._post.call_args.args[0] == f"/execution/executions/{EXECUTION_ID}/self-reported-records"
    assert transport._post.call_args.kwargs["json"] == {"kind": "LATE_OUTCOME"}
    gateway.list_self_reported_records(EXECUTION_ID)
    gateway.get_self_reported_record("srr_1")
    gateway.export_self_reported_record("srr_1")
    assert [call.args[0] for call in transport._get.call_args_list] == [
        f"/execution/executions/{EXECUTION_ID}/self-reported-records",
        "/execution/self-reported-records/srr_1",
        "/execution/self-reported-records/srr_1/export",
    ]
    gateway.verify_self_reported_record_online({"record_type": "x"})
    assert transport._post.call_args.args[0] == "/execution/self-reported-records/verify"
    assert transport._post.call_args.kwargs["json"] == {"record": {"record_type": "x"}}


def test_verify_and_consume_send_execution_mode_only_when_given():
    transport = MagicMock()
    gateway = ExecutionGatewayClient(transport)
    gateway.consume(token="t", processor="p", action_type="a")
    assert "execution_mode" not in transport._post.call_args.kwargs["json"]
    gateway.consume(token="t", processor="p", action_type="a", execution_mode="customer_executed")
    assert transport._post.call_args.kwargs["json"]["execution_mode"] == "customer_executed"
    gateway.verify(token="t", processor="p", action_type="a", amount_minor=1, currency="USD",
                   idempotency_key="k" * 8, subject_reference="s", execution_mode="adapter")
    assert transport._post.call_args.kwargs["json"]["execution_mode"] == "adapter"


def test_execute_consequential_action_does_not_spend_a_customer_executed_permission():
    client = BlocklogClient(api_key="bl_test", base_url="http://127.0.0.1:9/api/v1")
    try:
        gateway = MagicMock()
        gateway.authorize.return_value = {"execution_id": EXECUTION_ID, "execution_mode": "customer_executed",
                                          "token": "BLX.t", "outcome": {"decision": "APPROVED"}}
        client.execution_gateway = gateway
        result = client.execute_consequential_action(processor="payments", action_type="refund",
                                                     idempotency_key="refund-order-42")
        assert result["status"] == "CUSTOMER_EXECUTED_MODE" and result["executed"] is False
        gateway.verify.assert_not_called()
        gateway.consume.assert_not_called()
    finally:
        client.close()


def test_client_execute_customer_action_delegates_to_the_helper():
    client = BlocklogClient(api_key="bl_test", base_url="http://127.0.0.1:9/api/v1")
    try:
        client.execution_gateway = FakeGateway()
        run = Counter()
        result = client.execute_customer_action(run=run, sleep=no_sleep, **ACTION)
        assert result.state == REPORTED and run.count == 1
    finally:
        client.close()
