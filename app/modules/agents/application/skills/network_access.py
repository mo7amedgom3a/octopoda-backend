"""How people and services reach a placed resource: the person's placement choices made concrete.

The catalog (``network.questions``) says what can be asked and what each answer means; this module
turns an answer into declarations:

- a **private EC2 instance** is reached through
  - ``ssm``: an instance profile with ``AmazonSSMManagedInstanceCore`` (and, when the VPC has no NAT
    gateway, interface endpoints for ssm / ssmmessages / ec2messages that allow 443 from the
    instance's security group);
  - ``eic``: an EC2 Instance Connect Endpoint in the subnet; the instance allows SSH only from the
    endpoint's security group;
  - ``bastion``: a public bastion; the instance allows SSH only from the bastion's security group;
- a **public EC2 instance** opens exactly what ``inbound`` says (web, SSH from an admin range, none);
- a **database** allows its engine port only from the security groups of what connects to it (a
  security-group reference, never a CIDR), plus a bastion's group when admins go through one.

Placement (``placement._Run``) owns the topology and the handle set; everything here appends to it.
"""

from __future__ import annotations

import ipaddress
import json
from typing import TYPE_CHECKING, Any

from app.modules.agents.application.skills.decls import Decl, Edge

if TYPE_CHECKING:
    from app.modules.agents.application.skills.placement import Subnet, _Run

AL2023_AMI = "resolve:ssm:/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
#: The permissions of the AWS managed policy AmazonSSMManagedInstanceCore, inline: provider 6.x
#: deprecates ``managed_policy_arns`` and the catalog has no policy-attachment kind.
SSM_CORE_ACTIONS = (
    "ssm:DescribeAssociation",
    "ssm:GetDeployablePatchSnapshotForInstance",
    "ssm:GetDocument",
    "ssm:DescribeDocument",
    "ssm:GetManifest",
    "ssm:GetParameter",
    "ssm:GetParameters",
    "ssm:ListAssociations",
    "ssm:ListInstanceAssociations",
    "ssm:PutInventory",
    "ssm:PutComplianceItems",
    "ssm:PutConfigurePackageResult",
    "ssm:UpdateAssociationStatus",
    "ssm:UpdateInstanceAssociationStatus",
    "ssm:UpdateInstanceInformation",
    "ssmmessages:CreateControlChannel",
    "ssmmessages:CreateDataChannel",
    "ssmmessages:OpenControlChannel",
    "ssmmessages:OpenDataChannel",
    "ec2messages:AcknowledgeMessage",
    "ec2messages:DeleteMessage",
    "ec2messages:FailMessage",
    "ec2messages:GetEndpoint",
    "ec2messages:GetMessages",
    "ec2messages:SendReply",
)
SSM_CORE_POLICY = json.dumps(
    {
        "Version": "2012-10-17",
        "Statement": [{"Effect": "Allow", "Action": list(SSM_CORE_ACTIONS), "Resource": "*"}],
    },
    separators=(",", ":"),
)
EC2_TRUST = (
    '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"ec2.amazonaws.com"},'
    '"Action":"sts:AssumeRole"}]}'
)
#: Documentation range (RFC 5737): a visible placeholder the person must replace, never 0.0.0.0/0.
ADMIN_CIDR = "203.0.113.0/24"
SSM_SERVICES = ("ssm", "ssmmessages", "ec2messages")
DB_KINDS = frozenset({"aws_db_instance", "aws_rds_cluster"})
CLIENT_INTENTS = frozenset({"reads_writes", "reads_from", "writes_to"})


def unique(run: _Run, base: str) -> str:
    name, number = base, 2
    while name in run.handles:
        name, number = f"{base}-{number}", number + 1
    run.handles.add(name)
    return name


def declare(run: _Run, alias: str, base: str, attrs: dict[str, Any], parent: str | None = None) -> str:
    handle = unique(run, base)
    run.added.append(Decl(alias, handle, attrs, parent))
    return handle


def rule(run: _Run, group: str, base: str, **attrs: Any) -> str:
    """An ``aws_security_group_rule`` on ``group`` (``source_security_group_id`` = a reference)."""
    return declare(run, "sg-rule", base, {"protocol": "tcp", **attrs}, group)


