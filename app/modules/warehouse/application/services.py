"""Warehouse use cases: change-set submit/validate/read, conflict resolution, proposals.

One public method per use case. No ``commit`` here: the API layer owns the transaction boundary
(``app.core.db.unit_of_work.get_write_session``), so a request either fully happens or leaves
nothing behind.

The submit sequence (the contract, made concrete):

    authz → replay → ensure_head → insert change set → validate → conflict detect →
    claim revision → apply (savepoint) → commit

Validation and conflict detection are read-only, so a rejected change set consumes no revision.
Rejections, conflicts and stale bases are *returned*, not raised: their change-set rows must still
be committed (WH6), and the stored status decides the HTTP code on a later replay.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ConflictError, ForbiddenError, NotFoundError, OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.modules.warehouse.application import policy
from app.modules.warehouse.application.dto import (
    ApplyResult,
    ChangeScope,
    ComponentView,
    GraphView,
    ProposalPage,
    ProposalView,
    ResolveResult,
    ValidationReport,
)
from app.modules.warehouse.application.serialization import public_ops
from app.modules.warehouse.application.validation import ChangeSetValidator
from app.modules.warehouse.domain import events
from app.modules.warehouse.domain.change_set import codes
from app.modules.warehouse.domain.change_set.conflict import detect
from app.modules.warehouse.domain.change_set.envelope import ChangeSetRequest, canonical_hash
from app.modules.warehouse.domain.change_set.ops import ComponentAdd, EdgeAdd
from app.modules.warehouse.domain.change_set.pipeline import (
    Plan,
    TouchedPath,
    connection_document,
    content_document,
    content_hash,
    graph_hash,
)
from app.modules.warehouse.domain.entities import (
    ChangeSet,
    Component,
    ComponentRevision,
    Conflict,
    ConnectionRevision,
    Proposal,
    ProvenanceRecord,
    RevisionEntry,
)
from app.modules.warehouse.domain.graph import blast_radius
from app.modules.warehouse.domain.provenance import authority_for
from app.modules.warehouse.domain.repositories import (
    ChangeSetRepository,
    ConflictRepository,
    GraphRepository,
    LiveGraph,
    OutboxMessage,
    ProposalRepository,
    ProvenanceRepository,
)
from app.modules.warehouse.domain.value_objects import (
    ChangeOrigin,
    ChangeSetStatus,
    ConflictStatus,
    GraphSubject,
    Lifecycle,
    ProposalDiff,
    ProposalImpact,
    ProposalStatus,
    Resolution,
    ValidationIssue,
    ValidationResult,
)
from app.modules.warehouse.ports.outbound import VersionRecord, VersionsPort
from app.shared.audit import AuditAction, AuditEntry, AuditOutcome, AuditTrail, NullAuditTrail
from app.shared.authz import ActorContext
from app.shared.clock import utcnow
from app.shared.pagination import CursorKey, clamp_limit, decode_cursor, encode_cursor
from app.shared.sync import NullSyncReporter, SyncComponent, SyncFinish, SyncOutcome, SyncReporter, SyncStart
from app.shared.vocabulary import ActorType, Severity

#: Bumped when the stored revision document changes shape; versions read it back.
SCHEMA_VERSION = "1"

#: Terminal change-set states that are audited (``validated``/``proposed`` are not decisions).
_STATUS_ACTIONS: dict[ChangeSetStatus, AuditAction] = {
    ChangeSetStatus.APPLIED: AuditAction.CHANGE_SET_APPLIED,
    ChangeSetStatus.REJECTED: AuditAction.CHANGE_SET_REJECTED,
    ChangeSetStatus.CONFLICTED: AuditAction.CHANGE_SET_CONFLICTED,
}

#: Proposal origins that report to Sync Health (the adapter is the proposer).
_PROPOSING_ADAPTERS: dict[ChangeOrigin, SyncComponent] = {
    ChangeOrigin.MCP: SyncComponent.MCP,
    ChangeOrigin.AGENT: SyncComponent.AGENTS,
}


class ChangeSetService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        graph: GraphRepository,
        change_sets: ChangeSetRepository,
        provenance: ProvenanceRepository,
        proposals: ProposalRepository,
        conflicts: ConflictRepository,
        validator: ChangeSetValidator,
        versions: VersionsPort | None = None,
        audit: AuditTrail | None = None,
        sync: SyncReporter | None = None,
    ) -> None:
        self._session = session
        self._versions = versions
        self._audit = audit or NullAuditTrail()
        self._sync = sync or NullSyncReporter()
        self._graph = graph
        self._change_sets = change_sets
        self._provenance = provenance
        self._proposals = proposals
        self._conflicts = conflicts
        self._validator = validator

    # --- change sets -----------------------------------------------------------------------

    async def submit(
        self,
        actor: ActorContext,
        scope: ChangeScope,
        request: ChangeSetRequest,
        *,
        idempotency_key: str,
    ) -> ApplyResult:
        policy.require_write(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        policy.ensure_active(scope.archived)

        fingerprint = canonical_hash(
            base_revision=request.base_revision,
            source=request.source,
            origin=request.origin,
            ops=request.ops,
        )
        existing = await self._change_sets.get_by_key(actor.org_id, idempotency_key)
        if existing is not None:
            return await self._replay(existing, fingerprint)

        await self._graph.ensure_head(actor.org_id, scope.architecture_id)
        change_set = ChangeSet(
            org_id=actor.org_id,
            project_id=scope.project_id,
            architecture_id=scope.architecture_id,
            base_revision=request.base_revision,
            origin=request.origin,
            actor_type=actor.actor.type,
            actor_id=actor.actor.id,
            actor=actor.actor,
            source=request.source,
            idempotency_key=idempotency_key,
            ops=request.ops,
            status=ChangeSetStatus.PROPOSED,
            approval_required=False,
            rebaseable=False,
            auto_apply=True,
        )
        await self._change_sets.insert(change_set)

        current = await self._current_revision(scope.org_id, scope.architecture_id)
        plan, validation = await self._validator.run(
            org_id=scope.org_id,
            architecture_id=scope.architecture_id,
            ops=request.ops,
            revision=current + 1,
        )
        change_set.validation = validation
        if plan is None:
            return await self._mark_rejected(change_set, validation)

        live = await self._graph.load_live_graph(scope.org_id, scope.architecture_id)
        conflicts = detect(
            plan,
            request.ops,
            await self._provenance.list_for_subjects(
                scope.org_id,
                scope.architecture_id,
                [touched.subject_id for touched in plan.touched_paths],
            ),
            live,
            org_id=scope.org_id,
            architecture_id=scope.architecture_id,
            change_set_id=change_set.id,
            incoming_authority=authority_for(request.origin),
            source=request.source,
            revision=current + 1,
        )
        if conflicts:
            return await self._mark_conflicted(change_set, validation, conflicts)

        return await self._apply(change_set, plan)

    async def replay_by_key(
        self, actor: ActorContext, scope: ChangeScope, idempotency_key: str
    ) -> ApplyResult | None:
        """The stored outcome for a key, for callers that cannot rebuild the exact ops (the canvas
        translates against the *current* graph). ``None`` = the key is unused."""
        policy.require_write(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        existing = await self._change_sets.get_by_key(actor.org_id, idempotency_key)
        if existing is None:
            return None
        if existing.architecture_id != scope.architecture_id:
            raise ConflictError(
                "This Idempotency-Key was already used for another architecture",
                code=codes.ERROR_IDEMPOTENCY_MISMATCH,
            )
        fingerprint = canonical_hash(
            base_revision=existing.base_revision,
            source=existing.source,
            origin=existing.origin,
            ops=existing.ops,
        )
        return await self._replay(existing, fingerprint)

    async def validate(
        self,
        actor: ActorContext,
        scope: ChangeScope,
        request: ChangeSetRequest,
    ) -> ValidationReport:
        """Dry run: same pipeline, nothing persisted (not even the head row)."""
        policy.require_write(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        policy.ensure_active(scope.archived)
        current = await self._current_revision(scope.org_id, scope.architecture_id)
        _plan, validation = await self._validator.run(
            org_id=scope.org_id,
            architecture_id=scope.architecture_id,
            ops=request.ops,
            revision=current + 1,
        )
        return ValidationReport(
            ok=validation.ok,
            issues=tuple(validation.issues),
            current_revision=current,
        )

    async def get_change_set(self, actor: ActorContext, change_set: ChangeSet) -> ChangeSet:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, change_set.project_id)
        return change_set

    async def resolve(
        self,
        actor: ActorContext,
        change_set: ChangeSet,
        *,
        resolution: Resolution,
        reason: str | None = None,
    ) -> ResolveResult:
        policy.require_write(actor)
        policy.ensure_project_visible(actor, change_set.project_id)
        if resolution == Resolution.MERGE:
            raise OctopodaError(
                "merge needs a three-way patch, which P2 does not implement; choose mine or theirs",
                code=codes.ERROR_INVALID_OP,
                status_code=400,
                paths=["resolution"],
            )
        if change_set.status != ChangeSetStatus.CONFLICTED:
            raise ConflictError(
                f"Change set is {change_set.status.value}, not conflicted",
                code=codes.ERROR_CONFLICT,
            )
        conflicts = [
            conflict
            for conflict in await self._conflicts.list_for_change_set(change_set.id)
            if conflict.status.value == "open"
        ]
        now = utcnow()
        user_id = policy.user_id_of(actor)

        if resolution == Resolution.MINE:
            for conflict in conflicts:
                conflict.status = ConflictStatus.RESOLVED
                conflict.resolution = Resolution.MINE
                conflict.resolved_by = user_id
                conflict.resolved_at = now
            await self._conflicts.update_many(conflicts)
            change_set.status = ChangeSetStatus.SUPERSEDED
            change_set.rejection_reason = _clean_reason(reason) or "kept the user's value"
            await self._change_sets.update(change_set)
            await self._emit_status(change_set)
            await self._audit_resolution(actor, change_set, Resolution.MINE, conflicts, None)
            return ResolveResult(resolution=Resolution.MINE, conflicts=tuple(conflicts))

        result, fix = await self._reapply_as_fix(actor, change_set)
        for conflict in conflicts:
            conflict.status = ConflictStatus.RESOLVED
            conflict.resolution = Resolution.THEIRS
            conflict.resolved_by = user_id
            conflict.resolved_at = now
            conflict.resolution_change_set_id = fix.id
        await self._conflicts.update_many(conflicts)
        change_set.status = ChangeSetStatus.SUPERSEDED
        await self._change_sets.update(change_set)
        await self._emit_status(change_set)
        await self._audit_resolution(actor, change_set, Resolution.THEIRS, conflicts, fix.id)
        return ResolveResult(
            resolution=Resolution.THEIRS,
            conflicts=tuple(conflicts),
            change_set_id=fix.id,
            revision=result.revision,
        )

    # --- proposals -------------------------------------------------------------------------

    async def propose(
        self,
        actor: ActorContext,
        scope: ChangeScope,
        request: ChangeSetRequest,
        *,
        title: str,
        rationale: str | None = None,
        idempotency_key: str | None = None,
    ) -> ProposalView:
        policy.require_propose(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        policy.ensure_active(scope.archived)
        if idempotency_key is not None:
            existing = await self._change_sets.get_by_key(scope.org_id, idempotency_key)
            if existing is not None and existing.architecture_id == scope.architecture_id:
                proposal = await self._proposals.get_by_change_set(scope.org_id, existing.id)
                if proposal is not None:
                    return ProposalView(proposal=proposal, change_set=existing)
        current = await self._current_revision(scope.org_id, scope.architecture_id)
        plan, validation = await self._validator.run(
            org_id=scope.org_id,
            architecture_id=scope.architecture_id,
            ops=request.ops,
            revision=current + 1,
        )
        if plan is None:
            raise _rejected_error(validation)
        base_revision = request.base_revision
        if base_revision < current:
            # The head moved while the caller (an agent run, an import) was working. Its ops still
            # validate on the head; they carry over unless they touch a path written since.
            overlaps = await self._overlaps(scope.org_id, scope.architecture_id, plan, base_revision)
            if overlaps:
                raise _stale_error(base_revision, current, overlaps)
            base_revision = current

        live = await self._graph.load_live_graph(scope.org_id, scope.architecture_id)
        now = utcnow()
        change_set = ChangeSet(
            org_id=scope.org_id,
            project_id=scope.project_id,
            architecture_id=scope.architecture_id,
            base_revision=base_revision,
            origin=request.origin,
            actor_type=actor.actor.type,
            actor_id=actor.actor.id,
            actor=actor.actor,
            source=request.source,
            idempotency_key=idempotency_key or f"prp-{uuid.uuid4().hex}",
            ops=request.ops,
            status=ChangeSetStatus.VALIDATED,
            approval_required=False,
            rebaseable=False,
            auto_apply=False,
            validation=validation,
            validated_at=now,
        )
        await self._change_sets.insert(change_set)
        proposal = Proposal(
            org_id=scope.org_id,
            architecture_id=scope.architecture_id,
            change_set_id=change_set.id,
            title=_clean_title(title),
            rationale=rationale,
            created_by=actor.actor,
            client=actor.actor.client,
            status=ProposalStatus.OPEN,
            diff=_diff(plan, live),
            impact=_impact(plan, live),
        )
        await self._proposals.insert(proposal)
        await self._graph.write_outbox(
            OutboxMessage(
                org_id=scope.org_id,
                event_type=events.PROPOSAL_CREATED,
                aggregate_type=events.AGGREGATE_PROPOSAL,
                aggregate_id=proposal.id,
                architecture_id=scope.architecture_id,
                payload={
                    "proposalId": encode(IdPrefix.PROPOSAL, proposal.id),
                    "changeSetId": encode(IdPrefix.CHANGE_SET, change_set.id),
                    "status": proposal.status.value,
                },
            )
        )
        await self._emit_status(change_set)
        await self._audit.record(
            AuditEntry(
                org_id=scope.org_id,
                actor=actor.actor,
                action=AuditAction.PROPOSAL_CREATED,
                subject_type="proposal",
                subject_id=encode(IdPrefix.PROPOSAL, proposal.id),
                project_id=scope.project_id,
                architecture_id=scope.architecture_id,
                detail={
                    "changeSetId": encode(IdPrefix.CHANGE_SET, change_set.id),
                    "origin": change_set.origin.value,
                    "title": proposal.title,
                    "ops": len(change_set.ops),
                },
            )
        )
        component = _PROPOSING_ADAPTERS.get(change_set.origin)
        if component is not None:
            await self._sync.record(
                SyncStart(
                    org_id=scope.org_id,
                    project_id=scope.project_id,
                    component=component,
                    trigger=f"{component.value}.propose",
                    architecture_id=scope.architecture_id,
                ),
                SyncFinish(outcome=SyncOutcome.SUCCEEDED, change_set_id=change_set.id),
            )
        return ProposalView(proposal=proposal, change_set=change_set, validation=validation)

    async def accept(self, actor: ActorContext, proposal: Proposal) -> ApplyResult:
        policy.require_person_writer(actor)
        change_set = await self._proposal_change_set(proposal)
        policy.ensure_project_visible(actor, change_set.project_id)
        return await self._accept(actor, proposal, change_set)

    async def accept_import(
        self, actor: ActorContext, proposal: Proposal, *, since_revision: int | None
    ) -> ApplyResult:
        """Accept a repository import as the system (git auto-apply), never anything else.

        Only an open ``terraform-import`` proposal qualifies: a person's, an agent's or a canvas
        change always waits for a person. On top of the stale check every accept makes, nothing it
        touches may have changed since ``since_revision`` (the platform edits git has not seen yet,
        i.e. since the last export): such an overlap is returned as a conflict, never merged.
        """
        if actor.actor.type is not ActorType.SYSTEM:
            raise ForbiddenError("Only the system accepts imports on its own", code=codes.ERROR_FORBIDDEN)
        change_set = await self._proposal_change_set(proposal)
        if change_set.origin is not ChangeOrigin.IMPORT or change_set.source.component != "terraform-import":
            raise ForbiddenError(
                "Only a repository import can be applied without a person", code=codes.ERROR_FORBIDDEN
            )
        if since_revision is not None and since_revision < change_set.base_revision:
            current = await self._current_revision(change_set.org_id, change_set.architecture_id)
            plan, _validation = await self._validator.run(
                org_id=change_set.org_id,
                architecture_id=change_set.architecture_id,
                ops=change_set.ops,
                revision=current + 1,
            )
            overlaps = (
                await self._overlaps(change_set.org_id, change_set.architecture_id, plan, since_revision)
                if plan is not None
                else []
            )
            if overlaps:
                raise _stale_error(since_revision, current, overlaps)
        return await self._accept(actor, proposal, change_set)

    async def _accept(self, actor: ActorContext, proposal: Proposal, change_set: ChangeSet) -> ApplyResult:
        if proposal.status != ProposalStatus.OPEN:
            raise ConflictError(f"Proposal is {proposal.status.value}", code=codes.ERROR_CONFLICT)
        current = await self._current_revision(change_set.org_id, change_set.architecture_id)
        plan, validation = await self._validator.run(
            org_id=change_set.org_id,
            architecture_id=change_set.architecture_id,
            ops=change_set.ops,
            revision=current + 1,
        )
        if change_set.base_revision != current:
            overlaps = (
                await self._overlaps(
                    change_set.org_id, change_set.architecture_id, plan, change_set.base_revision
                )
                if plan is not None
                else None
            )
            if overlaps is None or overlaps:
                paths = overlaps or await self._graph.changed_paths_since(
                    change_set.org_id, change_set.architecture_id, change_set.base_revision
                )
                raise _stale_error(change_set.base_revision, current, paths)
            # Nothing it touches changed since its base: carry it onto the head (a rebase).
            change_set.base_revision = current
        if plan is None:
            raise _rejected_error(validation)
        change_set.validation = validation
        result = await self._apply(change_set, plan)
        if not result.applied:
            return result
        proposal.status = ProposalStatus.ACCEPTED
        proposal.decided_by = policy.user_id_of(actor)
        proposal.decided_at = utcnow()
        proposal.updated_at = utcnow()
        await self._proposals.update(proposal)
        await self._proposal_event(proposal)
        await self._audit_proposal(
            actor, proposal, change_set, AuditAction.PROPOSAL_ACCEPTED, revision=result.revision
        )
        return result

    async def reject(self, actor: ActorContext, proposal: Proposal, *, reason: str) -> Proposal:
        policy.require_person_writer(actor)
        change_set = await self._proposal_change_set(proposal)
        policy.ensure_project_visible(actor, change_set.project_id)
        cleaned = _clean_reason(reason)
        if cleaned is None:
            raise _validation_error("A rejection reason is required", "reason", code=codes.ERROR_INVALID_OP)
        if proposal.status != ProposalStatus.OPEN:
            raise ConflictError(f"Proposal is {proposal.status.value}", code=codes.ERROR_CONFLICT)
        now = utcnow()
        proposal.status = ProposalStatus.REJECTED
        proposal.decision_reason = cleaned
        proposal.decided_by = policy.user_id_of(actor)
        proposal.decided_at = now
        proposal.updated_at = now
        await self._proposals.update(proposal)
        change_set.status = ChangeSetStatus.REJECTED
        change_set.rejection_reason = cleaned
        await self._change_sets.update(change_set)
        await self._proposal_event(proposal)
        await self._emit_status(change_set)
        await self._audit_proposal(actor, proposal, change_set, AuditAction.PROPOSAL_REJECTED, reason=cleaned)
        return proposal

    async def list_proposals(
        self,
        actor: ActorContext,
        scope: ChangeScope,
        *,
        cursor: str | None,
        limit: int,
    ) -> ProposalPage:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        page_size = clamp_limit(limit)
        rows = await self._proposals.find(
            scope.org_id,
            scope.architecture_id,
            after=_cursor_key(cursor),
            limit=page_size + 1,
        )
        page, has_more = rows[:page_size], len(rows) > page_size
        next_cursor = (
            encode_cursor(page[-1].created_at, encode(IdPrefix.PROPOSAL, page[-1].id))
            if has_more and page
            else None
        )
        return ProposalPage(data=tuple(page), next_cursor=next_cursor)

    async def get_proposal(self, actor: ActorContext, proposal: Proposal) -> ProposalView:
        policy.require_read(actor)
        change_set = await self._proposal_change_set(proposal)
        policy.ensure_project_visible(actor, change_set.project_id)
        return ProposalView(
            proposal=proposal,
            change_set=change_set,
            validation=change_set.validation,
        )

    # --- graph reads -----------------------------------------------------------------------

    async def graph_view(self, actor: ActorContext, scope: ChangeScope) -> GraphView:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        live = await self._graph.load_live_graph(scope.org_id, scope.architecture_id)
        return GraphView(
            architecture_id=scope.architecture_id,
            revision=await self._current_revision(scope.org_id, scope.architecture_id),
            components=tuple(
                component
                for component in live.components.values()
                if component.lifecycle != Lifecycle.DELETED
            ),
            connections=tuple(
                connection
                for connection in live.connections.values()
                if connection.lifecycle != Lifecycle.DELETED
            ),
        )

    async def component_view(
        self, actor: ActorContext, scope: ChangeScope, component_id: UUID
    ) -> ComponentView:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        component = await self._graph.get_component(scope.org_id, scope.architecture_id, component_id)
        if component is None:
            raise NotFoundError("Component not found", code=codes.ERROR_NOT_FOUND)
        provenance = await self._provenance.list_for_subject(
            scope.org_id, scope.architecture_id, component_id
        )
        return ComponentView(component=component, provenance=tuple(provenance))

    async def blast_radius(
        self, actor: ActorContext, scope: ChangeScope, component_ids: Sequence[UUID]
    ) -> set[UUID]:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        live = await self._graph.load_live_graph(scope.org_id, scope.architecture_id)
        return blast_radius(live, component_ids)

    async def query_components(
        self,
        actor: ActorContext,
        scope: ChangeScope,
        *,
        kind: str | None = None,
        handle_prefix: str | None = None,
        limit: int = 50,
    ) -> list[Component]:
        policy.require_read(actor)
        policy.ensure_project_visible(actor, scope.project_id)
        live = await self._graph.load_live_graph(scope.org_id, scope.architecture_id)
        matches = [
            component
            for component in live.components.values()
            if component.lifecycle != Lifecycle.DELETED
            and (kind is None or component.resource_type_key == kind)
            and (handle_prefix is None or component.handle.startswith(handle_prefix))
        ]
        matches.sort(key=lambda component: component.handle)
        return matches[: max(1, min(limit, 500))]

    # --- apply -----------------------------------------------------------------------------

    async def _apply(self, change_set: ChangeSet, plan: Plan) -> ApplyResult:
        """Claim ``base_revision + 1`` and persist the plan; every writer goes through here.

        The claim is the serialisation point (it is what makes two concurrent applies safe), so it
        belongs to the one method that writes — submit, accept and a ``theirs`` fix all call it.
        """
        await self._graph.ensure_head(change_set.org_id, change_set.architecture_id)
        claimed = await self._graph.claim_revision(change_set.architecture_id, change_set.base_revision)
        if claimed is None:
            return await self._mark_stale(change_set, change_set.base_revision)

        live = await self._graph.load_live_graph(change_set.org_id, change_set.architecture_id)
        try:
            async with self._session.begin_nested():
                version_id = await self._persist(change_set, plan, live, claimed)
        except IntegrityError:
            issue = ValidationIssue(
                code=codes.ERROR_CONFLICT,
                message=(
                    "a unique graph constraint was violated by a concurrent change; "
                    "refetch the graph and resubmit"
                ),
                severity=Severity.HIGH,
                blocking=True,
            )
            validation = ValidationResult(ok=False, issues=[issue], checked_at=utcnow())
            change_set.status = ChangeSetStatus.REJECTED
            change_set.validation = validation
            change_set.rejection_reason = issue.message
            await self._change_sets.update(change_set)
            await self._emit_status(change_set)
            return ApplyResult(
                change_set=change_set,
                status=ChangeSetStatus.REJECTED,
                issues=tuple(validation.issues),
                error_code=codes.ERROR_CONFLICT,
            )
        await self._resync_open_proposals(change_set, claimed)
        return ApplyResult(
            change_set=change_set,
            status=ChangeSetStatus.APPLIED,
            revision=change_set.applied_revision,
            version_id=version_id,
            component_ids={
                temp: subject_id
                for temp, (subject, subject_id) in plan.id_map.items()
                if subject == GraphSubject.COMPONENT
            },
            connection_ids={
                temp: subject_id
                for temp, (subject, subject_id) in plan.id_map.items()
                if subject == GraphSubject.CONNECTION
            },
        )

    async def _persist(
        self, change_set: ChangeSet, plan: Plan, live: LiveGraph, revision: int
    ) -> UUID | None:
        now = utcnow()
        org_id = change_set.org_id
        architecture_id = change_set.architecture_id

        for subject_id, component in plan.components.items():
            document = content_document(component)
            component.current_revision_id = await self._graph.store_component_revision(
                ComponentRevision(
                    org_id=org_id,
                    architecture_id=architecture_id,
                    subject_id=subject_id,
                    content_hash=content_hash(document),
                    document=document,
                    schema_version=SCHEMA_VERSION,
                )
            )
            component.updated_at = now
            await self._graph.save_component(component)

        for subject_id, connection in plan.connections.items():
            document = connection_document(connection)
            connection.current_revision_id = await self._graph.store_connection_revision(
                ConnectionRevision(
                    org_id=org_id,
                    architecture_id=architecture_id,
                    subject_id=subject_id,
                    content_hash=content_hash(document),
                    document=document,
                    schema_version=SCHEMA_VERSION,
                )
            )
            connection.updated_at = now
            await self._graph.save_connection(connection)

        await self._provenance.upsert_many(_provenance_rows(change_set, plan, revision, now))

        digest = graph_hash(
            {**live.components, **plan.components},
            {**live.connections, **plan.connections},
        )
        await self._graph.append_revision(
            RevisionEntry(
                architecture_id=architecture_id,
                revision=revision,
                org_id=org_id,
                change_set_id=change_set.id,
                ops=plan.resolved_ops,
                changed_component_ids=list(plan.changed_component_ids),
                changed_connection_ids=list(plan.changed_connection_ids),
                actor=change_set.actor,
                source=change_set.source,
                graph_hash=digest,
                applied_at=now,
            )
        )
        await self._graph.update_head(architecture_id, graph_hash=digest, change_set_id=change_set.id)
        version_id = await self._record_version(change_set, plan, live, revision, digest)

        change_set.status = ChangeSetStatus.APPLIED
        change_set.applied_revision = revision
        change_set.applied_at = now
        change_set.validated_at = now
        await self._change_sets.update(change_set)
        await self._graph.write_outbox(
            OutboxMessage(
                org_id=org_id,
                event_type=events.GRAPH_PATCHED,
                aggregate_type=events.AGGREGATE_ARCHITECTURE,
                aggregate_id=architecture_id,
                architecture_id=architecture_id,
                revision=revision,
                payload={
                    "revision": revision,
                    "changeSetId": encode(IdPrefix.CHANGE_SET, change_set.id),
                    "versionId": encode(IdPrefix.VERSION, version_id) if version_id else None,
                    "ops": public_ops(plan.resolved_ops),
                    "changedIds": {
                        "components": [
                            encode(IdPrefix.COMPONENT, subject) for subject in plan.changed_component_ids
                        ],
                        "connections": [
                            encode(IdPrefix.EDGE, subject) for subject in plan.changed_connection_ids
                        ],
                    },
                },
            )
        )
        await self._emit_status(change_set, revision=revision)
        return version_id

    async def _record_version(
        self,
        change_set: ChangeSet,
        plan: Plan,
        live: LiveGraph,
        revision: int,
        digest: str,
    ) -> UUID | None:
        """Freeze the graph as a version, in this transaction (M-VER-01)."""
        if self._versions is None:
            return None
        components = {**live.components, **plan.components}
        connections = {**live.connections, **plan.connections}
        return await self._versions.record_version(
            VersionRecord(
                org_id=change_set.org_id,
                project_id=change_set.project_id,
                architecture_id=change_set.architecture_id,
                graph_revision=revision,
                graph_hash=digest,
                change_set_id=change_set.id,
                components={
                    subject_id: component.current_revision_id
                    for subject_id, component in components.items()
                    if component.lifecycle != Lifecycle.DELETED and component.current_revision_id is not None
                },
                connections={
                    subject_id: connection.current_revision_id
                    for subject_id, connection in connections.items()
                    if connection.lifecycle != Lifecycle.DELETED
                    and connection.current_revision_id is not None
                },
                actor=change_set.actor,
                message=f"{change_set.origin.value} change set",
            )
        )

    async def _reapply_as_fix(
        self, actor: ActorContext, change_set: ChangeSet
    ) -> tuple[ApplyResult, ChangeSet]:
        """``theirs``: apply the same ops as a new ``fix`` change set at the current head."""
        scope = ChangeScope(
            org_id=change_set.org_id,
            project_id=change_set.project_id,
            architecture_id=change_set.architecture_id,
        )
        current = await self._current_revision(scope.org_id, scope.architecture_id)
        fix = ChangeSet(
            org_id=scope.org_id,
            project_id=scope.project_id,
            architecture_id=scope.architecture_id,
            base_revision=current,
            origin=ChangeOrigin.FIX,
            actor_type=actor.actor.type,
            actor_id=actor.actor.id,
            actor=actor.actor,
            source=change_set.source,
            idempotency_key=f"fix-{change_set.id.hex}-{uuid.uuid4().hex[:12]}",
            ops=change_set.ops,
            status=ChangeSetStatus.PROPOSED,
            approval_required=False,
            rebaseable=False,
            auto_apply=True,
        )
        await self._change_sets.insert(fix)
        plan, validation = await self._validator.run(
            org_id=scope.org_id,
            architecture_id=scope.architecture_id,
            ops=fix.ops,
            revision=current + 1,
        )
        fix.validation = validation
        if plan is None:
            await self._mark_rejected(fix, validation)
            raise _rejected_error(validation)
        result = await self._apply(fix, plan)
        if not result.applied:
            raise ConflictError(
                "the incoming change could not be applied at the current head",
                code=codes.ERROR_CONFLICT,
                details=result.details,
            )
        return result, fix

    # --- status transitions ----------------------------------------------------------------

    async def _replay(self, change_set: ChangeSet, fingerprint: str) -> ApplyResult:
        stored = canonical_hash(
            base_revision=change_set.base_revision,
            source=change_set.source,
            origin=change_set.origin,
            ops=change_set.ops,
        )
        if stored != fingerprint:
            raise ConflictError(
                "This Idempotency-Key was already used with a different body",
                code=codes.ERROR_IDEMPOTENCY_MISMATCH,
                details={"changeSetId": encode(IdPrefix.CHANGE_SET, change_set.id)},
            )
        if change_set.status == ChangeSetStatus.APPLIED:
            component_ids, connection_ids = await self._id_map(change_set)
            return ApplyResult(
                change_set=change_set,
                status=ChangeSetStatus.APPLIED,
                revision=change_set.applied_revision,
                component_ids=component_ids,
                connection_ids=connection_ids,
            )
        if change_set.status == ChangeSetStatus.CONFLICTED:
            conflicts = await self._conflicts.list_for_change_set(change_set.id)
            return ApplyResult(
                change_set=change_set,
                status=ChangeSetStatus.CONFLICTED,
                conflicts=tuple(conflicts),
                error_code=codes.ERROR_CONFLICT,
            )
        if change_set.status == ChangeSetStatus.REJECTED:
            issues = tuple(change_set.validation.issues) if change_set.validation else ()
            return ApplyResult(
                change_set=change_set,
                status=ChangeSetStatus.REJECTED,
                issues=issues,
                error_code=_first_code(issues) or codes.ERROR_INVALID_OP,
            )
        raise ConflictError(
            f"Change set is already stored as {change_set.status.value}",
            code=codes.ERROR_CONFLICT,
            details={"changeSetId": encode(IdPrefix.CHANGE_SET, change_set.id)},
        )

    async def _id_map(self, change_set: ChangeSet) -> tuple[dict[str, UUID], dict[str, UUID]]:
        component_ids: dict[str, UUID] = {}
        connection_ids: dict[str, UUID] = {}
        if change_set.applied_revision is None:
            return component_ids, connection_ids
        entry = await self._graph.revision(change_set.architecture_id, change_set.applied_revision)
        if entry is None:
            return component_ids, connection_ids
        for op in entry.ops:
            if isinstance(op, ComponentAdd) and op.component.temp_id and op.component.id:
                component_ids[op.component.temp_id] = op.component.id
            elif isinstance(op, EdgeAdd) and op.edge.temp_id and op.edge.id:
                connection_ids[op.edge.temp_id] = op.edge.id
        return component_ids, connection_ids

    async def _mark_rejected(self, change_set: ChangeSet, validation: ValidationResult) -> ApplyResult:
        blocking = [issue for issue in validation.issues if issue.blocking]
        change_set.status = ChangeSetStatus.REJECTED
        change_set.validation = validation
        change_set.validated_at = utcnow()
        change_set.rejection_reason = blocking[0].message if blocking else "rejected"
        await self._change_sets.update(change_set)
        await self._emit_status(change_set)
        return ApplyResult(
            change_set=change_set,
            status=ChangeSetStatus.REJECTED,
            issues=tuple(validation.issues),
            error_code=_first_code(validation.issues) or codes.ERROR_INVALID_OP,
        )

    async def _mark_conflicted(
        self,
        change_set: ChangeSet,
        validation: ValidationResult,
        conflicts: list[Conflict],
    ) -> ApplyResult:
        change_set.status = ChangeSetStatus.CONFLICTED
        change_set.validation = validation
        change_set.conflict_paths = [conflict.path for conflict in conflicts]
        change_set.validated_at = utcnow()
        await self._conflicts.insert_many(conflicts)
        await self._change_sets.update(change_set)
        await self._graph.write_outbox(
            OutboxMessage(
                org_id=change_set.org_id,
                event_type=events.CONFLICT_DETECTED,
                aggregate_type=events.AGGREGATE_CHANGE_SET,
                aggregate_id=change_set.id,
                architecture_id=change_set.architecture_id,
                payload={
                    "changeSetId": encode(IdPrefix.CHANGE_SET, change_set.id),
                    "paths": change_set.conflict_paths,
                    "conflicts": len(conflicts),
                },
            )
        )
        await self._emit_status(change_set)
        return ApplyResult(
            change_set=change_set,
            status=ChangeSetStatus.CONFLICTED,
            conflicts=tuple(conflicts),
            error_code=codes.ERROR_CONFLICT,
        )

    async def _mark_stale(self, change_set: ChangeSet, base_revision: int) -> ApplyResult:
        current = await self._current_revision(change_set.org_id, change_set.architecture_id)
        paths = await self._graph.changed_paths_since(
            change_set.org_id, change_set.architecture_id, base_revision
        )
        issue = ValidationIssue(
            code=codes.ERROR_STALE_REVISION,
            message=f"baseRevision {base_revision} is not the head ({current})",
            severity=Severity.HIGH,
            blocking=True,
        )
        previous = change_set.validation
        merged = ValidationResult(
            ok=False,
            issues=[*(previous.issues if previous is not None else []), issue],
            checked_at=utcnow(),
        )
        change_set.status = ChangeSetStatus.REJECTED
        change_set.validation = merged
        change_set.validated_at = utcnow()
        change_set.rejection_reason = issue.message
        await self._change_sets.update(change_set)
        await self._emit_status(change_set)
        return ApplyResult(
            change_set=change_set,
            status=ChangeSetStatus.REJECTED,
            issues=tuple(merged.issues),
            error_code=codes.ERROR_STALE_REVISION,
            details={"currentRevision": current, "paths": paths},
        )

    # --- keeping proposals in step with the head --------------------------------------------

    async def _overlaps(
        self, org_id: UUID, architecture_id: UUID, plan: Plan, base_revision: int
    ) -> list[str]:
        """Paths the plan writes that someone else wrote after ``base_revision`` (``[]`` = the
        change still means the same thing on the head, so it can be rebased)."""
        touched = plan.touched_paths
        if not touched:
            return []
        records = await self._provenance.list_for_subjects(
            org_id, architecture_id, list({item.subject_id for item in touched})
        )
        moved = [record for record in records if record.revision > base_revision]
        return sorted(
            {
                record.path or "/"
                for record in moved
                for item in touched
                if record.subject_id == item.subject_id and _paths_overlap(record.path, item.path)
            }
        )[:50]

    async def _resync_open_proposals(self, applied: ChangeSet, revision: int) -> None:
        """The head is now ``revision``: rebase every other open proposal on this architecture
        that still applies cleanly, and announce the ones that went stale.

        Runs in the applying transaction, so the head and its open proposals move together (an
        agent's proposal never silently points at a revision the canvas has already left).
        """
        proposals = await self._proposals.find(
            applied.org_id, applied.architecture_id, after=None, limit=RESYNC_LIMIT
        )
        live: LiveGraph | None = None
        for proposal in proposals:
            if proposal.status != ProposalStatus.OPEN or proposal.change_set_id == applied.id:
                continue
            change_set = await self._change_sets.get(proposal.change_set_id)
            if change_set is None or change_set.base_revision >= revision:
                continue
            plan, validation = await self._validator.run(
                org_id=change_set.org_id,
                architecture_id=change_set.architecture_id,
                ops=change_set.ops,
                revision=revision + 1,
            )
            overlaps = (
                await self._overlaps(
                    change_set.org_id, change_set.architecture_id, plan, change_set.base_revision
                )
                if plan is not None
                else ["(no longer applies)"]
            )
            sync: dict[str, Any]
            if plan is not None and not overlaps:
                previous = change_set.base_revision
                change_set.base_revision = revision
                change_set.validation = validation
                change_set.validated_at = utcnow()
                await self._change_sets.update(change_set)
                live = live or await self._graph.load_live_graph(applied.org_id, applied.architecture_id)
                proposal.diff = _diff(plan, live)
                proposal.impact = _impact(plan, live)
                proposal.updated_at = utcnow()
                await self._proposals.update(proposal)
                sync = {"state": "rebased", "fromRevision": previous, "baseRevision": revision}
            else:
                sync = {
                    "state": "stale",
                    "baseRevision": change_set.base_revision,
                    "currentRevision": revision,
                    "paths": overlaps,
                }
            await self._proposal_event(proposal, sync=sync)

    # --- helpers ---------------------------------------------------------------------------

    async def _current_revision(self, org_id: UUID, architecture_id: UUID) -> int:
        head = await self._graph.head(org_id, architecture_id)
        return head.revision if head is not None else 0

    async def _proposal_change_set(self, proposal: Proposal) -> ChangeSet:
        change_set = await self._change_sets.get(proposal.change_set_id)
        if change_set is None:
            raise NotFoundError("Change set not found", code=codes.ERROR_NOT_FOUND)
        return change_set

    async def _emit_status(self, change_set: ChangeSet, *, revision: int | None = None) -> None:
        await self._record_status(change_set, revision)
        await self._graph.write_outbox(
            OutboxMessage(
                org_id=change_set.org_id,
                event_type=events.CHANGE_SET_STATUS,
                aggregate_type=events.AGGREGATE_CHANGE_SET,
                aggregate_id=change_set.id,
                architecture_id=change_set.architecture_id,
                revision=revision,
                payload={
                    "changeSetId": encode(IdPrefix.CHANGE_SET, change_set.id),
                    "status": change_set.status.value,
                    "validation": change_set.validation.model_dump(by_alias=True, mode="json")
                    if change_set.validation is not None
                    else None,
                },
            )
        )

    async def _record_status(self, change_set: ChangeSet, revision: int | None) -> None:
        """Audit + Sync Health for a terminal change-set transition (one hook for every path)."""
        action = _STATUS_ACTIONS.get(change_set.status)
        if action is None:
            return
        issues = change_set.validation.issues if change_set.validation is not None else []
        blocking = [issue for issue in issues if issue.blocking]
        detail: dict[str, Any] = {
            "origin": change_set.origin.value,
            "baseRevision": change_set.base_revision,
            "revision": revision or change_set.applied_revision,
            "ops": len(change_set.ops),
            "sourceRef": change_set.source.ref if change_set.source else None,
        }
        if blocking:
            detail["issues"] = [{"code": issue.code, "path": issue.path} for issue in blocking[:20]]
        if change_set.rejection_reason:
            detail["reason"] = change_set.rejection_reason
        await self._audit.record(
            AuditEntry(
                org_id=change_set.org_id,
                actor=change_set.actor,
                action=action,
                subject_type="change_set",
                subject_id=encode(IdPrefix.CHANGE_SET, change_set.id),
                outcome=AuditOutcome.SUCCESS
                if action is AuditAction.CHANGE_SET_APPLIED
                else AuditOutcome.FAILURE,
                project_id=change_set.project_id,
                architecture_id=change_set.architecture_id,
                detail=detail,
            )
        )
        if change_set.origin is ChangeOrigin.DSL and change_set.auto_apply:
            applied = change_set.status == ChangeSetStatus.APPLIED
            await self._sync.record(
                SyncStart(
                    org_id=change_set.org_id,
                    project_id=change_set.project_id,
                    component=SyncComponent.DSL,
                    trigger="dsl.save",
                    architecture_id=change_set.architecture_id,
                    idempotency_key=f"cs-{change_set.id}",
                ),
                SyncFinish(
                    outcome=SyncOutcome.SUCCEEDED if applied else SyncOutcome.FAILED,
                    change_set_id=change_set.id,
                    error=None
                    if applied
                    else {
                        "code": blocking[0].code if blocking else change_set.status.value,
                        "message": blocking[0].message
                        if blocking
                        else f"change set {change_set.status.value}",
                    },
                ),
            )

    async def _audit_proposal(
        self,
        actor: ActorContext,
        proposal: Proposal,
        change_set: ChangeSet,
        action: AuditAction,
        *,
        revision: int | None = None,
        reason: str | None = None,
    ) -> None:
        detail: dict[str, Any] = {
            "changeSetId": encode(IdPrefix.CHANGE_SET, change_set.id),
            "origin": change_set.origin.value,
            "proposedBy": proposal.created_by.id if proposal.created_by else None,
        }
        if revision is not None:
            detail["revision"] = revision
        if reason:
            detail["reason"] = reason
        await self._audit.record(
            AuditEntry(
                org_id=change_set.org_id,
                actor=actor.actor,
                action=action,
                subject_type="proposal",
                subject_id=encode(IdPrefix.PROPOSAL, proposal.id),
                project_id=change_set.project_id,
                architecture_id=change_set.architecture_id,
                detail=detail,
            )
        )

    async def _audit_resolution(
        self,
        actor: ActorContext,
        change_set: ChangeSet,
        resolution: Resolution,
        conflicts: list[Conflict],
        fix_id: UUID | None,
    ) -> None:
        await self._audit.record(
            AuditEntry(
                org_id=change_set.org_id,
                actor=actor.actor,
                action=AuditAction.CONFLICT_RESOLVED,
                subject_type="change_set",
                subject_id=encode(IdPrefix.CHANGE_SET, change_set.id),
                project_id=change_set.project_id,
                architecture_id=change_set.architecture_id,
                detail={
                    "resolution": resolution.value,
                    "conflicts": [encode(IdPrefix.CONFLICT, conflict.id) for conflict in conflicts],
                    "fixChangeSetId": encode(IdPrefix.CHANGE_SET, fix_id) if fix_id else None,
                },
            )
        )

    async def _proposal_event(self, proposal: Proposal, *, sync: dict[str, Any] | None = None) -> None:
        await self._graph.write_outbox(
            OutboxMessage(
                org_id=proposal.org_id,
                event_type=events.PROPOSAL_UPDATED,
                aggregate_type=events.AGGREGATE_PROPOSAL,
                aggregate_id=proposal.id,
                architecture_id=proposal.architecture_id,
                payload={
                    "proposalId": encode(IdPrefix.PROPOSAL, proposal.id),
                    "changeSetId": encode(IdPrefix.CHANGE_SET, proposal.change_set_id),
                    "status": proposal.status.value,
                    **({"sync": sync} if sync is not None else {}),
                },
            )
        )


# --- module helpers ----------------------------------------------------------------------------

#: Open proposals re-checked after each apply (newest first); older ones are checked on accept.
RESYNC_LIMIT = 20


def _paths_overlap(written: str, touched: str) -> bool:
    """JSON Pointers overlap when equal or one contains the other (``""``/``"/"`` = the subject)."""
    a, b = written.rstrip("/"), touched.rstrip("/")
    if not a or not b:
        return True
    return a == b or a.startswith(f"{b}/") or b.startswith(f"{a}/")


def _stale_error(base_revision: int, current: int, paths: list[str]) -> ConflictError:
    return ConflictError(
        f"baseRevision {base_revision} is stale (head is {current}) and the change overlaps edits "
        "made since; re-propose at the current revision",
        code=codes.ERROR_STALE_REVISION,
        details={"currentRevision": current, "paths": paths},
        paths=paths,
    )


def _provenance_rows(
    change_set: ChangeSet, plan: Plan, revision: int, now: datetime
) -> list[ProvenanceRecord]:
    unique: dict[tuple[GraphSubject, UUID, str], TouchedPath] = {}
    for touched in plan.touched_paths:
        unique.setdefault((touched.subject, touched.subject_id, touched.path), touched)
    authority = authority_for(change_set.origin)
    return [
        ProvenanceRecord(
            org_id=change_set.org_id,
            architecture_id=change_set.architecture_id,
            subject_type=touched.subject,
            subject_id=touched.subject_id,
            path=touched.path,
            authority=authority,
            source=change_set.source.component,
            ref=change_set.source.ref,
            change_set_id=change_set.id,
            revision=revision,
            actor=change_set.actor,
            recorded_at=now,
        )
        for touched in unique.values()
    ]


def _diff(plan: Plan, live: LiveGraph) -> ProposalDiff:
    added: list[str] = []
    changed: list[str] = []
    removed: list[str] = []
    renamed: dict[str, str] = {}
    for subject_id, component in plan.components.items():
        existing = live.components.get(subject_id)
        if existing is None:
            if component.lifecycle != Lifecycle.DELETED:
                added.append(component.handle)
        elif component.lifecycle == Lifecycle.DELETED:
            removed.append(existing.handle)
        elif existing.handle != component.handle:
            renamed[existing.handle] = component.handle
        else:
            changed.append(component.handle)
    return ProposalDiff(
        added=sorted(added),
        changed=sorted(changed),
        removed=sorted(removed),
        renamed=renamed,
    )


def _impact(plan: Plan, live: LiveGraph) -> ProposalImpact:
    reached = blast_radius(live, plan.components) | set(plan.components)
    return ProposalImpact(
        blast_radius=[encode(IdPrefix.COMPONENT, subject) for subject in sorted(reached)],
        cost_delta_cents=None,
        findings_delta=None,
    )


def _cursor_key(cursor: str | None) -> CursorKey | None:
    if cursor is None:
        return None
    try:
        created_at, public = decode_cursor(cursor)
        return created_at, decode(public, IdPrefix.PROPOSAL)
    except ValueError as exc:
        raise _validation_error("Malformed cursor", "cursor", code=codes.ERROR_SCHEMA) from exc


def _first_code(issues: Sequence[ValidationIssue]) -> str | None:
    for issue in issues:
        if issue.blocking:
            return issue.code
    return issues[0].code if issues else None


def _rejected_error(validation: ValidationResult) -> OctopodaError:
    blocking = [issue for issue in validation.issues if issue.blocking]
    return OctopodaError(
        blocking[0].message if blocking else "The change set is not valid",
        code=_first_code(validation.issues) or codes.ERROR_INVALID_OP,
        status_code=400,
        paths=[issue.path for issue in blocking if issue.path],
        details={"issues": [issue.model_dump(by_alias=True, mode="json") for issue in validation.issues]},
    )


def _validation_error(message: str, field: str, *, code: str) -> OctopodaError:
    return OctopodaError(message, code=code, status_code=422, paths=[field])


def _clean_reason(reason: str | None) -> str | None:
    if reason is None:
        return None
    cleaned = reason.strip()
    return cleaned or None


def _clean_title(title: str) -> str:
    cleaned = title.strip()
    return cleaned or "Untitled proposal"
