"""Set each Entity's version from its history."""

from django.db import migrations, transaction
from django.db.models import Count


# pylint: disable=unused-argument
def backfill_entity_version(apps, schema_editor):
    """Number each Entity's history 1, 2, 3 and so on, and set its version.

    It takes the first history record as the create, as
    logger.0033_populate_entityhistory_mutation_type does. Entities created
    before logger.0018 added history have no create record, so it numbers them
    from their first update. Entities with at most one history record keep
    version 1.
    """
    # pylint: disable=invalid-name
    Entity = apps.get_model("logger", "Entity")
    EntityHistory = apps.get_model("logger", "EntityHistory")
    alias = schema_editor.connection.alias
    entity_pk_qs = (
        EntityHistory.objects.using(alias)
        .values("entity_id")
        .annotate(history_count=Count("pk"))
        .filter(history_count__gt=1)
        .values_list("entity_id", flat=True)
    )
    updated_count = 0

    for entity_pk in entity_pk_qs.iterator(chunk_size=100):
        # Lock the Entity so the count includes any update applied meanwhile
        with transaction.atomic(using=alias):
            Entity.objects.using(alias).select_for_update().filter(
                pk=entity_pk
            ).first()
            history = list(
                EntityHistory.objects.using(alias)
                .filter(entity_id=entity_pk)
                .order_by("pk")
                .only("pk")
            )

            for version, entry in enumerate(history, start=1):
                entry.version = version

            EntityHistory.objects.using(alias).bulk_update(history, ["version"])
            # Deleting a RegistrationForm may have deleted the history meanwhile
            Entity.objects.using(alias).filter(pk=entity_pk).update(
                version=max(1, len(history))
            )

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