def egress_all(run: _Run, group: str) -> None:
    """Terraform drops AWS's default allow-all egress; compute needs it back (packages, SSM…)."""
    rule(
        run,
        group,
        f"{group}-egress",
        type="egress",
        protocol="-1",
        from_port=0,
        to_port=0,
        cidr_blocks=["0.0.0.0/0"],
        description="All outbound (the AWS default)",
    )


def new_group(run: _Run, base: str, vpc: str, description: str, *, egress: bool) -> str:
    group = declare(run, "sg", base, {"name": base, "description": description}, vpc)
    if egress:
        egress_all(run, group)
    from app.modules.agents.application.skills.placement import Group  # noqa: PLC0415 - cycle

    run.top.groups[group] = Group(handle=group, vpc=vpc)
    return group


def ensure_vpc(run: _Run) -> str:
    """A VPC for an architecture that has none (10.0.0.0/16, DNS hostnames on)."""
    vpc = declare(run, "vpc", "main-vpc", {"cidr_block": "10.0.0.0/16", "enable_dns_hostnames": True})
    run.top.vpcs[vpc] = {"cidr": "10.0.0.0/16", "igw": False, "nat": False}
    run.top.kind[vpc] = "aws_vpc"
    run.notes.append(f"The architecture had no network: added VPC `{vpc}` (10.0.0.0/16).")
    return vpc


def ensure_subnet(run: _Run, tier: str, vpc: str) -> Subnet | None:
    """A subnet of ``tier`` in ``vpc``: reuse one, else declare it (and, for public, the internet
    gateway, a route table with ``0.0.0.0/0 → igw`` and the association)."""
    found = sorted(
        (s for s in run.top.subnets.values() if s.vpc == vpc and s.tier == tier), key=lambda s: s.handle
    )
    return found[0] if found else new_subnet(run, tier, vpc)


def new_subnet(run: _Run, tier: str, vpc: str) -> Subnet | None:
    from app.modules.agents.application.skills.placement import PUBLIC, Subnet  # noqa: PLC0415

    cidr = _free_cidr(run, vpc)
    if cidr is None:
        run.advice.append(f"`{vpc}` has no free /24 for a {tier} subnet; add one by hand.")
        return None
    attrs: dict[str, Any] = {"cidr_block": cidr, "tags": {"Tier": tier}}
    zone = _next_zone(run, vpc, tier)
    if zone is not None:
        attrs["availability_zone"] = zone
    if tier == PUBLIC:
        attrs["map_public_ip_on_launch"] = True
    handle = declare(run, "subnet", f"{vpc}-{tier}", attrs, vpc)
    subnet = Subnet(
        handle=handle, vpc=vpc, tier=tier, az=zone, cidr=cidr, why=f"created as the VPC had no {tier} subnet"
    )
    run.top.subnets[handle] = subnet
    run.top.parent[handle] = vpc
    if tier == PUBLIC:
        table = run.top.public_tables.get(vpc)
        if table is None:
            gateway = run.top.gateways.get(vpc) or declare(run, "igw", f"{vpc}-igw", {}, vpc)
            run.top.gateways[vpc] = gateway
            run.top.vpcs[vpc]["igw"] = True
            table = declare(run, "route-table", f"{vpc}-public-rt", {}, vpc)
            route = declare(
                run, "route", f"{vpc}-to-internet", {"destination_cidr_block": "0.0.0.0/0"}, table
            )
            run.linked.append(Edge(route, gateway, "routes_to"))
            run.top.public_tables[vpc] = table
        association = declare(run, "route-association", f"{handle}-rta", {}, table)
        run.linked.append(Edge(association, handle, "routes_to"))
    run.notes.append(f"Added {tier} subnet `{handle}` ({cidr}{', ' + zone if zone else ''}) in `{vpc}`.")
    return subnet


def _next_zone(run: _Run, vpc: str, tier: str) -> str | None:
    """The first AZ of the region this VPC's ``tier`` subnets do not use yet (a, b, c)."""
    if not run.region_known:
        return None
    used = {s.az for s in run.top.subnets.values() if s.vpc == vpc and s.tier == tier}
    return next((f"{run.region}{letter}" for letter in "abc" if f"{run.region}{letter}" not in used), None)


