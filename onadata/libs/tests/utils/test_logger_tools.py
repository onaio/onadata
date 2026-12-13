# -*- coding: utf-8 -*-
"""
Test logger_tools utility functions.
"""

import os
import re
from datetime import timedelta
from io import BytesIO
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import InMemoryUploadedFile
from django.http.request import HttpRequest
from django.test import SimpleTestCase
from django.test.utils import override_settings
from django.utils import timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from defusedxml import minidom
from defusedxml.ElementTree import ParseError

from onadata.apps.logger.import_tools import django_file
from onadata.apps.logger.models import Instance, InstanceHistory
from onadata.apps.logger.models.kms import KMSKey
from onadata.apps.logger.models.survey_type import SurveyType
from onadata.apps.logger.models.xform import XForm, XLSFormError
from onadata.apps.logger.models.xform_version import XFormVersion
from onadata.apps.logger.xform_instance_parser import AttachmentNameError
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.kms.tools import clean_public_key, encrypt_xform
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.test_utils.pyxform_test_case import PyxformTestCase
from onadata.libs.utils.common_tags import MEDIA_ALL_RECEIVED, MEDIA_COUNT, TOTAL_MEDIA
from onadata.libs.utils.logger_tools import (
    InstanceEditConflictError,
    create_instance,
    delete_xform_submissions,
    generate_content_disposition_header,
    get_edited_instance,
    get_storages_media_download_url,
    publish_xls_form,
    publish_xml_form,
    response_with_mimetype_and_name,
    safe_create_instance,
    same_public_key,
)
from onadata.libs.utils.user_auth import get_user_default_project


