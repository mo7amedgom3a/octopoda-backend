"""Agents application DTOs.

``TerraformDraft`` is the typed contract the LLM must return (via ``with_structured_output``).
Every field is required and has no default so the schema works with strict JSON-schema mode.
"""

from pydantic import BaseModel, ConfigDict, Field


class TerraformFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(description="Relative file path, e.g. 'main.tf' or 'variables.tf'.")
    content: str = Field(description="Complete HCL content of the file, without markdown fences.")


class TerraformDraft(BaseModel):
    """A proposed Terraform configuration. A draft only: nothing is planned or applied."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(description="One or two sentences describing what the configuration does.")
    provider: str = Field(description="Primary Terraform provider, e.g. 'aws'.")
    resources: list[str] = Field(description="Every resource address declared, e.g. 'aws_s3_bucket.main'.")
    files: list[TerraformFile] = Field(description="The Terraform files that make up the draft.")
    assumptions: list[str] = Field(
        description="Assumptions made where the request was ambiguous (empty list if none)."
    )
