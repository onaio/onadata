"""
Mark every EntityList as updated so that the server regenerates its export.
"""

from django.core.management.base import BaseCommand
from django.utils import timezone

from onadata.apps.logger.models import EntityList


class Command(BaseCommand):
    """
    Management command to mark stored EntityList exports as outdated.

    Usage:
    python manage.py refresh_entity_list_exports
    """

    help = (
        "Marks every EntityList as updated now, so that the server generates a "
        "new CSV and devices download it. Run it after a release that changes "
        "the CSV columns, once all web servers and Celery workers are on the "
        "new version."
    )

    def handle(self, *args, **options):
        count = 0
        # Include soft-deleted EntityLists because they can be restored
        pk_qs = EntityList.objects.order_by("pk").values_list("pk", flat=True)

        # A single update locks the rows in no fixed order, so it could deadlock
        # with a submission that changes several EntityLists
        for pk in pk_qs.iterator():
            count += EntityList.objects.filter(pk=pk).update(
                last_entity_update_time=timezone.now()
            )

        self.stdout.write(
            self.style.SUCCESS(f"Marked {count} entity lists as updated.")
        )
