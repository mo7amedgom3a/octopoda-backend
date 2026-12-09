"""Placement: which VPC / subnet (tier, AZ) and security group a new networked resource gets."""

from __future__ import annotations

from typing import Any

from app.modules.agents.application.skills import placement
from app.modules.agents.application.skills.decls import Decl, Edge
from app.modules.agents.application.skills.iac import AL2023_AMI, plan
from app.modules.agents.application.skills.intent import parse


def _c(cid: str, handle: str, kind: str, parent: str | None = None, **overrides: Any) -> dict[str, Any]:
    return {"id": cid, "handle": handle, "kind": kind, "parentId": parent, "overrides": overrides}


def _e(src: str, dst: str, intent: str) -> dict[str, Any]:
    return {"fromId": src, "toId": dst, "intent": intent}


def network() -> dict[str, Any]:
    """main-vpc: public-a/b routed to an IGW, app-a/b private; a db and the app SG it uses."""
    return {
        "revision": 4,
        "components": [
            _c("vpc", "main-vpc", "aws_vpc", cidr_block="10.0.0.0/16"),
            _c("igw", "main-igw", "aws_internet_gateway", "vpc"),
            _c("rt", "public-rt", "aws_route_table", "vpc"),
            _c("route", "to-internet", "aws_route", "rt"),
            _c("assoc-a", "public-a-assoc", "aws_route_table_association", "rt"),
            _c("assoc-b", "public-b-assoc", "aws_route_table_association", "rt"),
            # Named neutrally: public only because the route table says so.
            _c("sa", "edge-1", "aws_subnet", "vpc", availability_zone="us-east-1a", cidr_block="10.0.1.0/24"),
            _c("sb", "edge-2", "aws_subnet", "vpc", availability_zone="us-east-1b", cidr_block="10.0.2.0/24"),
            _c("pa", "app-a", "aws_subnet", "vpc", availability_zone="us-east-1a", cidr_block="10.0.10.0/24"),
            _c("pb", "app-b", "aws_subnet", "vpc", availability_zone="us-east-1b", cidr_block="10.0.11.0/24"),
            _c("dbg", "db-subnets", "aws_db_subnet_group", "pa"),
            _c("db", "orders-db", "aws_db_instance", "dbg"),
            _c("sg", "web-sg", "aws_security_group", "vpc"),
            _c(
                "rule",
                "web-https",
                "aws_security_group_rule",
                "sg",
                type="ingress",
                protocol="tcp",
                from_port=443,
                to_port=443,
                cidr_blocks=["0.0.0.0/0"],
            ),
        ],
        "connections": [
            _e("route", "igw", "routes_to"),
            _e("assoc-a", "sa", "routes_to"),
            _e("assoc-b", "sb", "routes_to"),
        ],
    }


def test_the_topology_reads_tiers_from_routes_and_groups_from_rules() -> None:
    top = placement.Topology.from_graph(network())
    assert {h: s.tier for h, s in top.subnets.items()} == {
        "edge-1": "public",
        "edge-2": "public",
        "app-a": "private",
        "app-b": "private",
    }
    assert top.subnets["edge-1"].why == "its route table routes to an internet gateway"
    assert top.vpcs["main-vpc"]["igw"] is True
    assert top.vpc_of("orders-db") == "main-vpc"
    fact = top.fact()[0]
    assert fact["securityGroups"] == [
        {"handle": "web-sg", "usedBy": [], "ingress": ["ingress tcp/443 from 0.0.0.0/0"]}
    ]


def test_an_app_server_goes_private_in_the_vpc_of_its_database_with_a_new_group() -> None:
    server = Decl("ec2", "api-server", {"ami": AL2023_AMI, "instance_type": "t3.micro"})
    decls, edges, placed, advice = placement.resolve(
        [server], [Edge("api-server", "orders-db", "reads_writes")], network()
    )
    assert server.parent == "app-a"
    assert {k: v for k, v in placed[0].items() if k != "notes"} | {"why": ""} == {
        "handle": "api-server",
        "kind": "aws_instance",
        "vpc": "main-vpc",
        "subnet": "app-a",
        "tier": "private",
        "az": "us-east-1a",
        "securityGroups": [{"handle": "api-server-sg", "how": "new"}],
        "why": "",
    }
    assert "in the VPC of the resources it connects to" in placed[0]["why"]
    group = next(decl for decl in decls if decl.alias == "sg")
    assert (group.handle, group.parent) == ("api-server-sg", "main-vpc")
    assert Edge("api-server", "api-server-sg", "secured_by") in edges
    assert advice == []
    assert placement.describe(placed[0]) == (
        "`api-server` → private subnet `app-a` (us-east-1a) in `main-vpc`, secured by `api-server-sg` (new)"
    )