class CreateInstanceTestCase(PyxformTestCase, TestBase):
    """Tests for create_instance() function."""

    # pylint: disable=invalid-name
    def test_generate_content_disposition_header(self):
        """Test generate_content_disposition_header() function."""
        file_name = "export"
        extension = "ext"

        date_pattern = "\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2}"  # noqa
        file_name_pattern = f"{file_name}.{extension}"
        file_name_with_timestamp_pattern = f"{file_name}-{date_pattern}.{extension}"
        return_value_with_no_name = generate_content_disposition_header(None, extension)
        self.assertEqual(return_value_with_no_name, "attachment;")

        return_value_with_name_and_no_show_date = generate_content_disposition_header(
            file_name, extension
        )
        self.assertTrue(
            re.search(
                file_name_with_timestamp_pattern,
                return_value_with_name_and_no_show_date,
            )
        )

        return_value_with_name_and_false_show_date = (
            generate_content_disposition_header(file_name, extension, False)
        )
        self.assertTrue(
            re.search(file_name_pattern, return_value_with_name_and_false_show_date)
        )

    def test_generate_content_disposition_w_non_ascii_name(self):
        """Content disposition header is generated correctly for non-ASCII name."""
        file_name = "exporté"
        extension = "csv"
        return_value = generate_content_disposition_header(
            file_name, extension, show_date=False
        )
        self.assertEqual(
            return_value,
            "attachment; filename=\"download.csv\"; filename*=UTF-8''export%C3%A9.csv",
        )

    def test_attachment_tracking(self):
        """
        Test that when a submission with many attachments is made,
        we keep track of the total number of attachments expected
        and if we have received all of them
        """
        md = """
        | survey |       |        |       |
        |        | type  | name   | label |
        |        | image | image1 | Photo |
        |        | image | image2 | Photo |
        """
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)

        xml_string = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:UJ5jSMAJ1Jz4EszdgHy8n851AsKaqBPO5</instanceID>
            </meta>
            <image1>1300221157303.jpg</image1>
            <image2>1300375832136.jpg</image2>
        </data>
        """
        file_path = (
            f"{settings.PROJECT_ROOT}/apps/logger/tests/Health_2011_03_13."
            "xml_2011-03-15_20-30-28/1300221157303.jpg"
        )
        media_file = django_file(
            path=file_path, field_name="image1", content_type="image/jpeg"
        )
        instance = create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[media_file],
        )
        instance.refresh_from_db()
        self.assertFalse(instance.json[MEDIA_ALL_RECEIVED])
        self.assertEqual(instance.json[TOTAL_MEDIA], 2)
        self.assertEqual(instance.json[MEDIA_COUNT], 1)
        self.assertEqual(instance.json[TOTAL_MEDIA], instance.total_media)
        self.assertEqual(instance.json[MEDIA_COUNT], instance.media_count)
        self.assertEqual(instance.json[MEDIA_ALL_RECEIVED], instance.media_all_received)
        file2_path = (
            f"{settings.PROJECT_ROOT}/apps/logger/tests/"
            "Water_2011_03_17_2011-03-17_16-29-59/1300375832136.jpg"
        )
        media2_file = django_file(
            path=file2_path, field_name="image2", content_type="image/jpeg"
        )
        create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[media2_file],
        )
        instance2 = Instance.objects.get(pk=instance.pk)
        self.assertTrue(instance2.json[MEDIA_ALL_RECEIVED])
        self.assertEqual(instance2.json[TOTAL_MEDIA], 2)
        self.assertEqual(instance2.json[MEDIA_COUNT], 2)
        self.assertEqual(instance2.json[TOTAL_MEDIA], instance2.total_media)
        self.assertEqual(instance2.json[MEDIA_COUNT], instance2.media_count)
        self.assertEqual(
            instance2.json[MEDIA_ALL_RECEIVED], instance2.media_all_received
        )
        media2_file = django_file(
            path=file2_path, field_name="image2", content_type="image/jpeg"
        )
        create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[media2_file],
        )
        instance3 = Instance.objects.get(pk=instance.pk)
        self.assertTrue(instance3.json[MEDIA_ALL_RECEIVED])
        self.assertEqual(instance3.json[TOTAL_MEDIA], 2)
        self.assertEqual(instance3.json[MEDIA_COUNT], 2)
        self.assertEqual(instance3.json[TOTAL_MEDIA], instance2.total_media)
        self.assertEqual(instance3.json[MEDIA_COUNT], instance2.media_count)
        self.assertEqual(
            instance3.json[MEDIA_ALL_RECEIVED], instance3.media_all_received
        )

    def test_attachment_tracking_for_repeats(self):
        """
        Test that when a submission with many attachments is made,
        we keep track of the total number of attachments expected
        and if we have received all of them
        """
        md = """
        | survey |              |        |        |
        |        | type         | name   | label  |
        |        | begin repeat | images | Photos |
        |        | image        | image1 | Photo  |
        |        | end repeat   |        |        |
        """
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)

        xml_string = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:UJ5jz4EszdgH8uhy8nss1AsKaqBPO5VN7</instanceID>
            </meta>
            <images>
                <image1>1300221157303.jpg</image1>
            </images>
            <images>
                <image1>1300375832136.jpg</image1>
            </images>
        </data>
        """
        file_path = (
            f"{settings.PROJECT_ROOT}/apps/logger/tests/Health_2011_03_13."
            "xml_2011-03-15_20-30-28/1300221157303.jpg"
        )
        media_file = django_file(
            path=file_path, field_name="image1", content_type="image/jpeg"
        )
        instance = create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[media_file],
        )
        instance.refresh_from_db()
        self.assertFalse(instance.json[MEDIA_ALL_RECEIVED])
        self.assertEqual(instance.json[TOTAL_MEDIA], 2)
        self.assertEqual(instance.json[MEDIA_COUNT], 1)
        self.assertEqual(instance.json[TOTAL_MEDIA], instance.total_media)
        self.assertEqual(instance.json[MEDIA_COUNT], instance.media_count)
        self.assertEqual(instance.json[MEDIA_ALL_RECEIVED], instance.media_all_received)
        file2_path = (
            f"{settings.PROJECT_ROOT}/apps/logger/tests/"
            "Water_2011_03_17_2011-03-17_16-29-59/1300375832136.jpg"
        )
        media2_file = django_file(
            path=file2_path, field_name="image1", content_type="image/jpeg"
        )
        create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[media2_file],
        )
        instance2 = Instance.objects.get(pk=instance.pk)
        self.assertTrue(instance2.json[MEDIA_ALL_RECEIVED])
        self.assertEqual(instance2.json[TOTAL_MEDIA], 2)
        self.assertEqual(instance2.json[MEDIA_COUNT], 2)
        self.assertEqual(instance2.json[TOTAL_MEDIA], instance2.total_media)
        self.assertEqual(instance2.json[MEDIA_COUNT], instance2.media_count)
        self.assertEqual(
            instance2.json[MEDIA_ALL_RECEIVED], instance2.media_all_received
        )

    def test_attachment_tracking_for_nested_repeats(self):
        """
        Test that when a submission with many attachments is made,
        we keep track of the total number of attachments expected
        and if we have received all of them
        """
        md = """
        | survey |              |        |        |
        |        | type         | name   | label  |
        |        | begin repeat | images | Photos |
        |        | begin repeat | g      | G      |
        |        | image        | image1 | Photo  |
        |        | end repeat   |        |        |
        |        | end repeat   |        |        |
        """
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)

        xml_string = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:UJ5jz4EszdgH8uhy8n851AsKaqBPO5VN7</instanceID>
            </meta>
            <images>
                <g><image1>1300221157303.jpg</image1></g>
            </images>
            <images>
                <g><image1>1300375832136.jpg</image1></g>
            </images>
        </data>
        """
        file_path = (
            f"{settings.PROJECT_ROOT}/apps/logger/tests/Health_2011_03_13."
            "xml_2011-03-15_20-30-28/1300221157303.jpg"
        )
        media_file = django_file(
            path=file_path, field_name="image1", content_type="image/jpeg"
        )
        instance = create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[media_file],
        )
        instance.refresh_from_db()
        self.assertFalse(instance.json[MEDIA_ALL_RECEIVED])
        self.assertEqual(instance.json[TOTAL_MEDIA], 2)
        self.assertEqual(instance.json[MEDIA_COUNT], 1)
        self.assertEqual(instance.json[TOTAL_MEDIA], instance.total_media)
        self.assertEqual(instance.json[MEDIA_COUNT], instance.media_count)
        self.assertEqual(instance.json[MEDIA_ALL_RECEIVED], instance.media_all_received)
        file2_path = (
            f"{settings.PROJECT_ROOT}/apps/logger/tests/"
            "Water_2011_03_17_2011-03-17_16-29-59/1300375832136.jpg"
        )
        media2_file = django_file(
            path=file2_path, field_name="image1", content_type="image/jpeg"
        )
        create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[media2_file],
        )
        instance2 = Instance.objects.get(pk=instance.pk)
        self.assertTrue(instance2.json[MEDIA_ALL_RECEIVED])
        self.assertEqual(instance2.json[TOTAL_MEDIA], 2)
        self.assertEqual(instance2.json[MEDIA_COUNT], 2)
        self.assertEqual(instance2.json[TOTAL_MEDIA], instance2.total_media)
        self.assertEqual(instance2.json[MEDIA_COUNT], instance2.media_count)
        self.assertEqual(
            instance2.json[MEDIA_ALL_RECEIVED], instance2.media_all_received
        )

    def test_replaced_attachments_not_tracked(self):
        """
        Test that when a submission with an attachments is made,
        and later edited, whereby the attachment is replaced,
        the replaced attachment is no longer tracked for that
        submission
        """
        md = """
        | survey |       |        |       |
        |        | type  | name   | label |
        |        | file  | file   | File  |
        |        | image | image  | Image |
        """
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
        instance.refresh_from_db()
        self.assertTrue(instance.json[MEDIA_ALL_RECEIVED])
        self.assertEqual(
            instance.attachments.filter(deleted_at__isnull=True).count(), 2
        )
        self.assertEqual(instance.json[TOTAL_MEDIA], 2)
        self.assertEqual(instance.json[MEDIA_COUNT], 2)
        self.assertEqual(instance.json[TOTAL_MEDIA], instance.total_media)
        self.assertEqual(instance.json[MEDIA_COUNT], instance.media_count)
        self.assertEqual(instance.json[MEDIA_ALL_RECEIVED], instance.media_all_received)
        patch_value = "onadata.apps.logger.models.Instance.get_expected_media"
        with patch(patch_value) as get_expected_media:
            get_expected_media.return_value = ["1300375832136.jpg"]
            updated_xml_string = f"""
            <data id="{xform.id_string}">
                <meta>
                    <instanceID>uuid:UJ5jz4EszdgH8uhy8nss1AsKaqBPO5VN7</instanceID>
                </meta>
                <images>
                    <image1>1300375832136.jpg</image1>
                </images>
            </data>
            """
            file2_path = (
                f"{settings.PROJECT_ROOT}/apps/logger/tests/Water_2011_03_17_2011"
                "-03-17_16-29-59/1300375832136.jpg"
            )
            media2_file = django_file(
                path=file2_path, field_name="image1", content_type="image/jpeg"
            )
            create_instance(
                self.user.username,
                BytesIO(updated_xml_string.strip().encode("utf-8")),
                media_files=[media2_file],
            )

            instance2 = Instance.objects.get(pk=instance.pk)
            self.assertTrue(instance2.json[MEDIA_ALL_RECEIVED])
            # Test that only one attachment is recognised for this submission
            # Since the file is no longer present in the submission
            self.assertEqual(instance2.json[TOTAL_MEDIA], 1)
            self.assertEqual(instance2.json[MEDIA_COUNT], 1)
            self.assertEqual(instance2.json[TOTAL_MEDIA], instance2.total_media)
            self.assertEqual(instance2.json[MEDIA_COUNT], instance2.media_count)
            self.assertEqual(
                instance2.json[MEDIA_ALL_RECEIVED], instance2.media_all_received
            )

    def test_attachment_tracking_duplicate(self):
        """
        Test that duplicate attachments does not affect if all attachments were
        received.
        """
        md = """
        | survey |       |        |       |
        |        | type  | name   | label |
        |        | image | image1 | Photo |
        |        | image | image2 | Photo |
        """
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)

        xml_string = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:UJ5jSMAJ1Jz4EszdgHy8n851AsKaqBPO5</instanceID>
            </meta>
            <image1>1300221157303.jpg</image1>
            <image2>1300375832136.jpg</image2>
        </data>
        """
        file_path = (
            f"{settings.PROJECT_ROOT}/apps/logger/tests/Health_2011_03_13."
            "xml_2011-03-15_20-30-28/1300221157303.jpg"
        )
        media_file = django_file(
            path=file_path, field_name="image1", content_type="image/jpeg"
        )
        instance = create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[media_file],
        )
        instance.refresh_from_db()
        self.assertFalse(instance.json[MEDIA_ALL_RECEIVED])
        self.assertEqual(instance.json[TOTAL_MEDIA], 2)
        self.assertEqual(instance.json[MEDIA_COUNT], 1)
        self.assertEqual(instance.json[TOTAL_MEDIA], instance.total_media)
        self.assertEqual(instance.json[MEDIA_COUNT], instance.media_count)
        self.assertEqual(instance.json[MEDIA_ALL_RECEIVED], instance.media_all_received)
        media2_file = django_file(
            path=file_path, field_name="image1", content_type="image/jpeg"
        )
        create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[media2_file],
        )
        instance2 = Instance.objects.get(pk=instance.pk)
        self.assertFalse(instance2.json[MEDIA_ALL_RECEIVED])
        self.assertEqual(instance2.json[TOTAL_MEDIA], 2)
        self.assertEqual(instance2.json[MEDIA_COUNT], 1)
        self.assertEqual(instance2.json[TOTAL_MEDIA], instance2.total_media)
        self.assertEqual(instance2.json[MEDIA_COUNT], instance2.media_count)
        self.assertEqual(
            instance2.json[MEDIA_ALL_RECEIVED], instance2.media_all_received
        )

    def test_attachment_tracking_not_in_submission(self):
        """
        Test attachment not in submission is not saved.
        """
        md = """
        | survey |       |        |       |
        |        | type  | name   | label |
        |        | image | image1 | Photo |
        |        | image | image2 | Photo |
        """
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)

        xml_string = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:UJ5jSMAJ1Jz4EszdgHy8n851AsKaqBPO5</instanceID>
            </meta>
            <image1>1300221157303.jpg</image1>
            <image2>1300375832136.jpg</image2>
        </data>
        """
        file_path = (
            f"{settings.PROJECT_ROOT}/apps/logger/tests/Health_2011_03_13."
            "xml_2011-03-15_20-30-28/1300221157303.jpg"
        )
        file2_path = (
            f"{settings.PROJECT_ROOT}/libs/tests/utils/fixtures/"
            "tutorial/instances/uuid1/1442323232322.jpg"
        )
        media_file = django_file(
            path=file_path, field_name="image1", content_type="image/jpeg"
        )
        media2_file = django_file(
            path=file2_path, field_name="image1", content_type="image/jpeg"
        )
        instance = create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[media_file, media2_file],
        )
        instance.refresh_from_db()
        self.assertFalse(instance.json[MEDIA_ALL_RECEIVED])
        self.assertEqual(instance.json[TOTAL_MEDIA], 2)
        self.assertEqual(instance.json[MEDIA_COUNT], 1)
        self.assertEqual(instance.json[TOTAL_MEDIA], instance.total_media)
        self.assertEqual(instance.json[MEDIA_COUNT], instance.media_count)
        self.assertEqual(instance.json[MEDIA_ALL_RECEIVED], instance.media_all_received)

    def test_audit_log_saved(self):
        """Audit log sent with a submission is kept as an attachment."""
        md = """
        | survey |       |       |       |
        |        | type  | name  | label |
        |        | audit | audit |       |
        |        | text  | name  | Name  |
        """
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)
        xml_string = f"""
        <data id="{xform.id_string}">
            <name>Bob</name>
            <meta>
                <audit>audit.csv</audit>
                <instanceID>uuid:8f0a4f1c-2a65-4b5e-9a3d-6f1d2c7b9e10</instanceID>
            </meta>
        </data>
        """
        content = b"event,node,start,end\nform start,,1700000000000,\n"
        audit_file = InMemoryUploadedFile(
            BytesIO(content),
            field_name="audit.csv",
            name="audit.csv",
            content_type="text/csv",
            size=len(content),
            charset=None,
        )

        instance = create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[audit_file],
        )

        instance.refresh_from_db()
        self.assertEqual(
            list(
                instance.attachments.filter(deleted_at__isnull=True).values_list(
                    "name", flat=True
                )
            ),
            ["audit.csv"],
        )
        self.assertEqual(instance.json[TOTAL_MEDIA], 1)
        self.assertEqual(instance.json[MEDIA_COUNT], 1)
        self.assertTrue(instance.json[MEDIA_ALL_RECEIVED])

    def test_check_encryption_status(self):
        """
        Test that the encryption status of a submission is checked and
        unencrypted submissions are rejected when made to encrypted forms.
        """
        form_path = (
            f"{settings.PROJECT_ROOT}/libs/tests/"
            "fixtures/tutorial/tutorial_encrypted.xlsx"
        )
        self._publish_xls_file_and_set_xform(form_path)
        instance_xml = f"""
        <data xmlns:jr="http://openrosa.org/javarosa"
            xmlns:orx="http://openrosa.org/xforms" id="{self.xform.id_string}" version="{self.xform.version}">
            <name>Bob</name>
            <age>20</age>
            <picture/>
            <has_children>0</has_children>
            <gps/>
            <web_browsers>firefox chrome safari</web_browsers>
            <meta>
                <instanceID>uuid:332f956b-b923-4f88-899d-849485ae66d0</instanceID>
            </meta>
        </data>
        """  # noqa
        req = HttpRequest()
        req.user = self.user
        ret = safe_create_instance(
            self.user.username,
            BytesIO(instance_xml.strip().encode("utf-8")),
            [],
            None,
            req,
        )
        response = ret[0]
        expected_error = "Unencrypted submissions are not allowed for encrypted forms."
        self.assertIsNone(ret[1])
        self.assertEqual(response.status_code, 400)
        self.assertIn(expected_error, str(response.content))

        # Test incorrectly formatted encrypted submission is rejected
        instance_xml = f"""
        <data id="{self.xform.id_string}" version="{self.xform.version}" encrypted="yes"
            xmlns="http://www.opendatakit.org/xforms/encrypted">
            <orx:meta xmlns:orx="http://openrosa.org/xforms">
                <orx:instanceID>uuid:6850c987-fcd6-4469-a843-7ce200af00e2</orx:instanceID>
            </orx:meta>\n<encryptedXmlFile>submission.xml.enc</encryptedXmlFile>
            <base64EncryptedElementSignature>PfYw8EIFutyhT03rdOf6rT/1FuETsOHbcnIOJdB9qBre7BWGu0k4fRUpv3QdyTil9wCez64MyOXbsHzFyTcazAkBmBPKuqiK7k3dws57rRuJEpmLjOtniQoAuTaXnAlTwp2x6KEvLt9Kqfa8kD8cFvwsRBs8rvkolAl33UAuNjzO7j9h0N94R9syqc6jNR5gGGaG74KlhYvAZnekoPXGb3MjZMDqjCSnYdiPz8iVOUsPBvuitzYIqGdfe1sW8EkQBOp0ACsD31EQ03iWyb8Mg5JSTCdz7T+qdtd0R65EjQ4ZTpDv72/owocteXVV6dCKi564YFXbiwpdkzf80B+QoQ==</base64EncryptedElementSignature>
        </data>
        """  # noqa
        ret = safe_create_instance(
            self.user.username,
            BytesIO(instance_xml.strip().encode("utf-8")),
            [],
            None,
            req,
        )
        response = ret[0]
        expected_error = "Encrypted submission incorrectly formatted."
        self.assertIsNone(ret[1])
        self.assertEqual(response.status_code, 400)
        self.assertIn(expected_error, str(response.content))

    def test_attachment_file_name_validation(self):
        """
        Test that a clear exception is raised when an attachement
        is received whose file name exceeds 100 chars
        """
        md = """
        | survey |       |        |       |
        |        | type  | name   | label |
        |        | image | image1 | Photo |
        |        | image | image2 | Photo |
        """
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)

        xml_string = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:UJ5jSMAJ1Jz4EszdgHy8n851AsKaqBPO5</instanceID>
            </meta>
            <image1>1300221157303.jpg</image1>
            <image2>1300375832136.jpg</image2>
        </data>
        """
        file_path = (
            f"{settings.PROJECT_ROOT}/apps/logger/tests/Health_2011_03_13."
            "xml_2011-03-15_20-30-28/1300221157303.jpg"
        )
        with open(file_path, "rb") as f:
            media_file = InMemoryUploadedFile(
                file=f,
                field_name="image1",
                name=(
                    f"{f.name}test_file_name_test_file_name_test_file_name_"
                    "test_file_name_test_file_name_test_file_name"
                ),
                content_type="image/jpeg",
                size=os.path.getsize(file_path),
                charset=None,
            )
            with self.assertRaises(AttachmentNameError):
                create_instance(
                    self.user.username,
                    BytesIO(xml_string.strip().encode("utf-8")),
                    media_files=[media_file],
                )

    def test_handle_parse_error(self):
        """
        Test that an invalid XML results is handled
        """
        self._create_user_and_login()

        xml_string = """
        <data id="id_string">
            <meta>
                <instanceID>uuid:368f423e-6350-43b2-b061-7baae01aacdb
        """

        req = HttpRequest()
        req.user = self.user
        with patch(
            "onadata.libs.utils.logger_tools.create_instance"
        ) as create_instance_mock:
            create_instance_mock.side_effect = [ParseError]
            ret = safe_create_instance(
                self.user.username,
                BytesIO(xml_string.strip().encode("utf-8")),
                [],
                None,
                req,
            )
            self.assertContains(ret[0].content.decode(), "Improperly formatted XML.")

    @patch("onadata.libs.utils.logger_tools.save_attachments")
    def test_media_all_received_false_by_default(self, mock_save_attachments):
        """Media all received is False by default"""
        md = """
        | survey |      |      |       |
        |        | type | name | label |
        |        | text | name | Name  |
        """
        xform = self._publish_markdown(md, self.user)
        xml_string = f"""
        <data id="{xform.id_string}" version="2025121501">
            <meta>
                <instanceID>uuid:81e421f0-220a-4051-998f-058a6926d60f</instanceID>
            </meta>
            <name>Test Name</name>
        </data>
        """
        req = HttpRequest()
        req.user = self.user
        instance = create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[],
            request=req,
        )
        self.assertEqual(instance.media_all_received, False)

    @override_settings(INSTANCE_EDIT_CONFLICT_RESOLUTION="reject")
    def test_edit_conflict_resolution_reject(self):
        """A conflict edit is rejected when the resolution strategy is set to reject"""
        md = """
        | survey |      |      |       |
        |        | type | name | label |
        |        | text | name | Name  |
        """
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)
        old_uuid = "d37ba258-ca63-4773-9535-37c1e7198516"
        latest_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:f793c627-ce05-4225-8426-b59b86416754</instanceID>
                <deprecatedID>uuid:{old_uuid}</deprecatedID>
            </meta>
            <name>Test Name 2</name>
        </data>
        """.strip()
        instance = Instance.objects.create(
            xform=xform,
            xml=latest_xml,
            survey_type=SurveyType.objects.create(slug="slug-foo"),
        )

        # Simulate a previous successful edit
        old_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:{old_uuid}</instanceID>
            </meta>
            <name>Test Name</name>
        </data>
        """.strip()
        InstanceHistory.objects.create(
            xform_instance=instance,
            uuid=old_uuid,
            user=self.user,
            xml=old_xml,
        )

        # Now edit Instance with the same old uuid
        conflict_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:5feeba39-d3fc-422a-89a9-ecdbe6c0835d</instanceID>
                <deprecatedID>uuid:{old_uuid}</deprecatedID>
            </meta>
            <name>Test Name 3</name>
        </data>
        """.strip()
        request = HttpRequest()
        request.user = self.user

        with self.assertRaises(InstanceEditConflictError):
            create_instance(
                self.user.username,
                BytesIO(conflict_xml.strip().encode("utf-8")),
                [],
                request=request,
            )

        # No changes should be made to the instance
        instance.refresh_from_db()
        self.assertEqual(instance.xml, latest_xml)
        self.assertEqual(instance.uuid, "f793c627-ce05-4225-8426-b59b86416754")

    @override_settings(INSTANCE_EDIT_CONFLICT_RESOLUTION="last_write_wins")
    def test_edit_conflict_resolution_last_write_wins(self):
        """An edit conflict is resolved by editing if the strategy is last write wins"""
        md = """
        | survey |      |      |       |
        |        | type | name | label |
        |        | text | name | Name  |
        """
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)
        old_uuid = "d37ba258-ca63-4773-9535-37c1e7198516"
        latest_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:f793c627-ce05-4225-8426-b59b86416754</instanceID>
                <deprecatedID>uuid:{old_uuid}</deprecatedID>
            </meta>
            <name>Test Name 2</name>
        </data>
        """.strip()
        instance = Instance.objects.create(
            xform=xform,
            xml=latest_xml,
            survey_type=SurveyType.objects.create(slug="slug-foo"),
        )

        # Simulate a previous successful edit
        old_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:{old_uuid}</instanceID>
            </meta>
            <name>Test Name</name>
        </data>
        """.strip()
        InstanceHistory.objects.create(
            xform_instance=instance,
            uuid=old_uuid,
            user=self.user,
            xml=old_xml,
        )

        # Now edit Instance with the same old uuid
        conflict_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:5feeba39-d3fc-422a-89a9-ecdbe6c0835d</instanceID>
                <deprecatedID>uuid:{old_uuid}</deprecatedID>
            </meta>
            <name>Test Name 3</name>
        </data>
        """.strip()
        request = HttpRequest()
        request.user = self.user

        create_instance(
            self.user.username,
            BytesIO(conflict_xml.strip().encode("utf-8")),
            [],
            request=request,
        )
        instance.refresh_from_db()

        self.assertEqual(instance.xml, conflict_xml)
        self.assertEqual(instance.uuid, "5feeba39-d3fc-422a-89a9-ecdbe6c0835d")

    @override_settings(INSTANCE_EDIT_CONFLICT_RESOLUTION="unknown")
    def test_edit_conflict_resolution_unknown(self):
        """An edit conflict raises an error if the strategy is unknown"""
        md = """
        | survey |      |      |       |
        |        | type | name | label |
        |        | text | name | Name  |
        """
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)
        old_uuid = "d37ba258-ca63-4773-9535-37c1e7198516"
        latest_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:f793c627-ce05-4225-8426-b59b86416754</instanceID>
                <deprecatedID>uuid:{old_uuid}</deprecatedID>
            </meta>
            <name>Test Name 2</name>
        </data>
        """.strip()
        instance = Instance.objects.create(
            xform=xform,
            xml=latest_xml,
            survey_type=SurveyType.objects.create(slug="slug-foo"),
        )

        # Simulate a previous successful edit
        old_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:{old_uuid}</instanceID>
            </meta>
            <name>Test Name</name>
        </data>
        """.strip()
        InstanceHistory.objects.create(
            xform_instance=instance,
            uuid=old_uuid,
            user=self.user,
            xml=old_xml,
        )

        # Now edit Instance with the same old uuid
        conflict_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:5feeba39-d3fc-422a-89a9-ecdbe6c0835d</instanceID>
                <deprecatedID>uuid:{old_uuid}</deprecatedID>
            </meta>
            <name>Test Name 3</name>
        </data>
        """.strip()
        request = HttpRequest()
        request.user = self.user

        with self.assertRaises(ValueError):
            create_instance(
                self.user.username,
                BytesIO(conflict_xml.strip().encode("utf-8")),
                [],
                request=request,
            )

        # No changes should be made to the instance
        instance.refresh_from_db()
        self.assertEqual(instance.xml, latest_xml)
        self.assertEqual(instance.uuid, "f793c627-ce05-4225-8426-b59b86416754")

    def test_default_edit_conflict_resolution(self):
        """The default edit conflict resolution is reject"""
        md = """
        | survey |      |      |       |
        |        | type | name | label |
        |        | text | name | Name  |
        """
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)
        old_uuid = "d37ba258-ca63-4773-9535-37c1e7198516"
        latest_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:f793c627-ce05-4225-8426-b59b86416754</instanceID>
                <deprecatedID>uuid:{old_uuid}</deprecatedID>
            </meta>
            <name>Test Name 2</name>
        </data>
        """.strip()
        instance = Instance.objects.create(
            xform=xform,
            xml=latest_xml,
            survey_type=SurveyType.objects.create(slug="slug-foo"),
        )

        # Simulate a previous successful edit
        old_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:{old_uuid}</instanceID>
            </meta>
            <name>Test Name</name>
        </data>
        """.strip()
        InstanceHistory.objects.create(
            xform_instance=instance,
            uuid=old_uuid,
            user=self.user,
            xml=old_xml,
        )

        # Now edit Instance with the same old uuid
        conflict_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:5feeba39-d3fc-422a-89a9-ecdbe6c0835d</instanceID>
                <deprecatedID>uuid:{old_uuid}</deprecatedID>
            </meta>
            <name>Test Name 3</name>
        </data>
        """.strip()
        request = HttpRequest()
        request.user = self.user

        with self.assertRaises(InstanceEditConflictError):
            create_instance(
                self.user.username,
                BytesIO(conflict_xml.strip().encode("utf-8")),
                [],
                request=request,
            )

        # No changes should be made to the instance
        instance.refresh_from_db()
        self.assertEqual(instance.xml, latest_xml)
        self.assertEqual(instance.uuid, "f793c627-ce05-4225-8426-b59b86416754")


