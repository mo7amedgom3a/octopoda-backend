"""Projects value objects."""

from enum import StrEnum


class Environment(StrEnum):
    DEV = "dev"
    STAGING = "staging"
    PROD = "prod"
    OTHER = "other"


class ScopeLevel(StrEnum):
    """Where an architecture target lives in the provider hierarchy (aliases only, never real ids)."""

    ACCOUNT = "account"
    PROJECT = "project"
    SUBSCRIPTION = "subscription"
    RESOURCE_GROUP = "resource_group"
