"""Device state reported by the installation, and the per-device push outcome.

Additive only: four nullable columns and two mismatch-tracking columns (one
with a database default, so a 0.34.x INSERT still works) on the device row, one on
the journal, ``token`` relaxed to NULL (no rewrite on PostgreSQL: DROP NOT
NULL is a catalogue change), a partial unique index that only tokenless rows
can match (no existing row can violate it), and an index on the device row's
``updated_at`` for ``prune_push_devices``. A process still running 0.34.x
leaves the new columns out of its INSERT and gets NULL, the "never reported"
value; tokenless rows are written inactive, so its send loop never meets one.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0016_notificationlog_reason_db_default'),
    ]

    operations = [
        migrations.AddField(
            model_name='devicepushtoken',
            name='app_version',
            field=models.CharField(blank=True, help_text='App version string the installation last reported.', max_length=64, null=True),
        ),
        migrations.AddField(
            model_name='devicepushtoken',
            name='locale',
            field=models.CharField(blank=True, help_text='BCP 47 language tag the installation last reported.', max_length=35, null=True),
        ),
        migrations.AddField(
            model_name='devicepushtoken',
            name='permission',
            field=models.CharField(blank=True, choices=[('granted', 'Granted'), ('denied', 'Denied'), ('unknown', 'Unknown')], help_text='The OS notification permission the installation last reported. denied: nothing is sent to this row. NULL: never reported (a client older than 0.35.0), delivered to as before.', max_length=16, null=True),
        ),
        migrations.AddField(
            model_name='devicepushtoken',
            name='sender_mismatch_count',
            field=models.PositiveIntegerField(db_default=0, default=0, help_text='Consecutive sends in which the provider refused this token with a sender-id mismatch and nothing in the send succeeded. Reset by a delivery. See PUSH_SENDER_MISMATCH_LIMIT.'),
        ),
        migrations.AddField(
            model_name='devicepushtoken',
            name='sender_mismatch_since',
            field=models.DateTimeField(blank=True, help_text='When the current run of sender-id mismatches began.', null=True),
        ),
        migrations.AddField(
            model_name='devicepushtoken',
            name='timezone',
            field=models.CharField(blank=True, help_text="IANA time zone the installation last reported. The user's most recently seen device zone is a quiet-hours fallback.", max_length=64, null=True),
        ),
        migrations.AddField(
            model_name='notificationlog',
            name='device_outcomes',
            field=models.JSONField(blank=True, help_text='Per-device result of a push: a list of {device, platform, outcome[, error]} where outcome is sent, denied (the device reported permission=denied), deactivated (the provider rejected the token for good) or failed (a transient or unknown error; the row stays active). NULL on every other channel, on rows written before 0.35.0 and for a custom provider that reports only a count.', null=True),
        ),
        migrations.AlterField(
            model_name='devicepushtoken',
            name='token',
            field=models.CharField(blank=True, help_text="The provider's device token. NULL on a row an installation registered with permission=denied and no token: the device exists and cannot show notifications. Such a row is kept is_active=False.", max_length=500, null=True, unique=True),
        ),
        migrations.AlterField(
            model_name='devicepushtoken',
            name='updated_at',
            field=models.DateTimeField(auto_now=True, db_index=True, help_text='Last registration of this row (last_seen). Rows older than DEVICE_STALE_DAYS are removed by prune_push_devices.'),
        ),
        migrations.AlterField(
            model_name='notificationlog',
            name='reason',
            field=models.CharField(blank=True, db_default='', default='', help_text='Machine reason for a row that is not a plain delivery: category_muted, quiet_hours, rate_limited, provider_unconfigured, no_address, preference_off, provider_failed; on a sent push row devices_denied (every device reported permission denied). Empty on a plain sent row and on rows written before 0.32.0. See outcomes.py.', max_length=40),
        ),
        migrations.AlterField(
            model_name='quiethours',
            name='timezone',
            field=models.CharField(blank=True, default='', help_text="IANA time zone the window is read in. The host's TIMEZONE_RESOLVER is asked first; empty: the zone of the most recently seen device, else QUIET_HOURS_DEFAULT_TIMEZONE, else settings.TIME_ZONE.", max_length=64),
        ),
        migrations.AddConstraint(
            model_name='devicepushtoken',
            constraint=models.UniqueConstraint(condition=models.Q(('token__isnull', True)), fields=('user_id', 'device_id'), name='notif_device_tokenless_uniq'),
        ),
    ]
