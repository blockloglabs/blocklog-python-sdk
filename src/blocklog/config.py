from os import getenv

from pydantic import BaseModel, Field, SecretStr

from blocklog.signing.event_attestation import EventAttestationConfig


class BlocklogConfig(BaseModel):
    # Only BLOCKLOG_-prefixed variables are read. The generic API_KEY and
    # BACKEND_URL fallbacks could send another service's credential to Blocklog,
    # or Blocklog events to another service's URL.
    base_url: str = Field(
        default_factory=lambda: (
            getenv("BLOCKLOG_BASE_URL")
            or "https://api.blocklogsecurity.com/api/v1"
        )
    )
    api_key: str = Field(
        repr=False,
        default_factory=lambda: getenv("BLOCKLOG_API_KEY") or ""
    )
    access_token: str = Field(
        repr=False,
        default_factory=lambda: getenv("BLOCKLOG_ACCESS_TOKEN", "")
    )
    signing_key: str = Field(
        repr=False,
        default_factory=lambda: (
            getenv("BLOCKLOG_SDK_SIGNING_KEY") or getenv("BLOCKLOG_SIGNING_KEY") or ""
        )
    )
    signing_algorithm: str = Field(
        default_factory=lambda: getenv("BLOCKLOG_SIGNING_ALG", "ed25519")
    )
    key_id: str | None = Field(
        default_factory=lambda: getenv("BLOCKLOG_KEY_ID") or None
    )

    event_attestation: EventAttestationConfig | None = None

    timeout: float = Field(
        default_factory=lambda: float(getenv("BLOCKLOG_TIMEOUT", "10"))
    )
    max_retries: int = Field(
        default_factory=lambda: int(getenv("BLOCKLOG_MAX_RETRIES", "3")),
        ge=0,
        le=10,
        validate_default=True,
    )
    batch_size: int = Field(
        default_factory=lambda: int(getenv("BLOCKLOG_BATCH_SIZE", "100")),
        ge=1,
        le=1000,
        validate_default=True,
    )
    # Seconds between background flushes of queued events; 0 disables them.
    flush_interval: float = Field(
        default_factory=lambda: float(getenv("BLOCKLOG_FLUSH_INTERVAL", "2")),
        ge=0,
        validate_default=True,
    )
    # Longest time close()/aclose() spend delivering queued events.
    close_timeout: float = Field(
        default_factory=lambda: float(getenv("BLOCKLOG_CLOSE_TIMEOUT", "5")),
        ge=0,
        validate_default=True,
    )
    event_queue_path: str | None = None
    event_queue_agent_scope: bool = False
    event_queue_encryption_key: SecretStr | None = None
    event_queue_retention_seconds: int | None = Field(default=None, ge=1)
    event_queue_database_max_bytes: int | None = Field(default=None, ge=4096)
    event_queue_max_events: int = Field(default=1000, ge=1)
    event_queue_max_bytes: int = Field(default=16 * 1024 * 1024, ge=1)
    event_redact_fields: frozenset[str] = frozenset()
    propagate_trace_context: bool = False
    debug: bool = False

    @classmethod
    def from_env(cls) -> "BlocklogConfig":
        return cls()
