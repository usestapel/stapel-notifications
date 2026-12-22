"""OpenAPI descriptions for the enum components this library puts into a schema.

drf-spectacular lifts a choice list out of a field into a component of its own
and gives that component only the generated ``* `value` - label`` list, so a
client generated from the schema meets ``PermissionEnum`` with no statement of
what its values mean. :func:`postprocess_enum_descriptions` writes the real one,
from :data:`ENUM_DESCRIPTIONS`, onto the component itself.
"""
from __future__ import annotations

#: Component name -> what the type means.
ENUM_DESCRIPTIONS: dict[str, str] = {
    "PermissionEnum": (
        "The installation's notification permission as last reported by the "
        "device. `granted`: the OS or browser lets the app show notifications "
        "(iOS provisional counts as granted). `denied`: the person or the OS "
        "refused. `unknown`: not asked yet, or cannot be determined."
    ),
    "NullEnum": "The explicit null of a nullable enumerated field.",
}

#: ``direction`` of an anchor-paginated list. An inline enum under a parameter
#: is a type a client generator has to name, so it is one component, described.
#: The values and the default are core's paginator's, unchanged.
PAGE_DIRECTION_NAME = "PageDirectionEnum"
PAGE_DIRECTION_REF = f"#/components/schemas/{PAGE_DIRECTION_NAME}"
PAGE_DIRECTION_SCHEMA = {
    "type": "string",
    "enum": ["next", "prev", "center"],
    "default": "next",
    "description": (
        "Paging direction from an anchor: `next` the items after it, `prev` "
        "the items before it, `center` a page around it."
    ),
}

#: What ``items`` of a page envelope says. The envelope is built by core's
#: paginator around a placeholder that drf-spectacular uses to wrap examples
#: into the page, so the description is added to the finished component.
PAGE_ITEMS_DESCRIPTION = "The rows of this page, in the order of the list."


def postprocess_enum_descriptions(result, generator, request, public):
    """drf-spectacular post-processing hook: describe what the generator leaves bare.

    The enum components, and the paginated list components with their ``items``.
    """
    schemas = (result.get("components") or {}).get("schemas") or {}
    for name, description in ENUM_DESCRIPTIONS.items():
        component = schemas.get(name)
        if isinstance(component, dict):
            component["description"] = description
    for name, component in schemas.items():
        if name.startswith("Paginated") and name.endswith("List"):
            if not component.get("description"):
                component["description"] = (
                    "One page of the list: its rows plus the anchors, "
                    "flags and counts that move to the neighbouring pages."
                )
            items = (component.get("properties") or {}).get("items")
            if isinstance(items, dict) and not items.get("description"):
                items["description"] = PAGE_ITEMS_DESCRIPTION
    _add_page_direction(result, schemas)
    return result


def _operations(result):
    for item in (result.get("paths") or {}).values():
        for operation in (item or {}).values():
            if isinstance(operation, dict):
                yield operation


def _add_page_direction(result, schemas):
    """Add the component the ``direction`` parameters point at, when any do."""
    referenced = any(
        isinstance(parameter, dict)
        and (parameter.get("schema") or {}).get("$ref") == PAGE_DIRECTION_REF
        for operation in _operations(result)
        for parameter in operation.get("parameters") or []
    )
    if referenced and PAGE_DIRECTION_NAME not in schemas:
        schemas[PAGE_DIRECTION_NAME] = dict(PAGE_DIRECTION_SCHEMA)
        # drf-spectacular emits components sorted by name; keep that.
        ordered = dict(sorted(schemas.items()))
        schemas.clear()
        schemas.update(ordered)


def register_hook() -> None:
    """Append the hook to the active drf-spectacular settings, once."""
    from drf_spectacular.settings import spectacular_settings

    hooks = list(spectacular_settings.POSTPROCESSING_HOOKS)
    if postprocess_enum_descriptions not in hooks:
        spectacular_settings.POSTPROCESSING_HOOKS = [*hooks, postprocess_enum_descriptions]
