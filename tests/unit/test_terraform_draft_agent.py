"""TerraformDraftAgent with a scripted fake chat model (no network)."""

import json
from collections.abc import Sequence
from typing import Any

import pytest
from langchain_aws import ChatBedrockConverse
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field, SecretStr

from app.core.config import Settings
from app.modules.agents.application.dto import TerraformDraft
from app.modules.agents.application.services import TerraformDraftAgent, TerraformDraftError
from app.modules.agents.infrastructure.llm import (
    GatewayModelRouter,
    LlmNotConfiguredError,
    build_chat_model,
)

DRAFT = {
    "summary": "Private S3 bucket with versioning.",
    "provider": "aws",
    "resources": ["aws_s3_bucket.main", "aws_s3_bucket_versioning.main"],
    "files": [{"path": "main.tf", "content": 'resource "aws_s3_bucket" "main" {}\n'}],
    "assumptions": [],
}


class ScriptedChatModel(BaseChatModel):
    """Returns queued AIMessages in order and records the prompts it received."""

    responses: list[AIMessage]
    calls: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> "ScriptedChatModel":
        return self  # tool schemas are irrelevant to the fake; responses are pre-scripted

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.calls.append(list(messages))
        return ChatResult(generations=[ChatGeneration(message=self.responses.pop(0))])


def tool_call(args: dict[str, Any]) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": "TerraformDraft", "args": args, "id": "c1"}])


def model(*responses: AIMessage) -> ScriptedChatModel:
    return ScriptedChatModel(responses=list(responses))


async def test_returns_typed_draft_from_tool_call() -> None:
    fake = model(tool_call(DRAFT))
    draft = await TerraformDraftAgent(fake).draft("private bucket")

    assert isinstance(draft, TerraformDraft)
    assert draft.resources == ["aws_s3_bucket.main", "aws_s3_bucket_versioning.main"]
    assert draft.files[0].path == "main.tf"
    system, human = fake.calls[0]
    assert "never run plan or apply" in str(system.content)
    assert human.content == "private bucket"


async def test_falls_back_to_json_in_message_text() -> None:
    fenced = f"```json\n{json.dumps(DRAFT)}\n```"
    draft = await TerraformDraftAgent(model(AIMessage(content=fenced))).draft("bucket")
    assert draft.provider == "aws"


async def test_repairs_once_with_error_feedback() -> None:
    fake = model(AIMessage(content='{"summary": "x",'), tool_call(DRAFT))
    draft = await TerraformDraftAgent(fake, max_attempts=2).draft("bucket")

    assert draft.summary == DRAFT["summary"]
    assert len(fake.calls) == 2
    retry = fake.calls[1]
    assert retry[-2].type == "ai" and retry[-2].content == '{"summary": "x",'
    assert "could not be used" in str(retry[-1].content)


async def test_raises_after_max_attempts() -> None:
    fake = model(AIMessage(content="not json"), AIMessage(content="still not json"))
    with pytest.raises(TerraformDraftError, match="does not match TerraformDraft"):
        await TerraformDraftAgent(fake, max_attempts=2).draft("bucket")
    assert len(fake.calls) == 2


async def test_rejects_schema_violations() -> None:
    bad = {**DRAFT, "unexpected": True}
    with pytest.raises(TerraformDraftError):
        await TerraformDraftAgent(model(tool_call(bad), tool_call(bad))).draft("bucket")


async def test_rejects_empty_request() -> None:
    with pytest.raises(ValueError):
        await TerraformDraftAgent(model()).draft("   ")


def test_empty_optional_files_are_dropped() -> None:
    draft = TerraformDraft.model_validate(
        {
            **DRAFT,
            "files": [
                {"path": "main.tf", "content": 'resource "aws_s3_bucket" "main" {}\n'},
                {"path": "variables.tf", "content": "  \n"},
            ],
        }
    )
    assert [item.path for item in draft.files] == ["main.tf"]


def test_build_chat_model_targets_gateway_compat() -> None:
    settings = Settings(
        environment="test",
        ACCOUNT_ID="acc123",
        cloudflare_gateway_id="gw",
        cloudflare_api_token=SecretStr("token"),
        openai_api_key=None,
        openai_api_base=None,
        openrouter_api_key=None,
        llm_model="dynamic/route",
    )
    chat = build_chat_model(settings)
    assert chat.openai_api_base == "https://gateway.ai.cloudflare.com/v1/acc123/gw/compat"
    assert chat.model_name == "dynamic/route"
    assert build_chat_model(settings, model="openai/gpt-4.1").model_name == "openai/gpt-4.1"


def test_build_chat_model_prefers_openrouter_over_gateway() -> None:
    settings = Settings(
        environment="test",
        _env_file=None,
        ACCOUNT_ID="acc123",
        cloudflare_gateway_id="gw",
        cloudflare_api_token=SecretStr("token"),
        openrouter_api_key=SecretStr("or-key"),
    )
    chat = build_chat_model(settings)
    assert chat.openai_api_base == "https://openrouter.ai/api/v1"
    assert chat.model_name == "deepseek/deepseek-v4.1-flash-1017"
    assert chat.openai_api_key is not None and chat.openai_api_key.get_secret_value() == "or-key"


def test_model_router_supports_direct_bedrock_models_without_openrouter() -> None:
    settings = Settings(
        environment="test",
        _env_file=None,
        aws_region="us-west-2",
        openai_api_key=None,
        openai_api_base=None,
        openrouter_api_key=None,
        cloudflare_api_token=None,
        cloudflare_account_id=None,
        cloudflare_gateway_id=None,
        agents_model_strong="bedrock/anthropic.claude-3-7-sonnet-20250219-v1:0",
    )

    router = GatewayModelRouter(settings)
    model = router.model_for("planner")

    assert router.configured
    assert isinstance(model, ChatBedrockConverse)
    assert model.model == "anthropic.claude-3-7-sonnet-20250219-v1:0"
    assert model.region_name == "us-west-2"
    assert router.model_for("chat") is None


def test_build_chat_model_requires_configuration() -> None:
    settings = Settings(
        environment="test",
        _env_file=None,
        ACCOUNT_ID=None,
        cloudflare_gateway_id=None,
        cloudflare_api_token=SecretStr("token"),
    )
    with pytest.raises(LlmNotConfiguredError):
        build_chat_model(settings)
