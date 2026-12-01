"""Application settings loaded from environment variables (see .env.example)."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", populate_by_name=True
    )

    # App
    app_name: str = "octopoda"
    environment: Literal["local", "test", "staging", "production"] = "local"
    debug: bool = False
    log_level: str = "INFO"
    log_json: bool = False
    api_prefix: str = "/v1"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])

    # Postgres
    database_url: str = "postgresql+asyncpg://octopoda:octopoda@localhost:5432/octopoda"
    database_pool_size: int = 10
    database_echo: bool = False

    # Auth (dev JWT + API tokens). A real secret is mandatory outside local/test.
    auth_jwt_secret: SecretStr | None = None
    auth_jwt_ttl_minutes: int = 60
    auth_jwt_issuer: str = "octopoda"
    auth_jwt_audience: str = "octopoda-api"

    # Redis
    redis_url: str = "redis://localhost:6379/0"

    # Realtime: the outbox relay runs in the API lifespan; disable it when only the worker
    # should publish (or in a test that does not want background traffic).
    realtime_enabled: bool = True
    realtime_interval_seconds: float = 0.25

    # Temporal
    temporal_host: str = "localhost:7233"
    temporal_namespace: str = "default"
    temporal_task_queue: str = "octopoda-main"

    # Object storage. R2 (S3-compatible, preferred) → S3/LocalStack → local filesystem under
    # ARTIFACTS_DIR. The terraform module keeps plans in memory when neither remote is configured.
    s3_endpoint_url: str | None = None
    s3_bucket: str = "octopoda-artifacts"
    aws_region: str = "me-central-1"
    artifacts_dir: str = "var/artifacts"
    #: Provider plugin cache for `terraform init -backend=false`. Unset = fmt-only validation.
    terraform_plugin_dir: str | None = None
    #: Run terraform jobs on Temporal. Off by default so `make dev` never depends on a worker
    #: running the same code revision; production turns it on with the API and worker deployed
    #: together.
    terraform_temporal_enabled: bool = False

    # Sandboxes (execution module ↔ Go execution engine on the ``octopoda-execution`` queue).
    execution_enabled: bool = True
    execution_task_queue: str = "octopoda-execution"
    #: PEM (PKCS#8) Ed25519 private key; the gateway holds the matching public key. Unset = no terminals.
    execution_ticket_private_key_path: str | None = None
    execution_ticket_ttl_seconds: int = 30
    execution_ticket_audience: str = "octopoda-exec"
    #: Absolute gateway base (e.g. ``wss://exec.example.com``). Unset = same origin as the API.
    execution_gateway_public_url: str | None = None
    execution_max_active_per_org: int = 2
    execution_default_ttl_minutes: int = 60
    execution_max_ttl_minutes: int = 480
    #: Ephemeral scan sandboxes share the node with user workspaces but have their own cap.
    execution_max_active_scans_per_org: int = 1

    # Evidence scans (P5). `local` runs the toolchain as a subprocess on the worker for
    # development and tests; `execution` runs it in an execution-engine sandbox. The run service
    # refuses `local` in staging/production (a scan is the only place that would use it).
    evidence_temporal_enabled: bool = False
    evidence_sandbox_backend: Literal["local", "execution"] = "local"
    evidence_scan_timeout_seconds: int = 300
    evidence_scan_ttl_seconds: int = 900
    evidence_max_tool_output_bytes: int = 1_000_000
    #: OPA policy directory (conftest). Unset = the OPA step is skipped.
    evidence_opa_policy_dir: str | None = None
    #: Auto-scan sweeper (opt-in per project via PUT /v1/projects/{p}/scan-policy). Off by default
    #: so tests and one-off processes never start background scans; `.env.example` turns it on.
    evidence_auto_scan_enabled: bool = False
    evidence_auto_scan_interval_seconds: float = 15.0
    #: A version is scanned once nothing newer arrived for this long (debounces canvas sessions).
    evidence_auto_scan_quiet_seconds: int = 60
    evidence_auto_scan_lookback_hours: int = 24
    evidence_auto_scan_max_starts: int = 3
    # Backend-owned SDUI geometry. `stored` remains available on `/view?layout=stored` for one release.
    ui_auto_layout_enabled: bool = True
    ui_layout_max_nodes: int = 1000
    ui_layout_max_depth: int = 32

    # Cost pricing ingestion (AWS Price List bulk CSV → cost.skus). The worker registers a weekly
    # Temporal Schedule only when enabled; `make ingest-aws-prices` runs the same job by hand.
    cost_pricing_ingest_enabled: bool = False
    cost_pricing_schedule_cron: str = "0 3 * * 1"  # Mondays 03:00 UTC
    cost_pricing_regions: list[str] = [
        "us-east-1",
        "us-west-2",
        "eu-west-1",
        "eu-central-1",
        "me-central-1",
        "ap-southeast-1",
        "ap-northeast-1",
    ]
    cost_pricing_base_url: str = "https://pricing.us-east-1.amazonaws.com"

    # Cloudflare / R2 (public catalog assets: icons). Env names kept as configured in .env.
    cloudflare_account_id: str | None = Field(default=None, validation_alias="ACCOUNT_ID")
    cloudflare_api_token: SecretStr | None = None
    r2_endpoint_url: str | None = Field(default=None, validation_alias="R2_API_ENDPOINT")
    r2_access_key_id: str | None = Field(default=None, validation_alias="CLOUDFLARE_R2_ACCESS_KEY_ID")
    r2_secret_access_key: SecretStr | None = Field(
        default=None, validation_alias="CLOUDFLARE_SECRET_ACCESS_KEY"
    )
    r2_assets_bucket: str = "octopoda-catalog-assets"
    #: Bucket for plans/export bundles on the same R2 account. Unset = reuse the assets bucket
    #: (the project already owns it); set a **private** bucket in production, because the assets
    #: bucket is published through the CDN for icons.
    r2_artifacts_bucket: str | None = None
    # Public base URL for catalog assets (r2.dev today, a custom domain later). The catalog stores
    # object keys only, so changing this never requires a data migration.
    assets_cdn_base_url: str | None = None

    # Cloudflare AI Gateway (routes LLM calls; account + token reuse the fields above).
    cloudflare_gateway_id: str | None = None

    # LLM
    openai_api_key: str | None = None
    openai_api_base: str | None = None
    openai_model: str | None = None
    anthropic_api_key: str | None = None
    aws_region: str | None = None
    bedrock_agent_id: str | None = None
    bedrock_agent_alias_id: str | None = None
    bedrock_agent_role_arn: str | None = None
    action_group_lambda_arn: str | None = None
    tool_gateway_url: str | None = None
    tool_gateway_token: SecretStr | None = None
    planner_model_id: str | None = None
    # Gateway model: "{provider}/{model}" or "dynamic/{route}" (see agents/infrastructure/llm.py).
    llm_model: str = "workers-ai/@cf/meta/llama-3.3-70b-instruct-fp8-fast"
    #: Who thinks for the agents: `mock` is fully local; `langgraph` requires an OpenAI-compatible
    #: provider or AWS Bedrock configuration.
    agents_runtime: Literal["mock", "langgraph"] = "mock"
    #: Pause between streamed steps of a mock run (makes the studio stream watchable in demos).
    agents_step_delay_ms: int = 0
    agents_run_timeout_seconds: float = 120.0
    #: MCP server (POST /v1/mcp): tools switched off for every client, and a per-caller limit.
    mcp_disabled_tools: list[str] = []
    mcp_calls_per_minute: int = 120
    llm_max_tokens: int = 4096
    llm_timeout_seconds: float = 120

    @model_validator(mode="after")
    def _require_secret_outside_local(self) -> "Settings":
        if self.environment in {"staging", "production"} and self.auth_jwt_secret is None:
            raise ValueError("AUTH_JWT_SECRET must be set when ENVIRONMENT is staging/production")
        return self

    def jwt_secret(self) -> str:
        """Signing key. A fixed, clearly-labelled default is used only for local development."""
        if self.auth_jwt_secret is not None:
            return self.auth_jwt_secret.get_secret_value()
        return "octopoda-local-dev-secret-change-me"  # local-only fallback


@lru_cache
def get_settings() -> Settings:
    return Settings()
