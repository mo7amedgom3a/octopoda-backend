"""Factories for warehouse unit tests: real entities and kinds, no database, no network."""

from typing import Any
from uuid import UUID

from pydantic import TypeAdapter

from app.modules.warehouse.domain.catalog import ConnectionRuleSnapshot, KindSnapshot
from app.modules.warehouse.domain.change_set.ops import ChangeOp
from app.modules.warehouse.domain.entities import Component, Connection, ProvenanceRecord
from app.modules.warehouse.domain.repositories import LiveGraph
from app.modules.warehouse.domain.value_objects import (
    ChangeOrigin,
    ChangeSource,
    GraphSubject,
    Lifecycle,
)
from app.shared.ids import new_id
from app.shared.vocabulary import ActorRef, ActorType, Authority, Intent

ORG_ID = UUID("00000000-0000-0000-0000-000000000001")
ARCHITECTURE_ID = UUID("00000000-0000-0000-0000-000000000002")

VPC = "aws_vpc"
SUBNET = "aws_subnet"
LAMBDA = "aws_lambda_function"
BUCKET = "aws_s3_bucket"
DATABASE = "aws_db_instance"
ROLE = "aws_iam_role"

_ACTOR = ActorRef(type=ActorType.USER, id="usr_00000000000000000000000000", name="Test")

#: A schema with one string, one map and ``additionalProperties: false`` — enough to prove that
#: type and unknown-property violations block while ``required`` only warns.
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "cidr_block": {"type": "string"},
        "tags": {"type": "object", "additionalProperties": {"type": "string"}},
        "multi_az": {"type": "boolean"},
    },
    "additionalProperties": False,
}


def ops(*payloads: dict[str, Any]) -> list[ChangeOp]:
    return TypeAdapter(list[ChangeOp]).validate_python(list(payloads))


def kind(
    type_key: str,
    *,
    canonical: str | None = None,
    parents: tuple[str, ...] = (),
    outbound: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (),
    required: tuple[str, ...] = (),
    companions: tuple[str, ...] = (),
    schema: dict[str, Any] | None = None,
) -> KindSnapshot:
    return KindSnapshot(
        type_key=type_key,
        canonical_kind=canonical or type_key,
        category="compute",
        kind_version=1,
        allowed_parents=parents,
        connections=tuple(
            ConnectionRuleSnapshot(direction="outbound", kind=to_kind, intents=intents, actions=actions)
            for to_kind, intents, actions in outbound
        ),
        companions=companions,
        required_attrs=required,
        json_schema=SCHEMA if schema is None else schema,
    )


def vpc_kind() -> KindSnapshot:
    return kind(VPC, canonical="virtual_network")


def subnet_kind() -> KindSnapshot:
    return kind(SUBNET, canonical="subnet", parents=(VPC,), required=("vpc_id",))


def lambda_kind() -> KindSnapshot:
    return kind(
        LAMBDA,
        canonical="serverless_function",
        parents=(SUBNET,),
        outbound=(
            (BUCKET, ("writes_to", "reads_from"), ("s3:PutObject",)),
            (DATABASE, ("reads_writes",), ()),
        ),
        required=("function_name", "role"),
        companions=(ROLE,),
    )


def role_kind() -> KindSnapshot:
    return kind(ROLE, canonical="identity_role")


def bucket_kind() -> KindSnapshot:
    return kind(BUCKET, canonical="object_storage")


def all_kinds() -> dict[str, KindSnapshot]:
    kinds = [vpc_kind(), subnet_kind(), lambda_kind(), bucket_kind(), kind(DATABASE), role_kind()]
    return {snapshot.type_key: snapshot for snapshot in kinds}


def component(
    handle: str,
    *,
    type_key: str = VPC,
    parent: Component | None = None,
    overrides: dict[str, Any] | None = None,
    revision: int = 1,
    revision_id: UUID | None = None,
) -> Component:
    return Component(
        org_id=ORG_ID,
        architecture_id=ARCHITECTURE_ID,
        handle=handle,
        name=handle,
        resource_type_key=type_key,
        parent_id=parent.id if parent is not None else None,
        overrides=overrides or {},
        lifecycle=Lifecycle.ACTIVE,
        current_revision_id=revision_id or new_id(),
        created_revision=revision,
        updated_revision=revision,
    )


def connection(
    source: Component,
    target: Component,
    *,
    intent: Intent = Intent.WRITES_TO,
    actions: list[str] | None = None,
    revision: int = 1,
) -> Connection:
    return Connection(
        org_id=ORG_ID,
        architecture_id=ARCHITECTURE_ID,
        from_component_id=source.id,
        to_component_id=target.id,
        intent=intent,
        actions=actions or [],
        lifecycle=Lifecycle.ACTIVE,
        current_revision_id=new_id(),
        created_revision=revision,
        updated_revision=revision,
    )


def live(components: list[Component] | None = None, connections: list[Connection] | None = None) -> LiveGraph:
    return LiveGraph(
        components={item.id: item for item in components or []},
        connections={item.id: item for item in connections or []},
    )


def provenance_row(
    subject: GraphSubject,
    subject_id: UUID,
    path: str,
    *,
    authority: Authority = Authority.USER,
    revision: int = 1,
    source: str = "dsl",
) -> ProvenanceRecord:
    return ProvenanceRecord(
        org_id=ORG_ID,
        architecture_id=ARCHITECTURE_ID,
        subject_type=subject,
        subject_id=subject_id,
        path=path,
        authority=authority,
        source=source,
        change_set_id=new_id(),
        revision=revision,
        actor=_ACTOR,
    )


def source(component_name: str = "dsl") -> ChangeSource:
    return ChangeSource(component=component_name)


DSL = ChangeOrigin.DSL
IMPORT = ChangeOrigin.IMPORT
