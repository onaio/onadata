"""
Set each Entity's version from its history.

Usage:
    python manage.py backfill_entity_versions
"""

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Count, F, Max, Min
from django.utils.translation import gettext as _

from multidb.pinning import use_master

from onadata.apps.logger.models import Entity, EntityHistory


class Command(BaseCommand):
    """Number each Entity's history 1, 2, 3 and so on, and set its version.

    The first history record is taken as the create, as in
    logger.0033_populate_entityhistory_mutation_type. Entities created before
    history was recorded (logger.0018) have no create record, so they are
    numbered from their first update. Entities with at most one history record
    keep their version.

    Run it once every server runs code that records versions, and again after
    rolling back to code that doesn't. Entities already numbered are skipped.
    """

    help = _("Set each Entity's version from its history.")

    def handle(self, *args, **options):
        with use_master:
            entity_pk_qs = (
                Entity.objects.alias(
                    history_count=Count("history"),
                    lowest_version=Min("history__version"),
                    highest_version=Max("history__version"),
                    distinct_versions=Count("history__version", distinct=True),
                )
                .filter(history_count__gt=1)
                .exclude(
                    version=F("history_count"),
                    lowest_version=1,
                    highest_version=F("history_count"),
                    distinct_versions=F("history_count"),
                )
                .order_by("pk")
                .values_list("pk", flat=True)
            )
            updated_count = 0

            for entity_pk in entity_pk_qs.iterator(chunk_size=100):
                self._number_history(entity_pk)
                updated_count += 1

                if updated_count % 1000 == 0:
                    self.stdout.write(f"Processed {updated_count} entities")

        self.stdout.write(f"Updated {updated_count} entities")

    @staticmethod
    @transaction.atomic()
    def _number_history(entity_pk):
        # Lock the Entity so the count includes any update applied meanwhile
        Entity.objects.select_for_update().filter(pk=entity_pk).first()
        history = list(
            EntityHistory.objects.filter(entity_id=entity_pk)
            .order_by("pk")
            .only("pk", "version")
        )

        for version, entry in enumerate(history, start=1):
            entry.version = version

        EntityHistory.objects.bulk_update(history, ["version"])
        Entity.objects.filter(pk=entity_pk).update(version=len(history))
