"""A block the configuration did not open is not mounted.

Each ``NOTIFICATIONS_*`` route axis gates one block of the URLconf. Off: the
routes do not resolve and their operations are absent from the OpenAPI
schema generated for that configuration. On: both are there. Each test
rebuilds the URLconf under a configuration; the suite's own mount runs with
the whole surface on (``_codegen_settings.FULL_SURFACE``), so these tests are
the ones that read the shipped defaults.
"""
import importlib
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest
from django.test import override_settings
from django.urls import Resolver404, clear_url_caches, include, path, resolve

from stapel_notifications import urls as notifications_urls
from stapel_notifications import urls_v1

MOUNT = "/notifications/api/v1/"

#: axis -> (capabilities key, sample routes, schema paths, operations).
AXES = {
    "NOTIFICATIONS_PUSH_DEVICES": (
        "push_devices",
        ["devices/", "devices/by-id/1/", "devices/unregister/", "devices/tok-1/"],
        {
            ("/notifications/api/v1/devices/", "get"),
            ("/notifications/api/v1/devices/", "post"),
            ("/notifications/api/v1/devices/by-id/{device_id}/", "delete"),
            ("/notifications/api/v1/devices/unregister/", "post"),
            ("/notifications/api/v1/devices/{token}/", "delete"),
        },
    ),
    "NOTIFICATIONS_FEED": (
        "feed",
        ["feed/", "feed/read/"],
        {
            ("/notifications/api/v1/feed/", "get"),
            ("/notifications/api/v1/feed/read/", "post"),
        },
    ),
    "NOTIFICATIONS_INBOX": (
        "inbox",
        ["inbox/", "inbox/unread-count/", "inbox/read/"],
        {
            ("/notifications/api/v1/inbox/", "get"),
            ("/notifications/api/v1/inbox/unread-count/", "get"),
            ("/notifications/api/v1/inbox/read/", "post"),
        },
    ),
    "NOTIFICATIONS_PREFERENCES": (
        "preferences",
        ["preferences/"],
        {
            ("/notifications/api/v1/preferences/", "get"),
            ("/notifications/api/v1/preferences/", "patch"),
        },
    ),
}
ALL_OFF = {axis: False for axis in AXES}
ALWAYS_ON = ["notification-keys/", "capabilities/"]

#: The default surface: 0.31.1's seven routes plus capabilities/, in order.
#: A host that used neither the inbox nor the preferences screen sees no
#: other change after upgrading.
DEFAULT_ROUTES = [
    "devices/",
    "devices/by-id/<int:device_id>/",
    "devices/unregister/",
    "devices/<str:token>/",
    "notification-keys/",
    "feed/",
    "feed/read/",
    "capabilities/",
]


@pytest.fixture(autouse=True)
def _product_defaults_then_restore_full_surface():
    """Read what a deployment gets by default: put the shipped defaults back
    (the suite overlays open ones), and rebuild the suite's surface after."""
    from stapel_notifications.conf import DEFAULTS, notifications_settings

    saved = dict(notifications_settings.defaults)
    notifications_settings.defaults.clear()
    notifications_settings.defaults.update(DEFAULTS)
    notifications_settings.reload()
    yield
    notifications_settings.defaults.clear()
    notifications_settings.defaults.update(saved)
    notifications_settings.reload()
    importlib.reload(urls_v1)
    importlib.reload(notifications_urls)
    clear_url_caches()


def _urlconf_under(config):
    """The mounted URLconf as a deployment with this STAPEL_NOTIFICATIONS builds it."""
    with override_settings(STAPEL_NOTIFICATIONS=config):
        importlib.reload(urls_v1)
        importlib.reload(notifications_urls)
        module = types.ModuleType("_surface_by_config_urls")
        module.urlpatterns = [path("notifications/api/", include(notifications_urls))]
        module.inner = [str(p.pattern) for p in urls_v1.urlpatterns]
    clear_url_caches()
    return module


def _resolves(urlconf, relative):
    try:
        resolve(f"{MOUNT}{relative}", urlconf=urlconf)
        return True
    except Resolver404:
        return False


def _key(config):
    return json.dumps(config, sort_keys=True)


#: Every configuration whose schema a test reads.
CONFIGS = (
    [{axis: False} for axis in AXES]
    + [{axis: True} for axis in AXES]
    + [{**ALL_OFF, axis: True} for axis in AXES]
    + [ALL_OFF, {}]
)


@pytest.fixture(scope="module")
def schema_operations():
    """``{config: {(path, method)}}`` — the OpenAPI schema drf-spectacular
    generates over the URLconf rebuilt under each configuration, in one clean
    interpreter (tests/_schema_under_config.py)."""
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("_schema_under_config.py"))],
        input=json.dumps(CONFIGS), capture_output=True, text=True,
        cwd=str(Path(__file__).resolve().parent.parent),
    )
    assert proc.returncode == 0, proc.stderr[-4000:]
    answers = json.loads(proc.stdout)
    assert len(answers) == len(CONFIGS)
    return {_key(c): {tuple(op) for op in ops} for c, ops in zip(CONFIGS, answers)}


