"""LLM client adapter: LangChain chat models over configured providers.

Provider precedence for chat:

1. A model prefixed ``bedrock/`` uses the native AWS Bedrock Converse API and AWS credentials.
2. An OpenAI-compatible base (``OPENAI_API_BASE``/``OPENAI_API_KEY``): local dev, a self-hosted proxy.
3. OpenRouter (``OPENROUTER_API_KEY``), default model ``OPENROUTER_MODEL``
   (``deepseek/deepseek-v4.1-flash-1017``).
4. Cloudflare AI Gateway's compat endpoint:
   ``https://gateway.ai.cloudflare.com/v1/{account}/{gateway}/compat``, with model names
   ``{provider}/{model}`` or ``dynamic/{route}``.

Embeddings prefer the OpenAI-compatible base, then the Cloudflare gateway, then OpenRouter, so a
Workers AI embedding model keeps working while chat runs on OpenRouter.

``GatewayModelRouter`` picks the model per agent: ``AGENTS_MODELS[agent]``, else the agent's tier
(``AGENTS_MODEL_STRONG`` for planner/iac/security/reviewer, ``AGENTS_MODEL_FAST`` for the rest),
else the default model.
"""

from __future__ import annotations

from langchain_aws import ChatBedrockConverse
from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from pydantic import SecretStr

from app.core.config import Settings
from app.modules.agents.domain.value_objects import EMBEDDING_DIMENSIONS

GATEWAY_BASE = "https://gateway.ai.cloudflare.com/v1"
BEDROCK_PREFIX = "bedrock/"
STRONG_AGENTS = frozenset({"planner", "iac", "security", "reviewer", "terraform"})


class LlmNotConfiguredError(RuntimeError):
    pass


def _openai_compatible(settings: Settings) -> bool:
    return bool(settings.openai_api_key or settings.openai_api_base)


def _openrouter_key(settings: Settings) -> SecretStr | None:
    key = settings.openrouter_api_key
    return key if key is not None and key.get_secret_value() else None


def _cloudflare_key(settings: Settings) -> SecretStr | None:
    if settings.cloudflare_account_id and settings.cloudflare_gateway_id:
        return settings.cloudflare_api_token
    return None


def _bedrock_model(model: str | None) -> str | None:
    if model and model.startswith(BEDROCK_PREFIX):
        model_id = model.removeprefix(BEDROCK_PREFIX).strip()
        return model_id or None
    return None


def _has_bedrock_model(settings: Settings) -> bool:
    configured_models = [
        *settings.agents_models.values(),
        settings.agents_model_strong,
        settings.agents_model_fast,
    ]
    return any(_bedrock_model(model) for model in configured_models)


def gateway_base_url(settings: Settings) -> str:
    if not (settings.cloudflare_account_id and settings.cloudflare_gateway_id):
        raise LlmNotConfiguredError("ACCOUNT_ID and CLOUDFLARE_GATEWAY_ID must be set")
    return f"{GATEWAY_BASE}/{settings.cloudflare_account_id}/{settings.cloudflare_gateway_id}/compat"


def llm_configured(settings: Settings) -> bool:
    return (
        _openai_compatible(settings)
        or bool(_openrouter_key(settings) or _cloudflare_key(settings))
        or _has_bedrock_model(settings)
    )


def default_model(settings: Settings) -> str:
    if _openai_compatible(settings):
        return settings.openai_model or "gpt-4.1-mini"
    if _openrouter_key(settings):
        return settings.openrouter_model
    return settings.llm_model


def _chat(
    *,
    model: str,
    base_url: str | None,
    api_key: SecretStr | str,
    settings: Settings,
    max_tokens: int | None = None,
) -> ChatOpenAI:
    return ChatOpenAI(
        model=model,
        base_url=base_url,
        api_key=api_key if isinstance(api_key, SecretStr) else SecretStr(api_key),
        temperature=0,
        max_completion_tokens=max_tokens or settings.llm_max_tokens,
        timeout=settings.llm_timeout_seconds,
        max_retries=2,
        stream_usage=True,
    )


