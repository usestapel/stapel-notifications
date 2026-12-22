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
    return result


def register_hook() -> None:
    """Append the hook to the active drf-spectacular settings, once."""
    from drf_spectacular.settings import spectacular_settings

    hooks = list(spectacular_settings.POSTPROCESSING_HOOKS)
    if postprocess_enum_descriptions not in hooks:
        spectacular_settings.POSTPROCESSING_HOOKS = [*hooks, postprocess_enum_descriptions]
