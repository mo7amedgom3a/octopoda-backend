"""Agents value objects."""

from enum import StrEnum

EMBEDDING_DIMENSIONS = 1024  # workers-ai/@cf/baai/bge-m3 (the gateway's reachable embedding model)


class SessionStatus(StrEnum):
    ACTIVE = "active"
    WAITING = "waiting"  # interrupted for human approval
    CLOSED = "closed"
    ERROR = "error"


class MessageRole(StrEnum):
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"
    SYSTEM = "system"


class AgentRunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"


class ToolCallStatus(StrEnum):
    RUNNING = "running"  # a sandbox check in flight (recorded at start; finished in place)
    OK = "ok"
    ERROR = "error"
    DENIED = "denied"  # disabled tool / missing scope / apply attempt


class PolicyDecision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"


class AgentKind(StrEnum):
    """The specialist agents of the MVP (backlog A1-A8). The runtime decides how each one thinks:
    the deterministic mock or the LangGraph graphs; the API and the tools stay the same."""

    PLANNER = "planner"  # A1 supervisor: routes and merges into one proposal
    CHAT = "chat"  # A2 co-pilot: answers, hands change requests to the planner
    IAC = "iac"  # A3 architect: .octo patch -> compile -> validate -> repair -> propose
    SECURITY = "security"  # A4: explains findings, proposes fixes
    COST = "cost"  # A5: cost drivers, saving proposals with a delta
    REVIEWER = "reviewer"  # A6 gate: validation, blast radius, destructive ops
    ADVISOR = "advisor"  # A8 reliability: DLQ, multi-AZ, backups
    CLASSIFIER = "classifier"  # A7: proposes catalog kinds for imported `generic` components
    REPO = "repo"  # A9: reads a bound repository in a sandbox, plans it and fixes what blocks the plan
    TERRAFORM = "terraform"  # A10: writes the Terraform generation plan a person approves
    ASSESS = "assess"  # onboarding: security, cost, reliability and review of a proposal (report only)