def build_chat_model(
    settings: Settings, *, model: str | None = None, max_tokens: int | None = None
) -> BaseChatModel:
    """``max_tokens`` overrides ``LLM_MAX_TOKENS`` (an agent with a long structured answer)."""
    if model_id := _bedrock_model(model):
        return ChatBedrockConverse(
            model_id=model_id,
            region_name=settings.aws_region,
            temperature=0,
            max_tokens=max_tokens or settings.llm_max_tokens,
            timeout=settings.llm_timeout_seconds,
            max_retries=2,
            streaming=True,
        )
    if _openai_compatible(settings):
        return _chat(
            model=model or settings.openai_model or "gpt-4.1-mini",
            base_url=settings.openai_api_base,
            api_key=settings.openai_api_key or "not-required",
            settings=settings,
            max_tokens=max_tokens,
        )
    if openrouter_key := _openrouter_key(settings):
        return _chat(
            model=model or settings.openrouter_model,
            base_url=settings.openrouter_base_url,
            api_key=openrouter_key,
            settings=settings,
            max_tokens=max_tokens,
        )
    if settings.cloudflare_api_token is None:
        raise LlmNotConfiguredError("OPENROUTER_API_KEY or CLOUDFLARE_API_TOKEN must be set")
    return _chat(
        model=model or settings.llm_model,
        base_url=gateway_base_url(settings),
        api_key=settings.cloudflare_api_token,
        settings=settings,
        max_tokens=max_tokens,
    )


def build_embeddings(settings: Settings) -> Embeddings | None:
    """Embeddings for RAG, or ``None`` when not configured."""
    model = settings.agents_embedding_model
    if not model or not llm_configured(settings):
        return None
    base: str | None
    if _openai_compatible(settings):
        base, key = settings.openai_api_base, SecretStr(settings.openai_api_key or "not-required")
    elif cloudflare_key := _cloudflare_key(settings):
        base, key = gateway_base_url(settings), cloudflare_key
    elif openrouter_key := _openrouter_key(settings):
        base, key = settings.openrouter_base_url, openrouter_key
    else:
        return None
    return OpenAIEmbeddings(
        model=model,
        openai_api_base=base,
        openai_api_key=key,
        dimensions=EMBEDDING_DIMENSIONS,
        check_embedding_ctx_length=False,
    )


class GatewayModelRouter:
    """``graph.models.ModelRouter`` over the configured provider: one cached client per model name."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._cache: dict[tuple[str, int | None], BaseChatModel] = {}

    @property
    def configured(self) -> bool:
        return llm_configured(self._settings)

    def name_for(self, agent: str) -> str:
        settings = self._settings
        tier = settings.agents_model_strong if agent in STRONG_AGENTS else settings.agents_model_fast
        return settings.agents_models.get(agent) or tier or default_model(settings)

    def model_for(self, agent: str) -> BaseChatModel | None:
        name = self.name_for(agent)
        has_compat_provider = (
            _openai_compatible(self._settings)
            or _openrouter_key(self._settings) is not None
            or _cloudflare_key(self._settings) is not None
        )
        if not self.configured or (_bedrock_model(name) is None and not has_compat_provider):
            return None
        max_tokens = self._settings.agents_max_tokens.get(agent)
        key = (name, max_tokens)
        if key not in self._cache:
            try:
                self._cache[key] = build_chat_model(self._settings, model=name, max_tokens=max_tokens)
            except LlmNotConfiguredError:
                return None
        return self._cache[key]


__all__ = [
    "GATEWAY_BASE",
    "GatewayModelRouter",
    "LlmNotConfiguredError",
    "build_chat_model",
    "build_embeddings",
    "default_model",
    "gateway_base_url",
    "llm_configured",
]
