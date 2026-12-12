"""A database default for ``NotificationLog.reason`` (N-1 write safety).

0015 added ``reason`` as NOT NULL with only a Python default, so the column
had no default in the database. A process still running the previous release
(0.31.x) does not know the column and leaves it out of its INSERT, which the
database then rejects (NotNullViolation) for the whole rollout window.

This only sets the column default (``ALTER COLUMN ... SET DEFAULT ''`` on
PostgreSQL: a catalogue change, no table rewrite, no scan). A host that runs
0015 and 0016 in one ``migrate`` ends with the safe schema.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0015_categories_inbox_quiet_hours'),
    ]

    operations = [
        migrations.AlterField(
            model_name='notificationlog',
            name='reason',
            field=models.CharField(blank=True, db_default='', default='', help_text='Machine reason for a row that is not a plain delivery: category_muted, quiet_hours, rate_limited, provider_unconfigured, no_address, preference_off, provider_failed. Empty on a sent row and on rows written before 0.32.0. See outcomes.py.', max_length=40),
        ),
    ]
