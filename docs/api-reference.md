# API Reference

## Environment Variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `BLOCKLOG_API_KEY` | Yes | — | Your Blocklog API key |
| `BLOCKLOG_BASE_URL` | No | `https://api.blocklogsecurity.com/api/v1` | API endpoint |
| `BLOCKLOG_SDK_SIGNING_KEY` | No | `""` | HMAC-SHA256 signing key |
| `BLOCKLOG_TIMEOUT` | No | `10` | Request timeout in seconds |
| `BLOCKLOG_MAX_RETRIES` | No | `3` | Retry attempts on failure |
| `BLOCKLOG_BATCH_SIZE` | No | `100` | Events per batch flush |
| `BLOCKLOG_FLUSH_INTERVAL` | No | `2` | Seconds between auto-flushes |

---

## Initialization

### `blocklog.init`
```python
def init(
    api_key: str | None = None,
    *,
    base_url: str | None = None,
    signing_key: str | None = None,
    timeout: float | None = None,
    max_retries: int | None = None,
    debug: bool = False,
) -> "BlocklogClient"
```
**Purpose:** Initializes the Blocklog SDK. Call once at application startup.

**Parameters:**
- `api_key` (str, optional): Your Blocklog API key. Falls back to `BLOCKLOG_API_KEY`.
- `base_url` (str, optional): Override the default API base URL. Falls back to `BLOCKLOG_BASE_URL`.
- `signing_key` (str, optional): HMAC-SHA256 key for tamper-evident log signatures. Falls back to `BLOCKLOG_SDK_SIGNING_KEY`. Note: this is not asymmetric Ed25519 signing.
- `timeout` (float, optional): Per-request timeout in seconds (default: 10). Falls back to `BLOCKLOG_TIMEOUT`.
- `max_retries` (int, optional): Number of automatic retries (default: 3). Falls back to `BLOCKLOG_MAX_RETRIES`.
- `debug` (bool, optional): If `True`, logs every outbound request to stderr.

**Returns:** `BlocklogClient`

**Example:**
```python
client = blocklog.init(api_key="blk_live_...")
```

---

## Decorators

### `@blocklog.agent`
```python
def agent(
    func=None,
    *,
    name: str | None = None,
    version: str = "1.0",
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
)
```
**Purpose:** Traces an AI agent function, linking it to a Blocklog session. Automatically handles sync and async functions.

> **Warning:** Class decoration only emits `AGENT_START`. For full lifecycle tracing, decorate the specific method (e.g. `run`, `execute`) rather than the class itself.

**Parameters:**
- `name`: Human-readable agent name. Defaults to `func.__name__`.
- `version`: Semver-style version string.
- `tags`: Optional list of string tags.
- `metadata`: Arbitrary extra data.

**Returns:** Decorated callable or class.

**Example:**
```python
@blocklog.agent(name="analyst", version="1.0")
def run_analyst():
    pass
```

---

### `@blocklog.tool`
```python
def tool(
    func=None,
    *,
    name: str | None = None,
    schema: dict[str, Any] | None = None,
    tags: list[str] | None = None,
    metadata: dict[str, Any] | None = None,
)
```
**Purpose:** Records a tool call as a Blocklog event, capturing inputs, outputs, duration, and errors. Inherits trace context from the surrounding `@agent`.

**Parameters:**
- `name`: Human-readable tool name. Defaults to `func.__name__`.
- `schema`: Optional dict describing the input schema.
- `tags`: Optional string tags.
- `metadata`: Arbitrary extra data.

**Returns:** Decorated callable.

**Example:**
```python
@blocklog.tool(name="fetch-price")
def get_price(ticker: str) -> float:
    return 100.0
```

---

## Context Managers

### `blocklog.decision`
```python
def decision(
    *,
    type: str,
    asset: str | None = None,
    confidence: float | None = None,
    metadata: dict[str, Any] | None = None,
    agent_id: str | None = None,
    trace_id: str | None = None,
) -> Generator[DecisionContext, None, None]
```
**Purpose:** Context manager for recording an AI decision.

**Parameters:**
- `type` (str): Decision type identifier (e.g. `"BUY"`).
- `asset` (str, optional): Asset this decision is about.
- `confidence` (float, optional): Model confidence score (0 to 1).
- `metadata` (dict, optional): Extra fields.

**Returns:** Yields `DecisionContext`.

**Example:**
```python
with blocklog.decision(type="BUY", asset="TSLA") as d:
    d.record_input(price=412.50)
    d.record_output(status="executed")
```

### `DecisionContext`
Live handle to a decision being recorded.

