"""Schemas for ``POST /ui/actions`` and ``GET /components/{c}/ui`` (camelCase, public ids).

Component ids are ``cmp_…``, connection ids ``edg_…``; anything else in an id field is a client
**ref** naming an ``add`` (or ``connect``) earlier in the same batch.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.core.errors import OctopodaError
from app.core.ids import IdPrefix, decode, encode
from app.modules.ui_schema.application import controllers as c
from app.modules.ui_schema.application.actions import ActionResult
from app.modules.ui_schema.ports.outbound import Placement

MAX_ACTIONS = 200
_PUBLIC = re.compile(r"^(cmp|edg)_[0-9A-Z]{26}$")
RefOrId = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")]


class ApiInput(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


class ApiModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, from_attributes=True)


class PositionIn(ApiInput):
    x: float
    y: float
    width: float | None = Field(default=None, gt=0)
    height: float | None = Field(default=None, gt=0)
    pinned: bool = True

    def placement(self) -> Placement:
        return Placement(x=self.x, y=self.y, width=self.width, height=self.height, pinned=self.pinned)


class AddIn(ApiInput):
    type: Literal["add"]
    kind: str = Field(min_length=1, max_length=128)
    ref: RefOrId | None = None
    handle: str | None = Field(default=None, max_length=128)
    name: str | None = Field(default=None, max_length=200)
    parent_id: RefOrId | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    position: PositionIn | None = None


class UpdateIn(ApiInput):
    type: Literal["update"]
    component_id: RefOrId
    config: dict[str, Any] = Field(default_factory=dict, description="A null value unsets the key")
    name: str | None = Field(default=None, max_length=200)
    handle: str | None = Field(default=None, max_length=128)


class MoveIn(ApiInput):
    type: Literal["move"]
    component_id: RefOrId
    parent_id: RefOrId | None


class PlaceIn(ApiInput):
    type: Literal["position"]
    component_id: RefOrId
    x: float
    y: float
    width: float | None = Field(default=None, gt=0)
    height: float | None = Field(default=None, gt=0)
    pinned: bool = True


class ConnectIn(ApiInput):
    type: Literal["connect"]
    from_id: RefOrId
    to_id: RefOrId
    ref: RefOrId | None = None
    intent: str | None = Field(default=None, max_length=32)
    actions: list[str] = Field(default_factory=list, max_length=50)
    protocol: str | None = Field(default=None, max_length=32)
    port: int | None = Field(default=None, ge=0, le=65535)


class DisconnectIn(ApiInput):
    type: Literal["disconnect"]
    connection_id: RefOrId


class RemoveIn(ApiInput):
    type: Literal["remove"]
    component_id: RefOrId
    with_children: bool = False


ActionIn = Annotated[
    AddIn | UpdateIn | MoveIn | PlaceIn | ConnectIn | DisconnectIn | RemoveIn, Field(discriminator="type")
]


class ActionsIn(ApiInput):
    base_revision: int = Field(ge=0)
    dry_run: bool = False
    view_id: str = Field(default="default", min_length=1, max_length=64)
    actions: list[ActionIn] = Field(min_length=1, max_length=MAX_ACTIONS)

    def to_domain(self) -> list[c.Action]:
        return [_action(item) for item in self.actions]


def _id(value: str | None) -> str | None:
    """``cmp_…``/``edg_…`` → UUID string; a ref stays as it is."""
    if value is None or not _PUBLIC.match(value):
        return value
    try:
        return str(decode(value, IdPrefix(value.split("_", 1)[0])))
    except ValueError as exc:
        raise OctopodaError(f"Malformed id {value!r}", code="OCTO_UI_422_ID", status_code=422) from exc


def _action(item: Any) -> c.Action:  # noqa: PLR0911 - one branch per action type
    if isinstance(item, AddIn):
        return c.AddAction(
            kind=item.kind,
            ref=item.ref,
            handle=item.handle,
            name=item.name,
            parent=_id(item.parent_id),
            config=dict(item.config),
            position=item.position.placement() if item.position else None,
        )
    if isinstance(item, UpdateIn):
        return c.UpdateAction(
            component=str(_id(item.component_id)),
            config=dict(item.config),
            name=item.name,
            handle=item.handle,
        )
    if isinstance(item, MoveIn):
        return c.MoveAction(component=str(_id(item.component_id)), parent=_id(item.parent_id))
    if isinstance(item, PlaceIn):
        return c.PositionAction(
            component=str(_id(item.component_id)),
            placement=Placement(x=item.x, y=item.y, width=item.width, height=item.height, pinned=item.pinned),
        )
    if isinstance(item, ConnectIn):
        return c.ConnectAction(
            source=str(_id(item.from_id)),
            target=str(_id(item.to_id)),
            ref=item.ref,
            intent=item.intent,
            actions=tuple(item.actions),
            protocol=item.protocol,
            port=item.port,
        )
    if isinstance(item, DisconnectIn):
        return c.DisconnectAction(connection=str(_id(item.connection_id)))
    return c.RemoveAction(component=str(_id(item.component_id)), with_children=item.with_children)


# --- output -------------------------------------------------------------------------------------


_REF_KEYS = {"targetId": IdPrefix.COMPONENT, "parentId": IdPrefix.COMPONENT}


def public(value: Any, prefix: IdPrefix) -> Any:
    if isinstance(value, UUID):
        return encode(prefix, value)
    if isinstance(value, str):
        try:
            return encode(prefix, UUID(value))
        except ValueError:
            return value
    return value


def public_op(op: dict[str, Any]) -> dict[str, Any]:
    out = dict(op)
    edge_op = str(op.get("op", "")).startswith("edge.")
    if "targetId" in out:
        out["targetId"] = public(out["targetId"], IdPrefix.EDGE if edge_op else IdPrefix.COMPONENT)
    if "parentId" in out:
        out["parentId"] = public(out["parentId"], IdPrefix.COMPONENT)
    for key in ("component", "edge"):
        if isinstance(out.get(key), dict):
            draft = dict(out[key])
            for ref_key in ("parentId", "ownedById", "fromId", "toId"):
                if ref_key in draft:
                    draft[ref_key] = public(draft[ref_key], IdPrefix.COMPONENT)
            out[key] = draft
    return out


class ActionsOut(ApiModel):
    applied: bool
    dry_run: bool
    base_revision: int
    revision: int | None
    change_set_id: str | None
    id_map: dict[str, str]
    ops: list[dict[str, Any]]
    issues: list[dict[str, Any]]
    layout_revision: int | None
    placed: list[str]
    error_code: str | None = None
    message: str | None = None

    @classmethod
    def of(cls, result: ActionResult) -> ActionsOut:
        return cls(
            applied=result.applied,
            dry_run=result.dry_run,
            base_revision=result.base_revision,
            revision=result.revision,
            change_set_id=encode(IdPrefix.CHANGE_SET, result.change_set_id) if result.change_set_id else None,
            id_map={
                ref: encode(IdPrefix.EDGE if ref in result.edge_refs else IdPrefix.COMPONENT, uid)
                for ref, uid in result.id_map.items()
            },
            ops=[
                {**public_op(op), "actionIndex": index}
                for op, index in zip(result.ops, result.op_actions, strict=True)
            ],
            issues=[dict(issue) for issue in result.issues],
            layout_revision=result.layout_revision,
            placed=[str(public(item, IdPrefix.COMPONENT)) for item in result.placed],
            error_code=result.error_code,
            message=result.message,
        )


def public_record(record: dict[str, Any]) -> dict[str, Any]:
    """Encode UUIDs in the component record (``cmp_``, ``edg_``, ``cs_``, ``ver_``)."""

    def walk(value: Any, key: str = "") -> Any:
        if isinstance(value, dict):
            return {k: walk(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(item, key) for item in value]
        if isinstance(value, UUID):
            prefix = {
                "changeSetId": IdPrefix.CHANGE_SET,
                "versionId": IdPrefix.VERSION,
            }.get(key, IdPrefix.COMPONENT)
            return encode(prefix, value)
        return value

    encoded: dict[str, Any] = walk(record)
    for direction in ("outbound", "inbound"):
        for edge, raw in zip(
            encoded["connections"][direction], record["connections"][direction], strict=True
        ):
            edge["id"] = encode(IdPrefix.EDGE, raw["id"])
    return encoded