class SafeCreateInstanceTestCase(PyxformTestCase, TestBase):
    """Tests for safe_create_instance() function."""

    @override_settings(INSTANCE_EDIT_CONFLICT_RESOLUTION="reject")
    def test_edit_conflict_reject(self):
        """An edit conflict is rejected when the strategy is set to reject"""
        md = """
        | survey |      |      |       |
        |        | type | name | label |
        |        | text | name | Name  |
        """
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)
        old_uuid = "d37ba258-ca63-4773-9535-37c1e7198516"
        latest_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:f793c627-ce05-4225-8426-b59b86416754</instanceID>
                <deprecatedID>uuid:{old_uuid}</deprecatedID>
            </meta>
            <name>Test Name 2</name>
        </data>
        """.strip()
        instance = Instance.objects.create(
            xform=xform,
            xml=latest_xml,
            survey_type=SurveyType.objects.create(slug="slug-foo"),
        )

        # Simulate a previous successful edit
        old_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:{old_uuid}</instanceID>
            </meta>
            <name>Test Name</name>
        </data>
        """.strip()
        InstanceHistory.objects.create(
            xform_instance=instance,
            uuid=old_uuid,
            user=self.user,
            xml=old_xml,
        )

        # Now edit Instance with the same old uuid
        conflict_xml = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:5feeba39-d3fc-422a-89a9-ecdbe6c0835d</instanceID>
                <deprecatedID>uuid:{old_uuid}</deprecatedID>
            </meta>
            <name>Test Name 3</name>
        </data>
        """.strip()
        request = HttpRequest()
        request.user = self.user

        error, instance = safe_create_instance(
            self.user.username,
            BytesIO(conflict_xml.strip().encode("utf-8")),
            [],
            None,
            request=request,
        )

        self.assertIsNone(instance)
        self.assertEqual(error.status_code, 409)
        self.assertIn(
            "Submission has been modified since it was last fetched.",
            str(error.content),
        )


class GetEditedInstanceTestCase(TestBase):
    """Tests for get_edited_instance"""

    old_uuid = "d37ba258-ca63-4773-9535-37c1e7198516"
    new_uuid = "5feeba39-d3fc-422a-89a9-ecdbe6c0835d"
    latest_uuid = "f793c627-ce05-4225-8426-b59b86416754"

    def setUp(self):
        super().setUp()
        self._create_user_and_login()
        md = """
        | survey |      |      |       |
        |        | type | name | label |
        |        | text | name | Name  |
        """
        self.xform = self._publish_markdown(md, self.user)

    def _create_instance(self, uuid, xform=None):
        xform = xform or self.xform
        xml = (
            f'<data id="{xform.id_string}"><meta>'
            f"<instanceID>uuid:{uuid}</instanceID></meta></data>"
        )

        return Instance.objects.create(
            xform=xform,
            xml=xml,
            survey_type=SurveyType.objects.get_or_create(slug="slug-foo")[0],
        )

    def _edit_instance(self, instance, uuid):
        """Simulate an edit of ``instance`` to ``uuid``"""
        InstanceHistory.objects.create(
            xform_instance=instance, uuid=instance.uuid, xml=instance.xml
        )
        instance.xml = instance.xml.replace(instance.uuid, uuid)
        instance.uuid = uuid
        instance.save()

    def test_submission_to_edit(self):
        """The submission with the replaced uuid is returned"""
        instance = self._create_instance(self.old_uuid)

        self.assertEqual(
            get_edited_instance(self.xform.pk, self.old_uuid, self.new_uuid),
            (instance, False),
        )

    def test_no_submission(self):
        """None is returned when no submission ever had the replaced uuid"""
        self._create_instance(self.latest_uuid)

        self.assertEqual(
            get_edited_instance(self.xform.pk, self.old_uuid, self.new_uuid),
            (None, False),
        )

    def test_submission_of_another_form(self):
        """A submission of another form is not returned"""
        md = """
        | survey |      |      |       |
        |        | type | name | label |
        |        | text | city | City  |
        """
        other_xform = self._publish_markdown(md, self.user, id_string="other")
        self._create_instance(self.old_uuid, xform=other_xform)

        self.assertEqual(
            get_edited_instance(self.xform.pk, self.old_uuid, self.new_uuid),
            (None, False),
        )

    def test_edit_applied(self):
        """The submission is returned as applied when the edit was saved"""
        instance = self._create_instance(self.old_uuid)
        self._edit_instance(instance, self.new_uuid)

        self.assertEqual(
            get_edited_instance(self.xform.pk, self.old_uuid, self.new_uuid),
            (instance, True),
        )

    def test_edit_applied_and_edited_since(self):
        """The submission is returned as applied when the edit was superseded"""
        instance = self._create_instance(self.old_uuid)
        self._edit_instance(instance, self.new_uuid)
        self._edit_instance(instance, self.latest_uuid)

        self.assertEqual(
            get_edited_instance(self.xform.pk, self.old_uuid, self.new_uuid),
            (instance, True),
        )

    @override_settings(INSTANCE_EDIT_CONFLICT_RESOLUTION="reject")
    def test_edit_conflict_reject(self):
        """An edit of a submission edited since is rejected"""
        instance = self._create_instance(self.old_uuid)
        self._edit_instance(instance, self.latest_uuid)

        with self.assertRaises(InstanceEditConflictError):
            get_edited_instance(self.xform.pk, self.old_uuid, self.new_uuid)

    @override_settings(INSTANCE_EDIT_CONFLICT_RESOLUTION="last_write_wins")
    def test_edit_conflict_last_write_wins(self):
        """The submission edited since is returned if the last write wins"""
        instance = self._create_instance(self.old_uuid)
        self._edit_instance(instance, self.latest_uuid)

        self.assertEqual(
            get_edited_instance(self.xform.pk, self.old_uuid, self.new_uuid),
            (instance, False),
        )

    @override_settings(INSTANCE_EDIT_CONFLICT_RESOLUTION="unknown")
    def test_edit_conflict_unknown_resolution(self):
        """An unknown conflict resolution setting raises an error"""
        instance = self._create_instance(self.old_uuid)
        self._edit_instance(instance, self.latest_uuid)

        with self.assertRaises(ValueError):
            get_edited_instance(self.xform.pk, self.old_uuid, self.new_uuid)


class DeleteXFormSubmissionsTestCase(TestBase):
    """Tests for method `delete_xform_submissions`"""

    def setUp(self):
        super().setUp()

        self._publish_transportation_form()
        self._make_submissions()
        # Ordered so the two reads of instances[0] in a test agree. Not list():
        # it must stay unevaluated until the tests below read it, after mutating.
        self.instances = self.xform.instances.order_by("pk")

    def test_soft_delete_all(self):
        """All submissions are soft deleted"""
        delete_xform_submissions(self.xform, self.user)

        self.assertEqual(Instance.objects.filter(deleted_at__isnull=False).count(), 4)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.num_of_submissions, 0)

    @override_settings(ENABLE_SUBMISSION_PERMANENT_DELETE=True)
    def test_hard_delete_all(self):
        """All submissions are hard deleted"""
        delete_xform_submissions(self.xform, self.user, soft_delete=False)

        self.assertEqual(Instance.objects.count(), 0)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.num_of_submissions, 0)

    def test_soft_delete_subset(self):
        """Subset of submissions are soft deleted"""
        delete_xform_submissions(
            self.xform, self.user, instance_ids=[self.instances[0].pk]
        )

        self.assertEqual(Instance.objects.filter(deleted_at__isnull=False).count(), 1)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.num_of_submissions, 3)

    @override_settings(ENABLE_SUBMISSION_PERMANENT_DELETE=True)
    def test_hard_delete_subset(self):
        """Subset of submissions are hard deleted"""
        delete_xform_submissions(
            self.xform,
            self.user,
            instance_ids=[self.instances[0].pk],
            soft_delete=False,
        )

        self.assertEqual(Instance.objects.count(), 3)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.num_of_submissions, 3)

    def _assert_replica_still_has_four_submissions(self):
        self.assertEqual(
            Instance.objects.filter(xform=self.xform, deleted_at__isnull=True).count(),
            4,
        )

    def test_soft_delete_subset_with_lagging_replica(self):
        """The count drops when the replica hasn't replayed the delete"""
        instance_id = self.instances[0].pk
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.num_of_submissions, 4)

        with lagging_replica():
            delete_xform_submissions(self.xform, self.user, instance_ids=[instance_id])
            self._assert_replica_still_has_four_submissions()

        self.xform.refresh_from_db()
        self.assertEqual(self.xform.num_of_submissions, 3)

    def test_soft_delete_all_with_lagging_replica(self):
        """The count stays at 0 when the replica hasn't replayed the delete"""
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.num_of_submissions, 4)

        with lagging_replica():
            delete_xform_submissions(self.xform, self.user)
            self._assert_replica_still_has_four_submissions()

        self.xform.refresh_from_db()
        self.assertEqual(self.xform.num_of_submissions, 0)

    def test_sets_deleted_at(self):
        """deleted_at is set to the current time"""
        mocked_now = timezone.now()

        with patch("django.utils.timezone.now", Mock(return_value=mocked_now)):
            delete_xform_submissions(self.xform, self.user)

        self.assertTrue(
            all(instance.deleted_at == mocked_now for instance in self.instances)
        )

    def test_sets_date_modified(self):
        """date_modified is set to the current time"""
        mocked_now = timezone.now()

        with patch("django.utils.timezone.now", Mock(return_value=mocked_now)):
            delete_xform_submissions(self.xform, self.user)

        self.assertTrue(
            all(instance.date_modified == mocked_now for instance in self.instances)
        )

    def test_sets_deleted_by(self):
        """Deleted_by is set to the user who initiated the deletion"""
        delete_xform_submissions(self.xform, self.user)

        self.assertTrue(
            all(instance.deleted_by == self.user for instance in self.instances)
        )

    def test_project_date_modified_updated(self):
        """Project date_modified is updated to the current time"""
        mocked_now = timezone.now()

        with patch("django.utils.timezone.now", Mock(return_value=mocked_now)):
            delete_xform_submissions(self.xform, self.user)

        self.project.refresh_from_db()
        self.assertEqual(self.project.date_modified, mocked_now)

    @patch("onadata.libs.utils.logger_tools.send_message")
    def test_action_recorded(self, mock_send_message):
        """Action is recorded in the audit log"""
        delete_xform_submissions(self.xform, self.user, [self.instances[0].pk])

        mock_send_message.assert_called_once_with(
            instance_id=[self.instances[0].pk],
            target_id=self.xform.id,
            target_type="xform",
            user=self.user,
            message_verb="submission_deleted",
        )

    @patch("onadata.libs.utils.logger_tools.send_message")
    def test_send_message_includes_status_description(self, mock_send_message):
        """Test that send_message is called with message_description parameter"""
        md = """
        | survey |      |      |       |
        |        | type | name | label |
        |        | text | name | Name  |
        """
        self._create_user_and_login()
        xform = self._publish_markdown(md, self.user)

        xml_string = f"""
        <data id="{xform.id_string}">
            <meta>
                <instanceID>uuid:test123456789</instanceID>
            </meta>
            <name>Test Name</name>
        </data>
        """

        from io import BytesIO

        request = HttpRequest()
        request.user = self.user
        instance = create_instance(
            self.user.username,
            BytesIO(xml_string.strip().encode("utf-8")),
            media_files=[],
            request=request,
        )

        # Verify send_message was called with message_description
        mock_send_message.assert_called_once()
        call_kwargs = mock_send_message.call_args.kwargs
        self.assertEqual(call_kwargs["instance_id"], instance.id)
        self.assertEqual(call_kwargs["target_id"], instance.xform.id)
        self.assertEqual(call_kwargs["target_type"], "xform")
        self.assertEqual(call_kwargs["user"], self.user)
        self.assertEqual(call_kwargs["message_verb"], "submission_created")
        self.assertEqual(call_kwargs["message_description"], "submitted_via_web")

    def test_hard_delete_enabled(self):
        """Hard delete should be enabled for hard delete to be successful"""
        with self.assertRaises(PermissionDenied):
            delete_xform_submissions(self.xform, self.user, soft_delete=False)

    def test_cache_deleted(self):
        """Cache tracking submissions being deleted is cleared"""
        cache.set(f"xfm-submissions-deleting-{self.xform.id}", [self.instances[0].pk])
        delete_xform_submissions(self.xform, self.user)

        self.assertIsNone(cache.get(f"xfm-submissions-deleting-{self.xform.id}"))

    def test_decrypted_submission_count_updated(self):
        """Decrypted submission count is updated"""
        self.xform.is_managed = True
        self.xform.num_of_decrypted_submissions = 4
        self.xform.save(update_fields=["num_of_decrypted_submissions", "is_managed"])
        self.xform.refresh_from_db()

        self.assertEqual(self.xform.num_of_decrypted_submissions, 4)

        delete_xform_submissions(
            self.xform, self.user, instance_ids=[self.instances[0].pk]
        )

        self.xform.refresh_from_db()
        self.assertEqual(self.xform.num_of_decrypted_submissions, 3)


