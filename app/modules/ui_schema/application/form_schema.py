"""Inspector form schema: the kind's JSON Schema plus the catalog's field hints.

The catalog already carries everything an inspector needs (type/constraints in ``jsonSchema``,
labels/widgets/order in ``uiHints``); the backend merges them into one document so the frontend
never joins two payloads itself.
"""

from typing import Any

from app.modules.ui_schema.ports.outbound import KindView


def build_form_schema(kind: KindView) -> dict[str, Any]:
    hints = kind.ui_hints
    return {
        "typeKey": kind.type_key,
        "displayName": kind.display_name,
        "iconUrl": kind.icon_url,
        "shape": hints.get("shape"),
        "jsonSchema": kind.json_schema or {"type": "object", "additionalProperties": True},
        "fields": hints.get("fields") or {},
        "fieldOrder": hints.get("fieldOrder") or [],
        "groups": hints.get("groups") or [],
        "defaults": kind.defaults,
    }
