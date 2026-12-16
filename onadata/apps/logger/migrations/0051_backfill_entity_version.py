"""Set each Entity's version from its history."""

from django.db import migrations, transaction
from django.db.models import Count


# pylint: disable=unused-argument
def backfill_entity_version(apps, schema_editor):
    """Number each Entity's history 1, 2, 3 and so on, and set its version.

    The first history record is the create, as in logger.0033. Entities with
    at most one history record already have the right version, 1.
    """
    # pylint: disable=invalid-name
    Entity = apps.get_model("logger", "Entity")
    EntityHistory = apps.get_model("logger", "EntityHistory")
    entity_pk_qs = (
        EntityHistory.objects.values("entity_id")
        .annotate(history_count=Count("pk"))
        .filter(history_count__gt=1)
        .values_list("entity_id", flat=True)
    )
    updated_count = 0

    for entity_pk in entity_pk_qs.iterator(chunk_size=100):
        # Lock the Entity so the count includes any update applied meanwhile
        with transaction.atomic():
            Entity.objects.select_for_update().filter(pk=entity_pk).first()
            history_pks = list(
                EntityHistory.objects.filter(entity_id=entity_pk)
                .order_by("pk")
                .values_list("pk", flat=True)
            )

            for version, history_pk in enumerate(history_pks, start=1):
                EntityHistory.objects.filter(pk=history_pk).update(version=version)

            Entity.objects.filter(pk=entity_pk).update(version=len(history_pks))

        updated_count += 1

        if updated_count % 1000 == 0:
            print(f"Processed {updated_count} entities")

    print(f"Updated {updated_count} entities")


class Migration(migrations.Migration):
    # Lock each Entity in its own transaction, not for the whole run
    atomic = False

    dependencies = [
        ("logger", "0050_entity_version"),
    ]

    operations = [
        migrations.RunPython(
            backfill_entity_version,
            reverse_code=migrations.RunPython.noop,
        ),
    ]
