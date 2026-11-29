"""Domain event names written to ``core.outbox_events`` (the relay is M-RT-01)."""

GRAPH_PATCHED = "graph.patched"
CHANGE_SET_STATUS = "change_set.status"
CONFLICT_DETECTED = "conflict.detected"
PROPOSAL_CREATED = "proposal.created"
PROPOSAL_UPDATED = "proposal.updated"

AGGREGATE_ARCHITECTURE = "architecture"
AGGREGATE_CHANGE_SET = "change_set"
AGGREGATE_PROPOSAL = "proposal"

__all__ = [
    "AGGREGATE_ARCHITECTURE",
    "AGGREGATE_CHANGE_SET",
    "AGGREGATE_PROPOSAL",
    "CHANGE_SET_STATUS",
    "CONFLICT_DETECTED",
    "GRAPH_PATCHED",
    "PROPOSAL_CREATED",
    "PROPOSAL_UPDATED",
]
