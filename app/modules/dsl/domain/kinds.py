"""Kind and intent vocabulary of the DSL.

The catalog owns kinds; the DSL owns only the *short names* people type (``lambda`` for
``aws_lambda_function``) and the coarse intent words (``write`` for ``writes_to``). Everything
else (schema, defaults, parents, connection rules) arrives as :class:`DslKind` snapshots built by
``adapters/catalog_adapter.py`` — the domain never imports the catalog.

``tests/unit/test_dsl_kinds.py`` asserts the alias table covers every catalog definition.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from difflib import get_close_matches
from typing import Any

from app.shared.vocabulary import Intent

#: Canonical short name per type key. The printer emits these.
KIND_ALIASES: dict[str, str] = {
    "aws_vpc": "vpc",
    "aws_subnet": "subnet",
    "aws_internet_gateway": "igw",
    "aws_nat_gateway": "nat",
    "aws_eip": "eip",
    "aws_route_table": "route-table",
    "aws_route": "route",
    "aws_route_table_association": "route-association",
    "aws_security_group": "sg",
    "aws_security_group_rule": "sg-rule",
    "aws_lb": "lb",
    "aws_lb_listener": "listener",
    "aws_lb_target_group": "target-group",
    "aws_lambda_function": "lambda",
    "aws_apigatewayv2_api": "http-api",
    "aws_cloudfront_distribution": "cloudfront",
    "aws_route53_zone": "route53-zone",
    "aws_route53_record": "route53-record",
    "aws_ecr_repository": "ecr",
    "aws_ecs_cluster": "ecs-cluster",
    "aws_ecs_task_definition": "ecs-task",
    "aws_ecs_service": "ecs-service",
    "aws_instance": "ec2",
    "aws_ec2_instance_connect_endpoint": "ec2-connect",
    "aws_vpc_endpoint": "vpc-endpoint",
    "aws_iam_instance_profile": "instance-profile",
    "aws_kms_key": "kms",
    "aws_kms_alias": "kms-alias",
    "aws_secretsmanager_secret": "secret",
    "aws_s3vectors_vector_bucket": "vector-bucket",
    "aws_s3vectors_index": "vector-index",
    "aws_bedrock_guardrail": "bedrock-guardrail",
    "aws_bedrock_guardrail_version": "bedrock-guardrail-version",
    "aws_bedrockagent_agent": "bedrock-agent",
    "aws_bedrockagent_agent_alias": "bedrock-agent-alias",
    "aws_bedrockagent_knowledge_base": "bedrock-kb",
    "aws_bedrockagent_data_source": "bedrock-datasource",
    "aws_bedrock_inference_profile": "bedrock-model",
    "aws_agentcore": "agentcore",
    "aws_bedrock": "bedrock",
    "aws_bedrockagentcore_agent_runtime": "agentcore-runtime",
    "aws_bedrockagentcore_agent_runtime_endpoint": "agentcore-endpoint",
    "aws_bedrockagentcore_gateway": "agentcore-gateway",
    "aws_bedrockagentcore_gateway_target": "agentcore-target",
    "aws_bedrockagentcore_memory": "agentcore-memory",
    "aws_bedrockagentcore_memory_strategy": "agentcore-memory-strategy",
    "aws_bedrockagentcore_browser": "agentcore-browser",
    "aws_bedrockagentcore_code_interpreter": "agentcore-code",
    "aws_bedrockagentcore_workload_identity": "agentcore-identity",
    "aws_bedrockagentcore_oauth2_credential_provider": "agentcore-oauth",
    "aws_bedrockagentcore_api_key_credential_provider": "agentcore-api-key",
    "aws_bedrockagentcore_token_vault_cmk": "agentcore-token-vault",
    "aws_acm_certificate": "acm",
    "aws_iam_role": "iam-role",
    "aws_cloudwatch_log_group": "log-group",
    "aws_db_instance": "rds",
    "aws_rds_cluster": "aurora",
    "aws_rds_cluster_instance": "aurora-instance",
    "aws_dynamodb_table": "dynamodb",
    "aws_cloudwatch_event_bus": "event-bus",
    "aws_cloudwatch_event_rule": "event-rule",
    "aws_db_parameter_group": "db-parameter-group",
    "aws_db_subnet_group": "db-subnet-group",
    "aws_s3_bucket": "s3",
    "aws_s3_bucket_website_configuration": "s3-website",
    "aws_s3_bucket_public_access_block": "s3-public-access",
    "aws_s3_bucket_policy": "s3-policy",
    "aws_sqs_queue": "sqs",
    "aws_sns_topic": "sns",
    "generic": "generic",
}

#: Extra spellings accepted on parse (never printed).
EXTRA_KIND_ALIASES: dict[str, str] = {
    "alb": "aws_lb",
    "nlb": "aws_lb",
    "security-group": "aws_security_group",
    "db": "aws_db_instance",
    "bucket": "aws_s3_bucket",
    "queue": "aws_sqs_queue",
    "function": "aws_lambda_function",
}

#: Coarse intent words accepted on parse; the printer always emits the internal value.
INTENT_ALIASES: dict[str, Intent] = {
    "route": Intent.ROUTES_TO,
    "invoke": Intent.INVOKES,
    "read": Intent.READS_FROM,
    "write": Intent.WRITES_TO,
    "read-write": Intent.READS_WRITES,
    "trigger": Intent.TRIGGERS,
    "publish": Intent.PUBLISHES_TO,
    "subscribe": Intent.SUBSCRIBES_TO,
    "identity": Intent.USES_IDENTITY,
    "secured": Intent.SECURED_BY,
    "egress": Intent.EGRESS_TO,
}

KEYWORD_ARCHITECTURE = "architecture"
KEYWORD_WAS = "was"
KEYWORD_OF = "of"


def resolve_intent(token: str) -> Intent | None:
    """``writes_to``/``writes-to``/``write`` → ``Intent.WRITES_TO``; unknown → ``None``."""
    normalized = token.strip().lower()
    if normalized in INTENT_ALIASES:
        return INTENT_ALIASES[normalized]
    try:
        return Intent(normalized.replace("-", "_"))
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class ConnectionRule:
    """One outbound rule of a source kind: which target kind, intents and IAM actions."""

    target: str
    intents: frozenset[str]
    actions: frozenset[str]


@dataclass(frozen=True, slots=True)
class DslKind:
    """What the DSL needs to know about one catalog kind."""

    type_key: str
    #: Top-level property schemas (``json_schema.properties``); empty = unknown/free-form.
    properties: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    #: ``False`` for free-form kinds (``generic``): any key is accepted.
    closed: bool = True
    defaults: Mapping[str, Any] = field(default_factory=dict)
    allowed_parents: frozenset[str] = frozenset()
    outbound: tuple[ConnectionRule, ...] = ()
    companions: frozenset[str] = frozenset()
    enums: Mapping[str, tuple[Any, ...]] = field(default_factory=dict)
    is_container: bool = False
    display_name: str | None = None

    @property
    def alias(self) -> str:
        return KIND_ALIASES.get(self.type_key, self.type_key)


class KindIndex:
    """Lookup of :class:`DslKind` by type key or any alias."""

    def __init__(self, kinds: Iterable[DslKind]) -> None:
        self._by_key: dict[str, DslKind] = {kind.type_key: kind for kind in kinds}
        self._by_token: dict[str, str] = {}
        for key in self._by_key:
            self._by_token[key] = key
            alias = KIND_ALIASES.get(key)
            if alias:
                self._by_token[alias] = key
        for alias, key in EXTRA_KIND_ALIASES.items():
            if key in self._by_key:
                self._by_token.setdefault(alias, key)

    def __contains__(self, type_key: object) -> bool:
        return type_key in self._by_key

    def __len__(self) -> int:
        return len(self._by_key)

    def resolve(self, token: str) -> DslKind | None:
        key = self._by_token.get(token)
        if key is None:
            key = self._by_token.get(token.lower())
        return self._by_key.get(key) if key else None

    def get(self, type_key: str) -> DslKind | None:
        return self._by_key.get(type_key)

    def all(self) -> list[DslKind]:
        return [self._by_key[key] for key in sorted(self._by_key)]

    def tokens(self) -> list[str]:
        return sorted(self._by_token)

    def alias_for(self, type_key: str) -> str:
        """Printed kind token: the short alias when the catalog has the kind, else the key."""
        return KIND_ALIASES.get(type_key, type_key)

    def rule(self, source: str, target: str) -> ConnectionRule | None:
        """Union of the source kind's outbound rules to ``target`` (as the warehouse checks)."""
        kind = self._by_key.get(source)
        if kind is None:
            return None
        matches = [rule for rule in kind.outbound if rule.target == target]
        if not matches:
            return None
        return ConnectionRule(
            target=target,
            intents=frozenset().union(*(rule.intents for rule in matches)),
            actions=frozenset().union(*(rule.actions for rule in matches)),
        )


def suggest(word: str, candidates: Iterable[str], limit: int = 3) -> list[str]:
    """Closest spellings for a "did you mean" hint (stdlib difflib; deterministic)."""
    return get_close_matches(word, sorted(set(candidates)), n=limit, cutoff=0.6)
