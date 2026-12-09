"""A3 IaC skill: declarations → ``.octo`` patch → compile → repair (≤3) → ops.

``plan`` is a keyword recipe book (the mock runtime's "thinking", and the LangGraph fallback when
the model's draft is unusable). Everything after it is real: the patch is compiled by the DSL port
against the head graph (catalog + warehouse validation included), errors come back as diagnostics
with line numbers and are repaired by dropping the offending added lines.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

from app.modules.agents.application.skills import network_access
from app.modules.agents.application.skills import placement as places
from app.modules.agents.application.skills.base import Draft, SkillContext
from app.modules.agents.application.skills.decls import Decl, Edge, fmt_attr
from app.modules.agents.application.skills.intent import Intent

AGENT = "iac"
MAX_REPAIRS = 3
DLQ_RETENTION = 1_209_600  # 14 days
_TOP_EDGE = re.compile(r"^\S+\s+->\s")


#: A model's second try: given the compile errors, return corrected declarations (or ``None``).
Revise = Callable[
    [list[dict[str, Any]], list[Decl], list[Edge]], Awaitable[tuple[list[Decl], list[Edge]] | None]
]


async def generate(ctx: SkillContext, intent: Intent) -> Draft:
    """The recipe-book path: keyword intent → declarations → ``build``."""
    graph = await ctx.graph()
    revision = int(graph.get("revision", 0))
    repository = (
        await ctx.inspect_repository(intent.repository_url) if intent.repository_url is not None else None
    )
    if repository is not None and "error" in repository:
        error = repository["error"]
        return Draft(
            AGENT,
            base_revision=revision,
            advice=[f"Could not inspect the GitHub repository: {error.get('message', 'unknown error')}"],
        )
    if repository is not None:
        profile = repository.get("profile") or {}
        technologies = set(profile.get("technologies") or [])
        if {"Flask", "MySQL"} <= technologies:
            sizing = (ctx.report.get("requirements") or {}).get("sizing")
            decls, edges = _flask_mysql_architecture(graph.get("components", []), repository, sizing)
            draft = await build(
                ctx,
                decls,
                edges,
                detail={"source": "github", "repository": repository.get("fullName")},
            )
            draft.data["repository"] = ctx.report.get("repository")
            draft.advice.extend(
                [
                    "Package the unchanged Flask app with a small WSGI-to-Lambda adapter and publish "
                    "its deployment bundle.",
                    "Upload the repository's product images to the private S3 bucket and set "
                    "IMAGE_BASE_URL to the CloudFront URL.",
                    "Load store.sql into the private MySQL database and provide Flask and database "
                    "secrets through a secret store.",
                ]
            )
            if sizing:
                draft.notes.append(
                    f"Sized {sizing.get('tier')} for the stated requirements: "
                    + "; ".join(
                        (ctx.report.get("requirements") or {}).get("labels") or ["recommended defaults"]
                    )
                )
                draft.advice.extend(str(note) for note in sizing.get("notes") or [])
            return draft
        if intent.builds:
            return Draft(
                AGENT,
                base_revision=revision,
                advice=[
                    "I inspected the repository, but the local mock runtime has no infrastructure recipe for "
                    "this detected stack. Use the model-backed runtime or specify the target services.",
                ],
                data={"repository": ctx.report.get("repository")},
            )
    if not intent.builds:
        return Draft(AGENT, base_revision=revision)
    decls, edges = plan(intent, graph.get("components", []))
    return await build(
        ctx, decls, edges, detail={"wants": sorted(intent.wants), "production": intent.production}
    )


def _flask_mysql_architecture(
    components: list[dict[str, Any]],
    repository: dict[str, Any],
    sizing: dict[str, Any] | None = None,
) -> tuple[list[Decl], list[Edge]]:
    """A three-tier AWS baseline for a Flask/MySQL project with public static assets.

    With ``sizing`` (the person's requirements, ``application.requirements``) the database is
    Aurora MySQL Serverless v2 sized to the tier: it pauses when idle on the lean tier and gets a
    reader in a second AZ on the resilient one. Without it, the original RDS MySQL baseline."""
    full_name = str(repository.get("fullName") or "app-store")
    repo_name = full_name.rsplit("/", 1)[-1].lower()
    base = re.sub(r"[^a-z0-9-]+", "-", repo_name).strip("-")[:24] or "app"
    names = _Handles(components)
    vpc = names.unique(f"{base}-vpc")
    private_a = names.unique(f"{base}-private-a")
    private_b = names.unique(f"{base}-private-b")
    backend = names.unique(f"{base}-backend")
    backend_sg = names.unique(f"{base}-backend-sg")
    database_group = names.unique(f"{base}-db-subnets")
    database = names.unique(f"{base}-db")
    api = names.unique(f"{base}-api")
    images = names.unique(f"{base}-images")
    cdn = names.unique(f"{base}-cdn")

    memory = int(sizing.get("lambda_memory") or 1024) if sizing else 1024
    decls = [
        Decl("vpc", vpc, {"cidr_block": "10.50.0.0/16", "enable_dns_hostnames": True}),
        Decl("subnet", private_a, {"cidr_block": "10.50.10.0/24", "tier": "private"}, vpc),
        Decl("subnet", private_b, {"cidr_block": "10.50.11.0/24", "tier": "private"}, vpc),
        Decl(
            "lambda",
            backend,
            {
                "function_name": f"{base}-backend",
                "runtime": "python3.12",
                "handler": "handler.handler",
                "memory_size": memory,
                "timeout": 30,
                "environment": [{"variables": {"DB_NAME": "store", "DB_USER": "store"}}],
            },
            private_a,
        ),
        # A function in a VPC needs a security group (`vpc_config.security_group_ids` is required).
        Decl("sg", backend_sg, {"name": backend_sg, "description": f"{base} backend function"}, vpc),
        Decl("db-subnet-group", database_group, {"name": database_group}, private_a),
        *(
            _aurora(database, database_group, sizing, names)
            if sizing
            else [
                Decl(
                    "rds",
                    database,
                    {
                        "engine": "mysql",
                        "engine_version": "8.0",
                        "instance_class": "db.t4g.medium",
                        "allocated_storage": 20,
                        "storage_encrypted": True,
                        "multi_az": True,
                        "backup_retention_period": 7,
                        "deletion_protection": True,
                    },
                    database_group,
                )
            ]
        ),
        Decl("http-api", api, {"name": f"{base}-api"}),
        Decl("s3", images, {"bucket": f"{base}-product-images", "force_destroy": False}),
        Decl("cloudfront", cdn),
    ]
    edges = [
        Edge(database_group, private_b, "egress_to"),
        Edge(api, backend, "routes_to"),
        Edge(backend, backend_sg, "secured_by"),
        Edge(backend, database, "reads_writes"),
        Edge(cdn, images, "routes_to"),
    ]
    return decls, edges


def _aurora(database: str, group: str, sizing: dict[str, Any], names: _Handles) -> list[Decl]:
    scaling: dict[str, Any] = {
        "min_capacity": float(sizing.get("aurora_min_acu", 0.5)),
        "max_capacity": float(sizing.get("aurora_max_acu", 2)),
    }
    if sizing.get("auto_pause_seconds"):
        scaling["seconds_until_auto_pause"] = int(sizing["auto_pause_seconds"])
    cluster = Decl(
        "aurora",
        database,
        {
            "cluster_identifier": database,
            "engine": "aurora-mysql",
            "engine_mode": "provisioned",
            "database_name": "store",
            "master_username": "store",
            "manage_master_user_password": True,
            "storage_encrypted": True,
            "backup_retention_period": int(sizing.get("backup_days") or 7),
            "deletion_protection": bool(sizing.get("deletion_protection")),
            "serverlessv2_scaling_configuration": [scaling],
        },
        group,
    )
    instances = [
        Decl(
            "aurora-instance",
            names.unique(f"{database}-writer"),
            {"instance_class": "db.serverless", "engine": "aurora-mysql"},
            database,
        )
    ]
    if sizing.get("reader"):
        instances.append(
            Decl(
                "aurora-instance",
                names.unique(f"{database}-reader"),
                {"instance_class": "db.serverless", "engine": "aurora-mysql"},
                database,
            )
        )
    return [cluster, *instances]


LAMBDA_ALIASES = frozenset({"lambda", "aws_lambda_function"})
ROLE_ALIASES = frozenset({"iam-role", "aws_iam_role"})
LOG_ALIASES = frozenset({"log-group", "aws_cloudwatch_log_group"})

#: The trust policy every generated Lambda execution role needs (the standard AWS service principal).
LAMBDA_TRUST = (
    '{"Version":"2012-10-17","Statement":[{"Effect":"Allow",'
    '"Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}'
)


def _prepare_declarations(decls: list[Decl], existing: set[str]) -> tuple[list[Decl], list[str]]:
    """A Lambda's execution role and log group are catalog companions.

    Attach the role the model referenced, or create one (`<fn>-exec-role`), and add a correctly
    named log group, so the exported HCL has a real `aws_iam_role.<x>.arn` instead of a handle
    string.
    """
    advice: list[str] = []
    handles = existing | {decl.handle for decl in decls}
    additions: list[Decl] = []
    for decl in decls:
        if decl.alias not in LAMBDA_ALIASES:
            continue
        role_handle = decl.attrs.get("role")
        role = (
            next(
                (item for item in decls if item.handle == role_handle and item.alias in ROLE_ALIASES),
                None,
            )
            if isinstance(role_handle, str)
            else None
        )
        if not ({"filename", "s3_bucket", "image_uri"} & set(decl.attrs)):
            decl.attrs["filename"] = f"{decl.handle}.zip"
        if role is not None:
            role.owner = decl.handle
            decl.attrs.pop("role", None)
        elif not (isinstance(role_handle, str) and role_handle in existing):
            handle = f"{decl.handle}-exec-role"
            if handle not in handles:
                additions.append(
                    Decl(
                        "iam-role",
                        handle,
                        {"name": handle, "assume_role_policy": LAMBDA_TRUST},
                        owner=decl.handle,
                    )
                )
                handles.add(handle)
                decl.attrs.pop("role", None)
        if any(item.alias in LOG_ALIASES and item.owner == decl.handle for item in decls):
            continue
        handle = f"{decl.handle}-log-group"
        if handle in handles:
            continue
        name = str(decl.attrs.get("function_name") or decl.handle)
        additions.append(
            Decl(
                "log-group",
                handle,
                {"name": f"/aws/lambda/{name}", "retention_in_days": 14},
                owner=decl.handle,
            )
        )
        handles.add(handle)
    return decls + additions, advice


async def build(
    ctx: SkillContext,
    decls: list[Decl],
    edges: list[Edge],
    *,
    revise: Revise | None = None,
    detail: dict[str, Any] | None = None,
) -> Draft:
    """Declarations → ``.octo`` patch → ``compile_dsl`` → repair (≤3) → a ``Draft`` of ops.

    Repair asks ``revise`` (the model) first; without it, or when it has no answer, the rejected
    added lines are dropped. Lines the person wrote are never touched."""
    graph = await ctx.graph()
    revision = int(graph.get("revision", 0))
    existing = {str(item["handle"]) for item in graph.get("components", []) if item.get("handle")}
    decls, skipped = _prepare_declarations(decls, existing)
    # Where each networked resource goes (subnet tier, AZ, VPC) and what secures it.
    placing = _Placing(ctx, graph)
    decls, edges, misplaced = await placing.place(decls, edges)
    skipped += misplaced
    await ctx.step(
        "plan",
        AGENT,
        **(detail or {}),
        declarations=[f"{decl.alias} {decl.handle}" for decl in decls],
    )
    if not decls and not edges:
        return Draft(
            AGENT,
            base_revision=revision,
            advice=[*skipped, "Everything requested already exists."],
        )

    text = str(graph.get("octo") or f"architecture {ctx.request.architecture}\n")
    outline = await ctx.call("parse_dsl", text=text)
    lines_of = {item["handle"]: int(item["line"]) for item in outline.get("components", [])}
    patched, added = patch(text, decls, edges, lines_of)
    await ctx.step("propose", AGENT, octo="\n".join(sorted(added)))

    result: dict[str, Any] = {}
    asked: frozenset[tuple[str, str]] | None = None  # the diagnostics the model last answered
    for attempt in range(1, MAX_REPAIRS + 2):
        result = await ctx.call("compile_dsl", text=patched)
        if result.get("ok"):
            break
        errors = [item for item in result.get("diagnostics", []) if item.get("severity") == "error"]
        if attempt > MAX_REPAIRS or not errors:
            break
        await ctx.step(
            "repair", AGENT, attempt=attempt, diagnostics=[item.get("code") for item in errors][:10]
        )
        signature = frozenset((str(item.get("code")), str(item.get("message"))) for item in errors)
        # The model gets one try per distinct set of diagnostics: when its revision reproduces
        # them, asking again repeats the mistake, so the deterministic repair takes over.
        if revise is not None and signature != asked:
            asked = signature
            revised = await revise(errors, decls, edges)
            if revised is not None and (revised[0] or revised[1]):
                # Place the revision afresh: a model revision tends to drop what placement added.
                decls, edges, _ = await placing.place(*placing.strip(*revised))
                patched, added = patch(text, decls, edges, lines_of)
                continue
        stripped = strip_unknown_keys(patched, errors, decls)
        if stripped:
            skipped += stripped
            patched, added = patch(text, decls, edges, lines_of)
            continue
        patched, removed = repair(patched, errors, added)
        added -= removed
        if not removed:
            break
    if not result.get("ok"):
        messages = [f"{item.get('code')}: {item.get('message')}" for item in result.get("diagnostics", [])][
            :5
        ]
        return Draft(
            AGENT,
            base_revision=revision,
            advice=[*skipped, "I could not produce a valid .octo patch: " + "; ".join(messages)],
            data={"diagnostics": result.get("diagnostics", [])},
        )
    kept = [decl for decl in decls if decl.line().strip() in {line.strip() for line in added}]
    where = {item["handle"]: item for item in placing.placed}
    notes = [
        f"Add `{decl.alias}` {places.describe(where[decl.handle])} — {where[decl.handle]['why']}"
        if decl.handle in where
        else f"Add `{decl.alias} {decl.handle}`" + (f" in `{decl.parent}`" if decl.parent else "")
        for decl in kept
    ]
    notes += [
        f"Connect `{edge.source}` → `{edge.target}` ({edge.intent})" for edge in edges if edge.line() in added
    ]
    return Draft(
        AGENT,
        ops=list(result.get("ops", [])),
        notes=notes,
        advice=skipped,
        base_revision=int(result.get("baseRevision", revision)),
        data={"octoPatch": [decl.line() for decl in kept] + [e.line() for e in edges if e.line() in added]},
    )


class _Placing:
    """Placement for one build: re-runnable on a model revision without duplicating its additions."""

    def __init__(self, ctx: SkillContext, graph: dict[str, Any]) -> None:
        self._ctx = ctx
        self._graph = graph
        self._created: set[str] = set()
        self.placed: list[dict[str, Any]] = []

    async def place(self, decls: list[Decl], edges: list[Edge]) -> tuple[list[Decl], list[Edge], list[str]]:
        own = {decl.handle for decl in decls}
        decls, edges, self.placed, advice = places.resolve(
            decls,
            edges,
            self._graph,
            choices=self._ctx.report.get("placementChoices"),
            region=str(self._ctx.request.context.get("region") or "") or None,
        )
        self._created |= {decl.handle for decl in decls} - own
        if self.placed:
            self._ctx.report["placement"] = self.placed[:20]  # this design round's decisions
            await self._ctx.step(
                "placement", AGENT, placed=[places.describe(item) for item in self.placed][:10]
            )
        return decls, edges, advice

    def strip(self, decls: list[Decl], edges: list[Edge]) -> tuple[list[Decl], list[Edge]]:
        """The model's own declarations: what placement added last time is added again."""
        kept = [decl for decl in decls if decl.handle not in self._created]
        links = [e for e in edges if e.source not in self._created and e.target not in self._created]
        return kept, links


class _Handles:
    def __init__(self, components: list[dict[str, Any]]) -> None:
        self.taken = {component["handle"] for component in components}

    def unique(self, stem: str) -> str:
        candidate, number = stem, 2
        while candidate in self.taken:
            candidate, number = f"{stem}-{number}", number + 1
        self.taken.add(candidate)
        return candidate


def plan(intent: Intent, components: list[dict[str, Any]]) -> tuple[list[Decl], list[Edge]]:
    """The recipe book: which declarations a request needs, placed under valid parents."""
    names = _Handles(components)
    wants = intent.wants
    decls: list[Decl] = []
    subnet = _pick_subnet(components)
    vpc = _vpc_of(subnet, components)
    if ({"function", "database", "server"} & wants) and subnet is None:
        network = _network(intent, names)
        decls += network
        vpc, subnet = network[0].handle, network[1].handle
    function = _function(intent, names, subnet) if "function" in wants else None
    # No parent: placement picks the subnet (tier, AZ) and the security group from the topology.
    server = _server(intent, names) if "server" in wants else None
    guard = (
        Decl("sg", names.unique(f"{function.handle}-sg"), {"description": f"{function.handle} function"}, vpc)
        if function is not None and function.parent is not None and vpc is not None
        else None
    )
    queues = _queues(intent, names) if "queue" in wants else []
    bucket = (
        Decl(
            "s3",
            names.unique(f"{intent.base}-bucket"),
            {"bucket": f"{intent.base}-bucket", "force_destroy": False},
        )
        if "bucket" in wants
        else None
    )
    database = _database(intent, names, subnet) if "database" in wants and subnet is not None else []
    decls += [item for item in (function, guard, server, *queues, bucket, *database) if item is not None]
    edges: list[Edge] = []
    if function is not None and guard is not None:
        # A function in a VPC needs a security group (`vpc_config.security_group_ids` is required).
        edges.append(Edge(function.handle, guard.handle, "secured_by"))
    if server is not None and database:
        edges.append(Edge(server.handle, database[-1].handle, "reads_writes"))
    if function is not None:
        if queues:
            edges.append(Edge(queues[0].handle, function.handle, "triggers"))
        if bucket is not None:
            edges.append(Edge(function.handle, bucket.handle, "reads_writes"))
        if database:
            edges.append(Edge(function.handle, database[-1].handle, "reads_writes"))
    return decls, edges


def _network(intent: Intent, names: _Handles) -> list[Decl]:
    vpc = Decl(
        "vpc",
        names.unique(f"{intent.base}-vpc"),
        {"cidr_block": "10.20.0.0/16", "enable_dns_hostnames": True},
    )
    subnets = [
        Decl("subnet", names.unique(f"{intent.base}-private-a"), {"cidr_block": "10.20.1.0/24"}, vpc.handle)
    ]
    if intent.production:
        subnets.append(
            Decl(
                "subnet", names.unique(f"{intent.base}-private-b"), {"cidr_block": "10.20.2.0/24"}, vpc.handle
            )
        )
    return [vpc, *subnets]


def _function(intent: Intent, names: _Handles, subnet: str | None) -> Decl:
    attrs: dict[str, Any] = {
        "runtime": "python3.13",
        "handler": "app.handler",
        "memory_size": 1024 if intent.production else 512,
        "timeout": 30,
    }
    if intent.production or intent.cost:
        attrs["architectures"] = ["arm64"]
    return Decl("lambda", names.unique(f"{intent.base}-fn"), attrs, parent=subnet)


#: EC2 resolves this SSM parameter to the latest Amazon Linux 2023 AMI of the region at launch.
AL2023_AMI = network_access.AL2023_AMI


def _server(intent: Intent, names: _Handles) -> Decl:
    bastion = bool(re.search(r"\b(bastion|jump ?box)\b", intent.text.lower()))
    attrs: dict[str, Any] = {
        "ami": AL2023_AMI,
        "instance_type": "t3.small" if intent.production else "t3.micro",
        "associate_public_ip_address": bastion,
        "monitoring": intent.production,
        "metadata_options": [{"http_tokens": "required", "http_endpoint": "enabled"}],
        "root_block_device": [{"encrypted": True, "volume_type": "gp3", "volume_size": 20}],
    }
    return Decl("ec2", names.unique(f"{intent.base}-{'bastion' if bastion else 'server'}"), attrs)


def _queues(intent: Intent, names: _Handles) -> list[Decl]:
    attrs: dict[str, Any] = {"visibility_timeout_seconds": 180}
    if intent.production or intent.security:
        attrs["sqs_managed_sse_enabled"] = True
    queue = Decl("sqs", names.unique(f"{intent.base}-queue"), attrs)
    if "dlq" not in intent.wants and not intent.production:
        return [queue]
    return [
        queue,
        Decl("sqs", names.unique(f"{queue.handle}-dlq"), {"message_retention_seconds": DLQ_RETENTION}),
    ]


def _database(intent: Intent, names: _Handles, subnet: str) -> list[Decl]:
    group = Decl("db-subnet-group", names.unique(f"{intent.base}-db-subnets"), {}, parent=subnet)
    attrs: dict[str, Any] = {
        "engine": "postgres",
        "engine_version": "16.4",
        "instance_class": "db.t4g.medium",
        "allocated_storage": 20,
        "storage_encrypted": True,
    }
    if intent.production:
        attrs.update({"multi_az": True, "backup_retention_period": 7, "deletion_protection": True})
    return [group, Decl("rds", names.unique(f"{intent.base}-db"), attrs, parent=group.handle)]


def patch(text: str, decls: list[Decl], edges: list[Edge], lines_of: dict[str, int]) -> tuple[str, set[str]]:
    """Insert the declarations into the indentation tree; returns the text and the added lines."""
    lines = text.rstrip("\n").split("\n")
    step = _indent_step(lines)
    new = {decl.handle for decl in decls}
    children: dict[str, list[Decl]] = {}
    for decl in decls:
        if decl.parent in new:
            children.setdefault(str(decl.parent), []).append(decl)

    def render(decl: Decl, indent: int) -> list[str]:
        block = [" " * indent + decl.line()]
        for child in children.get(decl.handle, []):
            block += render(child, indent + step)
        return block

    inserts: list[tuple[int, list[str]]] = []
    top: list[str] = []
    for decl in decls:
        if decl.parent in new:
            continue
        if decl.parent is None or decl.parent not in lines_of:
            top += render(decl, 0)
        else:
            at = lines_of[decl.parent]
            indent = len(lines[at - 1]) - len(lines[at - 1].lstrip(" "))
            inserts.append((at, render(decl, indent + step)))
    for at, block in sorted(inserts, key=lambda item: -item[0]):
        lines[at:at] = block
    first_edge = next((index for index, line in enumerate(lines) if _TOP_EDGE.match(line)), len(lines))
    if top:
        lines[first_edge:first_edge] = [*top, ""] if first_edge < len(lines) else ["", *top]
    edge_lines = [edge.line() for edge in edges]
    if edge_lines:
        lines += ["", *edge_lines]
    added = {line.strip() for block in [b for _, b in inserts] for line in block} | {
        line.strip() for line in top if line
    }
    added |= set(edge_lines)
    return "\n".join(lines) + "\n", added


_UNKNOWN_ATTRIBUTE = re.compile(r"has no attribute '([^']+)'")
_UNKNOWN_FIELD = re.compile(r"'([^']+)' has no field '([^']+)'")
UNKNOWN_KEY = "OCTO_DSL_SEM_UNKNOWN_KEY"


def strip_unknown_keys(text: str, errors: list[dict[str, Any]], decls: list[Decl]) -> list[str]:
    """Remove the attributes the compiler does not know from the declarations, in place.

    Narrower than :func:`repair`: the resource stays and only the invented key goes (``acl`` on an
    s3 bucket). Returns one advice line per removed key; empty when nothing applied.
    """
    lines = text.split("\n")
    by_line = {decl.line().strip(): decl for decl in decls}
    notes: list[str] = []
    for item in errors:
        if item.get("code") != UNKNOWN_KEY:
            continue
        number = int(item.get("line") or 0)
        decl = by_line.get(lines[number - 1].strip()) if 0 < number <= len(lines) else None
        if decl is None:
            continue
        message = str(item.get("message") or "")
        if field := _UNKNOWN_FIELD.search(message):
            prefix = f"{field.group(1)}.{field.group(2)}"
        elif attribute := _UNKNOWN_ATTRIBUTE.search(message):
            prefix = attribute.group(1)
        else:
            continue
        for key in [key for key in decl.attrs if key == prefix or key.startswith(prefix + ".")]:
            del decl.attrs[key]
            notes.append(f"Dropped `{key}` from `{decl.handle}`: {decl.alias} has no such attribute.")
    return notes


def repair(text: str, errors: list[dict[str, Any]], added: set[str]) -> tuple[str, set[str]]:
    """Drop the added lines the compiler rejected (never a line the person wrote)."""
    lines = text.split("\n")
    bad = {int(item.get("line", 0)) for item in errors}
    removed: set[str] = set()
    kept: list[str] = []
    for number, line in enumerate(lines, start=1):
        if number in bad and line.strip() in added:
            removed.add(line.strip())
            continue
        kept.append(line)
    if removed:  # edges that point at a dropped declaration go too
        dropped = {line.split(" ")[1] for line in removed if " -> " not in line and len(line.split(" ")) > 1}
        kept = [
            line
            for line in kept
            if not (
                line.strip() in added and " -> " in line and any(f" {h} " in f" {line} " for h in dropped)
            )
        ]
        removed |= {line.strip() for line in lines if line.strip() in added} - {line.strip() for line in kept}
    return "\n".join(kept), removed


def _vpc_of(subnet: str | None, components: list[dict[str, Any]]) -> str | None:
    """The handle of the VPC an existing subnet lives in."""
    by_id = {str(item.get("id")): item for item in components}
    found = next((item for item in components if item.get("handle") == subnet), None)
    parent = by_id.get(str(found.get("parentId"))) if found is not None else None
    return str(parent["handle"]) if parent is not None and parent.get("kind") == "aws_vpc" else None


def _pick_subnet(components: list[dict[str, Any]]) -> str | None:
    subnets: list[str] = sorted(str(item["handle"]) for item in components if item["kind"] == "aws_subnet")
    private = [handle for handle in subnets if "private" in handle]
    found = private or subnets
    return found[0] if found else None


def _indent_step(lines: list[str]) -> int:
    indents = sorted(
        {len(line) - len(line.lstrip(" ")) for line in lines if line.strip() and line.startswith(" ")}
    )
    return indents[0] if indents else 2


__all__ = [
    "AGENT",
    "Decl",
    "Edge",
    "Revise",
    "build",
    "fmt_attr",
    "generate",
    "patch",
    "plan",
    "repair",
    "strip_unknown_keys",
]
