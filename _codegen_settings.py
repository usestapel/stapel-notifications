"""Single-module Django settings for stapel-notifications's harnesses.

Single source of truth for the ``settings.configure(...)`` block shared by:

  - the pytest suite (``conftest.py``) — mounts notifications on its *bare*
    urlconf (``stapel_notifications.urls``), the historical test layout; and
  - the contract-emission harness (``_codegen.py`` / ``make contract``) —
    mounts notifications on its *canonical* public API prefix
    (``stapel_notifications.codegen_urls`` → ``notifications/api/``) and
    enables drf-spectacular, so the emitted ``schema.json`` / ``flows.json``
    paths are byte-identical to the monolith aggregate's notifications slice
    (contract-pipeline.md §2).

Keeping one copy here means the harness and the tests can never drift in their
``INSTALLED_APPS`` / mock config — the exact hazard contract-pipeline.md §3
calls out ("~30 lines that *reference* the already-existing config, not a
second copy of it"). Copied from stapel-auth's etalon
(``_codegen_settings.py``); adapted to this module's actual conftest content
(no social_django/JWT/Twilio — notifications carries none of that).
"""
from __future__ import annotations


def _strict_templates(templates: list[dict]) -> list[dict]:
    """``TEMPLATES`` with stapel-core's missing-variable marker switched on.

    Imported inside the function on purpose: ``stapel_core.django``'s package
    ``__init__`` pulls in DRF, which reads ``settings.REST_FRAMEWORK`` at
    import time — and this module runs *before* ``settings.configure()``. A
    module-level import here is an ImproperlyConfigured at collection.
    """
    from stapel_core.templates import strict_template_variables

    return strict_template_variables(templates)


def _databases() -> dict:
    """SQLite in memory; PostgreSQL from the libpq ``PG*`` variables when
    ``STAPEL_NOTIFICATIONS_TEST_DATABASE=postgres`` (the ``postgres``-marked
    concurrency tests; CI job ``postgres``)."""
    import os

    if os.environ.get("STAPEL_NOTIFICATIONS_TEST_DATABASE") == "postgres":  # noqa: CFG001 — test harness
        return {"default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("PGDATABASE", "notifications"),  # noqa: CFG001 — test-harness database, not a module knob
            "USER": os.environ.get("PGUSER", "postgres"),  # noqa: CFG001 — test-harness database, not a module knob
            "PASSWORD": os.environ.get("PGPASSWORD", ""),  # noqa: CFG001 — test-harness database, not a module knob
            "HOST": os.environ.get("PGHOST", "localhost"),  # noqa: CFG001 — test-harness database, not a module knob
            "PORT": os.environ.get("PGPORT", "5432"),  # noqa: CFG001 — test-harness database, not a module knob
        }}
    return {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}


