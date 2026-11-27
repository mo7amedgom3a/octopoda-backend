"""Agents application services.

``TerraformDraftAgent`` is a minimal single-step agent: request → typed ``TerraformDraft``.
It depends only on LangChain's ``BaseChatModel`` interface, so the concrete client (Cloudflare
AI Gateway, OpenAI, a fake in tests) is injected by the caller.

Structured output uses ``with_structured_output(..., include_raw=True)``. Some gateway models
(e.g. Workers AI gpt-oss) answer a tool-call request with the JSON in the message text instead
of a tool call; in that case the text is validated against the same schema as a fallback.
If the output still does not validate, the agent retries with the error fed back (bounded by
``max_attempts``) — a one-step version of the planned validate → repair loop.
"""

import re
from typing import Any, Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from langchain_core.runnables import Runnable
from pydantic import ValidationError

from app.modules.agents.application.dto import TerraformDraft

StructuredOutputMethod = Literal["function_calling", "json_schema", "json_mode"]

SYSTEM_PROMPT = """\
You are Octopoda's infrastructure assistant. You write small, correct Terraform drafts.

Rules:
- Pin providers in a `terraform {{ required_providers {{ ... }} }}` block; never put `version`
  inside a `provider` block.
- Use current provider resources (for AWS provider v5+, configure S3 versioning, encryption and
  public-access blocks as separate resources, not inline blocks).
- Never include credentials, account IDs or secrets; use variables for anything environment
  specific.
- File contents are raw HCL without markdown fences.
- List resources as full addresses (`<type>.<name>`).
- You only propose code. You never run plan or apply.
"""

REPAIR_PROMPT = """\
Your previous answer could not be used: {error}
Return the complete answer again, valid for the required schema."""

_FENCE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL)


class TerraformDraftError(RuntimeError):
    """The model did not return a valid ``TerraformDraft``."""

    def __init__(self, message: str, *, raw_text: str = "") -> None:
        super().__init__(message)
        self.raw_text = raw_text


def _text_of(message: BaseMessage | None) -> str:
    if message is None:
        return ""
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") if isinstance(part, dict) else str(part) for part in content)


def _coerce(result: dict[str, Any]) -> TerraformDraft:
    parsed = result.get("parsed")
    if isinstance(parsed, TerraformDraft):
        return parsed
    if isinstance(parsed, dict):
        return TerraformDraft.model_validate(parsed)

    text = _text_of(result.get("raw"))
    if match := _FENCE.match(text):
        text = match.group(1)
    if not text.strip():
        error = result.get("parsing_error")
        raise TerraformDraftError(f"model returned no structured output (parsing_error={error!r})")
    try:
        return TerraformDraft.model_validate_json(text)
    except ValidationError as exc:
        raise TerraformDraftError(
            f"model output does not match TerraformDraft: {exc}", raw_text=text
        ) from exc


class TerraformDraftAgent:
    def __init__(
        self,
        model: BaseChatModel,
        *,
        method: StructuredOutputMethod = "function_calling",
        max_attempts: int = 2,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        prompt = ChatPromptTemplate.from_messages(
            [
                ("system", SYSTEM_PROMPT),
                ("human", "{request}"),
                MessagesPlaceholder("repair", optional=True),
            ]
        )
        structured = model.with_structured_output(TerraformDraft, method=method, include_raw=True)
        self._chain: Runnable[dict[str, Any], Any] = prompt | structured
        self._max_attempts = max_attempts

    async def draft(self, request: str) -> TerraformDraft:
        if not request.strip():
            raise ValueError("request must not be empty")
        inputs: dict[str, Any] = {"request": request}
        for attempt in range(1, self._max_attempts + 1):
            try:
                result = await self._chain.ainvoke(inputs)
            except Exception as exc:  # provider errors surface as one typed failure
                raise TerraformDraftError(f"model call failed: {exc}") from exc
            try:
                return _coerce(result)
            except TerraformDraftError as exc:
                if attempt == self._max_attempts:
                    raise
                inputs["repair"] = [
                    ("ai", exc.raw_text or "(no usable output)"),
                    ("human", REPAIR_PROMPT.format(error=str(exc)[:2000])),
                ]
        raise AssertionError("unreachable")
