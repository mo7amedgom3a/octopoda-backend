"""Insights value objects."""

from enum import StrEnum


class CostStatus(StrEnum):
    """Why an architecture does (or does not) carry a monthly cost on a dashboard."""

    PRICED = "priced"  # a saved estimate exists
    NOT_SCANNED = "not_scanned"  # no finished run, so nothing was priced yet
    UNSUPPORTED_REGION = "unsupported_region"  # no prices loaded for the architecture's region
    UNSUPPORTED_PROVIDER = "unsupported_provider"  # the provider is not priced at all
    NO_ESTIMATE = "no_estimate"  # scanned, priced region, but no estimate was saved


SEVERITIES: tuple[str, ...] = ("critical", "high", "medium", "low", "info")
