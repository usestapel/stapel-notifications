"""The description hook and the pagination schema descriptions, in-process."""
import copy

from django.apps import apps
from drf_spectacular.settings import spectacular_settings

from stapel_notifications import openapi
from stapel_notifications.openapi import ENUM_DESCRIPTIONS, postprocess_enum_descriptions
from stapel_notifications.views import FeedPagination, InboxPagination


def _run(schemas):
    result = {"components": {"schemas": schemas}}
    return postprocess_enum_descriptions(result, None, None, True)["components"]["schemas"]


def test_enum_with_an_entry_gets_its_description():
    out = _run({"PermissionEnum": {"enum": ["granted"], "description": "* `granted` - granted"}})
    assert out["PermissionEnum"]["description"] == ENUM_DESCRIPTIONS["PermissionEnum"]


def test_enum_without_an_entry_is_left_alone():
    schemas = {"OtherEnum": {"enum": ["a"], "description": "* `a` - a"}}
    assert _run(copy.deepcopy(schemas)) == schemas


def test_listed_enum_absent_from_the_schema_is_not_invented():
    assert "PermissionEnum" not in _run({"Thing": {"type": "object"}})


def test_paginated_list_without_items_gets_only_its_own_description():
    out = _run({"PaginatedThingList": {"type": "object", "properties": {"count": {"type": "integer"}}}})
    assert out["PaginatedThingList"]["description"]
    assert "items" not in out["PaginatedThingList"]["properties"]


def test_paginated_list_without_properties_does_not_crash():
    out = _run({"PaginatedThingList": {"type": "object"}})
    assert out["PaginatedThingList"]["description"]


def test_paginated_list_items_described_unless_already():
    out = _run({
        "PaginatedAList": {"properties": {"items": {"type": "array"}}},
        "PaginatedBList": {"description": "Mine.", "properties": {"items": {"type": "array", "description": "Own."}}},
    })
    assert out["PaginatedAList"]["properties"]["items"]["description"] == openapi.PAGE_ITEMS_DESCRIPTION
    assert out["PaginatedBList"]["description"] == "Mine."
    assert out["PaginatedBList"]["properties"]["items"]["description"] == "Own."


def test_unexpected_shapes_pass_through():
    for result in ({}, {"components": None}, {"components": {}}, {"components": {"schemas": None}}):
        assert postprocess_enum_descriptions(copy.deepcopy(result), None, None, True) == result
    odd = {"PaginatedXList": {"properties": {"items": "not a dict"}}, "PermissionEnum": "not a dict"}
    assert _run(copy.deepcopy(odd))["PermissionEnum"] == "not a dict"
    assert _run(copy.deepcopy(odd))["PaginatedXList"]["properties"]["items"] == "not a dict"


def test_hook_is_idempotent():
    first = _run({"PermissionEnum": {"enum": []}, "PaginatedAList": {"properties": {"items": {}}}})
    assert _run(copy.deepcopy(first)) == first


def test_hook_registers_once_across_repeated_ready(monkeypatch):
    from stapel_core.gdpr import gdpr_registry

    # ready() also registers the GDPR provider, which refuses a second time.
    monkeypatch.setattr(gdpr_registry, "register", lambda provider: None)
    original = list(spectacular_settings.POSTPROCESSING_HOOKS)
    try:
        spectacular_settings.POSTPROCESSING_HOOKS = [h for h in original if h is not postprocess_enum_descriptions]
        config = apps.get_app_config("notifications")
        config.ready()
        config.ready()
        hooks = list(spectacular_settings.POSTPROCESSING_HOOKS)
        assert hooks.count(postprocess_enum_descriptions) == 1
    finally:
        spectacular_settings.POSTPROCESSING_HOOKS = original


def test_ready_survives_a_host_without_drf_spectacular(monkeypatch):
    import builtins

    from stapel_core.gdpr import gdpr_registry

    monkeypatch.setattr(gdpr_registry, "register", lambda provider: None)
    real_import = builtins.__import__

    def refuse(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "openapi" and level == 1:
            raise ImportError(name)
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", refuse)
    apps.get_app_config("notifications").ready()


def test_register_hook_keeps_the_hooks_already_there():
    original = list(spectacular_settings.POSTPROCESSING_HOOKS)
    marker = object()
    try:
        spectacular_settings.POSTPROCESSING_HOOKS = [marker]
        openapi.register_hook()
        assert spectacular_settings.POSTPROCESSING_HOOKS == [marker, postprocess_enum_descriptions]
    finally:
        spectacular_settings.POSTPROCESSING_HOOKS = original


def test_pagination_direction_parameter_is_described():
    for cls in (FeedPagination, InboxPagination):
        params = {p["name"]: p for p in cls().get_schema_operation_parameters()}
        text = params["direction"]["description"]
        assert all(f"`{value}`" in text for value in ("next", "prev", "center"))
        assert params["anchor"]["description"] and params["limit"]["description"]


def test_pagination_envelope_keeps_the_sentinel_and_adds_unread_count():
    sentinel = object()
    for cls in (FeedPagination, InboxPagination):
        envelope = cls().get_paginated_response_schema(sentinel)
        assert envelope["properties"]["items"] is sentinel
        assert envelope["properties"]["unread_count"]["description"]
        assert "unread_count" in envelope["required"]


def _direction_ops(ref=openapi.PAGE_DIRECTION_REF):
    return {"/x/": {"get": {"parameters": [{"name": "direction", "schema": {"$ref": ref}}]}}}


def test_page_direction_component_is_added_when_a_parameter_points_at_it():
    result = {"paths": _direction_ops(), "components": {"schemas": {"ZEnum": {}, "AThing": {}}}}
    out = postprocess_enum_descriptions(result, None, None, True)["components"]["schemas"]
    component = out[openapi.PAGE_DIRECTION_NAME]
    assert component["enum"] == ["next", "prev", "center"] and component["default"] == "next"
    assert component["description"]
    assert list(out) == sorted(out)


def test_page_direction_component_is_not_invented_or_replaced():
    unreferenced = {"paths": _direction_ops("#/components/schemas/Other"), "components": {"schemas": {}}}
    assert openapi.PAGE_DIRECTION_NAME not in postprocess_enum_descriptions(
        unreferenced, None, None, True)["components"]["schemas"]
    own = {"enum": ["next"], "description": "Host's own."}
    kept = {"paths": _direction_ops(), "components": {"schemas": {openapi.PAGE_DIRECTION_NAME: own}}}
    assert postprocess_enum_descriptions(kept, None, None, True)["components"]["schemas"][
        openapi.PAGE_DIRECTION_NAME] is own


def test_page_direction_tolerates_odd_operations():
    result = {"paths": {"/x/": {"parameters": [], "get": {"parameters": ["x", {"schema": None}]}, "post": None},
                        "/y/": None}, "components": {"schemas": {}}}
    assert openapi.PAGE_DIRECTION_NAME not in postprocess_enum_descriptions(
        result, None, None, True)["components"]["schemas"]


def test_both_paginators_point_direction_at_the_component():
    for cls in (FeedPagination, InboxPagination):
        params = {p["name"]: p for p in cls().get_schema_operation_parameters()}
        assert params["direction"]["schema"] == {"$ref": openapi.PAGE_DIRECTION_REF}
