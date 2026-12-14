"""Add a composite index to django-activity-stream's Action table."""

from django.db import migrations


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("actstream", "0003_add_follow_flag"),
    ]

    operations = [
        migrations.RunSQL(
            sql=(
                'CREATE INDEX CONCURRENTLY "actstream_target_verb_time_idx" '
                'ON "actstream_action" ("target_object_id", "verb", "timestamp");'
            ),
            reverse_sql='DROP INDEX CONCURRENTLY "actstream_target_verb_time_idx";',
        ),
    ]
