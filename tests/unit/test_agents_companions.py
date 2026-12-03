"""The deterministic Lambda companion/role normalization (``skills/iac.py``)."""

from app.modules.agents.adapters.catalog_adapter import attribute_names
from app.modules.agents.application.skills.iac import Decl, _prepare_declarations, strip_unknown_keys


def test_a_referenced_role_becomes_the_lambda_companion() -> None:
    role = Decl("iam-role", "notify-role", {"assume_role_policy": "{}"})
    function = Decl("lambda", "notify-fn", {"role": "notify-role", "function_name": "notify"})

    prepared, advice = _prepare_declarations([function, role], set())

    assert advice == []
    assert role.owner == "notify-fn"
    assert "role" not in function.attrs
    log_group = next(item for item in prepared if item.alias == "log-group")
    assert log_group.owner == "notify-fn"
    assert log_group.attrs["name"] == "/aws/lambda/notify"


def test_a_lambda_without_a_role_gets_a_companion_pair() -> None:
    function = Decl("lambda", "orders-fn", {"function_name": "orders"})

    prepared, _ = _prepare_declarations([function], set())

    role = next(item for item in prepared if item.alias == "iam-role")
    log_group = next(item for item in prepared if item.alias == "log-group")
    assert role.handle == "orders-fn-exec-role" and role.owner == "orders-fn"
    assert "lambda.amazonaws.com" in role.attrs["assume_role_policy"]
    assert log_group.attrs["name"] == "/aws/lambda/orders"


def test_an_existing_role_reference_is_left_for_the_exporter() -> None:
    function = Decl("lambda", "notify-fn", {"role": "notifications-exec-role"})

    prepared, _ = _prepare_declarations([function], {"notifications-exec-role"})

    assert function.attrs["role"] == "notifications-exec-role"
    assert not any(item.alias == "iam-role" for item in prepared)


def test_attribute_names_are_compact_and_closed() -> None:
    schema = {
        "additionalProperties": False,
        "properties": {
            "bucket": {"type": "string"},
            "id": {"type": "string"},
            "tags": {"type": "object", "additionalProperties": {"type": "string"}},
            "index_document": {"type": "array", "items": {"type": "object"}, "maxItems": 1},
            "aliases": {"type": "array", "items": {"type": "string"}},
        },
    }
    assert attribute_names(schema) == "bucket, tags{}, index_document[], aliases"
    assert attribute_names({"properties": {}}) == "*"


def test_strip_unknown_keys_keeps_the_declaration() -> None:
    decl = Decl("s3", "site", {"bucket": "site", "acl": "public-read"})
    text = f"architecture demo\n\n{decl.line()}\n"
    errors = [{"code": "OCTO_DSL_SEM_UNKNOWN_KEY", "message": "s3 has no attribute 'acl'.", "line": 3}]

    notes = strip_unknown_keys(text, errors, [decl])

    assert decl.attrs == {"bucket": "site"}
    assert notes == ["Dropped `acl` from `site`: s3 has no such attribute."]
