"""
Module containing the tests for the recover_deleted_attachments
management command
"""

from io import BytesIO, StringIO
from datetime import datetime

from django.conf import settings
from django.core.management import call_command
from django.utils import timezone

from onadata.apps.main.tests.test_base import TestBase
from onadata.apps.logger.import_tools import django_file
from onadata.apps.logger.models import Attachment
from onadata.apps.logger.management.commands.recover_deleted_attachments import (
    recover_deleted_attachments,
)
from onadata.libs.utils.logger_tools import create_instance


class TestRecoverDeletedAttachments(TestBase):
    """TestRecoverDeletedAttachments Class"""

    # pylint: disable=invalid-name
    def test_recovers_wrongly_deleted_attachments(self):
        """
        Test that the command recovers the correct
        attachment
        """
        md = """
        | survey |       |        |       |
        |        | type  | name   | label |
        |        | file  | file   | File  |
        |        | image | image  | Image |
        """  # pylint: disable=invalid-name
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)

        xml_string = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:UJ5jz4EszdgH8uhy8nss1AsKaqBPO5VN7</instanceID>
            </meta>
            <file>Health_2011_03_13.xml_2011-03-15_20-30-28.xml</file>
            <image>1300221157303.jpg</image>
        </data>
        """
        media_root = (
            f"{settings.PROJECT_ROOT}/apps/logger/tests/Health"
            "_2011_03_13.xml_2011-03-15_20-30-28/"
        )
        image_media = django_file(
            path=f"{media_root}1300221157303.jpg",
            field_name="image",
            content_type="image/jpeg",
        )
        file_media = django_file(
            path=f"{media_root}Health_2011_03_13.xml_2011-03-15_20-30-28.xml",
            field_name="file",
            content_type="text/xml",
        )
        instance = create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[file_media, image_media],
        )
        self.assertEqual(
            instance.attachments.filter(deleted_at__isnull=True).count(), 2
        )
        attachment = instance.attachments.first()

        # Soft delete attachment
        attachment.deleted_at = datetime.now()
        attachment.deleted_by = self.user
        attachment.save()

        self.assertEqual(
            instance.attachments.filter(deleted_at__isnull=True).count(), 1
        )

        # Attempt recovery of attachment
        recover_deleted_attachments(form_id=instance.xform.id)

        self.assertEqual(
            instance.attachments.filter(deleted_at__isnull=True).count(), 2
        )
        attachment.refresh_from_db()
        self.assertIsNone(attachment.deleted_at)
        self.assertIsNone(attachment.deleted_by)

    def _create_submission(self):
        """Creates a submission with a file and an image attachment."""
        md = """
        | survey |       |        |       |
        |        | type  | name   | label |
        |        | file  | file   | File  |
        |        | image | image  | Image |
        """  # pylint: disable=invalid-name
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)
        xml_string = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:UJ5jz4EszdgH8uhy8nss1AsKaqBPO5VN7</instanceID>
            </meta>
            <file>Health_2011_03_13.xml_2011-03-15_20-30-28.xml</file>
            <image>1300221157303.jpg</image>
        </data>
        """
        media_root = (
            f"{settings.PROJECT_ROOT}/apps/logger/tests/Health"
            "_2011_03_13.xml_2011-03-15_20-30-28/"
        )
        image_media = django_file(
            path=f"{media_root}1300221157303.jpg",
            field_name="image",
            content_type="image/jpeg",
        )
        file_media = django_file(
            path=f"{media_root}Health_2011_03_13.xml_2011-03-15_20-30-28.xml",
            field_name="file",
            content_type="text/xml",
        )
        return create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[file_media, image_media],
        )

    def _copy_attachment(self, attachment, deleted_at=None):
        """Creates another copy of an attachment with the same name."""
        copy = Attachment.all_objects.get(pk=attachment.pk)
        copy.pk = None
        copy.deleted_at = deleted_at
        copy.save()
        return copy

    def test_recovers_when_another_attachment_is_duplicated(self):
        """
        A deleted attachment is recovered even when a duplicate of another
        attachment makes the number of attachments look complete
        """
        instance = self._create_submission()
        image = instance.attachments.get(name="1300221157303.jpg")
        image.deleted_at = timezone.now()
        image.save()
        self._copy_attachment(
            instance.attachments.get(
                name="Health_2011_03_13.xml_2011-03-15_20-30-28.xml"
            )
        )

        recover_deleted_attachments(form_id=instance.xform.id)

        image.refresh_from_db()
        self.assertIsNone(image.deleted_at)

    def test_skips_attachment_with_live_copy(self):
        """A deleted copy is not recovered when a live copy has the same name"""
        instance = self._create_submission()
        image = instance.attachments.get(name="1300221157303.jpg")
        old_image = self._copy_attachment(image, deleted_at=timezone.now())
        file = instance.attachments.get(
            name="Health_2011_03_13.xml_2011-03-15_20-30-28.xml"
        )
        file.deleted_at = timezone.now()
        file.save()

        recover_deleted_attachments(form_id=instance.xform.id)

        file.refresh_from_db()
        old_image.refresh_from_db()
        self.assertIsNone(file.deleted_at)
        self.assertIsNotNone(old_image.deleted_at)

    def test_recovers_latest_deleted_copy(self):
        """Only the most recent deleted copy of an attachment is recovered"""
        instance = self._create_submission()
        image = instance.attachments.get(name="1300221157303.jpg")
        image.deleted_at = timezone.now()
        image.save()
        latest_image = self._copy_attachment(image, deleted_at=timezone.now())

        recover_deleted_attachments(form_id=instance.xform.id)

        image.refresh_from_db()
        latest_image.refresh_from_db()
        self.assertIsNotNone(image.deleted_at)
        self.assertIsNone(latest_image.deleted_at)

    def test_recovers_only_named_attachment(self):
        """--name limits recovery to attachments with that name"""
        instance = self._create_submission()
        instance.attachments.update(deleted_at=timezone.now())

        call_command(
            "recover_deleted_attachments",
            "--form",
            str(instance.xform.id),
            "--name",
            "1300221157303.jpg",
            stdout=StringIO(),
        )

        self.assertEqual(
            list(
                instance.attachments.filter(deleted_at__isnull=True).values_list(
                    "name", flat=True
                )
            ),
            ["1300221157303.jpg"],
        )

    def test_recovering_entity_update_submission(self):
        """Recovering an attachment does not re-apply the submission's Entity update"""
        md = """
        | survey  |                                |               |                |                  |
        |         | type                           | name          | label          | save_to          |
        |         | select_one_from_file trees.csv | tree          | Tree           |                  |
        |         | integer                        | circumference | Circumference  | circumference_cm |
        |         | image                          | image         | Image          |                  |
        | settings|                                |               |                |                  |
        |         | form_title                     | form_id       | version        |                  |
        |         | Trees update                   | trees_update  | 2024050801     |                  |
        | entities| list_name                      | entity_id     |                |                  |
        |         | trees                          | ${tree}       |                |                  |
        """  # pylint: disable=invalid-name
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user, id_string="trees_update")
        xml_string = (
            '<data id="trees_update" version="2024050801">'
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<image>1300221157303.jpg</image>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48"'
            ' update="1" baseVersion=""/>'
            "</meta>"
            "</data>"
        )
        image_media = django_file(
            path=(
                f"{settings.PROJECT_ROOT}/apps/logger/tests/Health"
                "_2011_03_13.xml_2011-03-15_20-30-28/1300221157303.jpg"
            ),
            field_name="image",
            content_type="image/jpeg",
        )
        instance = create_instance(
            self.user.username,
            BytesIO(xml_string.encode("utf-8")),
            media_files=[image_media],
        )
        self._simulate_existing_entity()
        instance.attachments.update(deleted_at=timezone.now())

        recover_deleted_attachments(form_id=xform.id)

        self.assertFalse(instance.attachments.filter(deleted_at__isnull=False).exists())
        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 300)
        self.assertEqual(self.entity.history.count(), 0)
