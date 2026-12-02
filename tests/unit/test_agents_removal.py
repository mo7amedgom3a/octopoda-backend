"""Explicit removals are deterministic and refuse ambiguity (``skills/removal.py``)."""

from app.modules.agents.application.skills.removal import match

COMPONENTS = [
    {"id": "cmp_vpc", "handle": "main", "parentId": None},
    {"id": "cmp_private", "handle": "private-a", "parentId": "cmp_vpc"},
    {"id": "cmp_orders", "handle": "orders", "parentId": "cmp_private"},
    {"id": "cmp_queue", "handle": "orders-queue", "parentId": None},
]


def test_a_single_explicit_handle_is_removed() -> None:
    assert match("Remove the orders Lambda function", COMPONENTS) == COMPONENTS[2]


def test_a_quoted_handle_wins_over_other_words() -> None:
    assert match("Remove `orders-queue`, not the orders function", COMPONENTS) == COMPONENTS[3]


def test_two_candidate_handles_are_ambiguous() -> None:
    assert match("Remove orders-queue and orders", COMPONENTS) is None


def test_a_container_with_live_children_is_refused() -> None:
    # `main` has `private-a` as a child: cascading a subtree is not a one-shot removal.
    assert match("Remove the main VPC", COMPONENTS) is None


def test_a_request_without_a_removal_verb_is_not_a_removal() -> None:
    assert match("Why does orders exist?", COMPONENTS) is None


def test_an_unknown_handle_is_not_a_removal() -> None:
    assert match("Remove the billing queue", COMPONENTS) is None