def test_a_bastion_with_a_public_ip_goes_public() -> None:
    bastion = Decl("ec2", "ops-bastion", {"associate_public_ip_address": True})
    _, _, placed, _ = placement.resolve([bastion], [], network())
    assert (bastion.parent, placed[0]["tier"]) == ("edge-1", "public")
    assert "asks for a public IP" not in placed[0]["why"]  # the reason names the subnet choice
    assert "route table routes to an internet gateway" in placed[0]["why"]


def test_two_servers_spread_across_azs_and_share_one_group() -> None:
    first, second = Decl("ec2", "worker-1"), Decl("ec2", "worker-2")
    decls, _edges, placed, _ = placement.resolve([first, second], [], network())
    assert {first.parent, second.parent} == {"app-a", "app-b"}
    assert [item["securityGroups"] for item in placed] == [
        [{"handle": "worker-1-sg", "how": "new"}],
        [{"handle": "worker-1-sg", "how": "reused"}],  # same kind, same tier, same VPC
    ]
    assert [decl.handle for decl in decls if decl.alias == "sg"] == ["worker-1-sg", "main-vpc-endpoints-sg"]


def test_an_existing_group_used_by_the_same_kind_is_reused() -> None:
    graph = network()
    graph["components"].append(_c("old", "legacy-app", "aws_instance", "pa"))
    graph["connections"].append(_e("old", "sg", "secured_by"))
    _, edges, placed, _ = placement.resolve([Decl("ec2", "app-2")], [], graph)
    assert placed[0]["securityGroups"] == [{"handle": "web-sg", "how": "reused"}]
    assert Edge("app-2", "web-sg", "secured_by") in edges


def test_a_designers_choice_is_kept_but_a_tier_mismatch_is_flagged() -> None:
    server = Decl("ec2", "internal-api", parent="edge-2")
    _, _, placed, advice = placement.resolve([server], [], network())
    assert server.parent == "edge-2"
    assert placed[0]["tier"] == "public"
    assert advice == [
        "`internal-api` sits in public subnet `edge-2` although an application server stays off the "
        "internet (reach it via SSM or a load balancer)."
    ]


def test_a_given_security_group_is_respected() -> None:
    _, edges, placed, _ = placement.resolve(
        [Decl("ec2", "web-1")], [Edge("web-1", "web-sg", "secured_by")], network()
    )
    assert placed[0]["securityGroups"] == [{"handle": "web-sg", "how": "chosen"}]
    assert [e.target for e in edges if e.source == "web-1" and e.intent == "secured_by"] == ["web-sg"]


def test_functions_join_the_vpc_only_to_reach_something_inside_it() -> None:
    plain, data = Decl("lambda", "resize"), Decl("lambda", "reports")
    _, _, placed, _ = placement.resolve(
        [plain, data], [Edge("reports", "orders-db", "reads_writes")], network()
    )
    assert plain.parent is None
    assert [item["handle"] for item in placed] == ["reports"]
    assert (data.parent, placed[0]["securityGroups"][0]["how"]) == ("app-a", "new")


def test_load_balancers_report_their_companion_group_and_scheme() -> None:
    lb = Decl("lb", "public-lb", {"internal": False})
    _, _, placed, _ = placement.resolve([lb], [], network())
    assert placed[0]["tier"] == "public"
    assert placed[0]["securityGroups"] == [{"handle": "public-lb_sg", "how": "companion"}]
    internal = Decl("lb", "inner-lb")
    placement.resolve([internal], [], network(), choices={"aws_lb": {"tier": "private"}})
    assert internal.attrs["internal"] is True and internal.parent in {"app-a", "app-b"}


def test_without_any_network_a_server_gets_one() -> None:
    server = Decl("ec2", "lonely")
    decls, _, placed, advice = placement.resolve([server], [], {"components": [], "connections": []})
    assert server.parent == "main-vpc-private" and placed[0]["tier"] == "private"
    assert [d.alias for d in decls if d.alias in {"vpc", "subnet"}] == ["vpc", "subnet"]
    assert any("assumed region us-east-1" in item for item in advice)  # no AZ to read it from


