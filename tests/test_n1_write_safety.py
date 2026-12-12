"""N-1 write safety: the previous release can still INSERT into the new schema.

During a rolling deploy the migrations run first and processes on the previous
release (web, consumers, workers) keep writing for a while. Their INSERT lists
only the columns their models know, so every NOT NULL column added since must
carry a database default — a Python ``default`` is invisible to them. 0015
added ``NotificationLog.reason`` without one and an old process's INSERT failed
with NotNullViolation; 0016 sets ``db_default``.

* the old release's INSERT (the historical model at its last migration, i.e.
  the ORM statement it really sends, and the same statement as raw SQL)
  succeeds on the current schema — on the suite's database (SQLite synced from
  the models; PostgreSQL built by the migrations in the ``postgres`` CI job)
  and on a scratch SQLite built by the migrations;
* on PostgreSQL 0016 is a catalogue change only (``SET DEFAULT``, no rewrite);
* the guard: every NOT NULL column a migration after the 0.31.1 baseline adds
  to an existing table (or turns NOT NULL) has a ``db_default`` in the model
  equal to its Python default.
"""
import uuid

import pytest
from django.apps import apps as global_apps
from django.conf import settings
from django.db import connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.loader import MigrationLoader
from django.db.models import NOT_PROVIDED
from django.test import override_settings

from stapel_notifications.models import NotificationLog

APP = "notifications"
#: Last migration of 0.31.1, the oldest release a rolling deploy may still run
#: next to this one. Every migration after it must keep that release's
#: INSERTs valid.
BASELINE = (APP, "0014_device_session_binding")
FIX = (APP, "0016_notificationlog_reason_db_default")
#: The columns audited for 0.32.0..0.34.0 (all added after BASELINE).
AUDITED = {("notificationlog", "reason")}


def _with_notifications_migrations():
    modules = {k: v for k, v in settings.MIGRATION_MODULES.items() if k != APP}
    return override_settings(MIGRATION_MODULES=modules)


def _loader(conn=None):
    with _with_notifications_migrations():
        return MigrationLoader(conn, ignore_no_migrations=True)


def _old_log_model():
    """``NotificationLog`` exactly as the 0.31.1 release declares it."""
    return _loader().project_state(BASELINE).apps.get_model(APP, "NotificationLog")


def _old_insert_raw(conn, row_id):
    """The 0.31.1 INSERT as raw SQL: every column it knew, none it did not."""
    table = conn.ops.quote_name(NotificationLog._meta.db_table)
    with conn.cursor() as cursor:
        cursor.execute(
            f"INSERT INTO {table} (id, user_id, notification_type, channel, status, "
            "language, recipient, title, body, data, error_message, device_count, "
            "created_at, read_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [row_id.hex if conn.vendor == "sqlite" else row_id, None, "t.legacy",
             "email", "sent", "en", "a@example.com", "", "", "{}", "", None,
             "2026-12-01 10:00:00+00:00", None],
        )


def _reason(conn, row_id):
    table = conn.ops.quote_name(NotificationLog._meta.db_table)
    with conn.cursor() as cursor:
        cursor.execute(
            f"SELECT reason FROM {table} WHERE id = %s",
            [row_id.hex if conn.vendor == "sqlite" else row_id],
        )
        return cursor.fetchone()[0]


@pytest.mark.django_db
def test_the_previous_release_orm_insert_succeeds():
    old = _old_log_model()
    assert "reason" not in {f.name for f in old._meta.fields}
    row = old.objects.create(
        notification_type="t.legacy", channel="push", status="sent", recipient="device",
    )
    assert NotificationLog.objects.get(pk=row.pk).reason == ""


@pytest.mark.django_db
def test_the_previous_release_raw_insert_succeeds():
    row_id = uuid.uuid4()
    _old_insert_raw(connection, row_id)
    assert _reason(connection, row_id) == ""


ALIAS = "notifications_n1_test"


def test_the_migrated_schema_takes_the_previous_release_insert(tmp_path, django_db_blocker):
    """The migrations themselves, on a scratch SQLite: 0014 -> head in one run."""
    django_db_blocker.unblock()
    params = dict(connections["default"].settings_dict)
    params["ENGINE"] = "django.db.backends.sqlite3"
    params["NAME"] = str(tmp_path / "n1.sqlite3")
    connections.settings[ALIAS] = params
    conn = connections[ALIAS]
    before, after = uuid.uuid4(), uuid.uuid4()
    try:
        with _with_notifications_migrations():
            MigrationExecutor(conn).migrate([BASELINE])
            _old_insert_raw(conn, before)
            executor = MigrationExecutor(conn)
            executor.migrate(executor.loader.graph.leaf_nodes(APP))
            _old_insert_raw(conn, after)
            reasons = (_reason(conn, before), _reason(conn, after))
    finally:
        conn.close()
        del connections[ALIAS]
        connections.settings.pop(ALIAS, None)
        django_db_blocker.restore()
    assert reasons == ("", "")


@pytest.mark.django_db
def test_0016_is_metadata_only_on_postgresql():
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL DDL; runs in the postgres CI job")
    loader = _loader(connection)
    migration = loader.get_migration(*FIX)
    state = _state_before(loader, FIX)
    with connection.schema_editor(collect_sql=True, atomic=False) as editor:
        migration.apply(state, editor, collect_sql=True)
    sql = [s for s in editor.collected_sql if s.strip() and not s.startswith("--")]
    assert sql, "0016 emitted no SQL"
    for statement in sql:
        assert "SET DEFAULT" in statement, statement
        for rewrite in ("UPDATE", " TYPE ", "SET NOT NULL", "DROP NOT NULL"):
            assert rewrite not in statement, statement


def _state_before(loader, key):
    """Project state right before ``key`` is applied (its own app's parent)."""
    (parent,) = [p.key for p in loader.graph.node_map[key].parents if p.key[0] == APP]
    return loader.project_state(parent)


def _after_baseline(loader):
    graph = loader.graph
    leaf = graph.leaf_nodes(APP)[0]
    done = set(graph.forwards_plan(BASELINE))
    return [k for k in graph.forwards_plan(leaf) if k[0] == APP and k not in done]


def test_every_not_null_column_added_after_the_baseline_has_a_db_default():
    from django.db import migrations as ops

    loader = _loader()
    flagged = set()
    for key in _after_baseline(loader):
        migration = loader.get_migration(*key)
        before = _state_before(loader, key)
        for op in migration.operations:
            if isinstance(op, ops.AddField):
                if not op.field.null:
                    flagged.add((op.model_name_lower, op.name_lower))
            elif isinstance(op, ops.AlterField):
                model_state = before.models.get((APP, op.model_name_lower))
                old = model_state.fields.get(op.name) if model_state else None
                if old is not None and old.null and not op.field.null:
                    flagged.add((op.model_name_lower, op.name_lower))
    assert AUDITED <= flagged, "the audited columns are no longer found by the walk"
    missing = []
    for model_name, field_name in sorted(flagged):
        field = global_apps.get_model(APP, model_name)._meta.get_field(field_name)
        if field.db_default is NOT_PROVIDED:
            missing.append(f"{model_name}.{field_name}: no db_default")
            continue
        db_value = getattr(field.db_default, "value", field.db_default)
        if field.has_default() and db_value != field.get_default():
            missing.append(
                f"{model_name}.{field_name}: db_default {db_value!r} "
                f"!= default {field.get_default()!r}"
            )
    assert not missing, (
        "NOT NULL columns the previous release cannot fill (add db_default in a "
        "new migration): " + "; ".join(missing)
    )
