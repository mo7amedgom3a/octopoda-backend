"""The agent catalog (A1-A8) and the planner's routing table, shared by every runtime.

``GET /v1/agents`` lists ``AGENT_SPECS``; the contract test checks that each spec's tools exist.
Specialists never call ``propose_changes`` themselves: the run's single ``finalize`` step does,
after the A6 reviewer gate, so a run creates at most one proposal whichever agent leads it.
"""

from __future__ import annotations

from app.modules.agents.application.skills.intent import Intent
from app.modules.agents.ports.outbound import AgentSpec

#: Read tools every reasoning agent may use to look around.
READ_TOOLS: tuple[str, ...] = (
    "get_architecture",
    "inspect_github_repository",
    "query_components",
    "list_kinds",
    "get_kind",
    "placement_options",
)
#: Progressive-disclosure skill loading (``skills/``, ``application/skill_library.py``).
SKILL_TOOLS: tuple[str, ...] = ("activate_skill", "read_skill_resource")
#: Skill namespaces per agent: what its prompt's ``<available_skills>`` index lists.
TERRAFORM_SKILLS: tuple[str, ...] = ("vendor/hashicorp/terraform", "platform/octo-to-terraform")
COST_SKILLS: tuple[str, ...] = ("platform/cost-levers",)
#: Draft verification in the sandbox (optional, ``AGENTS_SANDBOX_VERIFY``).
VERIFY_TOOLS: tuple[str, ...] = ("render_terraform", "sandbox_validate")
#: The Terraform planner's tools (A10): context, check, sandbox test, save a draft.
TF_PLAN_TOOLS: tuple[str, ...] = (
    "terraform_plan_context",
    "check_terraform_spec",
    "verify_terraform_spec",
    "save_terraform_plan",
)
#: What finalize uses on behalf of the leading agent.
FINALIZE_TOOLS: tuple[str, ...] = (
    "validate_changes",
    "get_blast_radius",
    "propose_changes",
    "get_proposal_impact",
    "diff_terraform",
)

AGENT_SPECS: tuple[AgentSpec, ...] = (
    AgentSpec(
        "planner",
        "A1",
        "Planner",
        "Turns a request into a plan, delegates to specialists and merges their work into one proposal.",
        (*READ_TOOLS, *FINALIZE_TOOLS),
        "plan + one proposal",
    ),
    AgentSpec(
        "chat",
        "A2",
        "Co-pilot",
        "Answers questions about the architecture, its cost and findings; "
        "hands change requests to the planner.",
        (
            *READ_TOOLS,
            "get_estimate",
            "get_findings",
            "get_sync_health",
            "get_blast_radius",
            "search_knowledge",
            "render_terraform",
            "sandbox_scan",
        ),
        "answer with sources",
    ),
    AgentSpec(
        "iac",
        "A3",
        "Architect",
        "Writes a .octo patch for the request, compiles and repairs it (≤3), and proposes the change.",
        (*READ_TOOLS, "parse_dsl", "compile_dsl", *FINALIZE_TOOLS, *VERIFY_TOOLS, *SKILL_TOOLS),
        "proposal (ghost diff)",
        TERRAFORM_SKILLS,
    ),
    AgentSpec(
        "security",
        "A4",
        "Security",
        "Explains the open findings and proposes fixes for the rule types it knows.",
        ("get_findings", "sandbox_scan", "get_architecture", "search_knowledge", *FINALIZE_TOOLS),
        "findings summary + fix proposal",
    ),
    AgentSpec(
        "cost",
        "A5",
        "Cost",
        "Explains the cost drivers and proposes savings (Graviton, log retention) with the delta.",
        ("get_estimate", "get_architecture", "search_knowledge", *FINALIZE_TOOLS, *SKILL_TOOLS),
        "cost report + saving proposal",
        COST_SKILLS,
    ),
    AgentSpec(
        "reviewer",
        "A6",
        "Reviewer",
        "Gate before a proposal reaches you: validation, destructive ops, blast radius (≤3 repair loops).",
        ("validate_changes", "get_blast_radius", "get_proposal_impact", *VERIFY_TOOLS, "sandbox_scan"),
        "pass/fail + reasons",
    ),
    AgentSpec(
        "assess",
        "A6+",
        "Assessor",
        "Assesses a proposal before it is accepted (repository onboarding): security in the sandbox, "
        "cost and levers, reliability gaps and a review verdict. Proposes nothing.",
        (
            "get_architecture",
            "get_proposal_architecture",
            "get_proposal_impact",
            "get_estimate",
            "get_findings",
            "sandbox_scan",
        ),
        "assessment report",
    ),
    AgentSpec(
        "classifier",
        "A7",
        "Import classifier",
        "Proposes catalog kinds for imported generic components (retyped in place, with confidence).",
        ("get_architecture", "query_components", "list_kinds", "get_kind", *FINALIZE_TOOLS),
        "classification proposal",
    ),
    AgentSpec(
        "advisor",
        "A8",
        "Reliability advisor",
        "Finds reliability gaps (dead-letter queues, Multi-AZ, backups, single-AZ networks).",
        ("get_architecture", "sandbox_scan", "get_findings", "search_knowledge", *FINALIZE_TOOLS),
        "advice + proposal",
    ),
    AgentSpec(
        "repo",
        "A9",
        "Repository analyst",
        "Reads a bound repository in a sandbox, proves a credential-free plan and fixes what blocks it.",
        (),  # it acts through the sandbox (ls/rg/read/tofu/write), not the chat tool belt
        "corrected Terraform + fix PR",
    ),
    AgentSpec(
        "terraform",
        "A10",
        "Terraform planner",
        "Plans how the architecture's Terraform is parameterised and packaged (variables, outputs, "
        "tags, environments, tests), tests it in the sandbox and saves a plan for you to approve.",
        ("get_architecture", "get_kind", *TF_PLAN_TOOLS, *SKILL_TOOLS),
        "generation plan (draft)",
        TERRAFORM_SKILLS,
    ),
)

NAMES: dict[str, str] = {spec.kind: spec.name for spec in AGENT_SPECS}
#: Agents the planner can delegate to (each produces a ``Draft``).
SPECIALISTS: tuple[str, ...] = ("iac", "security", "cost", "advisor")


def route(intent: Intent) -> list[str]:
    """The planner's routing table (the mock router and the LangGraph fallback)."""
    steps: list[str] = []
    if intent.builds:
        steps.append("iac")
    if intent.security or intent.production:
        steps.append("security")
    if intent.cost or intent.production:
        steps.append("cost")
    if intent.reliability or intent.production:
        steps.append("advisor")
    return steps or ["iac"]


def proposal_title(lead: str, text: str) -> str:
    if lead == "planner":
        return f"Agent: {text.strip().rstrip('.')[:180]}"
    return {
        "iac": f"Architect: {text.strip()[:170]}",
        "security": "Security fixes from open findings",
        "cost": "Cost savings",
        "advisor": "Reliability improvements",
        "classifier": "Classify imported components",
    }.get(lead, "Agent proposal")


__all__ = [
    "AGENT_SPECS",
    "FINALIZE_TOOLS",
    "NAMES",
    "READ_TOOLS",
    "SPECIALISTS",
    "TF_PLAN_TOOLS",
    "VERIFY_TOOLS",
    "proposal_title",
    "route",
]