def test_without_a_public_subnet_a_bastion_lands_private_with_a_note() -> None:
    graph = network()
    graph["connections"] = []  # no route to the IGW any more, and neutral names: all private
    for item in graph["components"]:
        item["handle"] = item["handle"].replace("edge-", "zone-")
    bastion = Decl("ec2", "bastion", {"associate_public_ip_address": True})
    app = Decl("ec2", "app-1")
    _, _, placed, advice = placement.resolve([app, bastion], [], graph)
    assert placed[1]["tier"] == "private"
    assert placed[1]["why"].startswith("no public subnet exists")
    assert "cannot be reached from the internet: connect with SSM Session Manager" in advice[0]
    # A bastion that had to fall back to a private subnet still never shares the app servers' group.
    assert placed[1]["securityGroups"] == [{"handle": "bastion-sg", "how": "new"}]


def test_the_recipe_book_adds_a_server_and_lets_placement_place_it() -> None:
    decls, _ = plan(parse("add an ec2 server"), [])
    server = next(decl for decl in decls if decl.alias == "ec2")
    assert server.attrs["ami"] == AL2023_AMI
    assert server.attrs["associate_public_ip_address"] is False
    assert server.parent is None
    bastion = next(decl for decl in plan(parse("add a bastion host"), [])[0] if decl.alias == "ec2")
    assert bastion.handle.endswith("bastion") and bastion.attrs["associate_public_ip_address"] is True


# --- the person's choices ----------------------------------------------------------------------


def _by_alias(decls: list[Decl], alias: str) -> list[Decl]:
    return [decl for decl in decls if decl.alias == alias]


def test_private_with_session_manager_adds_a_profile_and_endpoints_without_nat() -> None:
    server = Decl("ec2", "app")
    decls, edges, placed, _ = placement.resolve(
        [server],
        [],
        network(),
        choices={"aws_instance": {"tier": "private", "access": "ssm"}},
        region="eu-west-1",
    )
    assert server.parent == "app-a" and server.attrs["associate_public_ip_address"] is False
    profile = _by_alias(decls, "instance-profile")[0]
    role = _by_alias(decls, "iam-role")[0]
    assert server.attrs["iam_instance_profile"] == profile.handle and profile.attrs["role"] == role.handle
    assert "ssmmessages:OpenDataChannel" in role.attrs["inline_policy"][0]["policy"]
    assert "managed_policy_arns" not in role.attrs  # deprecated in provider 6.x
    services = sorted(d.attrs["service_name"] for d in _by_alias(decls, "vpc-endpoint"))
    assert services == [f"com.amazonaws.eu-west-1.{name}" for name in ("ec2messages", "ssm", "ssmmessages")]
    https = next(d for d in _by_alias(decls, "sg-rule") if d.parent == "main-vpc-endpoints-sg")
    assert (https.attrs["from_port"], https.attrs["source_security_group_id"]) == (443, "app-sg")
    assert not [d for d in _by_alias(decls, "sg-rule") if d.attrs.get("from_port") == 22]  # no SSH at all
    assert placed[0]["choice"] == {"tier": "private", "access": "ssm"}
    assert Edge("main-vpc-ssm", "app-a", "egress_to") in edges


def test_session_manager_uses_the_nat_gateway_when_there_is_one() -> None:
    graph = network()
    graph["components"].append(_c("nat", "main-nat", "aws_nat_gateway", "sa"))
    decls, _, _, _ = placement.resolve(
        [Decl("ec2", "app")], [], graph, choices={"aws_instance": {"access": "ssm"}}
    )
    assert _by_alias(decls, "vpc-endpoint") == [] and len(_by_alias(decls, "instance-profile")) == 1


def test_an_instance_connect_endpoint_opens_ssh_only_from_its_group() -> None:
    decls, edges, _, _ = placement.resolve(
        [Decl("ec2", "app")], [], network(), choices={"aws_instance": {"tier": "private", "access": "eic"}}
    )
    endpoint = _by_alias(decls, "ec2-connect")[0]
    assert endpoint.parent == "app-a"
    group = next(e.target for e in edges if e.source == endpoint.handle and e.intent == "secured_by")
    ssh = next(d for d in _by_alias(decls, "sg-rule") if d.parent == "app-sg" and d.attrs["from_port"] == 22)
    assert ssh.attrs["source_security_group_id"] == group and "cidr_blocks" not in ssh.attrs
    egress = next(d for d in _by_alias(decls, "sg-rule") if d.parent == group)
    assert (egress.attrs["type"], egress.attrs["source_security_group_id"]) == ("egress", "app-sg")