def db_subnets(run: _Run, vpc: str) -> list[Subnet]:
    """Private subnets in two AZs: RDS refuses a DB subnet group that covers fewer."""
    from app.modules.agents.application.skills.placement import PRIVATE  # noqa: PLC0415

    def private() -> list[Subnet]:
        return sorted(
            (s for s in run.top.subnets.values() if s.vpc == vpc and s.tier == PRIVATE),
            key=lambda s: s.handle,
        )

    found = private()
    zones = {s.az or s.handle for s in found}
    while len(zones) < 2:  # noqa: PLR2004 - RDS needs two AZs
        created = new_subnet(run, PRIVATE, vpc)
        if created is None:
            break
        zones.add(created.az or created.handle)
        found = private()
    chosen: list[Subnet] = []
    for subnet in found:  # one per AZ is enough
        if (subnet.az or subnet.handle) not in {(s.az or s.handle) for s in chosen}:
            chosen.append(subnet)
    unpinned = [s.handle for s in chosen if not s.az]
    if unpinned and len(chosen) > 1:
        run.advice.append(
            "Set `availability_zone` on "
            + ", ".join(f"`{h}`" for h in unpinned)
            + " so the database's subnets are guaranteed to be in different AZs."
        )
    return chosen


def _free_cidr(run: _Run, vpc: str) -> str | None:
    block = run.top.vpcs.get(vpc, {}).get("cidr")
    try:
        network = ipaddress.ip_network(str(block)) if block else ipaddress.ip_network("10.0.0.0/16")
    except ValueError:
        return None
    used = []
    for subnet in run.top.subnets.values():
        if subnet.vpc == vpc and subnet.cidr:
            try:
                used.append(ipaddress.ip_network(subnet.cidr))
            except ValueError:
                continue
    if network.prefixlen > 24:  # noqa: PLR2004 - a /24 per subnet
        return None
    for candidate in network.subnets(new_prefix=24):
        if candidate.network_address == network.network_address:
            continue  # keep the first /24 free for the network's own conventions
        if not any(candidate.overlaps(item) for item in used):
            return str(candidate)
    return None


# --- EC2 ----------------------------------------------------------------------------------------


def instance(run: _Run, decl: Decl, subnet: Subnet, group: str | None, choice: dict[str, str]) -> None:
    from app.modules.agents.application.skills.placement import PUBLIC  # noqa: PLC0415

    decl.attrs.setdefault("ami", AL2023_AMI)
    decl.attrs.setdefault("instance_type", "t3.micro")
    decl.attrs.setdefault("metadata_options", [{"http_tokens": "required", "http_endpoint": "enabled"}])
    public = subnet.tier == PUBLIC
    decl.attrs["associate_public_ip_address"] = public
    if group is None or subnet.vpc is None:
        return
    if public:
        _inbound(run, decl, group, choice.get("inbound", "web"))
        return
    access = choice.get("access", "ssm")
    if access == "ssm":
        _ssm(run, decl, subnet, group)
    elif access == "eic":
        _eic(run, decl, subnet, group)
    elif access == "bastion":
        bastion = _bastion(run, subnet.vpc)
        if bastion is not None:
            _allow(
                run,
                group,
                bastion,
                port=22,
                base=f"{decl.handle}-ssh-from-bastion",
                description="SSH from the bastion",
            )
    else:
        run.notes.append(f"`{decl.handle}` has no interactive access; configure it with user data.")


def _inbound(run: _Run, decl: Decl, group: str, inbound: str) -> None:
    if inbound == "web":
        for port in (80, 443):
            rule(
                run,
                group,
                f"{decl.handle}-in-{port}",
                type="ingress",
                from_port=port,
                to_port=port,
                cidr_blocks=["0.0.0.0/0"],
                description=f"{'HTTPS' if port == 443 else 'HTTP'} from the internet",  # noqa: PLR2004
            )
        run.notes.append(f"`{decl.handle}` accepts HTTP/HTTPS from the internet; nothing else is open.")
    elif inbound == "ssh-admin":
        rule(
            run,
            group,
            f"{decl.handle}-ssh-admin",
            type="ingress",
            from_port=22,
            to_port=22,
            cidr_blocks=[ADMIN_CIDR],
            description="SSH from the admin range (replace the placeholder)",
        )
        run.advice.append(
            f"Replace the placeholder {ADMIN_CIDR} on `{decl.handle}`'s SSH rule with your office/VPN range."
        )