@pytest.mark.parametrize("axis", list(AXES))
def test_axis_off_unmounts_its_routes_and_its_operations(axis, schema_operations):
    _, routes, operations = AXES[axis]
    urlconf = _urlconf_under({axis: False})
    assert [r for r in routes if _resolves(urlconf, r)] == []
    published = schema_operations[_key({axis: False})]
    assert operations & published == set()
    assert ("/notifications/api/v1/capabilities/", "get") in published
    assert all(_resolves(urlconf, r) for r in ALWAYS_ON)


@pytest.mark.parametrize("axis", list(AXES))
def test_axis_on_mounts_its_routes_and_its_operations(axis, schema_operations):
    _, routes, operations = AXES[axis]
    urlconf = _urlconf_under({axis: True})
    assert [r for r in routes if not _resolves(urlconf, r)] == []
    assert operations <= schema_operations[_key({axis: True})]


@pytest.mark.parametrize("axis", list(AXES))
def test_one_axis_opens_exactly_its_own_block(axis, schema_operations):
    urlconf = _urlconf_under({**ALL_OFF, axis: True})
    gated = {r: a for a, (_, routes, _) in AXES.items() for r in routes}
    opened = {r for r in gated if _resolves(urlconf, r)}
    assert opened == set(AXES[axis][1])
    ops = schema_operations[_key({**ALL_OFF, axis: True})]
    assert {o for _, _, own in AXES.values() for o in own} & ops == AXES[axis][2]


def test_with_every_axis_off_only_the_always_on_blocks_remain(schema_operations):
    urlconf = _urlconf_under(ALL_OFF)
    assert urlconf.inner == ["notification-keys/", "capabilities/"]
    assert {p for p, _ in schema_operations[_key(ALL_OFF)]} == {
        "/notifications/api/v1/notification-keys/",
        "/notifications/api/v1/capabilities/",
    }


def test_the_default_surface_is_the_0_31_surface_plus_capabilities(schema_operations):
    urlconf = _urlconf_under({})
    assert urlconf.inner == DEFAULT_ROUTES
    assert not _resolves(urlconf, "inbox/")
    assert not _resolves(urlconf, "preferences/")
    assert {p for p, _ in schema_operations[_key({})]} == {
        "/notifications/api/v1/devices/",
        "/notifications/api/v1/devices/by-id/{device_id}/",
        "/notifications/api/v1/devices/unregister/",
        "/notifications/api/v1/devices/{token}/",
        "/notifications/api/v1/notification-keys/",
        "/notifications/api/v1/feed/",
        "/notifications/api/v1/feed/read/",
        "/notifications/api/v1/capabilities/",
    }


def test_the_registry_describes_the_full_surface_whatever_is_mounted():
    from stapel_core.django.surface import SURFACE_REGISTRY

    _urlconf_under(ALL_OFF)
    assert set(urls_v1.GATE_REGISTRY) == {
        "push_devices", "notification_keys", "feed", "inbox", "preferences", "capabilities",
    }
    blocks = {n: b for n, b in SURFACE_REGISTRY.items() if n.startswith("notifications.")}
    assert {n for n, b in blocks.items() if not b.mounted} == {
        "notifications.push_devices", "notifications.feed",
        "notifications.inbox", "notifications.preferences",
    }
    assert blocks["notifications.capabilities"].reason
    assert blocks["notifications.notification_keys"].reason


def test_each_block_is_gated_by_its_exported_tuple():
    _urlconf_under({})
    registry = urls_v1.GATE_REGISTRY
    assert registry["push_devices"].flags == urls_v1.PUSH_DEVICES_FLAGS
    assert registry["feed"].flags == urls_v1.FEED_FLAGS
    assert registry["inbox"].flags == urls_v1.INBOX_FLAGS
    assert registry["preferences"].flags == urls_v1.PREFERENCES_FLAGS
    assert registry["notification_keys"].flags == ()
    assert registry["capabilities"].flags == ()


def test_a_block_forced_on_against_its_axis_is_reported():
    """``enabled=True`` mounts a block the configuration turned off — on
    purpose, and the boot check says so."""
    from stapel_core.django import surface

    with override_settings(STAPEL_NOTIFICATIONS={"NOTIFICATIONS_INBOX": False}):
        assert urls_v1.get_inbox_urls(enabled=True)
        found = surface.check_surface()
    assert [f.id for f in found if "notifications.inbox" in f.msg] == [surface.W001_BLOCK_MOUNTED_OFF]


def test_the_environment_does_not_switch_an_axis(monkeypatch):
    """Booleans are env-closed: "false" in the environment is truthy."""
    from stapel_notifications.conf import SURFACE_AXES, notifications_settings

    for axis in SURFACE_AXES:
        monkeypatch.setenv(axis, "true" if not notifications_settings.defaults[axis] else "")
    from stapel_notifications.conf import DEFAULTS

    with override_settings(STAPEL_NOTIFICATIONS={}):
        notifications_settings.reload()
        assert {a: getattr(notifications_settings, a) for a in SURFACE_AXES} == {
            a: DEFAULTS[a] for a in SURFACE_AXES
        }
