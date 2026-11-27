"""TerraformDraftAgent against the real Cloudflare AI Gateway.

Skipped unless ACCOUNT_ID, CLOUDFLARE_GATEWAY_ID and CLOUDFLARE_API_TOKEN are configured.
Model: ``LLM_MODEL`` (default in settings). Costs one or two small LLM calls.
"""

import pytest

from app.core.config import get_settings
from app.modules.agents.application.services import TerraformDraftAgent
from app.modules.agents.infrastructure.llm import build_chat_model

settings = get_settings()
pytestmark = pytest.mark.skipif(
    not (settings.cloudflare_account_id and settings.cloudflare_gateway_id and settings.cloudflare_api_token),
    reason="Cloudflare AI Gateway not configured",
)


async def test_drafts_private_s3_bucket() -> None:
    agent = TerraformDraftAgent(build_chat_model(settings))
    draft = await agent.draft(
        "A private S3 bucket in me-central-1 with versioning and AES256 encryption, AWS provider ~> 5.0."
    )

    assert draft.provider.lower() == "aws"
    assert draft.files and all(f.path.endswith(".tf") and f.content.strip() for f in draft.files)
    hcl = "\n".join(f.content for f in draft.files)
    assert "```" not in hcl
    assert 'resource "aws_s3_bucket"' in hcl
    assert any(r.startswith("aws_s3_bucket") for r in draft.resources)
