"""LLM client adapter: LangChain chat models routed through Cloudflare AI Gateway.

Uses the gateway's OpenAI-compatible endpoint:
``https://gateway.ai.cloudflare.com/v1/{account}/{gateway}/compat``. The model name is
``{provider}/{model}`` or ``dynamic/{route}``, so switching models is a settings/dashboard change.
An OpenAI-compatible base (``OPENAI_API_BASE``/``OPENAI_API_KEY``) takes precedence (local dev,
a self-hosted proxy).

``GatewayModelRouter`` picks the model per agent: ``AGENTS_MODELS[agent]``, else the agent's tier
(``AGENTS_MODEL_STRONG`` for planner/iac/security/reviewer, ``AGENTS_MODEL_FAST`` for the rest),
else the default model.
"""

from __future__ import annotations

from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from pydantic import SecretStr

from app.core.config import Settings
from app.modules.agents.domain.value_objects import EMBEDDING_DIMENSIONS

GATEWAY_BASE = "https://gateway.ai.cloudflare.com/v1"
STRONG_AGENTS = frozenset({"planner", "iac", "security", "reviewer"})


class LlmNotConfiguredError(RuntimeError):
    pass


def gateway_base_url(settings: Settings) -> str:
    if not (settings.cloudflare_account_id and settings.cloudflare_gateway_id):
        raise LlmNotConfiguredError("ACCOUNT_ID and CLOUDFLARE_GATEWAY_ID must be set")
    return f"{GATEWAY_BASE}/{settings.cloudflare_account_id}/{settings.cloudflare_gateway_id}/compat"


def llm_configured(settings: Settings) -> bool:
    if settings.openai_api_key or settings.openai_api_base:
        return True
    return bool(
        settings.cloudflare_account_id and settings.cloudflare_gateway_id and settings.cloudflare_api_token
    )


def default_model(settings: Settings) -> str:
    if settings.openai_api_key or settings.openai_api_base:
        return settings.openai_model or "gpt-4.1-mini"
    return settings.llm_model


def build_chat_model(settings: Settings, *, model: str | None = None) -> ChatOpenAI:
    if settings.openai_api_key or settings.openai_api_base:
        return ChatOpenAI(
            model=model or settings.openai_model or "gpt-4.1-mini",
            base_url=settings.openai_api_base,
            api_key=settings.openai_api_key or "not-required",
            temperature=0,
            max_completion_tokens=settings.llm_max_tokens,
            timeout=settings.llm_timeout_seconds,
            max_retries=2,
            stream_usage=True,
        )
    if settings.cloudflare_api_token is None:
        raise LlmNotConfiguredError("CLOUDFLARE_API_TOKEN must be set")
    return ChatOpenAI(
        model=model or settings.llm_model,
        base_url=gateway_base_url(settings),
        api_key=settings.cloudflare_api_token,
        temperature=0,
        max_completion_tokens=settings.llm_max_tokens,
        timeout=settings.llm_timeout_seconds,
        max_retries=2,
        stream_usage=True,
    )


def build_embeddings(settings: Settings) -> Embeddings | None:
    """Embeddings for RAG through the same gateway, or ``None`` when not configured."""
    model = settings.agents_embedding_model
    if not model or not llm_configured(settings):
        return None
    if settings.openai_api_key or settings.openai_api_base:
        return OpenAIEmbeddings(
            model=model,
            openai_api_base=settings.openai_api_base,
            openai_api_key=SecretStr(settings.openai_api_key or "not-required"),
            dimensions=EMBEDDING_DIMENSIONS,
            check_embedding_ctx_length=False,
        )
    return OpenAIEmbeddings(
        model=model,
        openai_api_base=gateway_base_url(settings),
        openai_api_key=settings.cloudflare_api_token,
        dimensions=EMBEDDING_DIMENSIONS,
        check_embedding_ctx_length=False,
    )


class GatewayModelRouter:
    """``graph.models.ModelRouter`` over the gateway: one cached client per model name."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._cache: dict[str, BaseChatModel] = {}

    @property
    def configured(self) -> bool:
        return llm_configured(self._settings)

    def name_for(self, agent: str) -> str:
        settings = self._settings
        tier = settings.agents_model_strong if agent in STRONG_AGENTS else settings.agents_model_fast
        return settings.agents_models.get(agent) or tier or default_model(settings)

    def model_for(self, agent: str) -> BaseChatModel | None:
        if not self.configured:
            return None
        name = self.name_for(agent)
        if name not in self._cache:
            try:
                self._cache[name] = build_chat_model(self._settings, model=name)
            except LlmNotConfiguredError:
                return None
        return self._cache[name]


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
