"""Amazon Bedrock client factory.

Credentials are resolved exclusively by boto3's standard provider chain. This module never
accepts, stores or logs customer credentials.
"""

from boto3 import client
from botocore.client import BaseClient


def build_bedrock_runtime(region_name: str | None = None) -> BaseClient:
    return client("bedrock-runtime", region_name=region_name)
