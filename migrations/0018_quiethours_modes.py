"""The person's quiet-hours choice per notification type.

One JSON column with a database default: no row is rewritten, and a process of
the previous release, which leaves the column out of its INSERT, gets ``{}``.
"""
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0017_device_state'),
    ]

    operations = [
        migrations.AddField(
            model_name='quiethours',
            name='modes',
            field=models.JSONField(blank=True, db_default=models.Value({}, models.JSONField()), default=dict, help_text="The person's choice per notification type: {type: notify | silent | off}. Read only for a type declaring quiet_hours_choice; any other value means the type's declared mode."),
        ),
    ]