def test_a_bastion_lives_public_and_is_the_only_ssh_source() -> None:
    decls, _edges, _, advice = placement.resolve(
        [Decl("ec2", "app")],
        [],
        network(),
        choices={"aws_instance": {"tier": "private", "access": "bastion"}},
    )
    bastion = next(d for d in _by_alias(decls, "ec2") if d.handle.endswith("bastion"))
    assert bastion.parent == "edge-1" and bastion.attrs["associate_public_ip_address"] is True
    ssh = next(d for d in _by_alias(decls, "sg-rule") if d.parent == "app-sg" and d.attrs["from_port"] == 22)
    assert ssh.attrs["source_security_group_id"] == "main-vpc-bastion-sg"
    assert any("203.0.113.0/24" in item for item in advice)  # a placeholder, never 0.0.0.0/0


def test_choosing_public_without_a_public_subnet_builds_one_with_its_route() -> None:
    graph = network()
    graph["connections"] = []
    for item in graph["components"]:
        item["handle"] = item["handle"].replace("edge-", "zone-")
    graph["components"] = [c for c in graph["components"] if c["kind"] != "aws_internet_gateway"]
    web = Decl("ec2", "web")
    decls, edges, placed, _ = placement.resolve(
        [web], [], graph, choices={"aws_instance": {"tier": "public", "inbound": "web"}}
    )
    subnet = _by_alias(decls, "subnet")[0]
    assert web.parent == subnet.handle and subnet.attrs["map_public_ip_on_launch"] is True
    assert subnet.attrs["cidr_block"] == "10.0.3.0/24"  # the first free /24 in 10.0.0.0/16
    assert [d.alias for d in decls if d.alias in {"igw", "route-table", "route", "route-association"}] == [
        "igw",
        "route-table",
        "route",
        "route-association",
    ]
    route = _by_alias(decls, "route")[0]
    assert route.attrs["destination_cidr_block"] == "0.0.0.0/0"
    assert Edge(route.handle, "main-vpc-igw", "routes_to") in edges
    ports = sorted(
        d.attrs["from_port"] for d in _by_alias(decls, "sg-rule") if d.attrs.get("type") == "ingress"
    )
    assert ports == [80, 443] and placed[0]["tier"] == "public"


def test_a_database_allows_only_its_clients_by_security_group_reference() -> None:
    graph = network()
    graph["components"].append(_c("api", "orders-api", "aws_instance", "pa"))
    graph["components"].append(_c("api-sg", "orders-api-sg", "aws_security_group", "vpc"))
    graph["connections"].append(_e("api", "api-sg", "secured_by"))
    db = Decl("rds", "billing-db", {"engine": "postgres"}, parent="db-subnets")
    reporter = Decl("lambda", "reports")
    decls, edges, placed, _ = placement.resolve(
        [db, reporter],
        [Edge("orders-api", "billing-db", "reads_writes"), Edge("reports", "billing-db", "reads_from")],
        graph,
        choices={"aws_db_instance": {"tier": "private", "access": "app-only"}},
    )
    assert db.attrs["publicly_accessible"] is False
    assert Edge("billing-db", "billing-db-sg", "secured_by") in edges
    rules = {
        d.attrs["source_security_group_id"]: d.attrs
        for d in _by_alias(decls, "sg-rule")
        if d.parent == "billing-db-sg"
    }
    assert set(rules) == {"orders-api-sg", "reports-sg"}  # the lambda got its group first
    assert {attrs["from_port"] for attrs in rules.values()} == {5432}
    assert all("cidr_blocks" not in attrs for attrs in rules.values())
    record = next(item for item in placed if item["handle"] == "billing-db")
    assert record["tier"] == "private" and record["vpc"] == "main-vpc"
    assert any("security-group references" in note for note in record.get("notes", []))


def test_a_new_server_is_let_into_an_existing_database() -> None:
    graph = network()
    graph["components"].append(_c("dbsg", "orders-db_sg", "aws_security_group", "vpc"))
    graph["components"][-1]["ownedById"] = "db"  # the database's companion group
    server = Decl("ec2", "reports-box")
    decls, _, _, _ = placement.resolve(
        [server, Decl("rds", "audit-db", parent="db-subnets")],
        [Edge("reports-box", "audit-db", "reads_writes")],
        graph,
    )
    rule = next(d for d in _by_alias(decls, "sg-rule") if d.parent == "audit-db-sg")
    assert rule.attrs["source_security_group_id"] == "reports-box-sg" and rule.attrs["from_port"] == 3306


def test_the_region_comes_from_the_architecture_or_a_subnet_az() -> None:
    decls, _, _, advice = placement.resolve([Decl("ec2", "app")], [], network())
    assert _by_alias(decls, "vpc-endpoint")[0].attrs["service_name"] == "com.amazonaws.us-east-1.ssm"
    assert not any("assumed region" in item for item in advice)  # read from us-east-1a