class ResponseWithMimetypeAndNameTestCase(TestBase):
    """Tests for method `response_with_mimetype_and_name`"""

    @patch("onadata.libs.utils.logger_tools.get_storages_media_download_url")
    def test_signed_url_full_mime_type(self, mock_download_url):
        """Signed url is generated for full mime type"""
        mock_download_url.return_value = "https://test.com/test.csv"
        response = response_with_mimetype_and_name(
            "text/csv",
            "test",
            extension="csv",
            file_path="test.csv",
            full_mime=True,
            show_date=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        mock_download_url.assert_called_once_with(
            "test.csv",
            "attachment; filename=\"download.csv\"; filename*=UTF-8''test.csv",
            "text/csv",
            3600,
        )

    @patch("onadata.libs.utils.logger_tools.get_storages_media_download_url")
    def test_signed_url_no_full_mime(self, mock_download_url):
        """Signed url is generated for no full mime type"""
        mock_download_url.return_value = "https://test.com/test.csv"
        response = response_with_mimetype_and_name(
            "csv",
            "test",
            extension="csv",
            file_path="test.csv",
            full_mime=False,
            show_date=False,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        mock_download_url.assert_called_once_with(
            "test.csv",
            "attachment; filename=\"download.csv\"; filename*=UTF-8''test.csv",
            "application/csv",
            3600,
        )


class GetStoragesMediaDownloadUrlTestCase(TestBase):
    """Tests for method `get_storages_media_download_url`"""

    @override_settings(
        STORAGES={
            "default": {
                "BACKEND": "storages.backends.s3boto3.S3Boto3Storage",
                "OPTIONS": {
                    "access_key": "options-access-key",
                    "secret_key": "options-secret-key",
                    "security_token": "options-session-token",
                    "bucket_name": "options-bucket",
                    "endpoint_url": "https://s3.example.test",
                    "region_name": "eu-west-1",
                    "signature_version": "s3v4",
                },
            }
        },
    )
    @patch("storages.backends.s3boto3.S3Boto3Storage.url", autospec=True)
    def test_s3_url(self, mock_storage_url):
        """S3 signing uses the configured backend instance and its options."""
        mock_storage_url.return_value = "https://test.com/test.csv"

        url = get_storages_media_download_url(
            "test.csv", 'attachment; filename="test.csv"', "text/csv", 3600
        )

        self.assertEqual(url, "https://test.com/test.csv")
        storage = mock_storage_url.call_args.args[0]
        self.assertEqual(storage.access_key, "options-access-key")
        self.assertEqual(storage.secret_key, "options-secret-key")
        self.assertEqual(storage.security_token, "options-session-token")
        self.assertEqual(storage.bucket_name, "options-bucket")
        self.assertEqual(storage.endpoint_url, "https://s3.example.test")
        self.assertEqual(storage.region_name, "eu-west-1")
        self.assertEqual(storage.signature_version, "s3v4")
        mock_storage_url.assert_called_once_with(
            storage,
            "test.csv",
            parameters={
                "ResponseContentDisposition": 'attachment; filename="test.csv"',
                "ResponseContentType": "text/csv",
            },
            expire=3600,
        )

        with patch.object(storage, "querystring_auth", False):
            mock_storage_url.reset_mock()
            self.assertIsNone(
                get_storages_media_download_url(
                    "test.csv.gz",
                    'attachment; filename="test.csv"',
                    require_signed=True,
                )
            )
            mock_storage_url.assert_not_called()

        # Content type is application/octet-stream if not provided
        mock_storage_url.reset_mock()
        url = get_storages_media_download_url(
            "test.csv", 'attachment; filename="test.csv"', expires_in=3600
        )
        self.assertEqual(url, "https://test.com/test.csv")
        mock_storage_url.assert_called_once_with(
            storage,
            "test.csv",
            parameters={
                "ResponseContentDisposition": 'attachment; filename="test.csv"',
                "ResponseContentType": "application/octet-stream",
            },
            expire=3600,
        )

    @override_settings(
        STORAGES={
            "default": {
                "BACKEND": "storages.backends.azure_storage.AzureStorage",
                "OPTIONS": {
                    "account_name": "options-account",
                    "account_key": "options-key",
                    "azure_container": "options-container",
                    "endpoint_suffix": "blob.example.test",
                },
            }
        },
    )
    @patch("storages.backends.azure_storage.AzureStorage.url", autospec=True)
    def test_azure_url(self, mock_storage_url):
        """Azure signing uses the configured backend instance and its options."""
        mock_storage_url.return_value = "https://test.com/test.csv?sas-token"

        url = get_storages_media_download_url(
            "test.csv", 'attachment; filename="test.csv"', "text/csv", 3600
        )

        self.assertEqual(url, "https://test.com/test.csv?sas-token")
        storage = mock_storage_url.call_args.args[0]
        self.assertEqual(storage.account_name, "options-account")
        self.assertEqual(storage.account_key, "options-key")
        self.assertEqual(storage.azure_container, "options-container")
        self.assertEqual(storage.endpoint_suffix, "blob.example.test")
        mock_storage_url.assert_called_once_with(
            storage,
            "test.csv",
            parameters={
                "content_disposition": 'attachment; filename="test.csv"',
                "content_type": "text/csv",
            },
            expire=3600,
        )

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"}
        },
    )
    def test_local_storage_returns_none(self):
        """Unsupported storage backends do not generate a signed URL."""
        url = get_storages_media_download_url(
            "test.csv", 'attachment; filename="test.csv"', "text/csv", 3600
        )
        self.assertIsNone(url)


