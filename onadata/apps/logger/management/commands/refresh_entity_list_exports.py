"""
Mark every EntityList as updated so that stored exports are regenerated.
"""

from django.core.management.base import BaseCommand
from django.utils import timezone

from onadata.apps.logger.models import EntityList


class Command(BaseCommand):
    """
    Management command to make stored EntityList exports outdated.

    Usage:
    python manage.py refresh_entity_list_exports
    """

    help = (
        "Marks every EntityList as updated now, so that its CSV is generated "
        "again and devices download it again. Run after a release that changes "
        "the CSV columns is fully rolled out."
    )

    def handle(self, *args, **options):
        # Includes soft-deleted EntityLists, since they can be restored
        count = EntityList.objects.update(last_entity_update_time=timezone.now())

        self.stdout.write(
            self.style.SUCCESS(f"Marked {count} entity lists as updated.")
        )
