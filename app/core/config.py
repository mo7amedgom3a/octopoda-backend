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
    # Gateway model: "{provider}/{model}" or "dynamic/{route}" (see agents/infrastructure/llm.py).
    llm_model: str = "workers-ai/@cf/meta/llama-3.3-70b-instruct-fp8-fast"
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