def _ssm(run: _Run, decl: Decl, subnet: Subnet, group: str) -> None:
    role = declare(
        run,
        "iam-role",
        f"{decl.handle}-ssm-role",
        {
            "assume_role_policy": EC2_TRUST,
            "inline_policy": [{"name": "ssm-managed-instance-core", "policy": SSM_CORE_POLICY}],
        },
    )
    run.added[-1].attrs["name"] = role
    profile = declare(run, "instance-profile", f"{decl.handle}-profile", {"role": role})
    run.added[-1].attrs["name"] = profile
    decl.attrs["iam_instance_profile"] = profile
    vpc = str(subnet.vpc)
    if run.top.vpcs.get(vpc, {}).get("nat"):
        run.notes.append(f"`{decl.handle}` reaches Systems Manager through the NAT gateway.")
        return
    endpoints_group = run.top.endpoint_groups.get(vpc)
    if endpoints_group is None:
        endpoints_group = new_group(
            run, f"{vpc}-endpoints-sg", vpc, "Systems Manager interface endpoints", egress=False
        )
        run.top.endpoint_groups[vpc] = endpoints_group
        region = run.region
        for service in SSM_SERVICES:
            endpoint = declare(
                run,
                "vpc-endpoint",
                f"{vpc}-{service}",
                {
                    "service_name": f"com.amazonaws.{region}.{service}",
                    "vpc_endpoint_type": "Interface",
                    "private_dns_enabled": True,
                },
                vpc,
            )
            run.linked += [
                Edge(endpoint, subnet.handle, "egress_to"),
                Edge(endpoint, endpoints_group, "secured_by"),
            ]
        run.notes.append(
            f"No NAT gateway in `{vpc}`: added interface endpoints for {', '.join(SSM_SERVICES)} in "
            f"{region} so Session Manager works without internet."
        )
    _allow(
        run,
        endpoints_group,
        group,
        port=443,
        base=f"{endpoints_group}-from-{decl.handle}",
        description="HTTPS from the instances",
    )


def _eic(run: _Run, decl: Decl, subnet: Subnet, group: str) -> None:
    vpc = str(subnet.vpc)
    endpoint_group = run.top.eic_groups.get(vpc)
    if endpoint_group is None:
        endpoint = declare(
            run, "ec2-connect", f"{subnet.handle}-eic", {"preserve_client_ip": False}, subnet.handle
        )
        endpoint_group = new_group(run, f"{endpoint}-sg", vpc, "EC2 Instance Connect Endpoint", egress=False)
        run.linked.append(Edge(endpoint, endpoint_group, "secured_by"))
        run.top.eic_groups[vpc] = endpoint_group
    _allow(
        run,
        group,
        endpoint_group,
        port=22,
        base=f"{decl.handle}-ssh-from-eic",
        description="SSH from the Instance Connect Endpoint",
    )
    rule(
        run,
        endpoint_group,
        f"{endpoint_group}-to-{decl.handle}",
        type="egress",
        from_port=22,
        to_port=22,
        source_security_group_id=group,
        description=f"SSH to {decl.handle}",
    )
    run.notes.append(f"Connect to `{decl.handle}` with `aws ec2-instance-connect ssh --instance-id …`.")