def settings_kwargs(
    *,
    root_urlconf: str = "stapel_notifications.urls_v1",
    contract: bool = False,
) -> dict:
    """Return the ``settings.configure(**kwargs)`` for a single-module
    notifications instance.

    ``root_urlconf`` selects the mount: bare (``stapel_notifications.urls``)
    for the test suite, canonical-prefix (``stapel_notifications.codegen_urls``
    → ``notifications/api/``) for contract emission.

    ``contract=True`` swaps in the *production* ``REST_FRAMEWORK`` (the
    canonical stapel-core config, inlined as plain dotted paths — importing it
    would trip the same chicken-and-egg as spectacular). This matters for
    byte-identity: the monolith emits with
    ``DEFAULT_SCHEMA_CLASS=PermissionAwareAutoSchema`` and the real
    permission/renderer classes, and DRF caches ``REST_FRAMEWORK`` on first
    access, so it must be right at ``configure()`` time — a post-hoc
    assignment is too late. The test suite keeps its permissive config
    (``contract=False``, unset ``DEFAULT_PERMISSION_CLASSES`` — DRF's own
    default — matching the historical conftest, which never set
    ``REST_FRAMEWORK`` at all).

    ``SPECTACULAR_SETTINGS`` is deliberately *not* set. drf-spectacular builds
    its settings singleton at *import* time (``getattr(settings,
    'SPECTACULAR_SETTINGS', {})`` at module load), before a
    ``configure()``-based harness can populate it, so a Django-level
    ``SPECTACULAR_SETTINGS`` is silently ignored and the emitter runs on drf
    **defaults**. That is exactly what the monolith aggregate emits with too
    (the committed ``schema.json`` has ``info.title=""``, no
    ``x-stapel-*`` extensions). The one knob that still must be forced,
    ``SCHEMA_PATH_PREFIX``, is patched on the singleton directly by the
    harness (see ``_codegen._configure``).
    """
    try:
        import stapel_translate  # noqa: F401

        translate_apps = ["stapel_core.django.taskstore", "stapel_translate"]
    except ImportError:
        translate_apps = []

    # The realtime substrate is an OPTIONAL extra of this library (MODULE.md
    # § "Live feed"), so the harness must boot both with and without it —
    # exactly like the translate block above. Installed: the app registers the
    # "channels" signal transport from its own ready(), which is what lets the
    # feed-socket tests exercise real fan-out. Absent: those tests skip and
    # everything else is unchanged, which is the shape of a bare
    # `pip install stapel-notifications` in CI.
    try:
        import stapel_realtime  # noqa: F401

        realtime_apps = ["stapel_realtime"]
        realtime_comm = {"SIGNAL_TRANSPORT": "channels"}
        realtime_settings_kwargs = {
            # In-memory layer so consumer tests exercise group fan-out
            # without a broker.
            "CHANNEL_LAYERS": {
                "default": {"BACKEND": "channels.layers.InMemoryChannelLayer"},
            },
            # Exact origins, with their ports — an entry without the port is
            # an allowlist that silently never matches (realtime.E003).
            "STAPEL_REALTIME": {"ALLOWED_ORIGINS": ["http://testserver"]},
        }
    except ImportError:
        realtime_apps = []
        realtime_comm = {}
        realtime_settings_kwargs = {}

    if contract:
        # Mirror stapel_core.django.settings.REST_FRAMEWORK exactly (the config
        # the monolith emits under). Inlined, not imported, to dodge the
        # import-time settings read; kept in lockstep by test_contract.py's
        # identity gate.
        rest_framework = {
            "DEFAULT_AUTHENTICATION_CLASSES": [
                "stapel_core.django.jwt.authentication.JWTCookieAuthentication",
            ],
            "DEFAULT_PERMISSION_CLASSES": [
                "stapel_core.django.api.permissions.IsServiceRequest",
                "stapel_core.django.api.permissions.IsSuperUser",
            ],
            "DEFAULT_RENDERER_CLASSES": [
                "rest_framework.renderers.JSONRenderer",
                "rest_framework.renderers.BrowsableAPIRenderer",
            ],
            "DEFAULT_SCHEMA_CLASS": "stapel_core.django.openapi.schemas.PermissionAwareAutoSchema",
            "EXCEPTION_HANDLER": "stapel_core.django.api.errors.stapel_exception_handler",
        }
    else:
        rest_framework = None

    kwargs = dict(
        SECRET_KEY="test-secret-key-not-for-production",
        INSTALLED_APPS=[
            "django.contrib.contenttypes",
            "django.contrib.auth",
            "django.contrib.sessions",
            "django.contrib.messages",
            # contrib.admin so the ModelAdmin registrations in admin.py
            # are importable (and covered) in tests.
            "django.contrib.admin",
            # CommonDjangoConfig ships the stapel_core management commands
            # (generate_error_keys, used by the errors.json drift gate).
            "stapel_core.django.apps.CommonDjangoConfig",
            "stapel_core.django.users",
            "rest_framework",
            "drf_spectacular",
            "stapel_notifications",
            *translate_apps,
            *realtime_apps,
        ],
        AUTH_USER_MODEL="users.User",
        DATABASES=_databases(),
        DEFAULT_AUTO_FIELD="django.db.models.BigAutoField",
        USE_TZ=True,
        ROOT_URLCONF=root_urlconf,
        # A missing template variable renders as a visible marker here, not as
        # Django's default empty string. This harness is what the library's own
        # suite runs on, and a renamed context variable is a defect this
        # library would otherwise ship to every host: its templates would still
        # render, its tests would still pass, and only the delivered email
        # would have a hole in it. stapel_core.templates ships
        # the marker; tests/test_template_render.py asserts on it. Production
        # rendering is untouched — the host's own TEMPLATES decide that.
        TEMPLATES=_strict_templates([
            {
                "BACKEND": "django.template.backends.django.DjangoTemplates",
                "DIRS": [],
                "APP_DIRS": True,
                "OPTIONS": {"context_processors": []},
            }
        ]),
        CACHES={
            "default": {
                "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            }
        },
        # In-memory bus — no Kafka/Redis broker needed
        STAPEL_BUS_BACKEND="stapel_core.bus.backends.memory.MemoryBus",
        # Deliver comm actions synchronously in-process (no outbox tables)
        STAPEL_COMM={
            "OUTBOX_ENABLED": False,
            "ACTION_TRANSPORT": "inprocess",
            **realtime_comm,
        },
        **realtime_settings_kwargs,
        # The contract and the suite describe the WHOLE surface: every route
        # axis on. A deployment's own configuration decides what it mounts;
        # the published schema is what the frontend pairs are generated from,
        # and it has to name every operation any deployment may turn on.
        STAPEL_NOTIFICATIONS=dict(FULL_SURFACE),
        # Skip migrations — create tables directly from models
        # Synced tables on SQLite (fast). PostgreSQL runs the migrations, so
        # the concurrency job is also the migrations' PostgreSQL run.
        MIGRATION_MODULES=(
            {} if _databases()["default"]["ENGINE"].endswith("postgresql")
            else {
                "users": None,
                "notifications": None,
                "translate": None,
                "stapel_taskstore": None,
            }
        ),
    )
    if rest_framework is not None:
        kwargs["REST_FRAMEWORK"] = rest_framework
    return kwargs


#: Every axis that mounts a route, on. The suite and the contract emitter run
#: against this; tests of the default surface build their own.
FULL_SURFACE = {
    "NOTIFICATIONS_PUSH_DEVICES": True,
    "NOTIFICATIONS_FEED": True,
    "NOTIFICATIONS_INBOX": True,
    "NOTIFICATIONS_PREFERENCES": True,
}


#: The axes whose PRODUCT default is closed but which the suite's tests
#: (written before the axes existed) read as open. Overlaid on the test
#: process's settings object only, so a test that overrides
#: STAPEL_NOTIFICATIONS with a partial dict keeps the inbox and the
#: preferences on; the shipped defaults are ``stapel_notifications.conf.DEFAULTS``.
SUITE_OPEN_DEFAULTS = {
    key: True for key in ("NOTIFICATIONS_INBOX", "NOTIFICATIONS_PREFERENCES")
}


# The multi-module common path prefix drf-spectacular auto-detects in the
# monolith aggregate. Forced on the drf-spectacular settings singleton by the
# harness so a single-module instance derives the same operationIds (see
# _codegen._configure and the SCHEMA_PATH_PREFIX note above). Uniform across
# all five pair-backends.
CODEGEN_SCHEMA_PATH_PREFIX = "/"