- **`record_input(**kwargs)`**: Record structured inputs. Returns `self`.
- **`record_output(**kwargs)`**: Record structured outputs. Returns `self`.
- **`tag(*tags)`**: Attach string labels. Returns `self`.
- **`request_approval(reason, reviewer=None, execution_id=None)`**: Non-blocking request for human approval. Returns `self`.
- **`verify() -> dict`**: Verify the decision after the `with` block has exited. Raises `RuntimeError` if called before the decision is committed.

---

## Clients

### `BlocklogClient`
**Purpose:** Synchronous core client. Usually instantiated via `blocklog.init()`.

**Methods:**
- `from_env() -> BlocklogClient`: Create a client from environment variables.
- `add_hook(hook: Callable) -> BlocklogClient`: Register a middleware hook applied to every outbound event.
- `instrument_openai_agents() -> BlocklogClient`: Auto-instrument the OpenAI Agents SDK.
- `instrument_langchain() -> BlocklogClient`: Auto-instrument LangChain.
- `instrument_langgraph() -> BlocklogClient`: Auto-instrument LangGraph.
- `event(event_type, payload, **kwargs) -> IngestResponse`: Emit a single event immediately.
- `enqueue(event_type, payload, **kwargs)`: Enqueue an event for batched delivery.
- `flush(batch=None)`: Flush the event buffer.

### `AsyncBlocklogClient`
**Purpose:** Async client for use in async applications.

**Methods:** Same as `BlocklogClient` with async overrides:
- `async event(event_type, payload, **kwargs) -> IngestResponse`
- `async flush(batch=None)`

### `BlocklogConfig`
**Purpose:** Configuration Pydantic model.

**Fields:**
- `base_url`: str
- `api_key`: str
- `signing_key`: str — HMAC-SHA256 key, not Ed25519
- `timeout`: float
- `max_retries`: int
- `batch_size`: int
- `flush_interval`: float

---

## Layer 2 Sub-modules

*Available via `client.module.method()` or imported directly from `blocklog.api.*`.*

### `blocklog.api.decisions`
- `create(decision_type, asset, confidence, metadata, trace_id, session_id, agent_id) -> dict`
- `list() -> list[dict]`
- `get(decision_id) -> dict`
- `verify(decision_id) -> dict`
- `timeline(decision_id) -> list[dict]`
- `evidence(decision_id) -> dict`
- `replay(decision_id) -> dict`

### `blocklog.approval`
Human-in-the-loop workflows.
- `request(decision_id, reason, reviewer, log_id, metadata, execution_id) -> dict` (the API requires `execution_id`)
- `reject(reviewer, reason, decision_id, approval_id) -> dict` (needs `approval_id` and a user session)
- `escalate(from_reviewer, to_reviewer, reason, approval_id) -> dict` (the API requires `approval_id`)
- `list_overrides() -> list[dict]`
- `audit_trail() -> list[dict]`

### `blocklog.api.incidents`
Incident management. Not exported from the top-level `blocklog` namespace — import via `from blocklog.api.incidents import IncidentsClient` or access via `client.incidents`.
- `create(title, trace_id, severity, description, metadata) -> IncidentHandle`
- `get(incident_id) -> IncidentHandle`
- `list_all() -> list[IncidentHandle]`

### `blocklog.replay`
Forensic replay sessions.
- `replay(trace_id, token_id, metadata) -> ReplaySession`

### `blocklog.api.verify`
Access via `client.verify` to avoid naming conflict with `DecisionContext.verify()`.
- `log(log_id) -> dict`
- `batch(batch_id) -> dict`
- `decision(decision_id) -> dict`

### `blocklog.compliance`
Compliance report generation.
- `generate(trace_id, framework, date_from, date_to, metadata) -> dict`
- `get(report_id) -> dict`
- `list() -> list[dict]`
- `dashboard() -> dict`
- `share(report_id, expires_in, recipient_email) -> dict`
- `export(report_id, download) -> dict`
## Agent registry and runtime operations

`client.agents.list()` and `client.agents.get(agent_id)` return typed
`RegisteredAgent` objects. `client.agents.register(AgentRegistration(name="support"))`
requires a company-admin access token. Async clients expose the same methods.

Both clients expose `executions.runtime_status`, `runtime_checkpoint`,
`request_stop`, `evaluations`, `issue_receipt`, and `export_receipt`.
Use an execution-scoped API key where required by the backend. A stop request may
return `stop_requested` while handoff has already started. Checkpoint callers
must proceed only when `decision["allowed"] is True`.

Use `http_transport=` with a matching HTTPX transport to configure a custom
connection or exercise an application with `httpx.MockTransport`. The client
owns that transport's lifecycle.

## Client event attestation and spool lifecycle