def _bastion(run: _Run, vpc: str) -> str | None:
    """The VPC's bastion security group, declaring the bastion (public subnet, SSH from the admin
    range) the first time."""
    from app.modules.agents.application.skills.placement import PUBLIC  # noqa: PLC0415

    found = run.top.bastion_groups.get(vpc)
    if found is not None:
        return found
    subnet = ensure_subnet(run, PUBLIC, vpc)
    if subnet is None:
        return None
    group = new_group(run, f"{vpc}-bastion-sg", vpc, "Bastion host", egress=True)
    host = declare(
        run,
        "ec2",
        f"{vpc}-bastion",
        {
            "ami": AL2023_AMI,
            "instance_type": "t3.micro",
            "associate_public_ip_address": True,
            "metadata_options": [{"http_tokens": "required", "http_endpoint": "enabled"}],
        },
        subnet.handle,
    )
    run.linked.append(Edge(host, group, "secured_by"))
    rule(
        run,
        group,
        f"{group}-ssh-admin",
        type="ingress",
        from_port=22,
        to_port=22,
        cidr_blocks=[ADMIN_CIDR],
        description="SSH from the admin range (replace the placeholder)",
    )
    run.advice.append(
        f"Replace the placeholder {ADMIN_CIDR} on the bastion's SSH rule with your admin range."
    )
    run.top.bastion_groups[vpc] = group
    return group


def _allow(run: _Run, group: str, source: str, *, port: int, base: str, description: str) -> None:
    rule(
        run,
        group,
        base,
        type="ingress",
        from_port=port,
        to_port=port,
        source_security_group_id=source,
        description=description,
    )


# --- databases ----------------------------------------------------------------------------------


def database(run: _Run, decl: Decl, *, kind: str, vpc: str, group: str, choice: dict[str, str]) -> None:
    """Private by default; callers get the engine port through a security-group reference."""
    public = choice.get("tier") == "public"
    if kind == "aws_db_instance":
        decl.attrs["publicly_accessible"] = public
    if public:
        run.advice.append(
            f"`{decl.handle}` is publicly accessible: it needs public subnets in its DB subnet group "
            "and is reachable from the internet wherever its security group allows. Keep it private "
            "unless you really need it."
        )
    port = engine_port(decl.attrs)
    links = [e for e in [*run.edges, *run.linked] if e not in run.dropped]
    clients = sorted(
        {e.source for e in links if e.target == decl.handle and e.intent in CLIENT_INTENTS}
        | {e.target for e in links if e.source == decl.handle and e.intent in CLIENT_INTENTS}
    )
    allowed: list[str] = []
    for client in clients:
        groups = run.groups_of(client)
        if not groups:
            run.advice.append(
                f"`{client}` connects to `{decl.handle}` but has no security group to reference; "
                "give it one so the database can allow it."
            )
        for source in groups:
            _allow(
                run,
                group,
                source,
                port=port,
                base=f"{decl.handle}-from-{client}",
                description=f"{client} to the database",
            )
            allowed.append(client)
    access = choice.get("access", "app-only")
    if access == "admin-bastion":
        bastion = _bastion(run, vpc)
        if bastion is not None:
            _allow(
                run,
                group,
                bastion,
                port=port,
                base=f"{decl.handle}-from-bastion",
                description="Admins through the bastion",
            )
            allowed.append("the bastion")
    elif access == "admin-ssm":
        run.notes.append(
            f"Admins reach `{decl.handle}` with SSM port forwarding "
            "(AWS-StartPortForwardingSessionToRemoteHost) through an SSM-managed instance it allows."
        )
    run.notes.append(
        f"`{decl.handle}` accepts port {port} only from "
        + (
            ", ".join(f"`{item}`" for item in allowed)
            if allowed
            else "nothing yet (no client connects to it)"
        )
        + " — security-group references, no CIDRs."
    )


def engine_port(attrs: dict[str, Any]) -> int:
    if isinstance(attrs.get("port"), int):
        return int(attrs["port"])
    engine = str(attrs.get("engine", "mysql")).lower()
    return (
        5432
        if "postgres" in engine
        else 1433
        if "sqlserver" in engine
        else 1521
        if "oracle" in engine
        else 3306
    )


def region_of(run_region: str | None, subnets: list[Subnet]) -> tuple[str, bool]:
    """The architecture's region, else one read from a subnet's AZ, else us-east-1 (flagged)."""
    if run_region:
        return run_region, True
    for subnet in subnets:
        if subnet.az and subnet.az[-1].isalpha():
            return subnet.az[:-1], True
    return "us-east-1", False


__all__ = ["database", "engine_port", "ensure_subnet", "instance", "region_of"]
