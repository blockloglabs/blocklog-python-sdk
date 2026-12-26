# Changelog

All notable changes to the Blocklog Python SDK will be documented in this file.

## [Unreleased]

### Fixed
- With a backend that has the matching fix, `client.verify.log` and
  `client.verify.batch` raise `ConflictError` (409) when verification ran and
  failed, for example on a tampered payload. They raised `NotFoundError` (404),
  which looked like an unknown id. `NotFoundError` now means only an unknown id.
- `approval.request` and `decision.request_approval` accept `execution_id`, and
  `approval.reject` and `approval.escalate` accept `approval_id`. The API requires them.
- `decision.request_approval` logs clearly when no approval was requested.
- A queued batch the backend refused because of one event (409, 400, 422, 413)
  blocked delivery of everything behind it. The client now resends that batch
  one event at a time with the same idempotency keys, delivers the others and
  moves the refused event to the dead-letter queue with the reason. This also
  works for the in-memory queue, which had no dead-letter queue.

- `flush_interval` was documented but nothing read it: queued events waited for
  the next batch or an explicit `flush()`. A background flush now runs every
  `flush_interval` seconds (thread for `BlocklogClient`, task for
  `AsyncBlocklogClient`); it never runs in a forked child.
- `close()`, `aclose()` and the context managers closed the HTTP pool without
  delivering queued events. They now flush for at most `close_timeout` seconds
  and report undelivered events.
- Receipt verification did not say which fields its signature leaves out.
  `VerificationResult.unsigned_fields` lists them and a warning names them
  (for example `metadata`, `created_at`).

### Removed
- The `API_KEY` and `BACKEND_URL` environment fallbacks. Use `BLOCKLOG_API_KEY`
  and `BLOCKLOG_BASE_URL`. A process that set only the generic names now gets an
  empty API key and the default base URL.

### Added
- `dead_letters()` returns dead-letter record ids with their reasons.
- `close_timeout` (`BLOCKLOG_CLOSE_TIMEOUT`, default 5 seconds).

## [0.2.0] - Initial Public Release

### Added
- Core agent instrumentation decorators (`@blocklog.agent`, `@blocklog.tool`).
- `blocklog.decision()` context manager for recording AI decision outcomes.
- HTTP transport layer with automatic retry (`RetryPolicy`) and batched event buffering (`EventBuffer`).
- Integrations module with auto-instrumentation for LangChain, LangGraph, and OpenAI Agents.
- HITL Approval workflows (`blocklog.approval.request`).
- Forensic Replay factory (`blocklog.replay`).
- Incident management lifecycle API (`blocklog.incident`).
- Cryptographic verification helpers (`blocklog.verify`).
- Compliance report generators (`blocklog.compliance`).
- Code examples (`01_quickstart.py`, `02_stock_trading_agent.py`, `03_multi_agent_workflow.py`).

### Dependencies
- Requires Python >= 3.11
- `httpx` >= 0.27, < 1.0
- `pydantic` >= 2.8, < 3.0

## [0.3.0] - 2026-12-23

- Keep bounded telemetry batches pending until full acknowledgment. SQLite opt-in
  persists serialized events and rejects reuse under a different connection scope.
- Add explicit sync pool cleanup, HTTPX transport injection, bounded read retry
  delays, and safe errors without reflected response bodies.
- Submit domain mutations once per SDK call. Reconcile ambiguous outcomes using
  backend state and operation identifiers.
- Add typed agent registry access on both clients and async runtime checkpoints,
  stop requests, evaluation reads, and receipt issuance and export.
- Load provider integrations on demand and limit OpenAI streaming telemetry samples.

- Add the versioned Ed25519 client event attestation profile and verified
  acknowledgment requirements for signed Python ingestion.
- Add encrypted, agent-bound SQLite spool recovery, health and dead-letter
  controls, and public signing identity resources.
- Require explicit tenant ownership for provider instrumentation and add
  optional OpenTelemetry W3C transport propagation.
- Resolve legacy policy and receipt paths and qualify SDK suites on CPython
  3.10 through 3.14 on macOS.
- The LangChain, LangGraph and LiteLLM extras apply on Python 3.11+ only. On
  3.10 their dependency trees carry known vulnerabilities whose fixes need
  Python 3.11, so those extras install nothing there. The core SDK, its
  handlers and the OpenAI extra still support 3.10.
- The API reference renders as Markdown again, and its Contextra section states
  the binding, authorization and pagination rules directly.
