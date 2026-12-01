"""LLM client adapter: a LangChain chat model routed through Cloudflare AI Gateway.

Uses the gateway's OpenAI-compatible endpoint:
``https://gateway.ai.cloudflare.com/v1/{account}/{gateway}/compat``. The model name is
``{provider}/{model}`` or ``dynamic/{route}``, so switching models is a settings/dashboard change.
"""

from langchain_openai import ChatOpenAI

from app.core.config import Settings

GATEWAY_BASE = "https://gateway.ai.cloudflare.com/v1"


class LlmNotConfiguredError(RuntimeError):
    pass


def gateway_base_url(settings: Settings) -> str:
    if not (settings.cloudflare_account_id and settings.cloudflare_gateway_id):
        raise LlmNotConfiguredError("ACCOUNT_ID and CLOUDFLARE_GATEWAY_ID must be set")
    return f"{GATEWAY_BASE}/{settings.cloudflare_account_id}/{settings.cloudflare_gateway_id}/compat"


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
    )
