"""Sanitizer: nothing secret or account-identifying survives into the stored plan."""

from typing import Any

import pytest

from app.modules.terraform.application.sanitizer import (
    ACCOUNT_PLACEHOLDER,
    SENTINEL,
    sanitize_plan,
)
from tests.unit.terraform_factories import expression, fixture_plan, plan, resource


def _one(
    after: dict[str, Any],
    *,
    sensitive: dict[str, Any] | None = None,
    references: dict[str, list[str]] | None = None,
    type_key: str = "aws_db_instance",
    address: str = "aws_db_instance.orders",
) -> dict[str, Any]:
    document = plan(
        [resource(address, type_key, after=after)],
        expressions={address: references or {}},
    )
    document["resource_changes"][0]["change"]["after_sensitive"] = sensitive or {}
    return document


def test_sensitive_flag_redacts_the_value() -> None:
    document = _one({"password": "hunter2", "engine": "postgres"}, sensitive={"password": True})

    sanitized = sanitize_plan(document)

    assert sanitized.document["resource_changes"][0]["change"]["after"]["password"] == SENTINEL
    assert sanitized.document["resource_changes"][0]["change"]["after"]["engine"] == "postgres"
    assert sanitized.redacted["aws_db_instance.orders"] == ("password",)


def test_sensitive_flag_covers_a_nested_block() -> None:
    document = _one(
        {"default_action": [{"authenticate_oidc": [{"client_secret": "s3cr3t"}], "type": "forward"}]},
        sensitive={"default_action": [{"authenticate_oidc": [{"client_secret": True}]}]},
    )

    sanitized = sanitize_plan(document)

    block = sanitized.document["resource_changes"][0]["change"]["after"]["default_action"][0]
    assert block["authenticate_oidc"][0]["client_secret"] == SENTINEL
    assert block["type"] == "forward"
    assert "default_action.authenticate_oidc.client_secret" in sanitized.redacted["aws_db_instance.orders"]


def test_key_names_catch_secrets_the_provider_does_not_flag() -> None:
    """Terraform does not mark Lambda env vars sensitive; the key rule has to."""
    document = _one(
        {"environment": [{"variables": {"DB_PASSWORD": "pa55", "LOG_LEVEL": "info"}}]},
        type_key="aws_lambda_function",
        address="aws_lambda_function.orders",
    )

    sanitized = sanitize_plan(document)

    variables = sanitized.document["resource_changes"][0]["change"]["after"]["environment"][0]["variables"]
    assert variables == {"DB_PASSWORD": SENTINEL, "LOG_LEVEL": "info"}
    assert sanitized.redacted["aws_lambda_function.orders"] == ("environment.variables.DB_PASSWORD",)


def test_harmless_boolean_flags_survive() -> None:
    document = _one({"skip_credentials_validation": True, "access_key": "test"})
    document["configuration"] = {
        "provider_config": {
            "aws": {
                "expressions": {
                    "skip_credentials_validation": expression(value=True),
                    "access_key": expression(value="test"),
                }
            }
        }
    }

    sanitized = sanitize_plan(document)

    after = sanitized.document["resource_changes"][0]["change"]["after"]
    assert after["skip_credentials_validation"] is True
    assert after["access_key"] == SENTINEL
    provider = sanitized.document["configuration"]["provider_config"]["aws"]["expressions"]
    assert provider["skip_credentials_validation"] == {"constant_value": True}
    assert provider["access_key"] == SENTINEL


def test_arn_account_id_becomes_a_placeholder() -> None:
    arn = "arn:aws:acm:me-central-1:123456789012:certificate/1111"
    document = _one({"certificate_arn": arn})

    sanitized = sanitize_plan(document)

    cleaned = sanitized.document["resource_changes"][0]["change"]["after"]["certificate_arn"]
    assert cleaned == f"arn:aws:acm:me-central-1:{ACCOUNT_PLACEHOLDER}:certificate/1111"
    assert "123456789012" not in str(sanitized.document)
    assert [redaction.kind for redaction in sanitized.redactions] == ["account_id"]


def test_variables_are_redacted_by_name() -> None:
    document = _one({"name": "orders"})
    document["variables"] = {"db_password": {"value": "hunter2"}, "region": {"value": "me-central-1"}}

    sanitized = sanitize_plan(document)

    assert sanitized.document["variables"]["db_password"] == SENTINEL
    assert sanitized.document["variables"]["region"]["value"] == "me-central-1"


def test_the_input_document_is_not_mutated() -> None:
    document = _one({"password": "hunter2"}, sensitive={"password": True})

    sanitize_plan(document)

    untouched = document["resource_changes"][0]["change"]["after"]["password"]
    assert untouched == "hunter2"


def test_a_surviving_credential_is_reported_as_a_leak() -> None:
    document = _one({"note": "AKIAABCDEFGHIJKLMNOP"})

    sanitized = sanitize_plan(document)

    assert sanitized.leak == "aws_access_key_id"


def test_clean_plan_reports_nothing() -> None:
    sanitized = sanitize_plan(_one({"engine": "postgres"}))

    assert sanitized.count == 0
    assert sanitized.redacted == {}
    assert sanitized.leak is None


def test_fixture_plan_keeps_its_arn_shape() -> None:
    sanitized = sanitize_plan(fixture_plan())

    listener = next(
        change
        for change in sanitized.document["resource_changes"]
        if change["address"] == "aws_lb_listener.https"
    )
    assert ACCOUNT_PLACEHOLDER in listener["change"]["after"]["certificate_arn"]
    assert "123456789012" not in str(sanitized.document)
    assert (
        sanitized.document["resource_changes"][3]["change"]["after"].get("password")
        != "Octopoda-Demo-Passw0rd!"
    )


@pytest.mark.parametrize("key", ["password", "db_password", "client_secret", "api_key", "private_key"])
def test_secret_key_names(key: str) -> None:
    sanitized = sanitize_plan(_one({key: "value"}))

    assert sanitized.document["resource_changes"][0]["change"]["after"][key] == SENTINEL