class ResponseNosniffHeaderTestCase(TestBase):
    """Confirm download helpers set X-Content-Type-Options: nosniff."""

    def test_local_filesystem_path_sets_nosniff(self):
        """Local filesystem download response includes the nosniff header."""
        fixture_path = os.path.join(
            settings.PROJECT_ROOT,
            "apps",
            "main",
            "tests",
            "fixtures",
            "transportation",
            "screenshot.png",
        )

        response = response_with_mimetype_and_name(
            "image/png",
            "screenshot",
            extension="png",
            file_path=fixture_path,
            use_local_filesystem=True,
            full_mime=True,
            show_date=False,
        )

        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertIn("attachment", response["Content-Disposition"])

    def test_no_file_path_response_sets_nosniff(self):
        """Empty-payload response (no file_path) still sets the nosniff header."""
        response = response_with_mimetype_and_name(
            "csv",
            "report",
            extension="csv",
            file_path=None,
            full_mime=False,
            show_date=False,
        )

        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

    @patch("onadata.libs.utils.image_tools.get_storages_media_download_url")
    def test_generate_media_download_url_redirect_sets_nosniff(self, mock_download_url):
        """Signed-URL redirect from generate_media_download_url has nosniff."""
        from onadata.libs.utils.image_tools import generate_media_download_url

        mock_download_url.return_value = "https://signed.example.com/file.png"
        obj = Mock()
        obj.media_file.name = "user/attachments/file.png"
        obj.mimetype = "image/png"

        response = generate_media_download_url(obj)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")

    @patch("onadata.libs.utils.image_tools.open")
    @patch("onadata.libs.utils.image_tools.get_storages_media_download_url")
    def test_generate_media_download_url_local_sets_nosniff(
        self, mock_download_url, mock_open
    ):
        """Local-filesystem path from generate_media_download_url has nosniff."""
        from onadata.libs.utils.image_tools import generate_media_download_url

        mock_download_url.return_value = None
        mock_open.return_value = BytesIO(b"payload")
        obj = Mock()
        obj.media_file.name = "user/attachments/file.png"
        obj.mimetype = "image/png"

        response = generate_media_download_url(obj)

        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertIn("attachment", response["Content-Disposition"])


