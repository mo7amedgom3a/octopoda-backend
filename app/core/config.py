"""Application settings loaded from environment variables (see .env.example)."""

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _secret_value(value: SecretStr | None) -> str | None:
    """An unset secret and an empty env var are the same thing: not configured."""
    if value is None:
        return None
    return value.get_secret_value() or None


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
    cors_origins: list[str] = Field(default_factory=lambda: ["*"])
    #: Public origin of this API (e.g. ``https://api.octopoda.io`` or a tunnel URL). Used for the
    #: absolute MCP endpoint in client setup snippets; unset = derive it from the request.
    public_api_url: str | None = None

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
    # Temporal Cloud: set the API key to connect over TLS to TEMPORAL_API_ENDPOINT, in the cloud
    # namespace (shared with the execution engine, which reads the same variables).
    temporal_api_key: SecretStr | None = None
    temporal_api_endpoint: str | None = None
    temporal_cloud_namespace: str | None = Field(
        default=None, validation_alias=AliasChoices("TEMPORAL_CLOUD_NAMESPACE", "EXEC_TEMPORAL_NAMESPACE")
    )

    @property
    def temporal_cloud(self) -> bool:
        return bool(self.temporal_api_key and self.temporal_api_key.get_secret_value())

    @property
    def temporal_target(self) -> tuple[str, str]:
        """``(host, namespace)`` to connect to: Temporal Cloud when an API key is set."""
        if self.temporal_cloud:
            return (
                self.temporal_api_endpoint or self.temporal_host,
                self.temporal_cloud_namespace or self.temporal_namespace,
            )
        return self.temporal_host, self.temporal_namespace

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
    #: `local`: subprocess on this host (dev/tests). `execution`: Temporal + execution node.
    #: `http`: POST the scan to the execution node's scan API (separate hosts, no Temporal).
    evidence_sandbox_backend: Literal["local", "execution", "http"] = "local"
    #: The node's scan API (`EXEC_SCAN_LISTEN` behind Caddy) and its service token.
    execution_scan_url: str | None = None
    execution_scan_token: SecretStr | None = None
    execution_scan_timeout_seconds: float = 900.0
    evidence_scan_timeout_seconds: int = 300
    evidence_scan_ttl_seconds: int = 900
    evidence_max_tool_output_bytes: int = 1_000_000
    #: OPA policy directory (conftest). Unset = the OPA step is skipped.
    evidence_opa_policy_dir: str | None = None
    #: Auto-scan sweeper. Projects are scanned unless they opt out (PUT /v1/projects/{p}/scan-policy).
    #: The sweeper itself is off by default so tests and one-off processes never start background
    #: scans; `.env.example` (and every deployment) turns it on.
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
    #: OpenRouter (OpenAI-compatible). Takes precedence over the Cloudflare AI Gateway for chat.
    openrouter_api_key: SecretStr | None = None
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_model: str = "deepseek/deepseek-v4.1-flash-1017"
    anthropic_api_key: str | None = None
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
    #: Gateway model per tier ("{provider}/{model}"); empty falls back to `openai_model`/`llm_model`.
    #: `strong` thinks for planner/iac/security/reviewer, `fast` for chat/cost/advisor/classifier.
    agents_model_strong: str | None = None
    agents_model_fast: str | None = None
    #: Per-agent override, e.g. {"iac": "anthropic/claude-sonnet-5-5"}.
    agents_models: dict[str, str] = {}
    #: Per-agent output cap overriding ``LLM_MAX_TOKENS``: the Terraform planner answers with a
    #: whole generation spec (variables, tests, README), which does not fit 4k tokens.
    agents_max_tokens: dict[str, int] = {"terraform": 12_000}
    #: Price per 1k tokens in micro-dollars, keyed by model: {"model": [input, output]}.
    agents_model_prices: dict[str, list[int]] = {}
    #: Token budget of one run (model input + output); past it the agents finish deterministically.
    agents_run_token_budget: int = 60_000
    agents_max_repairs: int = 3
    #: Model ↔ tool round trips of one tool loop (chat and specialists).
    agents_max_tool_steps: int = 6
    #: Run agents as a Temporal `AgentRunWorkflow` (checkpointed, resumable, human-in-the-loop).
    agents_durable: bool = False
    #: Postgres DSN for the LangGraph checkpointer (psycopg form); defaults to `database_url`.
    agents_checkpoint_dsn: str | None = None
    #: How long an interrupted run waits for the person before the session closes.
    agents_interrupt_timeout_seconds: int = 86_400
    #: Let A3/A6 verify a draft in the sandbox (render + `tofu validate`) before proposing.
    agents_sandbox_verify: bool = False
    agents_sandbox_calls_per_run: int = 6  # a design + 2 sandbox repairs, per design round
    #: RAG embeddings through the gateway (OpenAI-compatible, 1536 dimensions), e.g.
    #: "openai/text-embedding-3-small". Without it `search_knowledge` is keyword-only.
    agents_embedding_model: str | None = None
    #: Weekly Temporal Schedule that re-ingests the knowledge corpus (`make agents-ingest` by hand).
    agents_knowledge_ingest_enabled: bool = False
    #: The repository analyst (A9): a sandboxed read/plan/fix loop over a bound repository. Off by
    #: default; without a model it only proves the plan and never edits.
    agents_repo_analyst: bool = False
    agents_repo_max_steps: int = 12
    agents_repo_max_fixes: int = 2
    agents_repo_token_budget: int = 40_000
    agents_repo_explore_files: int = 200
    agents_knowledge_schedule_cron: str = "30 3 * * 1"  # Mondays 03:30 UTC
    #: MCP server (POST /v1/mcp): tools switched off for every client, and a per-caller limit.
    # GitHub App (git integration phase 2). Off by default: without an App the module serves the
    # mock source only. The private key and the webhook secret are deployment secrets, never stored.
    github_enabled: bool = False
    github_app_id: int | None = None
    github_app_private_key: SecretStr | None = None
    #: Alternatively, the path of the downloaded ``.pem`` (e.g. ``/run/secrets/github-app.pem``).
    github_app_private_key_path: str | None = None
    github_webhook_secret: SecretStr | None = None
    github_app_slug: str = ""
    github_api_url: str = "https://api.github.com"
    #: Where GitHub sends the browser after an install (the UI's connections page).
    github_setup_redirect_url: str | None = None
    github_archive_max_bytes: int = 40 * 1024 * 1024
    github_webhook_max_bytes: int = 2_000_000
    github_webhooks_per_minute: int = 600
    #: Two-way sync: the sweeper that pushes applied versions to each binding's managed folder
    #: (one rolling PR). Off by default, like the evidence auto-scan: it plans in the sandbox.
    git_export_enabled: bool = False
    git_export_interval_seconds: float = 15.0
    git_export_quiet_seconds: int = 30
    git_export_max_per_sweep: int = 3
    #: Guardrails for applying a merged repository change without a person (auto-apply).
    git_auto_apply_max_removals: int = 10
    git_auto_apply_max_ops: int = 150

    mcp_disabled_tools: list[str] = []
    mcp_calls_per_minute: int = 120
    llm_max_tokens: int = 4096
    llm_timeout_seconds: float = 120

    @model_validator(mode="after")
    def _require_secret_outside_local(self) -> "Settings":
        if self.environment in {"staging", "production"} and self.auth_jwt_secret is None:
            raise ValueError("AUTH_JWT_SECRET must be set when ENVIRONMENT is staging/production")
        return self

    @model_validator(mode="after")
    def _require_llm_for_langgraph(self) -> "Settings":
        """Outside local/test, `langgraph` must not silently fall back to the mock runtime."""
        if self.agents_runtime != "langgraph" or self.environment not in {"staging", "production"}:
            return self
        openai = bool(self.openai_api_key or self.openai_api_base or self.openrouter_api_key)
        gateway = bool(
            self.cloudflare_account_id and self.cloudflare_gateway_id and self.cloudflare_api_token
        )
        bedrock = any(
            model and model.startswith("bedrock/") and model.removeprefix("bedrock/").strip()
            for model in [
                *self.agents_models.values(),
                self.agents_model_strong,
                self.agents_model_fast,
            ]
        )
        if not (openai or gateway or bedrock):
            raise ValueError(
                "AGENTS_RUNTIME=langgraph needs an OpenAI-compatible provider, OpenRouter, "
                "Cloudflare AI Gateway, or an AGENTS_MODEL_* value prefixed with bedrock/"
            )
        return self

    @model_validator(mode="after")
    def _require_scan_api_for_http(self) -> "Settings":
        if self.evidence_sandbox_backend == "http":
            if not self.execution_scan_url or self.execution_scan_token is None:
                raise ValueError(
                    "EXECUTION_SCAN_URL and EXECUTION_SCAN_TOKEN are required when "
                    "EVIDENCE_SANDBOX_BACKEND=http"
                )
            if self.execution_scan_timeout_seconds <= 0:
                raise ValueError("EXECUTION_SCAN_TIMEOUT_SECONDS must be positive")
            if self.environment in {"staging", "production"} and not (
                self.execution_scan_url or ""
            ).startswith("https://"):
                raise ValueError("EXECUTION_SCAN_URL must use HTTPS outside local/test")
        return self

    @model_validator(mode="after")
    def _require_github_credentials_when_enabled(self) -> "Settings":
        if not self.github_enabled:
            return self
        missing = [
            name
            for name, value in (
                ("GITHUB_APP_ID", self.github_app_id),
                ("GITHUB_APP_PRIVATE_KEY", self.github_private_key()),
                ("GITHUB_WEBHOOK_SECRET", _secret_value(self.github_webhook_secret)),
                ("GITHUB_APP_SLUG", self.github_app_slug or None),
            )
            if value in (None, "")
        ]
        if missing:
            raise ValueError(f"GITHUB_ENABLED requires: {', '.join(missing)}")
        if self.environment in {"staging", "production"} and not self.github_api_url.startswith("https://"):
            raise ValueError("GITHUB_API_URL must use HTTPS outside local/test")
        return self

    def github_private_key(self) -> str | None:
        """The App private key: the env value, else the file at ``GITHUB_APP_PRIVATE_KEY_PATH``."""
        inline = _secret_value(self.github_app_private_key)
        if inline:
            return inline
        if not self.github_app_private_key_path:
            return None
        from pathlib import Path  # noqa: PLC0415 - only needed when a key file is configured

        path = Path(self.github_app_private_key_path)
        try:
            return path.read_text(encoding="utf-8").strip() or None
        except OSError:
            # The same .env serves the container (``/run/secrets/…``) and host tooling (tests,
            # scripts): a path that only exists in the container resolves to ``secrets/<name>``
            # next to the backend, and is simply absent when neither exists.
            fallback = Path(__file__).resolve().parents[2] / "secrets" / path.name
            if fallback.is_file():
                return fallback.read_text(encoding="utf-8").strip() or None
            return None

    def jwt_secret(self) -> str:
        """Signing key. A fixed, clearly-labelled default is used only for local development."""
        if self.auth_jwt_secret is not None:
            return self.auth_jwt_secret.get_secret_value()
        return "octopoda-local-dev-secret-change-me"  # local-only fallback


@lru_cache
def get_settings() -> Settings:
    return Settings()
