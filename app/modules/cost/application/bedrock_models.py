"""Sample Bedrock model rates for the optional model-inference estimate.

Model inference is deliberately **not** part of the default estimate: the model and the token
volume vary per deployment and change often. The infrastructure estimate includes AgentCore
runtime, vectors, logs and the rest; this table only powers the opt-in "include model tokens"
what-if. New models can be added here and to ``rate_cards/aws/bedrock_models.yaml`` without
changing the engine.
"""

from dataclasses import dataclass

DEFAULT_MODEL = "claude-3-5-sonnet"


@dataclass(frozen=True, slots=True)
class BedrockModel:
    id: str
    label: str
    input_per_token: float
    output_per_token: float


MODELS: dict[str, BedrockModel] = {
    "claude-3-5-sonnet": BedrockModel("claude-3-5-sonnet", "Claude 3.5 Sonnet", 0.000003, 0.000015),
    "claude-3-haiku": BedrockModel("claude-3-haiku", "Claude 3 Haiku", 0.00000025, 0.00000125),
    "deepseek-v3.2": BedrockModel("deepseek-v3.2", "DeepSeek V3.2", 0.00000062, 0.00000185),
    "deepseek-r1": BedrockModel("deepseek-r1", "DeepSeek R1", 0.00000135, 0.0000054),
    "nova-pro": BedrockModel("nova-pro", "Amazon Nova Pro", 0.0000008, 0.0000032),
}

#: Foundation-model ids as they appear in a Bedrock agent/configuration.
ALIASES: dict[str, str] = {
    "anthropic.claude-3-5-sonnet-20240620-v1:0": "claude-3-5-sonnet",
    "anthropic.claude-3-5-sonnet-20241022-v2:0": "claude-3-5-sonnet",
    "anthropic.claude-3-haiku-20240307-v1:0": "claude-3-haiku",
    "anthropic.claude-3-sonnet-20240229-v1:0": "claude-3-5-sonnet",
    "deepseek.v3.2": "deepseek-v3.2",
    "deepseek.v3": "deepseek-v3.2",
    "deepseek.r1-v1:0": "deepseek-r1",
    "us.deepseek.r1-v1:0": "deepseek-r1",
    "amazon.nova-pro-v1:0": "nova-pro",
}


def resolve_model(value: str | None) -> BedrockModel:
    """Model id, alias or ARN fragment → a table entry; unknown ids use the default."""
    key = (value or "").strip()
    if not key:
        return MODELS[DEFAULT_MODEL]
    lookup = key.lower()
    if lookup in MODELS:
        return MODELS[lookup]
    if lookup in ALIASES:
        return MODELS[ALIASES[lookup]]
    for alias, model_id in ALIASES.items():
        if alias in lookup:
            return MODELS[model_id]
    return MODELS[DEFAULT_MODEL]