def test_an_empty_architecture_gets_the_smallest_network_for_the_choice() -> None:
    server = Decl("ec2", "app")
    decls, _, placed, advice = placement.resolve(
        [server],
        [],
        {"components": [], "connections": []},
        choices={"aws_instance": {"tier": "private"}},
        region="eu-west-1",
    )
    vpc = _by_alias(decls, "vpc")[0]
    subnet = _by_alias(decls, "subnet")[0]
    assert (vpc.handle, subnet.parent, server.parent) == ("main-vpc", "main-vpc", subnet.handle)
    assert subnet.attrs["cidr_block"] == "10.0.1.0/24" and "map_public_ip_on_launch" not in subnet.attrs
    assert placed[0]["tier"] == "private" and advice == []


def test_a_group_the_designer_declared_gets_outbound_back() -> None:
    server = Decl("ec2", "app")
    group = Decl("sg", "app-sg", {"name": "app-sg"}, parent="main-vpc")
    decls, _, _, _ = placement.resolve([server, group], [Edge("app", "app-sg", "secured_by")], network())
    egress = [d for d in _by_alias(decls, "sg-rule") if d.parent == "app-sg" and d.attrs["type"] == "egress"]
    assert [(e.attrs["protocol"], e.attrs["cidr_blocks"]) for e in egress] == [("-1", ["0.0.0.0/0"])]


def test_the_live_database_draft_is_made_reachable_and_two_az() -> None:
    """Reproduces a real model draft: a subnet group as a raw `subnet_ids` list, one private subnet,
    and the instance dropped into the database's own security group."""
    graph = {
        "components": [
            _c("vpc", "main-vpc", "aws_vpc", cidr_block="10.0.0.0/16"),
            _c(
                "p1",
                "main-vpc-private",
                "aws_subnet",
                "vpc",
                cidr_block="10.0.1.0/24",
                availability_zone="eu-west-1a",
            ),
            _c("i", "reporting-instance", "aws_instance", "p1"),
            _c("isg", "reporting-instance-sg", "aws_security_group", "vpc"),
        ],
        "connections": [_e("i", "isg", "secured_by")],
    }
    group = Decl("db-subnet-group", "reporting-db-subnet-group", {"subnet_ids": ["main-vpc-private"]})
    db = Decl("rds", "reporting-db", {"engine": "postgres"}, parent="reporting-db-subnet-group")
    dbsg = Decl("sg", "reporting-db-sg", {"name": "reporting-db-sg"}, parent="main-vpc")
    shared = Edge("reporting-instance", "reporting-db-sg", "secured_by")
    decls, edges, placed, _ = placement.resolve(
        [dbsg, group, db],
        [Edge("reporting-db", "reporting-db-sg", "secured_by"), shared],
        graph,
        choices={"aws_db_instance": {"tier": "private", "access": "app-only"}},
        region="eu-west-1",
    )
    assert "subnet_ids" not in group.attrs and group.parent == "main-vpc-private"
    second = _by_alias(decls, "subnet")[0]
    assert second.attrs["availability_zone"] == "eu-west-1b"  # RDS needs two AZs
    assert Edge("reporting-db-subnet-group", second.handle, "egress_to") in edges
    assert shared not in edges and Edge("reporting-instance", "reporting-db", "reads_writes") in edges
    rule = next(d for d in _by_alias(decls, "sg-rule") if d.parent == "reporting-db-sg")
    assert (
        rule.attrs["source_security_group_id"] == "reporting-instance-sg" and rule.attrs["from_port"] == 5432
    )
    record = next(item for item in placed if item["handle"] == "reporting-db")
    assert record["vpc"] == "main-vpc" and record["securityGroups"] == [
        {"handle": "reporting-db-sg", "how": "chosen"}
    ]


def test_a_group_the_designer_declared_but_did_not_attach_is_used() -> None:
    """A live draft declared `reporting-ec2-sg` without an edge; Checkov then flagged it as unattached."""
    server = Decl("ec2", "reporting")
    spare = Decl("sg", "reporting-ec2-sg", {"name": "reporting-ec2-sg"}, parent="main-vpc")
    decls, edges, placed, _ = placement.resolve([server, spare], [], network())
    assert Edge("reporting", "reporting-ec2-sg", "secured_by") in edges
    assert placed[0]["securityGroups"] == [{"handle": "reporting-ec2-sg", "how": "chosen"}]
    assert "reporting-sg" not in {d.handle for d in _by_alias(decls, "sg")}  # no second group