Configure `EventAttestationConfig` with the backend tenant, registered agent
UUID, signing key ID and an operator-managed Ed25519 private key.
`agents.get_identity`, `list_identities`, `create_identity`, `rotate_key` and
`revoke_identity` manage the registered public identity on supported backends.
Use a workspace administrator session for mutations and a machine credential
for ingestion. The [v1 profile](SDK_CLIENT_EVENT_ATTESTATION_V1.adoc)
defines the signed message and rotation behavior.

Both client modes support optional spool encryption, retention quarantine,
health reporting and explicit agent-credential binding. Install
`blocklog[otel]` and set `propagate_trace_context=True` to forward active W3C
trace context on HTTP requests. User-managed trace providers own processing
and export.

## Contextra and paired resources

`client.contextra` and `async_client.contextra` expose list, get and create
for collections and documents when a dedicated workspace gateway is configured.

- Deployment: the operator binds the workspace to its Contextra gateway in the
  backend's `CONTEXTRA_BINDINGS`. Without a binding every call answers 404.
  Creating documents also needs an embedding provider on the gateway.
- Authorization: a workspace owner or admin session can list, read and create.
  An agent credential can only list and read, and only when the binding names
  that agent as a reader. Any other principal receives 403.
- Pagination: `limit` is 1 to 20 (default 10). While `has_more` is true, pass
  the returned `next_cursor` to fetch the next page.

The async client also exposes executions, execution gateway, approvals,
decisions, traces, compliance, incidents, replay and verification. Await
network methods and methods on async incident or replay handles. Local receipt
verification is available without awaiting.

## Customer-executed actions and self-reported records

For a policy in `customer_executed` mode you run the action and report the
outcome. Blocklog signs a self-reported record of it.

### `client.execute_customer_action(*, processor, action_type, run, idempotency_key, ...)`

Options: `amount_minor`, `currency`, `destination`, `subject_reference`,
`context`, `approval`, `wait_for_approval` (seconds to poll a pending approval;
0 returns at once), `poll_interval`, `timeout` (for `run`), `report_retries`,
`report_backoff`. `run(ctx)` receives a `CustomerActionContext` with
`execution_id`, `idempotency_key`, `token_id`, `consumed_at` and
`report_deadline`. The async client accepts a sync or async `run`.

Returns a `CustomerActionResult` whose `state` is one of:

| State | Meaning | Callback ran |
|---|---|---|
| `REPORTED` | Outcome recorded; `self_reported_record_id` is set | yes |
| `REPORT_PENDING` | Every report attempt failed; send `pending_report` later | yes |
| `REPORT_CONFLICT` | A different outcome was already reported (409) | yes |
| `REPORT_REJECTED` | The report was refused (for example 422) | yes |
| `APPROVAL_PENDING` | Waiting for a reviewer; call again later with the same key | no |
| `DENIED` | The policy or a reviewer refused | no |
| `NOT_CUSTOMER_EXECUTED` | The policy is in adapter mode | no |
| `VERIFICATION_FAILED` | The token did not verify | no |
| `ALREADY_CONSUMED` | An earlier or concurrent call spent the permission | no |

Outcomes: a normal return is `SUCCEEDED` (return `CustomerActionOutcome` to add
`external_reference`, `evidence_hash` or `output`). `ActionNotPerformed` is
`FAILED` (or `CANCELLED`); raise it only when the action definitely did not
happen. Anything else, including a timeout, is `OUTCOME_UNKNOWN`.

### `client.execution_gateway`

- `report_customer_outcome(execution_id, status, *, external_reference, evidence_hash, output, output_hash, error)`
- `issue_self_reported_record(execution_id, kind="OUTCOME")`: idempotent; `kind` may be `LATE_OUTCOME`
- `list_self_reported_records(execution_id)`, `get_self_reported_record(record_id)`
- `export_self_reported_record(record_id)`: the signed document alone
- `verify_self_reported_record_online(record)`: checks against Blocklog's key registry
- `verify(..., execution_mode=)` and `consume(..., execution_mode=)`: refused (409) if the token was issued for the other mode

### `blocklog.verify_self_reported_record(record, trust_roots)`

Offline check of a `blocklog-self-reported-record/1.0` document. `trust_roots`
maps a key id to a public key (hex or base64) or to
`{"public_key": ..., "status": "active" | "revoked"}`; build it from the
published JWKS with `blocklog.self_reported.trust_roots_from_jwks`. The result
has `signature_status` (`valid`, `invalid`, `unknown_key`, `revoked_key`,
`malformed`, `wrong_record_type`), `signature_valid`, and always
`authoritative: false` and `outcome_independently_verified: false`.

A record proves what Blocklog authorized and what the customer reported. It
does not prove the action happened. `ReceiptVerifier` refuses records, and this
function refuses receipts.
