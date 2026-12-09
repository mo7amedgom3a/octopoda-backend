"""Where a new resource goes: which VPC, which subnet (public or private, which AZ) and which
security group. Deterministic, so a model's draft and the recipe book are placed by the same rules.

The live topology is read from the architecture graph:

- a subnet is **public** when its route table routes to an internet gateway, when it maps public
  IPs on launch, or when it is tagged/named public; otherwise **private**;
- a security group belongs to its VPC and is "used by" whatever is ``secured_by`` it.

For every new declaration that lives in a network, ``resolve``:

1. places it in a subnet of the right tier when it has none (an EC2 instance asking for a public IP,
   a bastion, an internet-facing load balancer or a NAT gateway → public; everything else, and
   every database and app server → private), preferring the VPC its connected peers live in;
2. keeps a subnet the model chose, but flags a tier mismatch (a private instance in a public subnet,
   a public IP in a private one);
3. secures it: reuses a security group in the same VPC already used by the same kind of resource in
   the same tier, otherwise declares ``<handle>-sg`` in the VPC with a ``secured_by`` edge.
   Databases and load balancers get their security group as a catalog companion;
4. applies the person's **placement choices** (asked from the catalog's ``network.questions``):
   the tier they picked wins, a missing subnet of that tier is created (a public one with its
   internet gateway and route), and the access answer is made concrete by ``network_access``
   (Session Manager, an Instance Connect Endpoint, a bastion; for databases, security-group
   references from every client);
5. records the decision and its reason (``report.placement``) for the chat and the proposal card.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from app.modules.agents.application.skills import network_access as access
from app.modules.agents.application.skills.decls import Decl, Edge

#: DSL aliases of the kinds placement reasons about (type keys are accepted as they are).
KINDS: dict[str, str] = {
    "vpc": "aws_vpc",
    "subnet": "aws_subnet",
    "sg": "aws_security_group",
    "security-group": "aws_security_group",
    "igw": "aws_internet_gateway",
    "nat": "aws_nat_gateway",
    "ec2": "aws_instance",
    "lambda": "aws_lambda_function",
    "function": "aws_lambda_function",
    "lb": "aws_lb",
    "alb": "aws_lb",
    "nlb": "aws_lb",
    "ecs-service": "aws_ecs_service",
    "rds": "aws_db_instance",
    "db": "aws_db_instance",
    "aurora": "aws_rds_cluster",
    "db-subnet-group": "aws_db_subnet_group",
    "ec2-connect": "aws_ec2_instance_connect_endpoint",
    "vpc-endpoint": "aws_vpc_endpoint",
}
#: Must sit in a subnet (the catalog marks the parent required).
NEEDS_SUBNET = frozenset({"aws_instance", "aws_nat_gateway"})
#: Get a security group from placement (``secured_by``) when they sit in a VPC.
NEEDS_GROUP = frozenset({"aws_instance", "aws_lambda_function", "aws_ecs_service"})
#: Get their security group as a catalog companion (``<handle>_sg``); placement only reports it.
COMPANION_GROUP = frozenset({"aws_db_instance", "aws_rds_cluster", "aws_lb"})
#: Resources only reachable inside a VPC: a function talking to one must be placed in a subnet.
VPC_ONLY = frozenset({"aws_db_instance", "aws_rds_cluster", "aws_instance", "aws_db_subnet_group"})
_PUBLIC_HINT = re.compile(r"(^|[-_])(public|pub|bastion|jump|edge|proxy|dmz)([-_]|$)")
_PRIVATE_HINT = re.compile(r"(^|[-_])(private|priv|app|data|db|internal|isolated)([-_]|$)")
PUBLIC, PRIVATE = "public", "private"


@dataclass(slots=True)
class Subnet:
    handle: str
    vpc: str | None
    tier: str
    az: str | None = None
    cidr: str | None = None
    why: str = ""
    hosts: list[str] = field(default_factory=list)  # kinds already placed in it


@dataclass(slots=True)
class Group:
    handle: str
    vpc: str | None
    used_by: list[tuple[str, str | None]] = field(default_factory=list)  # (kind, subnet tier)
    ingress: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Topology:
    vpcs: dict[str, dict[str, Any]] = field(default_factory=dict)  # handle → {cidr, igw, nat}
    subnets: dict[str, Subnet] = field(default_factory=dict)
    groups: dict[str, Group] = field(default_factory=dict)
    parent: dict[str, str | None] = field(default_factory=dict)  # handle → parent handle
    kind: dict[str, str] = field(default_factory=dict)  # handle → type key
    overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    secured: dict[str, list[str]] = field(default_factory=dict)  # component → its security groups
    gateways: dict[str, str] = field(default_factory=dict)  # vpc → internet gateway
    public_tables: dict[str, str] = field(default_factory=dict)  # vpc → route table to the IGW
    endpoint_groups: dict[str, str] = field(default_factory=dict)  # vpc → SSM endpoints' group
    eic_groups: dict[str, str] = field(default_factory=dict)  # vpc → Instance Connect group
    bastion_groups: dict[str, str] = field(default_factory=dict)  # vpc → bastion group

    @classmethod
    def from_graph(cls, graph: dict[str, Any]) -> Topology:
        components = [item for item in graph.get("components", []) if item.get("handle")]
        by_id = {str(item.get("id")): item for item in components}
        top = cls()
        for item in components:
            parent = by_id.get(str(item.get("parentId")))
            top.parent[item["handle"]] = parent["handle"] if parent is not None else None
            top.kind[item["handle"]] = str(item.get("kind"))
            top.overrides[item["handle"]] = dict(item.get("overrides") or {})
            owner = by_id.get(str(item.get("ownedById")))
            if item.get("kind") == "aws_security_group" and owner is not None:  # e.g. a DB's `<db>_sg`
                top.secured.setdefault(owner["handle"], []).append(item["handle"])
        pairs = [
            (by_id.get(str(edge.get("fromId"))), str(edge.get("intent")), by_id.get(str(edge.get("toId"))))
            for edge in graph.get("connections", [])
        ]
        edges = [(src, intent, dst) for src, intent, dst in pairs if src is not None and dst is not None]
        top._read_vpcs(components)
        top._read_subnets(components, top._routed_public(edges))
        top._read_groups(components, edges)
        return top

    def _read_vpcs(self, components: list[dict[str, Any]]) -> None:
        for item in components:
            if item.get("kind") == "aws_vpc":
                cidr = (item.get("overrides") or {}).get("cidr_block")
                self.vpcs[item["handle"]] = {"cidr": cidr, "igw": False, "nat": False}
        for item in components:
            vpc = self.vpc_of(item["handle"])
            flag = {"aws_internet_gateway": "igw", "aws_nat_gateway": "nat"}.get(str(item.get("kind")))
            if flag is not None and vpc in self.vpcs:
                self.vpcs[str(vpc)][flag] = True

    def _routed_public(self, edges: list[tuple[dict[str, Any], str, dict[str, Any]]]) -> set[str]:
        """Subnets associated with a route table that routes to an internet gateway."""
        tables = {
            self.parent.get(src["handle"])
            for src, _intent, dst in edges
            if src.get("kind") == "aws_route" and dst.get("kind") == "aws_internet_gateway"
        }
        for table in tables - {None}:
            vpc = self.vpc_of(table)
            if vpc is not None:
                self.public_tables.setdefault(vpc, str(table))
        for handle, kind in self.kind.items():
            vpc = self.vpc_of(handle)
            if kind == "aws_internet_gateway" and vpc is not None:
                self.gateways.setdefault(vpc, handle)
        return {
            dst["handle"]
            for src, _intent, dst in edges
            if src.get("kind") == "aws_route_table_association"
            and dst.get("kind") == "aws_subnet"
            and self.parent.get(src["handle"]) in tables
        }

    def _read_subnets(self, components: list[dict[str, Any]], routed_public: set[str]) -> None:
        for item in components:
            if item.get("kind") != "aws_subnet":
                continue
            overrides = item.get("overrides") or {}
            tier, why = _tier(item["handle"], overrides, item["handle"] in routed_public)
            self.subnets[item["handle"]] = Subnet(
                handle=item["handle"],
                vpc=self.parent.get(item["handle"]),
                tier=tier,
                az=overrides.get("availability_zone"),
                cidr=overrides.get("cidr_block"),
                why=why,
            )
        for item in components:
            subnet = self.parent.get(item["handle"])
            if subnet in self.subnets:
                self.subnets[str(subnet)].hosts.append(str(item.get("kind")))

    def _read_groups(
        self, components: list[dict[str, Any]], edges: list[tuple[dict[str, Any], str, dict[str, Any]]]
    ) -> None:
        for item in components:
            if item.get("kind") == "aws_security_group":
                self.groups[item["handle"]] = Group(
                    handle=item["handle"], vpc=self.parent.get(item["handle"])
                )
        for item in components:
            group = self.groups.get(str(self.parent.get(item["handle"])))
            if item.get("kind") == "aws_security_group_rule" and group is not None:
                group.ingress.append(_rule(item.get("overrides") or {}))
        for src, intent, dst in edges:
            if intent == "secured_by" and dst["handle"] in self.groups:
                self.secured.setdefault(src["handle"], []).append(dst["handle"])
                subnet = self.subnets.get(str(self.parent.get(src["handle"])))
                self.groups[dst["handle"]].used_by.append(
                    (str(src.get("kind")), subnet.tier if subnet else None)
                )

    def vpc_of(self, handle: str | None) -> str | None:
        """Walk up the parents to the VPC (subnet → vpc, db-subnet-group → subnet → vpc …)."""
        seen: set[str] = set()
        while handle is not None and handle not in seen:
            seen.add(handle)
            if self.kind.get(handle) == "aws_vpc":
                return handle
            handle = self.parent.get(handle)
        return None

    def fact(self) -> list[dict[str, Any]]:
        """The network as the design model sees it (compact)."""
        return [
            {
                "vpc": handle,
                "cidr": info.get("cidr"),
                "internetGateway": info.get("igw"),
                "natGateway": info.get("nat"),
                "subnets": [
                    {
                        "handle": s.handle,
                        "tier": s.tier,
                        "az": s.az,
                        "cidr": s.cidr,
                        "hosts": sorted(set(s.hosts)),
                    }
                    for s in self.subnets.values()
                    if s.vpc == handle
                ],
                "securityGroups": [
                    {
                        "handle": g.handle,
                        "usedBy": sorted({kind for kind, _ in g.used_by}),
                        "ingress": g.ingress[:5],
                    }
                    for g in self.groups.values()
                    if g.vpc == handle
                ],
            }
            for handle, info in self.vpcs.items()
        ]


def _tier(handle: str, overrides: dict[str, Any], routed_public: bool) -> tuple[str, str]:
    if routed_public:
        return PUBLIC, "its route table routes to an internet gateway"
    if overrides.get("map_public_ip_on_launch") is True:
        return PUBLIC, "it maps public IPs on launch"
    if str(overrides.get("tier", "")).lower() in {PUBLIC, PRIVATE}:
        return str(overrides["tier"]).lower(), "it is tagged that way"
    if _PUBLIC_HINT.search(handle.lower()):
        return PUBLIC, "its name says so"
    return PRIVATE, "no route to an internet gateway"


def _rule(overrides: dict[str, Any]) -> str:
    ports = overrides.get("from_port")
    if overrides.get("to_port") not in (None, ports):
        ports = f"{ports}-{overrides.get('to_port')}"
    source = ",".join(overrides.get("cidr_blocks") or []) or "a security group"
    return f"{overrides.get('type', 'ingress')} {overrides.get('protocol', 'tcp')}/{ports} from {source}"


def kind_of(alias: str) -> str:
    return KINDS.get(alias, alias)


def wants_public(decl: Decl) -> tuple[bool, str]:
    kind = kind_of(decl.alias)
    if kind == "aws_nat_gateway":
        return True, "a NAT gateway must sit in a public subnet"
    if kind == "aws_lb":
        internal = decl.attrs.get("internal") is True
        return (not internal, "an internal load balancer" if internal else "an internet-facing load balancer")
    if kind == "aws_instance":
        if decl.attrs.get("associate_public_ip_address") is True:
            return True, "it asks for a public IP"
        if _PUBLIC_HINT.search(decl.handle.lower()):
            return True, "it is an entry point (bastion / edge / proxy)"
        return False, "an application server stays off the internet (reach it via SSM or a load balancer)"
    return False, "it only needs to reach other resources inside the VPC"


def resolve(
    decls: list[Decl],
    edges: list[Edge],
    graph: dict[str, Any],
    *,
    choices: dict[str, dict[str, str]] | None = None,
    region: str | None = None,
) -> tuple[list[Decl], list[Edge], list[dict[str, Any]], list[str]]:
    """Place the new declarations; returns (decls, edges, placements, advice).

    ``choices``: the person's answers per kind (``{"aws_instance": {"tier": "private", "access":
    "ssm"}}``). Without them the catalog's recommended options apply (private, Session Manager,
    application-only database access)."""
    top = Topology.from_graph(graph)
    _add_drafted_network(top, decls)
    run = _Run(
        top=top,
        decls=decls,
        edges=edges,
        handles=set(top.kind) | {decl.handle for decl in decls},
        choices=dict(choices or {}),
    )
    run.region, known = access.region_of(region, list(top.subnets.values()))
    run.region_known = known
    # Databases last: the security groups of the clients they allow must exist first.
    for decl in sorted(decls, key=lambda item: kind_of(item.alias) in access.DB_KINDS):
        run.place(decl)
    if run.added and not known and any(d.alias == "vpc-endpoint" for d in run.added):
        run.advice.append(f"I assumed region {run.region} for the VPC endpoints; change it if needed.")
    placements = run.placements
    if run.notes and placements:
        placements[-1] = {**placements[-1], "notes": run.notes[:12]}
    kept = [edge for edge in edges if edge not in run.dropped]
    return decls + run.added, kept + run.linked, placements, run.advice


@dataclass(slots=True)
class _Run:
    top: Topology
    decls: list[Decl]
    edges: list[Edge]
    handles: set[str]
    choices: dict[str, dict[str, str]] = field(default_factory=dict)
    region: str = "us-east-1"
    region_known: bool = False
    dropped: list[Edge] = field(default_factory=list)
    added: list[Decl] = field(default_factory=list)
    linked: list[Edge] = field(default_factory=list)
    placements: list[dict[str, Any]] = field(default_factory=list)
    advice: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def groups_of(self, handle: str) -> list[str]:
        """The security groups a component uses (drafted ``secured_by`` edges, then the graph's)."""
        drafted = [
            e.target
            for e in [*self.edges, *self.linked]
            if e.source == handle and e.intent == "secured_by" and e not in self.dropped
        ]
        return list(dict.fromkeys([*drafted, *self.top.secured.get(handle, [])]))

    def place(self, decl: Decl) -> None:
        kind = kind_of(decl.alias)
        if kind not in NEEDS_SUBNET | NEEDS_GROUP | COMPANION_GROUP:
            return
        choice = self.choices.get(kind, {})
        public, reason = wants_public(decl)
        if choice.get("tier") in {PUBLIC, PRIVATE}:
            public, reason = choice["tier"] == PUBLIC, f"you chose {choice['tier']}"
        if kind in access.DB_KINDS:
            self.place_database(decl, kind, choice, reason)
            return
        if kind == "aws_lb":
            decl.attrs["internal"] = not public
        subnet = self.top.subnets.get(str(decl.parent)) if decl.parent else None
        if (
            kind == "aws_lambda_function"
            and subnet is None
            and not _talks_to_vpc(decl, self.edges, self.top, self.decls)
        ):
            return  # a function with no VPC peer stays out of the VPC (no NAT, no ENI cold starts)
        why = reason
        if subnet is None:
            subnet, why = self.find_subnet(decl, public, chosen="tier" in choice)
            if subnet is None:
                return
            decl.parent = subnet.handle
        elif (subnet.tier == PUBLIC) != public:
            why = f"kept in `{subnet.handle}` as designed, but {reason} and that subnet is {subnet.tier}"
            self.advice.append(
                f"`{decl.handle}` sits in {subnet.tier} subnet `{subnet.handle}` although {reason}."
            )
        subnet.hosts.append(kind)
        role = PUBLIC if public else PRIVATE  # the intended exposure, even when the subnet fell back
        groups = (
            [(f"{decl.handle}_sg", "companion")]
            if kind == "aws_lb"
            else self.secure(decl, kind, subnet, role)
        )
        if kind == "aws_instance":
            access.instance(self, decl, subnet, groups[0][0] if groups else None, choice)
        self.placements.append(
            _record(decl, kind=kind, vpc=subnet.vpc, subnet=subnet, groups=groups, why=why, choice=choice)
        )

    def find_subnet(self, decl: Decl, public: bool, *, chosen: bool) -> tuple[Subnet | None, str]:
        subnet, why = _choose(self.top, decl, self.edges, public)
        tier = PUBLIC if public else PRIVATE
        if subnet is not None and subnet.tier == tier:
            return subnet, why
        vpc = subnet.vpc if subnet is not None else next(iter(self.top.vpcs), None)
        if vpc is None and (chosen or kind_of(decl.alias) in NEEDS_SUBNET):
            vpc = access.ensure_vpc(self)  # an empty architecture: the smallest network that fits
        if vpc is not None and (chosen or subnet is None):  # build the subnet the choice needs
            created = access.ensure_subnet(self, tier, vpc)
            if created is not None:
                because = f"you chose {tier}" if chosen else "the architecture had no subnet"
                return created, f"new {tier} subnet `{created.handle}`, because {because}"
        if subnet is None:
            self.advice.append(
                f"`{decl.handle}` needs a subnet but the architecture has none: add a VPC and "
                "subnets first (or ask me to)."
            )
            return None, ""
        self.advice.append(
            f"No {tier} subnet exists in `{subnet.vpc}`, so `{decl.handle}` went to {subnet.tier} subnet "
            f"`{subnet.handle}`"
            + (
                " and cannot be reached from the internet: connect with SSM Session Manager "
                "instead, or ask me to add a public subnet with an internet gateway."
                if public
                else "; add a private subnet (NAT for egress) to keep it off the internet."
            )
        )
        return subnet, why

    def spare_group(self, vpc: str) -> str | None:
        """A security group the draft declares in ``vpc`` that nothing is secured by (yet)."""
        used = {
            e.target
            for e in [*self.edges, *self.linked]
            if e.intent == "secured_by" and e not in self.dropped
        }
        return next(
            (
                d.handle
                for d in self.decls
                if kind_of(d.alias) == "aws_security_group" and d.parent == vpc and d.handle not in used
            ),
            None,
        )

    def place_database(self, decl: Decl, kind: str, choice: dict[str, str], reason: str) -> None:
        """A database lives in private subnets in two AZs (its DB subnet group) and gets its own
        security group that allows only its clients (security-group references)."""
        vpc = self.subnet_group(decl)
        if vpc is None:
            self.advice.append(f"`{decl.handle}` has no VPC to live in; add one first (or ask me to).")
            groups = [(f"{decl.handle}_sg", "companion")]
            self.placements.append(_record(decl, kind=kind, vpc=None, subnet=None, groups=groups, why=reason))
            return
        given = [e.target for e in self.edges if e.source == decl.handle and e.intent == "secured_by"]
        if given:
            group, how = given[0], "chosen"
        else:
            group = access.new_group(self, f"{decl.handle}-sg", vpc, f"{decl.handle} database", egress=False)
            how = "new"
            self.linked.append(Edge(decl.handle, group, "secured_by"))
        self.top.secured.setdefault(decl.handle, []).append(group)
        self.unshare(decl, group)
        access.database(self, decl, kind=kind, vpc=vpc, group=group, choice=choice)
        tier = PUBLIC if choice.get("tier") == PUBLIC else PRIVATE
        self.placements.append(
            {
                **_record(
                    decl, kind=kind, vpc=vpc, subnet=None, groups=[(group, how)], why=reason, choice=choice
                ),
                "subnet": decl.parent,
                "tier": tier,
            }
        )

    def subnet_group(self, decl: Decl) -> str | None:
        """The database's VPC, with a DB subnet group over private subnets in two AZs.

        A drafted group's ``subnet_ids`` list of handles is rewritten the catalog's way (parent =
        the first subnet, ``egress_to`` the others) so the exporter emits real subnet ids."""
        group = next(
            (d for d in self.decls if d.handle == decl.parent and kind_of(d.alias) == "aws_db_subnet_group"),
            None,
        )
        named = (
            [str(item) for item in (group.attrs.get("subnet_ids") or []) if isinstance(item, str)]
            if group
            else []
        )
        listed = [self.top.subnets[handle] for handle in named if handle in self.top.subnets]
        vpc = (
            (listed[0].vpc if listed else None)
            or self.top.vpc_of(decl.parent)
            or next(iter(self.top.vpcs), None)
        )
        if vpc is None:
            return None
        if decl.parent is not None and group is None:
            return vpc  # an existing subnet group in the graph: keep it as it is
        subnets = access.db_subnets(self, vpc)
        if not subnets:
            return vpc
        if group is None:
            group = Decl("db-subnet-group", access.unique(self, f"{decl.handle}-subnets"), {}, None)
            group.attrs["name"] = group.handle
            self.added.append(group)
            decl.parent = group.handle
        group.attrs.pop("subnet_ids", None)
        group.parent = subnets[0].handle
        self.top.parent[group.handle] = group.parent
        for subnet in subnets[1:]:
            link = Edge(group.handle, subnet.handle, "egress_to")
            if link not in self.edges and link not in self.linked:
                self.linked.append(link)
        self.notes.append(
            f"`{decl.handle}` lives in private subnets "
            + ", ".join(f"`{s.handle}`" + (f" ({s.az})" if s.az else "") for s in subnets)
            + " through `"
            + group.handle
            + "`."
        )
        return vpc

    def unshare(self, decl: Decl, group: str) -> None:
        """Something attached to the database's own group becomes a client instead: sharing the
        group opens nothing (no rule allows it) and hides who may connect."""
        for edge in list(self.edges):
            if edge.intent == "secured_by" and edge.target == group and edge.source != decl.handle:
                self.dropped.append(edge)
                if not any(
                    e.source == edge.source and e.target == decl.handle for e in [*self.edges, *self.linked]
                ):
                    self.linked.append(Edge(edge.source, decl.handle, "reads_writes"))
                self.notes.append(
                    f"`{edge.source}` was put in `{decl.handle}`'s security group; it now connects "
                    "through a security-group reference instead."
                )

    def secure(self, decl: Decl, kind: str, subnet: Subnet, role: str) -> list[tuple[str, str]]:
        """A group for ``decl``: one in the VPC already used by the same kind with the same exposure
        (a second app server shares the app servers' group; a bastion never does), else a new one."""
        if subnet.vpc is None:
            return []
        given = [e.target for e in self.edges if e.source == decl.handle and e.intent == "secured_by"]
        if given:
            for handle in given:  # a group the designer declared in this draft: give it outbound
                drafted = next(
                    (
                        d
                        for d in self.decls
                        if d.handle == handle and kind_of(d.alias) == "aws_security_group"
                    ),
                    None,
                )
                has_egress = drafted is not None and (
                    "egress" in drafted.attrs
                    or any(
                        d.parent == handle and d.attrs.get("type") == "egress"
                        for d in [*self.decls, *self.added]
                        if d.alias == "sg-rule"
                    )
                )
                if drafted is not None and not has_egress:
                    access.egress_all(self, handle)
            return [(handle, "chosen") for handle in given]
        spare = self.spare_group(subnet.vpc)
        if spare is not None:  # the designer declared a group for it but did not attach it
            self.linked.append(Edge(decl.handle, spare, "secured_by"))
            self.top.groups.setdefault(spare, Group(handle=spare, vpc=subnet.vpc)).used_by.append(
                (kind, role)
            )
            access.egress_all(self, spare)
            return [(spare, "chosen")]
        group, how = _group(self.top, decl, kind=kind, vpc=subnet.vpc, role=role, handles=self.handles)
        if how == "new":
            description = f"{decl.handle} ({kind.removeprefix('aws_')})"
            group = access.new_group(self, group, subnet.vpc, description, egress=True)
        self.top.groups[group].used_by.append((kind, role))
        self.linked.append(Edge(decl.handle, group, "secured_by"))
        return [(group, how)]


def _add_drafted_network(top: Topology, decls: list[Decl]) -> None:
    """VPCs and subnets declared in the same draft count as places too."""
    for decl in decls:
        top.kind[decl.handle] = kind_of(decl.alias)
        top.parent[decl.handle] = decl.parent
    for decl in decls:
        kind = kind_of(decl.alias)
        if kind == "aws_vpc":
            top.vpcs.setdefault(
                decl.handle, {"cidr": decl.attrs.get("cidr_block"), "igw": False, "nat": False}
            )
        elif kind == "aws_subnet":
            tier, why = _tier(decl.handle, decl.attrs, False)
            top.subnets[decl.handle] = Subnet(
                handle=decl.handle,
                vpc=decl.parent,
                tier=tier,
                az=decl.attrs.get("availability_zone"),
                cidr=decl.attrs.get("cidr_block"),
                why=why,
            )
        elif kind == "aws_internet_gateway" and decl.parent in top.vpcs:
            top.vpcs[str(decl.parent)]["igw"] = True


def _peers(decl: Decl, edges: Iterable[Edge]) -> set[str]:
    return {e.target for e in edges if e.source == decl.handle} | {
        e.source for e in edges if e.target == decl.handle
    }


def _talks_to_vpc(decl: Decl, edges: list[Edge], top: Topology, decls: list[Decl]) -> bool:
    drafted = {item.handle: kind_of(item.alias) for item in decls}
    return any((drafted.get(peer) or top.kind.get(peer)) in VPC_ONLY for peer in _peers(decl, edges))


def _choose(top: Topology, decl: Decl, edges: list[Edge], public: bool) -> tuple[Subnet | None, str]:
    if not top.subnets:
        return None, ""
    tier = PUBLIC if public else PRIVATE
    peer_vpcs = {top.vpc_of(peer) for peer in _peers(decl, edges)} - {None}
    kind = kind_of(decl.alias)

    def rank(subnet: Subnet) -> tuple[int, int, int, str]:
        return (
            0 if subnet.tier == tier else 1,
            0 if subnet.vpc in peer_vpcs else 1,
            subnet.hosts.count(kind),  # spread the same kind across subnets (and AZs)
            subnet.handle,
        )

    best = min(top.subnets.values(), key=rank)
    where = f"{best.tier} subnet `{best.handle}`" + (f" ({best.az})" if best.az else "")
    if best.tier != tier:
        why = f"no {tier} subnet exists, so {where}; add one to change that"
    else:
        why = f"{where}, because {best.why}"
    if best.vpc in peer_vpcs:
        why += ", in the VPC of the resources it connects to"
    return best, why


def _group(
    top: Topology, decl: Decl, *, kind: str, vpc: str, role: str, handles: set[str]
) -> tuple[str, str]:
    """Reuse a group in the VPC used by the same kind with the same exposure, else a new one."""
    for group in sorted(top.groups.values(), key=lambda item: item.handle):
        if group.vpc == vpc and (kind, role) in group.used_by:
            return group.handle, "reused"
    name, number = f"{decl.handle}-sg", 2
    while name in handles:
        name, number = f"{decl.handle}-sg-{number}", number + 1
    return name, "new"


def _record(
    decl: Decl,
    *,
    kind: str,
    vpc: str | None,
    subnet: Subnet | None,
    groups: list[tuple[str, str]],
    why: str,
    choice: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        **({"choice": dict(choice)} if choice else {}),
        "handle": decl.handle,
        "kind": kind,
        "vpc": vpc,
        "subnet": subnet.handle if subnet is not None else decl.parent,
        "tier": subnet.tier if subnet is not None else None,
        "az": subnet.az if subnet is not None else None,
        "securityGroups": [{"handle": handle, "how": how} for handle, how in groups],
        "why": why,
    }


def describe(placement: dict[str, Any]) -> str:
    """One line: `web` → private subnet `app-a` (us-east-1a) in `main-vpc`, secured by `web-sg` (new)."""
    where = (
        f"{placement['tier']} subnet `{placement['subnet']}`"
        if placement.get("tier")
        else f"`{placement.get('subnet')}`"
    )
    if placement.get("az"):
        where += f" ({placement['az']})"
    if placement.get("vpc"):
        where += f" in `{placement['vpc']}`"
    groups = ", ".join(f"`{g['handle']}` ({g['how']})" for g in placement.get("securityGroups", []))
    return f"`{placement['handle']}` → {where}" + (f", secured by {groups}" if groups else "")


__all__ = ["PRIVATE", "PUBLIC", "Group", "Subnet", "Topology", "describe", "resolve"]