class PublishXmlFormReplaceTestCase(TestBase):
    """Replacing an XML form should always create a new XFormVersion."""

    def setUp(self):
        super().setUp()
        self.project = get_user_default_project(self.user)
        self.xml_path = os.path.join(
            settings.PROJECT_ROOT,
            "apps",
            "main",
            "tests",
            "fixtures",
            "transportation",
            "transportation.xml",
        )

    def _publish(self, id_string=None):
        with open(self.xml_path, "rb") as xml_file:
            return publish_xml_form(xml_file, self.user, self.project, id_string)

    def test_replace_with_same_version_creates_new_xform_version(self):
        dd = self._publish()
        xform_id = dd.pk
        initial_version = dd.version
        initial_count = XFormVersion.objects.filter(xform_id=xform_id).count()

        self._publish(id_string=dd.id_string)

        self.assertEqual(
            XFormVersion.objects.filter(xform_id=xform_id).count(),
            initial_count + 1,
        )
        xform = XForm.objects.get(pk=xform_id)
        self.assertNotEqual(xform.version, initial_version)
        self.assertEqual(xform.version, f"{initial_version}-2")
        doc = minidom.parseString(xform.xml)
        data_node = next(
            node
            for node in doc.getElementsByTagName("data")
            if node.getAttribute("id") == xform.id_string
        )
        self.assertEqual(data_node.getAttribute("version"), xform.version)
        self.assertTrue(
            XFormVersion.objects.filter(
                xform_id=xform_id, version=xform.version
            ).exists()
        )

    def _managed_encrypted_form_with_a_submission(self):
        """An XML form encrypted with a managed key, with one submission."""
        # The key goes in the XML. A save with ``public_key`` set and no
        # submissions rebuilds the XML from an XLSForm, which this form lacks.
        with open(self.xml_path, encoding="utf-8") as xml_file:
            xml = xml_file.read().replace(
                "</model>",
                '<submission base64RsaPublicKey="fake-public-key"/></model>',
                1,
            )
        dd = publish_xml_form(
            ContentFile(xml.encode(), name="transportation.xml"),
            self.user,
            self.project,
        )
        XForm.objects.filter(pk=dd.pk).update(
            public_key="fake-public-key", is_managed=True, num_of_submissions=1
        )
        xform = XForm.objects.get(pk=dd.pk)
        self.assertFalse(xform.xls)
        self.assertTrue(xform.encrypted)
        self.assertTrue(xform.is_managed)
        self.assertIn("base64RsaPublicKey", xform.xml)
        self.assertEqual(xform.num_of_submissions, 1)
        return xform

    def test_xml_without_a_key_cannot_replace_an_encrypted_form(self):
        """The replacement would turn encryption off, so it is refused and
        the form is left as it was."""
        xform = self._managed_encrypted_form_with_a_submission()
        version = xform.version

        with self.assertRaisesMessage(XLSFormError, "encryption setting"):
            self._publish(id_string=xform.id_string)

        xform.refresh_from_db()
        self.assertTrue(xform.encrypted)
        self.assertEqual(xform.version, version)
        self.assertIn("base64RsaPublicKey", xform.xml)

    def test_xml_with_another_key_cannot_replace_an_encrypted_form(self):
        """The replacement would encrypt the next submissions for whoever
        holds the other key, so it is refused and the form keeps its key."""
        xform = self._managed_encrypted_form_with_a_submission()
        version = xform.version
        xml = xform.xml.replace("fake-public-key", "another-public-key")
        self.assertIn("another-public-key", xml)

        with self.assertRaisesMessage(XLSFormError, "a different public key"):
            publish_xml_form(
                ContentFile(xml.encode(), name="transportation.xml"),
                self.user,
                self.project,
                xform.id_string,
            )

        xform.refresh_from_db()
        self.assertEqual(xform.version, version)
        self.assertIn("fake-public-key", xform.xml)
        self.assertNotIn("another-public-key", xform.xml)

    def test_xml_with_a_key_replaces_an_encrypted_form(self):
        """An XML form that carries a public key keeps the form encrypted."""
        xform = self._managed_encrypted_form_with_a_submission()
        version = xform.version
        xml_file = ContentFile(xform.xml.encode(), name="transportation.xml")

        publish_xml_form(xml_file, self.user, self.project, xform.id_string)

        xform.refresh_from_db()
        self.assertNotEqual(xform.version, version)
        self.assertTrue(xform.encrypted)
        self.assertIn("base64RsaPublicKey", xform.xml)

    def _form_encrypted_with_a_managed_key(self):
        """A form encrypted as KMS encrypts it, with one submission. Its key
        has line breaks, as every PEM key from KMS does."""
        self._publish_transportation_form()
        kms_key = self._create_kms_key(self.user)
        kms_key.public_key = _managed_public_key()
        kms_key.save()
        self._encrypt_xform(self.xform, kms_key)
        XForm.objects.filter(pk=self.xform.pk).update(num_of_submissions=1)
        self.xform.refresh_from_db()
        self.assertTrue(self.xform.is_managed)
        self.assertIn("\n", self.xform.json_dict()["public_key"])
        return self.xform

    def test_own_xml_replaces_a_form_with_a_managed_key(self):
        """The XML parser reads the line breaks in the key as spaces. The key
        is still the same key."""
        xform = self._form_encrypted_with_a_managed_key()
        version = xform.version

        publish_xml_form(
            ContentFile(xform.xml.encode(), name="transportation.xml"),
            self.user,
            xform.project,
            xform.id_string,
        )

        xform.refresh_from_db()
        self.assertNotEqual(xform.version, version)
        self.assertTrue(xform.encrypted)

    def test_another_key_cannot_replace_a_managed_key(self):
        """A key that differs in more than its blanks is refused."""
        xform = self._form_encrypted_with_a_managed_key()
        version = xform.version
        stored_key = xform.json_dict()["public_key"]
        self.assertIn(stored_key, xform.xml)
        xml = xform.xml.replace(stored_key, _managed_public_key())

        with self.assertRaisesMessage(XLSFormError, "a different public key"):
            publish_xml_form(
                ContentFile(xml.encode(), name="transportation.xml"),
                self.user,
                xform.project,
                xform.id_string,
            )

        xform.refresh_from_db()
        self.assertEqual(xform.version, version)
        self.assertEqual(xform.json_dict()["public_key"], stored_key)


