"""
Module containing the recover_deleted_attachments management command.

Used to recover attachments that were accidentally deleted within the system
but are still required/present within the submission XML

Sample usage: python manage.py recover_deleted_attachments --form 1 [--name audit.csv]
"""

from django.core.management.base import BaseCommand

from onadata.apps.logger.models import Instance, XForm


def recover_deleted_attachments(form_id: str, stdout=None, name=None):
    """
    Recovers attachments that were accidentally soft-deleted

    :param: (str) form_id: Unique identifier for an XForm object
    :param: (sys.stdout) stdout: Python standard output. Default: None
    :param: (str) name: Only recover attachments with this file name. Default: None
    """
    xform = XForm.objects.get(pk=form_id)
    instance_qs = Instance.objects.filter(xform=xform, deleted_at__isnull=True)
    for instance in instance_qs.iterator(chunk_size=500):
        # Share one XForm so its parsed survey is reused across submissions
        instance.xform = xform
        live_names = set(
            instance.attachments.filter(deleted_at__isnull=True).values_list(
                "name", flat=True
            )
        )
        missing_names = set(instance.get_expected_media()) - live_names
        if name:
            missing_names &= {name}
        if missing_names:
            attachments_to_recover = (
                instance.attachments(manager="all_objects")
                .filter(deleted_at__isnull=False, name__in=missing_names)
                .order_by("name", "-date_created", "-pk")
                .distinct("name")
            )
            for attachment in attachments_to_recover:
                attachment.deleted_at = None
                attachment.deleted_by = None
                attachment.save()

                if stdout:
                    stdout.write(f"Recovered {attachment.name} ID: {attachment.id}")
            # Regenerate instance JSON
            instance.json = instance.get_full_dict()
            instance.save(update_fields=["json", "date_modified"])


class Command(BaseCommand):
    """
    Management command used to recover wrongfully deleted
    attachments.
    """

    help = "Restore wrongly deleted attachments"

    def add_arguments(self, parser):
        parser.add_argument("-f", "--form", dest="form_id", type=int)
        parser.add_argument(
            "-n",
            "--name",
            dest="name",
            help="Only recover attachments with this file name, e.g. audit.csv",
        )

    def handle(self, *args, **options):
        form_id = options.get("form_id")
        recover_deleted_attachments(form_id, self.stdout, name=options.get("name"))
