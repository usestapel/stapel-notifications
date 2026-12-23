"""Per-module contract triad + drift gate (contract-pipeline.md §2-3).

stapel-notifications emits its **own** contract triad — ``docs/schema.json``
(drf-spectacular OpenAPI), ``docs/flows.json`` (generate_flow_docs machine
artifact) and ``docs/errors.json`` (generate_error_keys registry) — from a
single-module ``{notifications + core}`` Django instance mounted at the
canonical ``/notifications/api/`` prefix. The frontend codegen consumes these
committed artifacts instead of the monolith aggregate.

Copied from stapel-auth's etalon (``tests/test_contract.py``); adapted to
this module's name and mount prefix. This module has no ``@flow_step``
annotations, so ``flows.json`` is the valid empty array ``[]``.

The emitted schema is **byte-identical to the monolith aggregate's
notifications slice** (paths under ``/notifications/api/`` + their transitive
component closure); see ``test_matches_monolith_notifications_slice`` — the
guarantee the whole repoint rests on.

Regenerate after any change to a serializer / view / url / flow / error key:

    make contract        # or: python -m stapel_notifications._codegen --out docs

then commit ``docs/{schema,flows,errors}.json``. Without regenerating, the
drift gate below fails — the same byte-stable regenerate-and-diff discipline
as ``test_error_keys``.

The harness runs in a **subprocess**: this test process already configured
Django (via conftest, on the bare test urlconf), and the harness needs its
own canonical-prefix urlconf + drf-spectacular singleton — a clean
interpreter is the honest way to exercise exactly what ``make contract``
runs.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_PY = sys.version_info[:2]
if _PY != (3, 12):
    _GOT = f"{_PY[0]}.{_PY[1]}"
    _PY312_MSG = (
        "stapel-notifications contract tests require Python 3.12 (the "
        f"CI/monolith pin) — running {_GOT}. drf-spectacular renders "
        "component descriptions (Optional[X] vs X | None) differently "
        "across Python minor versions, so drift/identity checks "
        "emitted+compared under any other minor produce false diffs."
    )
    pytest.skip(
        _PY312_MSG + " Skipping on any non-3.12 interpreter (CI or local) — "
        "the contract canon is only defined on Python 3.12.",
        allow_module_level=True,
    )

REPO = Path(__file__).resolve().parent.parent
DOCS = REPO / "docs"
TRIAD = ("schema.json", "flows.json", "errors.json")
# The fourth artifact (capability-config.md §2): config axes over
# STAPEL_NOTIFICATIONS, emitted from conf.py DEFAULTS + the urls.py gate
# registry + schema.json + the curated docs/capabilities.meta.json.
# Same emit/drift discipline.
# The fifth artifact (badge-canon §3): docs/llms.txt, the module's own
# context slice for an agent, rendered from capabilities.json + the triad by
# stapel_tools.llms_txt. Same emit/drift discipline as the rest.
# The sixth artifact: docs/templates.json — notification type -> template
# path -> the context variables this library passes, emitted by
# stapel_tools.template_contract from routing.py + translation_keys.py + the
# AST of the render call site. Same emit/drift discipline; its own semantics
# live in tests/test_template_contract.py, which runs on any interpreter
# because this artifact needs neither Django settings nor drf-spectacular.
#
# The usage surface (services.py + routing.py + the 25 packaged email
# templates — the dispatch entry point, the routing readers and one line per
# ready-made letter) does not fit the generator's default 4000-token budget.
# Same exception stapel-auth and stapel-workspaces already take: raise the
# ceiling for this module, do not shorten intents to fit. Raised 4500 -> 5200
# when the unsubscribe policy added its three predicates to the surface, and
# 5200 -> 5400 for the two sides of a declined invitation, 5400 -> 5600 for
# the telegram channel's provider axis, and 5600 -> 5800 for the three
# stapel-moderation upstream letters plus listing_blocked's appeal path, and
# 5800 -> 6000 for the CHANNELS registry (an extension point that opens the
# channel set is exactly the kind of thing an agent must not have to
# rediscover) and the valid_pref_fields reader it makes necessary, and
# 6000 -> 6400 for the two device-registry operations of 0.17.0 (list the
# caller's push devices; unregister one by id), and 6400 -> 6600 for the two
# DSAR letters stapel-gdpr requests (gdpr.dsar.received/opened), and
# 6600 -> 6700 for the two order receipts (orders.placed/status_changed), and
# 6700 -> 7100 for the eight brick-wave letters (delivery, courses, referrals,
# promotions, inventory; measured 7089 with one-line intents), and
# 7100 -> 7200 for the orders.refunded letter (measured 7136); 7200 -> 7500
# for the inbox and preferences operations of 0.32.0 (measured 7338);
# 7500 -> 7800 for the four route axes and GET capabilities/ (measured 7717);
# 7800 -> 8000 for the device-state report's invalid-locale error (measured 7805);
# 8000 -> 8300 for the call-delivery keys (measured 7883).
# The budget stays enforced — matching the Makefile's contract targets.
ARTIFACTS = TRIAD + ("schema.v2.json", "push.json", "capabilities.json", "templates.json", "llms.txt")
LLMS_TXT_BUDGET = 8300


def _emit(out_dir: Path) -> None:
    for module in (
        "stapel_notifications._codegen",
        "stapel_notifications._capabilities",
        "stapel_notifications._template_contract",
    ):
        subprocess.run(
            [sys.executable, "-m", module, "--out", str(out_dir)],
            cwd=str(REPO),
            check=True,
            capture_output=True,
        )
    # llms_txt renders from the freshly emitted triad + capabilities.json
    # sitting flat in out_dir (this module's own convention, not <repo>/docs/),
    # so render in-process from those files rather than shelling out to the
    # CLI (which only ever reads <repo>/docs/*.json).
    from stapel_tools.llms_txt import render

    inputs = {"capabilities": json.loads((out_dir / "capabilities.json").read_text())}
    for key, name in (("schema", "schema.json"), ("errors", "errors.json"), ("flows", "flows.json")):
        path = out_dir / name
        inputs[key] = json.loads(path.read_text()) if path.is_file() else None
    (out_dir / "llms.txt").write_text(render(inputs, budget=LLMS_TXT_BUDGET))


def test_contract_artifacts_committed():
    for name in ARTIFACTS:
        assert (DOCS / name).is_file(), f"missing docs/{name} — run `make contract`"
    assert (DOCS / "capabilities.meta.json").is_file(), (
        "missing docs/capabilities.meta.json — the curated layer is "
        "hand-written and committed, not generated"
    )


def test_contract_has_no_drift(tmp_path):
    """Regenerate into a temp dir; committed artifacts must match byte-for-byte."""
    _emit(tmp_path)
    for name in ARTIFACTS:
        committed = (DOCS / name).read_bytes()
        regenerated = (tmp_path / name).read_bytes()
        assert committed == regenerated, (
            f"docs/{name} drifted — run `make contract` and commit docs/{name}"
        )


def test_emission_is_deterministic(tmp_path):
    """Two independent emissions are byte-identical (drift gate is meaningful)."""
    a, b = tmp_path / "a", tmp_path / "b"
    _emit(a)
    _emit(b)
    for name in ARTIFACTS:
        assert (a / name).read_bytes() == (b / name).read_bytes()


#: Elements that may stay without a description, as ``kind:name``. Empty on
#: purpose: a new entry here is a decision, not a convenience. (Response
#: objects are not checked: drf-spectacular writes ``""`` for each and
#: OpenAPI wants the key, not a sentence; client code generators read the
#: types, properties and parameters.)
UNDOCUMENTED_ALLOWLIST: frozenset[str] = frozenset()


def _bare(node):
    text = (node.get("description") or "").strip()
    return not text or text.startswith("* `")


def _undocumented_inline(node, path):
    """Inline enums and objects under *node*, however deep, without a
    description: a generator turns each into a named type, which needs a doc."""
    if not isinstance(node, dict) or ("$ref" in node and len(node) == 1):
        return []
    found = []
    if ("enum" in node or "properties" in node or node.get("type") == "object"
            or "additionalProperties" in node) and _bare(node):
        found.append(path)
    for name, prop in (node.get("properties") or {}).items():
        found += _undocumented_inline(prop, f"{path}/properties/{name}")
    found += _undocumented_inline(node.get("items"), f"{path}/items")
    for keyword in ("oneOf", "anyOf", "allOf"):
        for i, member in enumerate(node.get(keyword) or []):
            found += _undocumented_inline(member, f"{path}/{keyword}/{i}")
    found += _undocumented_inline(node.get("additionalProperties"), f"{path}/additionalProperties")
    return found


def _undocumented(schema):
    """Every component, component property, operation and parameter without a
    description (or with only the generated choice list), and every inline
    enum or object schema anywhere below them: parameter schemas, request and
    response bodies, array items, ``oneOf``/``anyOf``/``allOf`` members and
    ``additionalProperties``."""
    found = []
    for name, component in schema["components"]["schemas"].items():
        if _bare(component):
            found.append(f"#/components/schemas/{name}")
        for prop, prop_schema in (component.get("properties") or {}).items():
            if "$ref" in prop_schema and len(prop_schema) == 1:
                continue
            if _bare(prop_schema):
                found.append(f"#/components/schemas/{name}/properties/{prop}")
        found += _undocumented_inline(component, f"#/components/schemas/{name}")
    for path, item in schema["paths"].items():
        for method, operation in item.items():
            if not isinstance(operation, dict) or "operationId" not in operation:
                continue
            base = f"#/paths/{path}/{method}"
            if _bare(operation):
                found.append(base)
            for parameter in operation.get("parameters") or []:
                where = f"{base}/parameters/{parameter['name']}"
                if _bare(parameter):
                    found.append(where)
                found += _undocumented_inline(parameter.get("schema"), f"{where}/schema")
            for kind, content in (
                ("requestBody", (operation.get("requestBody") or {}).get("content")),
                *(
                    (f"responses/{code}", response.get("content"))
                    for code, response in (operation.get("responses") or {}).items()
                ),
            ):
                for media, body in (content or {}).items():
                    found += _undocumented_inline(body.get("schema"), f"{base}/{kind}/{media}")
    return sorted(set(found))


@pytest.mark.parametrize("name", ["schema.json", "schema.v2.json"])
def test_schema_elements_are_documented(name):
    """Client code generators refuse an undocumented type, property or
    parameter; the gap is closed at the source (``help_text``, ``extend_schema``
    or :mod:`stapel_notifications.openapi`), not in the generated file."""
    schema = json.loads((DOCS / name).read_text())
    missing = sorted(set(_undocumented(schema)) - UNDOCUMENTED_ALLOWLIST)
    assert not missing, (
        f"docs/{name}: elements without a description: {missing}. Document them "
        "at the source and run `make contract`."
    )


def test_paths_carry_canonical_prefix():
    """The mount-prefix fix: schema paths + flow endpoints are
    /notifications/api/*, not bare."""
    schema = json.loads((DOCS / "schema.json").read_text())
    assert schema["paths"], "schema has no paths"
    assert all(p.startswith("/notifications/api/") for p in schema["paths"]), (
        "schema paths are not mounted at the canonical /notifications/api/ prefix"
    )
    flows = json.loads((DOCS / "flows.json").read_text())
    for flow in flows:
        for step in flow.get("steps", []):
            for ep in step.get("endpoints", []):
                assert ep["path"].startswith("/notifications/api/"), (
                    f"flow endpoint {ep['path']} is not canonically prefixed"
                )


def test_flows_empty_no_flow_steps():
    """This module has no @flow_step annotations — flows.json is []."""
    flows = json.loads((DOCS / "flows.json").read_text())
    assert flows == []


# --- Byte-identity regression vs the monolith aggregate's notifications slice --
# Only runs in the workspace (the monolith is a sibling repo, absent in module CI).

_MONO = (
    REPO.parent
    / "stapel-example-monolith"
    / "codegen"
    / "generated"
    / "schema.json"
)


def _closure(schema: dict, seeds: set[str]) -> set[str]:
    import re

    comps = schema["components"]["schemas"]
    seen: set[str] = set()
    stack = list(seeds)
    while stack:
        name = stack.pop()
        if name in seen or name not in comps:
            continue
        seen.add(name)
        for ref in re.findall(r'"#/components/schemas/([^"]+)"', json.dumps(comps[name])):
            stack.append(ref)
    return seen


def _refs(obj) -> set[str]:
    import re

    return set(re.findall(r'"#/components/schemas/([^"]+)"', json.dumps(obj)))


@pytest.mark.skipif(
    not _MONO.exists() or os.environ.get("STAPEL_SKIP_MONOLITH_IDENTITY"),
    reason="monolith aggregate not present (module CI checks out only this repo)",
)
def test_matches_monolith_notifications_slice():
    """docs/schema.json == the monolith aggregate's /notifications/api/ slice,
    byte-for-byte.

    Compares path objects and the transitive component closure — the
    envelope (info/servers) is intentionally not compared (it names
    notifications, not the monolith).
    """
    mine = json.loads((DOCS / "schema.json").read_text())
    mono = json.loads(_MONO.read_text())

    mono_paths = {
        p: v for p, v in mono["paths"].items() if p.startswith("/notifications/api/")
    }
    assert set(mine["paths"]) == set(mono_paths), "path set differs from monolith slice"
    for p in mono_paths:
        assert json.dumps(mine["paths"][p], sort_keys=True) == json.dumps(
            mono_paths[p], sort_keys=True
        ), f"path object {p} differs from monolith slice"

    seeds: set[str] = set()
    for v in mono_paths.values():
        seeds |= _refs(v)
    mono_cl = _closure(mono, seeds)
    my_seeds: set[str] = set()
    for v in mine["paths"].values():
        my_seeds |= _refs(v)
    my_cl = _closure(mine, my_seeds)
    assert mono_cl == my_cl, "component closure differs from monolith slice"
    for c in mono_cl:
        assert json.dumps(mine["components"]["schemas"][c], sort_keys=True) == json.dumps(
            mono["components"]["schemas"][c], sort_keys=True
        ), f"component {c} differs from monolith slice"


# --- capabilities.json content sanity (capability-config.md §2) ---------------

_PROVIDER_AXES = {
    "EMAIL_PROVIDER",
    "SMS_PROVIDER",
    "PUSH_PROVIDER",
    "TELEGRAM_PROVIDER",
    "FLASH_CALL_PROVIDER",
}
#: Route axis -> (group, default, the operations its block carries).
_SURFACE_AXES = {
    "NOTIFICATIONS_PUSH_DEVICES": ("notifications.devices", True, [
        "list_device_tokens", "register_device_token", "unregister_device",
        "unregister_device_token", "unregister_push_device",
    ]),
    "NOTIFICATIONS_FEED": ("notifications.feed", True, [
        "get_notification_feed", "mark_notification_feed_read",
    ]),
    "NOTIFICATIONS_INBOX": ("notifications.inbox", False, [
        "get_notification_inbox", "get_notification_inbox_unread_count",
        "mark_notification_inbox_read",
    ]),
    "NOTIFICATIONS_PREFERENCES": ("notifications.preferences", False, [
        "get_notification_preferences", "update_notification_preferences",
    ]),
}
_EXPECTED_AXES = _PROVIDER_AXES | set(_SURFACE_AXES)


def _capabilities() -> dict:
    return json.loads((DOCS / "capabilities.json").read_text())


def test_capabilities_axes_inventory():
    """One provider selector per channel (enum, notifications.providers) and
    one boolean per route block (its own group, its shipped default)."""
    doc = _capabilities()
    assert {a["key"] for a in doc["axes"]} == _EXPECTED_AXES
    for axis in doc["axes"]:
        if axis["key"] in _PROVIDER_AXES:
            assert axis["kind"] == "enum", axis["key"]
            assert axis["group"] == "notifications.providers", axis["key"]
        else:
            group, default, _ = _SURFACE_AXES[axis["key"]]
            assert axis["kind"] == "bool", axis["key"]
            assert axis["group"] == group, axis["key"]
            assert axis["default"] is default, axis["key"]


def test_capabilities_every_axis_curated():
    """Every axis carries non-empty curated business semantics."""
    for axis in _capabilities()["axes"]:
        assert axis["curated"]["summary"], axis["key"]
        assert axis["curated"]["business_label"], axis["key"]


def test_capabilities_provider_axes_gate_no_operations():
    """Provider axes select backends; they never unmount endpoints."""
    for axis in _capabilities()["axes"]:
        if axis["key"] in _PROVIDER_AXES:
            assert axis["gates"]["operations"] == [], axis["key"]
            assert axis["gates"]["co_gates"] == [], axis["key"]


def test_capabilities_route_axes_gate_exactly_their_block():
    """A route axis gates its own block's operations and nothing else; the
    always-on blocks (notification-keys, capabilities) are gated by none."""
    gated = []
    for axis in _capabilities()["axes"]:
        if axis["key"] in _SURFACE_AXES:
            assert axis["gates"]["operations"] == _SURFACE_AXES[axis["key"]][2], axis["key"]
            assert axis["gates"]["co_gates"] == [], axis["key"]
            gated += axis["gates"]["operations"]
    assert "get_notification_keys" not in gated
    assert "get_notification_capabilities" not in gated


def test_capabilities_operations_total_matches_schema():
    schema = json.loads((DOCS / "schema.json").read_text())
    methods = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
    total = sum(
        1 for item in schema["paths"].values() for m in item if m in methods
    )
    assert _capabilities()["operations_total"] == total


def test_capabilities_envelope():
    doc = _capabilities()
    import tomllib

    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text())
    assert doc["module"] == pyproject["project"]["name"]
    assert doc["version"] == pyproject["project"]["version"]
    assert doc["provides"]
    assert doc["extension_points"]
    assert doc["requires"]


def test_capabilities_meta_out_of_sync_fails_loudly():
    """A curated-layer gap must be an emission ERROR, never a silent skip."""
    from stapel_tools.capabilities import build_capabilities

    from stapel_notifications._capabilities import AXIS_GROUP, IS_AXIS
    from stapel_notifications.conf import DEFAULTS
    from stapel_notifications.urls import GATE_REGISTRY

    schema = json.loads((DOCS / "schema.json").read_text())
    meta = json.loads((DOCS / "capabilities.meta.json").read_text())

    def _build(broken_meta):
        return build_capabilities(
            module="stapel-notifications",
            version="0.0.0",
            defaults=DEFAULTS,
            registry=GATE_REGISTRY,
            schema=schema,
            meta=broken_meta,
            is_axis=IS_AXIS,
            axis_group=AXIS_GROUP,
            canonical_prefix="/notifications/api",
        )

    # Baseline: intact meta builds.
    assert _build(json.loads(json.dumps(meta)))["axes"]

    # Missing axis entry → loud failure.
    broken = json.loads(json.dumps(meta))
    del broken["axes"]["SMS_PROVIDER"]
    with pytest.raises(SystemExit, match="SMS_PROVIDER"):
        _build(broken)

    # Missing route-axis entry → loud failure.
    broken = json.loads(json.dumps(meta))
    del broken["axes"]["NOTIFICATIONS_INBOX"]
    with pytest.raises(SystemExit, match="NOTIFICATIONS_INBOX"):
        _build(broken)

    # Stale (unknown) axis entry → loud failure.
    broken = json.loads(json.dumps(meta))
    broken["axes"]["FAX_PROVIDER"] = {"summary": "x", "business_label": "x"}
    with pytest.raises(SystemExit, match="FAX_PROVIDER"):
        _build(broken)

    # Empty business_label → loud failure.
    broken = json.loads(json.dumps(meta))
    broken["axes"]["EMAIL_PROVIDER"]["business_label"] = ""
    with pytest.raises(SystemExit, match="business_label"):
        _build(broken)