def _managed_public_key():
    """A public key as KMS stores it: the PEM body with its line breaks."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = (
        private_key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    return clean_public_key(pem)


class PublishXLSFormTestCase(TestBase):
    """Tests for publish_xls_form"""

    def test_update_with_deleted_twin(self):
        """Update is applied to the active form when a deleted twin exists"""
        id_string = "x" * 95
        md = """
        | survey |
        |        | type              | name   | label   |
        |        | select one fruits | fruit  | Fruit   |
        | choices |
        |         | list name         | name   | label  |
        |         | fruits            | orange | Orange |
        """
        dd = self._publish_markdown(md, self.user, id_string=id_string)
        deleted_xform = XForm.objects.get(pk=dd.pk)
        deleted_xform.soft_delete(self.user)
        new_dd = self._publish_markdown(md, self.user, id_string=id_string)
        active_xform = XForm.objects.get(pk=new_dd.pk)
        text_xls_form = (
            "survey\r\n"
            ",type,name,label\r\n"
            ",text,fruit,Fruit\r\n"
            "settings\r\n"
            ",form_title,id_string\r\n"
            f",Fruits updated,{id_string}\r\n"
        )
        xls_file = ContentFile(text_xls_form.encode(), name="fruits.csv")

        updated_dd = publish_xls_form(xls_file, self.user, self.project, id_string)

        self.assertEqual(updated_dd.pk, active_xform.pk)
        active_xform.refresh_from_db()
        self.assertEqual(active_xform.title, "Fruits updated")

    def test_replace_managed_form_registers_new_version_key(self):
        """Replacing a managed form registers the new version against its key."""
        org = self._create_organization(
            username="valigetta", name="Valigetta Inc", created_by=self.user
        )
        kms_key = KMSKey.objects.create(
            key_id="fake-key-id",
            description="Key-2025-04-03",
            public_key="fake-pub-key",
            content_type=ContentType.objects.get_for_model(org),
            object_id=org.pk,
            provider=KMSKey.KMSProvider.AWS,
        )
        project = get_user_default_project(org.user)
        text_xls_form = (
            "survey\r\n"
            ",type,name,label\r\n"
            ",text,fruit,Fruit\r\n"
            "settings\r\n"
            ",form_title,id_string\r\n"
            ",Fruits,fruits\r\n"
        )
        xls_file = ContentFile(text_xls_form.encode(), name="fruits.csv")
        dd = publish_xls_form(xls_file, org.user, project, None, self.user)
        encrypt_xform(XForm.objects.get(pk=dd.pk), encrypted_by=self.user)
        updated_text_xls_form = text_xls_form.replace(",Fruits,", ",Fruits updated,")
        xls_file = ContentFile(updated_text_xls_form.encode(), name="fruits.csv")

        updated_dd = publish_xls_form(xls_file, org.user, project, "fruits", self.user)

        xform = XForm.objects.get(pk=updated_dd.pk)
        self.assertEqual(xform.title, "Fruits updated")
        self.assertTrue(
            xform.kms_keys.filter(
                version=xform.version, kms_key=kms_key, encrypted_by=self.user
            ).exists()
        )

    def test_replace_managed_form_without_registered_key(self):
        """Replacing a managed form whose version has no key is logged."""
        org = self._create_organization(
            username="valigetta", name="Valigetta Inc", created_by=self.user
        )
        KMSKey.objects.create(
            key_id="fake-key-id",
            description="Key-2025-04-03",
            public_key="fake-pub-key",
            content_type=ContentType.objects.get_for_model(org),
            object_id=org.pk,
            provider=KMSKey.KMSProvider.AWS,
        )
        project = get_user_default_project(org.user)
        text_xls_form = (
            "survey\r\n"
            ",type,name,label\r\n"
            ",text,fruit,Fruit\r\n"
            "settings\r\n"
            ",form_title,id_string\r\n"
            ",Fruits,fruits\r\n"
        )
        xls_file = ContentFile(text_xls_form.encode(), name="fruits.csv")
        dd = publish_xls_form(xls_file, org.user, project, None, self.user)
        encrypt_xform(XForm.objects.get(pk=dd.pk), encrypted_by=self.user)
        encrypted_version = XForm.objects.get(pk=dd.pk).version
        # Simulate a managed form whose current version was never registered
        # against the key that encrypts it
        dd.kms_keys.all().delete()
        updated_text_xls_form = text_xls_form.replace(",Fruits,", ",Fruits updated,")
        xls_file = ContentFile(updated_text_xls_form.encode(), name="fruits.csv")

        with self.assertLogs(
            "onadata.libs.utils.logger_tools", level="ERROR"
        ) as log_context:
            updated_dd = publish_xls_form(
                xls_file, org.user, project, "fruits", self.user
            )

        xform = XForm.objects.get(pk=updated_dd.pk)
        # The replacement goes ahead, unregistered
        self.assertEqual(xform.title, "Fruits updated")
        self.assertFalse(xform.kms_keys.exists())
        self.assertEqual(len(log_context.output), 1)
        self.assertIn(str(xform.pk), log_context.output[0])
        self.assertIn(encrypted_version, log_context.output[0])


def _public_key_body():
    pem = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    return "\n".join(pem.strip().splitlines()[1:-1])


class SamePublicKeyTestCase(SimpleTestCase):
    """same_public_key compares key text apart from its blanks."""

    def setUp(self):
        self.key = _public_key_body()
        self.assertIn("\n", self.key)

    def test_a_key_matches_itself_in_another_layout(self):
        self.assertTrue(same_public_key(self.key, self.key))
        self.assertTrue(same_public_key(self.key, "".join(self.key.split())))
        self.assertTrue(same_public_key(self.key, self.key.replace("\n", " ")))

    def test_a_different_key_does_not_match(self):
        self.assertFalse(same_public_key(self.key, _public_key_body()))
        self.assertFalse(same_public_key(self.key, self.key[:-1]))
        self.assertFalse(same_public_key(self.key, ""))
