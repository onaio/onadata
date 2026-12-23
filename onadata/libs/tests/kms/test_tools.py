"""Tests for onadata.libs.kms.kms_tools"""

import base64
import os
from datetime import datetime, timedelta
from datetime import timezone as tz
from hashlib import sha256
from io import BytesIO
from unittest.mock import Mock, call, patch

from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ImproperlyConfigured
from django.core.files.base import File
from django.db import DatabaseError
from django.db.models.signals import post_save
from django.template.loader import render_to_string
from django.test import override_settings
from django.utils import timezone
from django.utils.html import strip_tags

from moto import mock_aws
from pyxform.builder import create_survey_element_from_dict
from valigetta.exceptions import (
    AliasAlreadyExistsException,
    CreateAliasException,
    GetPublicKeyException,
)
from valigetta.decryptor import decrypt_submission
from valigetta.exceptions import ConnectionException as ValigettaConnectionException
from valigetta.kms import APIKMSClient as BaseAPIClient
from valigetta.kms import AWSKMSClient as BaseAWSClient

from onadata.apps.logger.models import (
    Attachment,
    EntityList,
    Instance,
    InstanceHistory,
    KMSKey,
    RegistrationForm,
    SurveyType,
    XForm,
    XFormKey,
)
from onadata.apps.main.models.meta_data import MetaData
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.exceptions import (
    DecryptionError,
    EncryptionError,
    NotAllMediaReceivedError,
)
from onadata.libs.kms.clients import AWSKMSClient
from onadata.libs.kms.tools import (
    adjust_xform_num_of_decrypted_submissions,
    clean_public_key,
    commit_cached_xform_num_of_decrypted_submissions,
    create_key,
    decrypt_instance,
    disable_expired_keys,
    disable_key,
    disable_xform_encryption,
    encrypt_xform,
    get_kms_client,
    rotate_expired_keys,
    rotate_key,
    send_key_grace_expiry_reminder,
    send_key_rotation_reminder,
)


class GetKMSClientTestCase(TestBase):
    """Tests for get_kms_client"""

    @override_settings(
        KMS_PROVIDER="AWS",
        AWS_ACCESS_KEY_ID="fake-id",
        AWS_SECRET_ACCESS_KEY="fake-secret",
        AWS_KMS_REGION_NAME="us-east-1",
        KMS_CLIENT_CLASS="onadata.libs.kms.clients.AWSKMSClient",
    )
    def test_returns_client(self):
        """Configured client is returned."""
        client = get_kms_client()

        self.assertTrue(isinstance(client, AWSKMSClient))

    @override_settings(
        KMS_PROVIDER="foo",
        AWS_ACCESS_KEY_ID="fake-id",
        AWS_SECRET_ACCESS_KEY="fake-secret",
        AWS_KMS_REGION_NAME="us-east-1",
        KMS_CLIENT_CLASS="invalid",
    )
    def test_module_path_not_found(self):
        """Invalid module path is handled."""

        with self.assertRaises(ImproperlyConfigured) as exc_info:
            get_kms_client()

        exc_str = str(exc_info.exception)
        self.assertIn("Could not import KMS_CLIENT_CLASS 'invalid'", exc_str)

    @override_settings(
        KMS_PROVIDER="foo",
        AWS_ACCESS_KEY_ID="fake-id",
        AWS_SECRET_ACCESS_KEY="fake-secret",
        AWS_KMS_REGION_NAME="us-east-1",
        KMS_CLIENT_CLASS=None,
    )
    def test_module_path_required(self):
        """KMS_CLIENT_CLASS is required."""

        with self.assertRaises(ImproperlyConfigured) as exc_info:
            get_kms_client()

        exc_str = str(exc_info.exception)
        self.assertIn("KMS_CLIENT_CLASS setting is not defined", exc_str)

    @override_settings(
        AWS_ACCESS_KEY_ID="fake-id",
        AWS_SECRET_ACCESS_KEY="fake-secret",
        AWS_KMS_REGION_NAME="us-east-1",
    )
    def test_default_client(self):
        """AWS is the default provider."""
        client = get_kms_client()

        self.assertTrue(isinstance(client, AWSKMSClient))


@mock_aws
@override_settings(
    KMS_PROVIDER="AWS",
    AWS_ACCESS_KEY_ID="fake-id",
    AWS_SECRET_ACCESS_KEY="fake-secret",
    AWS_KMS_REGION_NAME="us-east-1",
)
class CreateKeyTestCase(TestBase):
    """Tests for create_key"""

    def setUp(self):
        super().setUp()

        self.org = self._create_organization(
            username="valigetta", name="Valigetta Inc", created_by=self.user
        )
        self.content_type = ContentType.objects.get_for_model(self.org)

    @patch("django.utils.timezone.now")
    def test_create_key(self, mock_now):
        """KMSKey is created."""
        mock_now.return_value = datetime(2025, 4, 2, tzinfo=tz.utc)
        kms_key = create_key(self.org, created_by=self.user)

        self.assertEqual(KMSKey.objects.count(), 1)
        self.assertEqual(kms_key.description, "Key-2025-04-02")
        self.assertEqual(kms_key.content_type, self.content_type)
        self.assertEqual(kms_key.object_id, self.org.pk)
        self.assertIsNotNone(kms_key.key_id)
        self.assertIsNotNone(kms_key.public_key)
        self.assertIsNone(kms_key.disabled_at)
        self.assertIsNone(kms_key.disabled_by)
        self.assertIsNone(kms_key.expiry_date)
        self.assertIsNone(kms_key.grace_end_date)
        self.assertEqual(kms_key.provider, KMSKey.KMSProvider.AWS)
        self.assertEqual(kms_key.created_by, self.user)
        self.assertTrue(kms_key.is_active)
        # Public PEM-encoded key is saved without the header and footer
        self.assertNotIn("-----BEGIN PUBLIC KEY-----", kms_key.public_key)
        self.assertNotIn("-----END PUBLIC KEY-----", kms_key.public_key)

    @override_settings(KMS_ROTATION_DURATION=timedelta(days=365))
    @patch("django.utils.timezone.now")
    def test_expiry_date(self, mock_now):
        """Expiry date is set if rotation duration available."""
        mocked_now = datetime(2025, 4, 2, tzinfo=tz.utc)
        mock_now.return_value = mocked_now

        kms_key = create_key(self.org)

        self.assertEqual(kms_key.expiry_date, mocked_now + timedelta(days=365))

    @patch("django.utils.timezone.now")
    def test_duplicate_description(self, mock_now):
        """Duplicate description is appended a suffix."""
        mock_now.return_value = datetime(2025, 4, 2, tzinfo=tz.utc)

        # Simulate existing description for the same organization
        KMSKey.objects.create(
            key_id="fake-key-id",
            description="Key-2025-04-02",
            public_key="fake-pub-key",
            content_type=self.content_type,
            object_id=self.org.pk,
            provider=KMSKey.KMSProvider.AWS,
        )

        # Duplicate 1
        kms_key = create_key(self.org)

        self.assertEqual(kms_key.description, "Key-2025-04-02-v2")

        # Duplicate 2
        kms_key = create_key(self.org)

        self.assertEqual(kms_key.description, "Key-2025-04-02-v3")

    def test_created_by_optional(self):
        """created_by is optional."""
        kms_key = create_key(self.org)

        self.assertIsNone(kms_key.created_by)

    @patch("onadata.libs.kms.tools.logger.error")
    def test_invalid_rotation_duration(self, mock_logger):
        """Invalid rotation duration is handled."""
        with override_settings(KMS_ROTATION_DURATION="invalid"):
            create_key(self.org)

        # KMSKey is still created
        self.assertEqual(KMSKey.objects.count(), 1)
        kms_key = KMSKey.objects.first()

        self.assertIsNone(kms_key.expiry_date)
        self.assertIsNone(kms_key.grace_end_date)

        mock_logger.assert_called_once_with(
            "KMS_ROTATION_DURATION is set to an invalid value: %s",
            "invalid",
        )

    @patch("onadata.libs.kms.tools._invalidate_organization_cache")
    def test_org_cache_invalidated(self, mock_invalidate_cache):
        """Organization cache is invalidated when a key is created."""
        create_key(self.org)

        mock_invalidate_cache.assert_called_once_with(self.org)

    @patch("django.utils.timezone.now")
    @patch("onadata.libs.kms.tools.get_kms_client")
    def test_description_created_on_kms(self, mock_get_kms_client, mock_now):
        """Correct description is created on KMS."""
        mock_now.return_value = datetime(2025, 6, 3, tzinfo=tz.utc)
        mock_client = Mock(spec=BaseAWSClient)
        mock_client.__class__ = BaseAWSClient
        mock_client.create_key.return_value = {"key_id": "abc123"}
        mock_client.get_public_key.return_value = "fake-pub-key"
        mock_get_kms_client.return_value = mock_client

        # Automatic rotation
        create_key(self.org)

        mock_client.create_key.assert_called_once_with(
            description="Key-2025-06-03 via automatic rotation"
        )

        # Manual rotation
        mock_client.reset_mock()
        KMSKey.objects.all().delete()
        create_key(self.org, created_by=self.user)

        mock_client.create_key.assert_called_once_with(
            description="Key-2025-06-03 via manual rotation"
        )

    @override_settings(DEPLOYMENT_NAME="Test")
    @patch("django.utils.timezone.now")
    @patch("onadata.libs.kms.tools.get_kms_client")
    def test_alias_created_on_kms(self, mock_get_kms_client, mock_now):
        """Alias is created on KMS."""
        mock_now.return_value = datetime(2025, 6, 3, tzinfo=tz.utc)
        mock_client = Mock(spec=BaseAWSClient)
        mock_client.__class__ = BaseAWSClient
        mock_client.create_key.return_value = {"key_id": "abc123"}
        mock_client.get_public_key.return_value = "fake-pub-key"
        mock_get_kms_client.return_value = mock_client

        create_key(self.org)

        mock_client.create_alias.assert_called_once_with(
            alias_name=f"alias/Test/{self.org.user.username}/Key-2025-06-03",
            key_id="abc123",
        )

    @patch("onadata.libs.kms.tools.logger.exception")
    @patch("onadata.libs.kms.tools.get_kms_client")
    def test_get_public_key_kms_error(self, mock_get_kms_client, mock_logger):
        """Key is disabled if get public key fails."""
        mock_client = Mock()
        mock_client.create_key.return_value = {"key_id": "abc123"}
        mock_client.get_public_key.side_effect = GetPublicKeyException()
        mock_get_kms_client.return_value = mock_client

        with self.assertRaises(GetPublicKeyException):
            create_key(self.org)

        mock_client.disable_key.assert_called_once()
        mock_logger.assert_called_once()

    @patch("onadata.libs.kms.tools.logger.exception")
    @patch("onadata.libs.kms.tools.get_kms_client")
    def test_create_alias_kms_error(self, mock_get_kms_client, mock_logger):
        """Key is disabled if get create alias fails."""
        mock_client = Mock()
        mock_client.create_key.return_value = {"key_id": "abc123"}
        mock_client.create_alias.side_effect = CreateAliasException()
        mock_get_kms_client.return_value = mock_client

        with self.assertRaises(CreateAliasException):
            create_key(self.org)

        mock_client.disable_key.assert_called_once()
        mock_logger.assert_called_once()

    @patch("onadata.libs.kms.tools.get_kms_client")
    def test_api_provider(self, mock_get_kms_client):
        """If KMSAPIClient is used provider is saved as API."""
        mock_client = Mock(spec=BaseAPIClient)
        mock_client.__class__ = BaseAPIClient
        mock_client.create_key.return_value = {"key_id": "abc123"}
        mock_client.get_public_key.return_value = "fake-pub-key"
        mock_get_kms_client.return_value = mock_client

        kms_key = create_key(self.org)

        self.assertEqual(kms_key.provider, KMSKey.KMSProvider.API)

    @patch("onadata.libs.kms.tools.get_kms_client")
    def test_create_alias_already_exists_kms_error(self, mock_get_kms_client):
        """KMSKey is created even if alias already exists."""
        mock_client = Mock(spec=BaseAPIClient)
        mock_client.__class__ = BaseAPIClient
        mock_client.create_key.return_value = {"key_id": "abc123"}
        mock_client.get_public_key.return_value = "fake-pub-key"
        mock_client.create_alias.side_effect = AliasAlreadyExistsException()
        mock_get_kms_client.return_value = mock_client

        create_key(self.org)

        self.assertTrue(KMSKey.objects.filter(key_id="abc123").exists())


@patch("onadata.libs.kms.tools.create_key")
class RotateKeyTestCase(TestBase):
    """Tests for rotate_key"""

    def setUp(self):
        super().setUp()

        self.org = self._create_organization(
            username="valigetta", name="Valigetta Inc", created_by=self.user
        )
        self.content_type = ContentType.objects.get_for_model(self.org)
        self.mocked_now = datetime(2025, 4, 3, 12, 20, tzinfo=tz.utc)
        self.kms_key = KMSKey.objects.create(
            key_id="fake-key-id",
            description="Key-2025-04-03",
            public_key="fake-pub-key",
            content_type=self.content_type,
            object_id=self.org.pk,
            provider=KMSKey.KMSProvider.AWS,
            expiry_date=self.mocked_now - timedelta(hours=2),
        )
        self._publish_transportation_form()
        self.xform.kms_keys.create(
            kms_key=self.kms_key,
            version=self.xform.version,
        )
        self.mock_key_data = {
            "key_id": "mock-key-id",
            "description": "Key-2025-04-03-v2",
            "public_key": "mock-pub-key",
            "content_type": self.content_type,
            "object_id": self.org.pk,
            "provider": KMSKey.KMSProvider.AWS,
        }
        self.friendly_date = lambda date: f"{date.strftime('%d %b, %Y %I:%M %p')} UTC"

    def create_mock_key(self):
        return KMSKey.objects.create(**self.mock_key_data)

    @patch("django.utils.timezone.now")
    def test_rotate(self, mock_now, mock_create_key):
        """KMS key is rotated."""
        mock_now.return_value = self.mocked_now
        mock_create_key.return_value = new_key = self.create_mock_key()

        rotate_key(
            kms_key=self.kms_key,
            rotated_by=self.user,
            rotation_reason="Test rotation",
        )

        self.xform.refresh_from_db()

        # New key is created since rotation of asymmetric is not allowed
        mock_create_key.assert_called_once_with(
            self.kms_key.content_object,
            created_by=self.user,
        )

        # Forms using old key are updated to use new key
        json_dict = self.xform.json_dict()
        survey = create_survey_element_from_dict(json_dict)
        self.assertEqual(json_dict.get("public_key"), new_key.public_key)
        self.assertEqual(json_dict.get("version"), "202504031220")
        self.assertEqual(self.xform.version, "202504031220")
        self.assertEqual(self.xform.public_key, new_key.public_key)
        self.assertTrue(self.xform.encrypted)
        self.assertTrue(self.xform.is_managed)
        self.assertEqual(self.xform.xml, survey.to_xml())
        self.assertTrue(
            self.xform.kms_keys.filter(
                kms_key=new_key, version="202504031220", encrypted_by=self.user
            ).exists()
        )
        # A XFormVersion of the new version is created
        self.assertTrue(self.xform.versions.filter(version="202504031220").exists())
        # Old key is marked as rotated
        self.kms_key.refresh_from_db()
        self.assertEqual(self.kms_key.rotated_at, self.mocked_now)
        self.assertEqual(self.kms_key.rotated_by, self.user)
        self.assertEqual(self.kms_key.rotation_reason, "Test rotation")
        self.assertFalse(self.kms_key.is_active)

    @patch("django.utils.timezone.now")
    def test_rotated_by_optional(self, mock_now, mock_create_key):
        """rotated_by is optional"""
        mock_now.return_value = self.mocked_now
        mock_create_key.return_value = new_key = self.create_mock_key()

        rotate_key(self.kms_key)

        xform_key = self.xform.kms_keys.get(kms_key=new_key, version="202504031220")

        self.assertIsNone(xform_key.encrypted_by)

        mock_create_key.assert_called_once_with(
            self.kms_key.content_object, created_by=None
        )
        self.kms_key.refresh_from_db()

        self.assertIsNone(self.kms_key.rotated_by)

    def test_rotation_reason_optional(self, mock_create_key):
        """rotation_reason is optional"""
        mock_create_key.return_value = self.create_mock_key()

        rotate_key(self.kms_key)

        self.kms_key.refresh_from_db()

        self.assertIsNone(self.kms_key.rotation_reason)

    @patch("django.utils.timezone.now")
    def test_pre_mature_rotation(self, mock_now, mock_create_key):
        """Expiry date is set to the current date if it is in the future."""
        mock_now.return_value = self.mocked_now
        mock_create_key.return_value = self.create_mock_key()
        # Set the expiry date into the future
        self.kms_key.expiry_date = self.mocked_now + timedelta(days=30)
        self.kms_key.grace_end_date = self.kms_key.expiry_date + timedelta(days=60)
        self.kms_key.save()

        grace_period_duration = timedelta(days=30)

        with override_settings(KMS_GRACE_PERIOD_DURATION=grace_period_duration):
            rotate_key(self.kms_key)

        self.kms_key.refresh_from_db()

        self.assertEqual(self.kms_key.expiry_date, self.mocked_now)
        self.assertEqual(
            self.kms_key.grace_end_date, self.mocked_now + grace_period_duration
        )

    @patch("django.utils.timezone.now")
    @patch("onadata.libs.kms.tools.logger.error")
    def test_invalid_grace_period_duration(
        self, mock_logger, mock_now, mock_create_key
    ):
        """Default grace period duration is used if duration is invalid."""
        mock_now.return_value = self.mocked_now
        mock_create_key.return_value = self.create_mock_key()

        with override_settings(KMS_GRACE_PERIOD_DURATION="invalid"):
            rotate_key(self.kms_key)

        mock_logger.assert_called_once_with(
            "KMS_GRACE_PERIOD_DURATION is set to an invalid value: %s",
            "invalid",
        )

        self.kms_key.refresh_from_db()

        # Default grace period duration is 30 days
        self.assertEqual(
            self.kms_key.grace_end_date,
            self.kms_key.expiry_date + timedelta(days=30),
        )

    def test_grace_duration_missing(self, mock_create_key):
        """Default grace duration is used if duration is missing."""
        mock_create_key.return_value = self.create_mock_key()

        with override_settings(KMS_GRACE_PERIOD_DURATION=None):
            rotate_key(self.kms_key)

        self.kms_key.refresh_from_db()

        self.assertEqual(
            self.kms_key.grace_end_date,
            self.kms_key.expiry_date + timedelta(days=30),
        )

    @patch("onadata.libs.kms.tools._invalidate_xform_list_cache")
    def test_xform_list_cache_invalidated(
        self, mock_invalidate_xform_list_cache, mock_create_key
    ):
        """FormList endpoint cache is invalidated."""
        mock_create_key.return_value = self.create_mock_key()

        rotate_key(self.kms_key)

        mock_invalidate_xform_list_cache.assert_called_once_with(self.xform)

    def test_disabled_key(self, mock_create_key):
        """Rotating an already disabled key is not allowed."""
        mock_create_key.return_value = self.create_mock_key()

        self.kms_key.disabled_at = timezone.now()
        self.kms_key.save()

        with self.assertRaises(EncryptionError) as exc_info:
            rotate_key(kms_key=self.kms_key, rotated_by=self.user)

        mock_create_key.assert_not_called()

        self.assertEqual(str(exc_info.exception), "Key is disabled.")

    def test_already_rotated_key(self, mock_create_key):
        """Rotating an already rotated key is not allowed."""
        mock_create_key.return_value = self.create_mock_key()

        self.kms_key.rotated_at = timezone.now()
        self.kms_key.save()

        with self.assertRaises(EncryptionError) as exc_info:
            rotate_key(self.kms_key, rotated_by=self.user)

        mock_create_key.assert_not_called()

        self.assertEqual(str(exc_info.exception), "Key already rotated.")

    @patch("onadata.libs.kms.tools.logger.exception")
    @patch("onadata.libs.kms.tools.create_xform_version")
    def test_create_xform_version_error(
        self, mock_create_xform_version, mock_logger, mock_create_key
    ):
        """Transaction is not rolled back if create_xform_version fails."""

        def create_mock_key():
            def _mock(*args, **kwargs):
                return self.create_mock_key()

            return _mock

        mock_create_key.side_effect = create_mock_key()
        mock_create_xform_version.side_effect = Exception("Mocked exception")

        rotate_key(self.kms_key)

        # No new key is created
        self.assertEqual(KMSKey.objects.count(), 2)
        # Old key is rotated
        self.kms_key.refresh_from_db()
        self.assertTrue(self.kms_key.rotated_at)
        # Forms are encrypted with the new key
        self.assertEqual(self.xform.kms_keys.all().count(), 2)
        mock_logger.assert_called_once()
        self.assertEqual(str(mock_logger.call_args[0][0]), "Mocked exception")

    @patch("onadata.libs.kms.tools._invalidate_organization_cache")
    def test_org_cache_invalidated(self, mock_invalidate_cache, mock_create_key):
        """Organization cache is invalidated when a key is created."""
        mock_create_key.return_value = self.create_mock_key()

        rotate_key(self.kms_key)

        mock_invalidate_cache.assert_called_once_with(self.org)

    @override_settings(DEFAULT_FROM_EMAIL="test@example.com")
    @patch("onadata.libs.kms.tools.send_mail")
    @patch("onadata.libs.kms.tools._get_org_owners_emails")
    def test_email_sent(
        self, mock_get_org_owners_emails, mock_send_mail, mock_create_key
    ):
        """Email is sent to the organization owners when a key is rotated."""
        mock_create_key.return_value = self.create_mock_key()
        mock_get_org_owners_emails.return_value = [self.user.email]

        rotate_key(
            kms_key=self.kms_key,
            rotated_by=self.user,
            rotation_reason="Test rotation",
        )
        mail_subject = f"Key Rotated for Organization: {self.org.name}"
        message = render_to_string(
            "organization/key_rotated.html",
            {
                "organization_name": self.org.name,
                "grace_end_date": self.friendly_date(self.kms_key.grace_end_date),
                "deployment_name": "Ona",
            },
        )
        mock_send_mail.assert_called_once_with(
            mail_subject,
            strip_tags(message),
            "test@example.com",
            [self.user.email],
            html_message=message,
        )

        # Custom deployment name is used if set
        mock_send_mail.reset_mock()
        kms_key = KMSKey.objects.create(
            key_id="custom-key-id",
            description="Key-2025-04-03",
            public_key="custom-pub-key",
            content_type=self.content_type,
            object_id=self.org.pk,
            provider=KMSKey.KMSProvider.AWS,
            expiry_date=self.mocked_now - timedelta(hours=2),
        )
        with override_settings(DEPLOYMENT_NAME="Test"):
            rotate_key(
                kms_key=kms_key,
                rotated_by=self.user,
                rotation_reason="Test rotation",
            )
            mail_subject = f"Key Rotated for Organization: {self.org.name}"
            message = render_to_string(
                "organization/key_rotated.html",
                {
                    "organization_name": self.org.name,
                    "grace_end_date": self.friendly_date(self.kms_key.grace_end_date),
                    "deployment_name": "Test",
                },
            )
            mock_send_mail.assert_called_once_with(
                mail_subject,
                strip_tags(message),
                "test@example.com",
                [self.user.email],
                html_message=message,
            )


@mock_aws
@override_settings(
    KMS_PROVIDER="AWS",
    AWS_ACCESS_KEY_ID="fake-id",
    AWS_SECRET_ACCESS_KEY="fake-secret",
    AWS_KMS_REGION_NAME="us-east-1",
)
@patch.object(AWSKMSClient, "disable_key")
class DisableKeyTestCase(TestBase):
    """Tests for disable_key."""

    def setUp(self):
        super().setUp()

        self.org = self._create_organization(
            username="valigetta", name="Valigetta Inc", created_by=self.user
        )
        self.content_type = ContentType.objects.get_for_model(self.org)
        self.kms_key = KMSKey.objects.create(
            key_id="fake-key-id",
            description="Key-2025-04-03",
            public_key="fake-pub-key",
            content_type=self.content_type,
            object_id=self.org.pk,
            provider=KMSKey.KMSProvider.AWS,
        )

    @patch("django.utils.timezone.now")
    def test_disable(self, mock_now, mock_aws_disable):
        """KMSKey is disabled."""
        mocked_now = datetime(2025, 4, 3, 12, 20, tzinfo=tz.utc)
        mock_now.return_value = mocked_now

        disable_key(kms_key=self.kms_key, disabled_by=self.user)

        mock_aws_disable.assert_called_once_with("fake-key-id")

        self.kms_key.refresh_from_db()

        self.assertEqual(self.kms_key.disabled_at, mocked_now)
        self.assertEqual(self.kms_key.disabled_by, self.user)
        self.assertFalse(self.kms_key.is_active)

    def test_disabled_by_optional(self, mock_aws_disable):
        """disabled_by is optional."""
        disable_key(self.kms_key)

        self.kms_key.refresh_from_db()

        self.assertIsNotNone(self.kms_key.disabled_at)
        self.assertIsNone(self.kms_key.disabled_by)
        self.assertFalse(self.kms_key.is_active)

    def test_already_disabled(self, mock_aws_disable):
        """Already disabled key is not disabled again."""
        self.kms_key.disabled_at = timezone.now()
        self.kms_key.save()

        disable_key(self.kms_key)

        mock_aws_disable.assert_not_called()

    @patch("onadata.libs.kms.tools._invalidate_organization_cache")
    def test_org_cache_invalidated(self, mock_invalidate_cache, mock_aws_disable):
        """Organization cache is invalidated when a key is disabled."""
        disable_key(self.kms_key)

        mock_invalidate_cache.assert_called_once_with(self.org)


class EncryptXFormTestCase(TestBase):
    """Test encrypt_xform works."""

    def setUp(self):
        super().setUp()

        self.org = self._create_organization(
            username="valigetta", name="Valigetta Inc", created_by=self.user
        )
        self.content_type = ContentType.objects.get_for_model(self.org)
        self.kms_key = KMSKey.objects.create(
            key_id="fake-key-id",
            description="Key-2025-04-03",
            public_key="fake-pub-key",
            content_type=self.content_type,
            object_id=self.org.pk,
            provider=KMSKey.KMSProvider.AWS,
        )
        self._publish_transportation_form()
        # Transfer xform to organization
        self.xform.user = self.org.user
        self.xform.save()

    @patch("django.utils.timezone.now")
    def test_encrypt_xform(self, mock_now):
        """Unencrypted XForm is encrypted."""
        mocked_now = datetime(2025, 4, 10, 12, 27, tzinfo=tz.utc)
        mock_now.return_value = mocked_now

        self.assertFalse(self.xform.encrypted)
        old_hash = self.xform.hash

        encrypt_xform(xform=self.xform, encrypted_by=self.user)

        self.xform.refresh_from_db()
        json_dict = self.xform.json_dict()
        survey = create_survey_element_from_dict(json_dict)

        self.assertEqual(json_dict.get("public_key"), "fake-pub-key")
        self.assertEqual(json_dict.get("version"), "202504101227")

        self.assertTrue(self.xform.encrypted)
        self.assertEqual(self.xform.xml, survey.to_xml())
        self.assertEqual(self.xform.public_key, self.kms_key.public_key)
        self.assertTrue(self.xform.encrypted)
        self.assertTrue(self.xform.is_managed)
        self.assertEqual(self.xform.version, "202504101227")
        self.assertTrue(self.xform.is_managed)
        # Hash should be updated
        self.assertNotEqual(self.xform.hash, old_hash)

        xform_kms_key_qs = self.xform.kms_keys.filter(
            kms_key=self.kms_key, version=self.xform.version, encrypted_by=self.user
        )

        self.assertTrue(xform_kms_key_qs.exists())
        # A XFormVersion of the new version is created
        self.assertTrue(self.xform.versions.filter(version="202504101227").exists())

    def test_kms_key_not_found(self):
        """No active KMSKey found for an organization."""
        self.kms_key.is_active = False
        self.kms_key.save()

        with self.assertRaises(EncryptionError) as exc_info:
            encrypt_xform(xform=self.xform, encrypted_by=self.user)

        self.assertEqual(
            str(exc_info.exception), "No encryption key found for the organization."
        )

    def test_owner_is_org(self):
        """XForm owner must be an organization user."""
        self.xform.user = self.user
        self.xform.save()

        with self.assertRaises(EncryptionError) as exc_info:
            encrypt_xform(xform=self.xform, encrypted_by=self.user)

        self.assertEqual(
            str(exc_info.exception), "XForm owner is not an organization user."
        )

    def test_encrypted_by_optional(self):
        """encrypted_by is optional."""
        encrypt_xform(self.xform)

        xform_key = self.xform.kms_keys.get(
            kms_key=self.kms_key, version=self.xform.version
        )

        self.assertIsNone(xform_key.encrypted_by)

    def test_should_have_zero_submissions(self):
        """XForm should have zero submissions."""
        self.xform.num_of_submissions = 90
        self.xform.save(update_fields=["num_of_submissions"])

        with self.assertRaises(EncryptionError) as exc_info:
            encrypt_xform(xform=self.xform, encrypted_by=self.user)

        self.assertEqual(str(exc_info.exception), "XForm already has submissions.")

    @patch("onadata.libs.kms.tools._invalidate_xform_list_cache")
    def test_xform_list_cache_invalidated(self, mock_invalidate_xform_list_cache):
        """FormList endpoint cache is invalidated."""
        encrypt_xform(self.xform, encrypted_by=self.user)

        mock_invalidate_xform_list_cache.assert_called_once_with(self.xform)

    def test_override_encryption(self):
        """Override encryption works."""
        self.xform.encrypted = True
        self.xform.save()

        encrypt_xform(self.xform, encrypted_by=self.user, override_encryption=True)

        self.assertEqual(self.xform.versions.count(), 1)

    @patch("django.utils.timezone.now")
    def test_choice_filter_xml_after_encryption(self, mock_now):
        """The XML after encryption is correct for choice filters."""
        mocked_now = datetime(2025, 8, 5, 14, tzinfo=tz.utc)
        mock_now.return_value = mocked_now

        xls_path = os.path.join(
            self.this_directory,
            "fixtures",
            "cascading_selects",
            "new_cascading_select.xlsx",
        )
        self._publish_xls_file_and_set_xform(xls_path, user=self.org.user)

        encrypt_xform(self.xform, encrypted_by=self.user)

        self.xform.refresh_from_db()
        expected_xml = """
<?xml version="1.0"?>
<h:html xmlns="http://www.w3.org/2002/xforms" xmlns:h="http://www.w3.org/1999/xhtml" xmlns:ev="http://www.w3.org/2001/xml-events" xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:jr="http://openrosa.org/javarosa" xmlns:orx="http://openrosa.org/xforms" xmlns:odk="http://www.opendatakit.org/xforms">
	<h:head>
		<h:title>cascading select test</h:title>
		<model odk:xforms-version="1.0.0">
			<submission base64RsaPublicKey="fake-pub-key"/>
			<instance>
				<data id="cascading_select_test" version="202508051400">
					<state/>
					<county/>
					<city/>
					<meta>
						<instanceID/>
					</meta>
				</data>
			</instance>
			<instance id="states">
				<root>
					<item>
						<name>texas</name>
						<label>Texas</label>
					</item>
					<item>
						<name>washington</name>
						<label>Washington</label>
					</item>
				</root>
			</instance>
			<instance id="counties">
				<root>
					<item>
						<name>king</name>
						<label>King</label>
						<state>washington</state>
					</item>
					<item>
						<name>pierce</name>
						<label>Pierce</label>
						<state>washington</state>
					</item>
					<item>
						<name>king</name>
						<label>King</label>
						<state>texas</state>
					</item>
					<item>
						<name>cameron</name>
						<label>Cameron</label>
						<state>texas</state>
					</item>
				</root>
			</instance>
			<instance id="cities">
				<root>
					<item>
						<name>dumont</name>
						<label>Dumont</label>
						<state>texas</state>
						<county>king</county>
					</item>
					<item>
						<name>finney</name>
						<label>Finney</label>
						<state>texas</state>
						<county>king</county>
					</item>
					<item>
						<name>brownsville</name>
						<label>brownsville</label>
						<state>texas</state>
						<county>cameron</county>
					</item>
					<item>
						<name>harlingen</name>
						<label>harlingen</label>
						<state>texas</state>
						<county>cameron</county>
					</item>
					<item>
						<name>seattle</name>
						<label>Seattle</label>
						<state>washington</state>
						<county>king</county>
					</item>
					<item>
						<name>redmond</name>
						<label>Redmond</label>
						<state>washington</state>
						<county>king</county>
					</item>
					<item>
						<name>tacoma</name>
						<label>Tacoma</label>
						<state>washington</state>
						<county>pierce</county>
					</item>
					<item>
						<name>puyallup</name>
						<label>Puyallup</label>
						<state>washington</state>
						<county>pierce</county>
					</item>
				</root>
			</instance>
			<bind nodeset="/data/state" type="string"/>
			<bind nodeset="/data/county" type="string"/>
			<bind nodeset="/data/city" type="string"/>
			<bind nodeset="/data/meta/instanceID" type="string" readonly="true()" jr:preload="uid"/>
		</model>
	</h:head>
	<h:body>
		<select1 ref="/data/state">
			<label>state</label>
			<itemset nodeset="instance(\'states\')/root/item">
				<value ref="name"/>
				<label ref="label"/>
			</itemset>
		</select1>
		<select1 ref="/data/county">
			<label>county</label>
			<itemset nodeset="instance(\'counties\')/root/item[state= /data/state ]">
				<value ref="name"/>
				<label ref="label"/>
			</itemset>
		</select1>
		<select1 ref="/data/city">
			<label>city</label>
			<itemset nodeset="instance(\'cities\')/root/item[state= /data/state  and county= /data/county ]">
				<value ref="name"/>
				<label ref="label"/>
			</itemset>
		</select1>
	</h:body>
</h:html>"""

        self.assertEqual(self._clean_xml(self.xform.xml), self._clean_xml(expected_xml))


@mock_aws
@override_settings(
    KMS_PROVIDER="AWS",
    AWS_ACCESS_KEY_ID="fake-id",
    AWS_SECRET_ACCESS_KEY="fake-secret",
    AWS_KMS_REGION_NAME="us-east-1",
)
class DecryptInstanceTestCase(TestBase):
    """Tests for decrypt_instance."""

    def setUp(self):
        super().setUp()

        self.instance_version = "202502131337"
        self.instance_uuid = "uuid:a10ead67-7415-47da-b823-0947ab8a8ef0"
        self.form_id = "test_valigetta"

        self.org = self._create_organization(
            username="valigetta", name="Valigetta Inc", created_by=self.user
        )
        self.dec_submission_xml = f"""
        <data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx="http://openrosa.org/xforms"
            id="{self.form_id}" version="{self.instance_version}">
            <formhub>
                <uuid>76972fb82e41400c840019938b188ce8</uuid>
            </formhub>
            <sunset>sunset.png</sunset>
            <forest>forest.mp4</forest>
            <meta>
                <instanceID>{self.instance_uuid}</instanceID>
            </meta>
        </data>
        """.strip()
        self.dec_submission_file = BytesIO(self.dec_submission_xml.encode("utf-8"))
        self.dec_media = {
            "sunset.png": BytesIO(b"Fake PNG image data"),
            "forest.mp4": BytesIO(b"Fake MP4 video data"),
        }
        self.dec_aes_key = b"0123456789abcdef0123456789abcdef"
        self.kms_key = create_key(self.org)
        self.enc_aes_key = self._kms_encrypt(
            key_id=self.kms_key.key_id, plain_text=self.dec_aes_key
        )
        enc_signature = self._create_encrypted_signature(
            key_id=self.kms_key.key_id,
            form_id=self.form_id,
            version=self.instance_version,
            enc_aes_key=self.enc_aes_key,
            instance_uuid=self.instance_uuid,
            dec_submission=self.dec_submission_file,
            dec_media=self.dec_media,
        )
        self.enc_key_b64 = base64.b64encode(self.enc_aes_key).decode("utf-8")
        enc_signature_b64 = base64.b64encode(enc_signature).decode("utf-8")

        self.metadata_xml = self._create_encrypted_submission_manifest(
            form_id=self.form_id,
            version=self.instance_version,
            enc_key_b64=self.enc_key_b64,
            instance_uuid=self.instance_uuid,
            enc_signature_b64=enc_signature_b64,
            media_files=["sunset.png.enc", "forest.mp4.enc"],
        )
        self.metadata_xml_file = BytesIO(self.metadata_xml.encode("utf-8"))

        md = """
        | survey  |
        |         | type  | name   | label                |
        |         | photo | sunset | Take photo of sunset |
        |         | video | forest | Take a video of forest|
        """
        self.xform = self._publish_markdown(md, self.user, id_string="nature")
        self.xform.is_managed = True
        self.xform.save(update_fields=["is_managed"])
        survey_type = SurveyType.objects.create(slug="slug-foo")
        self.instance = Instance.objects.create(
            xform=self.xform,
            xml=self.metadata_xml,
            user=self.user,
            survey_type=survey_type,
            checksum=sha256(self.metadata_xml_file.getvalue()).hexdigest(),
        )
        self.instance.refresh_from_db()
        dec_files = [
            ("sunset.png", self.dec_media["sunset.png"]),
            ("forest.mp4", self.dec_media["forest.mp4"]),
            ("submission.xml", self.dec_submission_file),
        ]
        attachments = []

        for index, (name, file) in enumerate(dec_files, start=1):
            enc_file_name = f"{name}.enc"
            enc_file = self._encrypt_submission_file(
                self.dec_aes_key, self.instance_uuid, index, file.getvalue()
            )
            attachment = Attachment(
                instance=self.instance,
                xform=self.xform,
                media_file=File(enc_file, name=enc_file_name),
                mimetype="application/octet-stream",
                extension="enc",
                file_size=len(file.getbuffer()),
                name=enc_file_name,
            )
            attachments.append(attachment)

        Attachment.objects.bulk_create(attachments)

        self.xform.kms_keys.create(version="202502131337", kms_key=self.kms_key)

    def _compute_file_sha256(self, buffer):
        return sha256(buffer.getvalue()).hexdigest()

    @patch(
        "onadata.apps.logger.tasks.adjust_xform_num_of_decrypted_submissions_async.delay"
    )
    def test_decrypt_submission(self, mock_adjust_decrypted_submission_count):
        """Decrypt submission is successful."""
        self.assertTrue(self.instance.is_encrypted)

        decrypt_instance(self.instance)

        self.instance.refresh_from_db()

        # Submission replaced
        self.assertEqual(self.instance.xml, self.dec_submission_xml)
        self.assertEqual(
            self.instance.checksum,
            sha256(self.dec_submission_file.getvalue()).hexdigest(),
        )
        self.assertFalse(self.instance.is_encrypted)
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.SUCCESS
        )
        self.assertEqual(
            self.instance.validation_status, Instance.ValidationStatus.VALID
        )

        # Decrypted media files are saved
        att_qs = Attachment.objects.filter(instance=self.instance).order_by("pk")

        self.assertEqual(att_qs.count(), 5)
        self.assertEqual(att_qs[3].name, "sunset.png")
        self.assertEqual(att_qs[3].extension, "png")
        self.assertEqual(att_qs[3].mimetype, "image/png")
        self.assertEqual(att_qs[3].xform, self.xform)
        self.assertEqual(att_qs[3].user, self.instance.user)

        with att_qs[3].media_file.open("rb") as dec_file:
            buffer = BytesIO(dec_file.read())
            original_file = self.dec_media["sunset.png"]

            self.assertEqual(
                self._compute_file_sha256(buffer),
                self._compute_file_sha256(original_file),
            )
            self.assertEqual(att_qs[3].file_size, len(original_file.getbuffer()))

        self.assertEqual(att_qs[4].name, "forest.mp4")
        self.assertEqual(att_qs[4].extension, "mp4")
        self.assertEqual(att_qs[4].mimetype, "video/mp4")
        self.assertEqual(att_qs[4].xform, self.xform)
        self.assertEqual(att_qs[4].user, self.instance.user)

        with att_qs[4].media_file.open("rb") as dec_file:
            buffer = BytesIO(dec_file.read())
            original_file = self.dec_media["forest.mp4"]

            self.assertEqual(
                self._compute_file_sha256(buffer),
                self._compute_file_sha256(original_file),
            )
            self.assertEqual(att_qs[4].file_size, len(original_file.getbuffer()))

        # Encrypted media files are soft deleted
        self.assertEqual(att_qs.filter(deleted_at__isnull=False).count(), 3)
        self.assertIsNotNone(att_qs.get(name="sunset.png.enc").deleted_at)
        self.assertIsNotNone(att_qs.get(name="forest.mp4.enc").deleted_at)
        self.assertIsNotNone(att_qs.get(name="submission.xml.enc").deleted_at)
        # Old submission is stored in history
        history_qs = self.instance.submission_history.all()

        self.assertEqual(history_qs.count(), 1)

        history = history_qs.first()

        self.assertEqual(history.xml, self.metadata_xml)
        self.assertEqual(
            history.checksum, sha256(self.metadata_xml_file.getvalue()).hexdigest()
        )

        # XForm decrypted submission count is incremented
        mock_adjust_decrypted_submission_count.assert_called_once_with(
            self.xform.pk, delta=1
        )

    @patch(
        "onadata.apps.logger.tasks.adjust_xform_num_of_decrypted_submissions_async.delay"
    )
    def test_overlapping_decryptions_decrypt_once(
        self, mock_adjust_decrypted_submission_count
    ):
        """Submission loaded by two decryptions at once is decrypted once."""
        first = Instance.objects.get(pk=self.instance.pk)
        second = Instance.objects.get(pk=self.instance.pk)

        decrypt_instance(first)
        decrypt_instance(second)

        self.instance.refresh_from_db()
        self.assertEqual(self.instance.xml, self.dec_submission_xml)
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.SUCCESS
        )
        self.assertEqual(
            sorted(
                self.instance.attachments.filter(deleted_at__isnull=True).values_list(
                    "name", flat=True
                )
            ),
            ["forest.mp4", "sunset.png"],
        )
        self.assertEqual(self.instance.attachments.count(), 5)
        self.assertEqual(self.instance.submission_history.count(), 1)
        mock_adjust_decrypted_submission_count.assert_called_once_with(
            self.xform.pk, delta=1
        )

    @patch(
        "onadata.apps.logger.tasks.adjust_xform_num_of_decrypted_submissions_async.delay"
    )
    def test_submission_edited_before_decryption_started(
        self, mock_adjust_decrypted_submission_count
    ):
        """A copy loaded before an edit leaves the edit to its own decryption."""
        Instance.objects.filter(pk=self.instance.pk).update(checksum="edited-checksum")

        decrypt_instance(self.instance)

        self.instance.refresh_from_db()
        self.assertEqual(self.instance.xml, self.metadata_xml)
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.PENDING
        )
        self.assertEqual(
            self.instance.attachments.filter(deleted_at__isnull=True).count(), 3
        )
        mock_adjust_decrypted_submission_count.assert_not_called()

    @patch("onadata.libs.kms.tools.decrypt_submission")
    @patch(
        "onadata.apps.logger.tasks.adjust_xform_num_of_decrypted_submissions_async.delay"
    )
    def test_submission_edited_while_being_decrypted(
        self, mock_adjust_decrypted_submission_count, mock_decrypt_submission
    ):
        """An edit saved while the submission is being decrypted is kept."""

        def edit_then_decrypt(**kwargs):
            Instance.objects.filter(pk=self.instance.pk).update(
                checksum="edited-checksum",
                decryption_status=Instance.DecryptionStatus.PENDING,
            )
            return decrypt_submission(**kwargs)

        mock_decrypt_submission.side_effect = edit_then_decrypt

        decrypt_instance(self.instance)

        self.instance.refresh_from_db()
        self.assertEqual(self.instance.xml, self.metadata_xml)
        self.assertEqual(self.instance.checksum, "edited-checksum")
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.PENDING
        )
        self.assertEqual(
            self.instance.attachments.filter(deleted_at__isnull=True).count(), 3
        )
        self.assertEqual(self.instance.submission_history.count(), 0)
        mock_adjust_decrypted_submission_count.assert_not_called()

    def test_validation_status_not_valid(self):
        """Submission not matching its signature is recorded as not valid."""
        mismatched_signature = self._create_encrypted_signature(
            key_id=self.kms_key.key_id,
            form_id=self.form_id,
            version=self.instance_version,
            enc_aes_key=self.enc_aes_key,
            instance_uuid=self.instance_uuid,
            dec_submission=BytesIO(b"Content that was never submitted"),
            dec_media=self.dec_media,
        )
        mismatched_xml = self._create_encrypted_submission_manifest(
            form_id=self.form_id,
            version=self.instance_version,
            enc_key_b64=self.enc_key_b64,
            instance_uuid=self.instance_uuid,
            enc_signature_b64=base64.b64encode(mismatched_signature).decode("utf-8"),
            media_files=["sunset.png.enc", "forest.mp4.enc"],
        )
        Instance.objects.filter(pk=self.instance.pk).update(
            xml=mismatched_xml,
            checksum=sha256(mismatched_xml.encode("utf-8")).hexdigest(),
        )
        self.instance.refresh_from_db()

        with self.assertLogs("onadata.libs.kms.tools", level="WARNING") as logs:
            decrypt_instance(self.instance)

        self.instance.refresh_from_db()

        # Decrypted submission is kept
        self.assertEqual(self.instance.xml, self.dec_submission_xml)
        self.assertFalse(self.instance.is_encrypted)
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.SUCCESS
        )
        self.assertEqual(
            self.instance.validation_status, Instance.ValidationStatus.NOT_VALID
        )
        self.assertIn(str(self.instance.pk), logs.output[0])

    def test_validation_status_not_validated(self):
        """Submission carrying no signature is recorded as not validated."""
        unsigned_xml = self._create_encrypted_submission_manifest(
            form_id=self.form_id,
            version=self.instance_version,
            enc_key_b64=self.enc_key_b64,
            instance_uuid=self.instance_uuid,
            enc_signature_b64=None,
            media_files=["sunset.png.enc", "forest.mp4.enc"],
        )
        Instance.objects.filter(pk=self.instance.pk).update(
            xml=unsigned_xml,
            checksum=sha256(unsigned_xml.encode("utf-8")).hexdigest(),
        )
        self.instance.refresh_from_db()

        decrypt_instance(self.instance)

        self.instance.refresh_from_db()

        self.assertEqual(self.instance.xml, self.dec_submission_xml)
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.SUCCESS
        )
        self.assertEqual(
            self.instance.validation_status, Instance.ValidationStatus.NOT_VALIDATED
        )

    @patch(
        "onadata.apps.logger.tasks.adjust_xform_num_of_decrypted_submissions_async.delay"
    )
    def test_decrypt_edited_submission_skips_increment(
        self, mock_adjust_decrypted_submission_count
    ):
        """Decrypting an edited submission does not increment count."""
        # Create prior history to simulate an edit
        InstanceHistory.objects.create(
            checksum=self.instance.checksum,
            xml=self.instance.xml,
            xform_instance=self.instance,
            uuid=self.instance.uuid,
            submission_date=self.instance.date_created,
        )

        decrypt_instance(self.instance)

        self.instance.refresh_from_db()

        # Decryption succeeds
        self.assertFalse(self.instance.is_encrypted)
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.SUCCESS
        )

        # History now has 2 entries: the pre-existing one + the one created by decrypt
        self.assertEqual(self.instance.submission_history.count(), 2)

        # XForm decrypted submission count is NOT incremented for edits
        mock_adjust_decrypted_submission_count.assert_not_called()

    @patch(
        "onadata.apps.logger.tasks.adjust_xform_num_of_decrypted_submissions_async.delay"
    )
    def test_decrypt_keeps_deleted_at_of_deleted_attachments(self, *_mocks):
        """Decryption does not change when earlier deleted attachments were deleted."""
        deleted_at = timezone.now() - timedelta(days=1)
        deleted_attachment = Attachment.objects.create(
            instance=self.instance,
            xform=self.xform,
            name="old.jpg",
            mimetype="image/jpeg",
            media_file=File(BytesIO(b"fake-content"), name="old.jpg"),
            deleted_at=deleted_at,
        )

        decrypt_instance(self.instance)

        deleted_attachment.refresh_from_db()
        self.assertEqual(deleted_attachment.deleted_at, deleted_at)

    def test_decrypt_excludes_soft_deleted_attachments(self):
        """Decryption only processes active (non-deleted) attachments."""
        # Soft-delete 1 attachment
        self.instance.attachments.filter(name="sunset.png.enc").update(
            deleted_at=timezone.now()
        )

        with self.assertRaises(DecryptionError) as exc_info:
            decrypt_instance(self.instance)

        self.assertEqual(
            str(exc_info.exception),
            "Media file sunset.png.enc not found in provided files.",
        )

    def test_unencrypted_submission(self):
        """Unencrypted Instance is left unchanged."""
        self._publish_transportation_form_and_submit_instance()
        instance = Instance.objects.order_by("-date_created").first()
        old_xml = instance.xml
        old_date_modified = instance.date_modified

        decrypt_instance(instance)

        instance.refresh_from_db()

        self.assertEqual(instance.xml, old_xml)
        self.assertEqual(instance.date_modified, old_date_modified)
        self.assertEqual(
            instance.decryption_status, Instance.DecryptionStatus.UNMANAGED
        )

    @patch(
        "onadata.apps.logger.tasks.adjust_xform_num_of_decrypted_submissions_async.delay"
    )
    def test_submission_being_decrypted(self, mock_adjust_decrypted_submission_count):
        """Submission another decryption has claimed is left unchanged."""
        Instance.objects.filter(pk=self.instance.pk).update(
            decryption_status=Instance.DecryptionStatus.IN_PROGRESS
        )

        decrypt_instance(self.instance)

        self.instance.refresh_from_db()
        self.assertEqual(self.instance.xml, self.metadata_xml)
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.IN_PROGRESS
        )
        self.assertEqual(
            self.instance.attachments.filter(deleted_at__isnull=True).count(), 3
        )
        mock_adjust_decrypted_submission_count.assert_not_called()

    def test_key_disabled(self):
        """Decryption fails if encryption key is disabled."""
        # Disable key
        self.kms_key.disabled_at = timezone.now()
        self.kms_key.save()

        old_xml = self.instance.xml

        with self.assertRaises(DecryptionError) as exc_info:
            decrypt_instance(self.instance)

        self.assertEqual(str(exc_info.exception), "KMSKey is disabled.")

        self.instance.refresh_from_db()

        # No change in XML
        self.assertEqual(self.instance.xml, old_xml)
        # Decryption status is updated to failed
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.FAILED
        )
        self.assertEqual(
            self.instance.json.get("_decryption_error"), "KMS_KEY_DISABLED"
        )

    def test_key_disabled_after_edit(self):
        """A decryption error does not overwrite an edit saved meanwhile."""
        self.kms_key.disabled_at = timezone.now()
        self.kms_key.save()
        edited_json = {**self.instance.json, "edited": True}
        get_key = XFormKey.objects.get

        def edit_then_get_key(**kwargs):
            Instance.objects.filter(pk=self.instance.pk).update(
                checksum="edited-checksum",
                json=edited_json,
                decryption_status=Instance.DecryptionStatus.PENDING,
            )
            return get_key(**kwargs)

        with patch.object(XFormKey.objects, "get", side_effect=edit_then_get_key):
            with self.assertRaises(DecryptionError):
                decrypt_instance(self.instance)

        self.instance.refresh_from_db()
        self.assertEqual(self.instance.json, edited_json)
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.PENDING
        )

    def test_encryption_key_not_found(self):
        """Decryption fails if key that encrypted the Instance version not found."""
        xform_key = self.xform.kms_keys.first()
        xform_key.version = "202505131337"  # Update the version
        xform_key.save()

        old_xml = self.instance.xml

        with self.assertRaises(DecryptionError) as exc_info:
            decrypt_instance(self.instance)

        self.assertEqual(
            str(exc_info.exception), "KMSKey used for encryption not found."
        )

        self.instance.refresh_from_db()

        # No change in XML
        self.assertEqual(self.instance.xml, old_xml)
        # Decryption status is updated to failed
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.FAILED
        )
        self.assertEqual(
            self.instance.json.get("_decryption_error"), "KMS_KEY_NOT_FOUND"
        )

    def test_decryption_failure(self):
        """Decryption failure is handled."""
        # Corrupt the encrypted submission so decryption yields invalid padding
        attachment = self.instance.attachments.get(name="submission.xml.enc")
        attachment.media_file.save(
            "submission.xml.enc", File(BytesIO(b"\x00" * 32)), save=True
        )

        old_xml = self.instance.xml

        with self.assertRaises(DecryptionError) as exc_info:
            decrypt_instance(self.instance)

        self.assertIn("Invalid padding", str(exc_info.exception))

        self.instance.refresh_from_db()

        # No change in XML
        self.assertEqual(self.instance.xml, old_xml)
        # Decryption status is updated to failed
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.FAILED
        )
        self.assertEqual(
            self.instance.json.get("_decryption_error"), "INVALID_SUBMISSION"
        )

    def test_decrypted_submission_not_valid_utf8(self):
        """Decryption fails if the submission plaintext is not valid UTF-8."""
        # A wrongly generated IV decrypts to bytes that are not valid
        # UTF-8. Encrypt such bytes as the submission
        attachment = self.instance.attachments.get(name="submission.xml.enc")
        enc_file = self._encrypt_submission_file(
            self.dec_aes_key,
            self.instance_uuid,
            3,
            b"\xf8" + self.dec_submission_xml.encode("utf-8"),
        )
        attachment.media_file.save("submission.xml.enc", File(enc_file), save=True)

        old_xml = self.instance.xml

        with self.assertRaises(DecryptionError) as exc_info:
            decrypt_instance(self.instance)

        self.assertEqual(str(exc_info.exception), "Corrupted data.")

        self.instance.refresh_from_db()

        self.assertEqual(self.instance.xml, old_xml)
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.FAILED
        )
        self.assertEqual(
            self.instance.json.get("_decryption_error"), "INVALID_SUBMISSION"
        )

    def _get_stored_files(self):
        """Return the name and content of each file in the attachments folder"""
        media_file = self.instance.attachments.first().media_file
        folder = os.path.dirname(media_file.name)
        stored_files = {}

        for name in media_file.storage.listdir(folder)[1]:
            with media_file.storage.open(os.path.join(folder, name), "rb") as file:
                stored_files[name] = file.read()

        return stored_files

    def _add_invalid_entity_id(self):
        """Make the encrypted submission update an entity with an invalid ID"""
        entity_list = EntityList.objects.create(
            name="trees", project=self.xform.project
        )
        RegistrationForm.objects.create(entity_list=entity_list, xform=self.xform)
        attachment = self.instance.attachments.get(name="submission.xml.enc")
        enc_file = self._encrypt_submission_file(
            self.dec_aes_key,
            self.instance_uuid,
            3,
            self.dec_submission_xml.replace(
                "</meta>", '<entity dataset="trees" id="12345" update="1"/></meta>'
            ).encode("utf-8"),
        )
        attachment.media_file.save("submission.xml.enc", File(enc_file), save=True)

    def test_decrypted_submission_invalid_entity_id(self):
        """Decryption fails if an entity update has an invalid ID."""
        self._add_invalid_entity_id()
        old_xml = self.instance.xml
        old_files = self._get_stored_files()

        for review in ("false", "true"):
            with self.subTest(review=review):
                MetaData.submission_review(self.xform, review)
                Instance.objects.filter(pk=self.instance.pk).update(
                    decryption_status=Instance.DecryptionStatus.PENDING, json={}
                )
                instance = Instance.objects.get(pk=self.instance.pk)

                with self.assertRaises(DecryptionError):
                    decrypt_instance(instance)

                instance = Instance.objects.get(pk=self.instance.pk)
                self.assertEqual(instance.xml, old_xml)
                self.assertEqual(
                    instance.decryption_status, Instance.DecryptionStatus.FAILED
                )
                self.assertEqual(
                    instance.json.get("_decryption_error"), "INVALID_SUBMISSION"
                )
                self.assertFalse(instance.submission_history.exists())
                self.assertEqual(
                    instance.attachments.filter(deleted_at__isnull=True).count(), 3
                )
                # Decrypted media is deleted and encrypted files are unchanged
                self.assertEqual(self._get_stored_files(), old_files)

    def test_attachment_error_deletes_decrypted_media(self):
        """Decrypted media is deleted if saving its attachment fails."""
        old_files = self._get_stored_files()

        def fail(instance, **kwargs):
            if instance.name == "forest.mp4":
                raise DatabaseError("Attachment not saved")

        post_save.connect(fail, sender=Attachment)
        self.addCleanup(post_save.disconnect, fail, sender=Attachment)

        with self.assertRaises(DatabaseError):
            decrypt_instance(self.instance)

        self.assertEqual(self._get_stored_files(), old_files)
        self.instance.refresh_from_db()
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.PENDING
        )

    def test_decrypted_media_not_deleted(self):
        """A storage error during cleanup does not hide the decryption failure."""
        self._add_invalid_entity_id()

        with patch(
            "django.core.files.storage.FileSystemStorage.delete",
            side_effect=OSError("Storage unavailable"),
        ) as mock_delete:
            with self.assertRaises(DecryptionError):
                decrypt_instance(self.instance)

        self.assertEqual(mock_delete.call_count, 2)
        self.instance.refresh_from_db()
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.FAILED
        )
        self.assertEqual(
            self.instance.json.get("_decryption_error"), "INVALID_SUBMISSION"
        )

    def test_encryption_unmanaged(self):
        """Decryption fails if encryption is not using managed keys."""
        self.xform.kms_keys.all().delete()
        self.xform.is_managed = False
        self.xform.save()
        old_xml = self.instance.xml
        old_date_modified = self.instance.date_modified
        self.instance.refresh_from_db()

        with self.assertRaises(DecryptionError) as exc_info:
            decrypt_instance(self.instance)

        self.assertEqual(
            str(exc_info.exception), "Encryption is not using managed keys."
        )

        self.instance.refresh_from_db()

        # No update was made to Instance
        self.assertEqual(self.instance.xml, old_xml)
        self.assertEqual(self.instance.date_modified, old_date_modified)
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.PENDING
        )
        self.assertIsNone(self.instance.json.get("_decryption_error"))

    @patch(
        "onadata.apps.logger.tasks.adjust_xform_num_of_decrypted_submissions_async.delay"
    )
    def test_decrypt_inactive_form(self, mock_adjust_decrypted_submission_count):
        """Decryption succeeds even when the form is inactive."""
        self.xform.downloadable = False
        self.xform.save(update_fields=["downloadable"])
        self.instance.refresh_from_db()

        decrypt_instance(self.instance)

        self.instance.refresh_from_db()

        self.assertFalse(self.instance.is_encrypted)
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.SUCCESS
        )
        self.assertEqual(self.instance.xml, self.dec_submission_xml)
        mock_adjust_decrypted_submission_count.assert_called_once_with(
            self.xform.pk, delta=1
        )

    @patch("onadata.libs.kms.tools.decrypt_submission")
    def test_kms_connection_error(self, mock_decrypt_submission):
        """Decryption waits for KMS to be reachable."""
        mock_decrypt_submission.side_effect = ValigettaConnectionException

        with self.assertRaises(ValigettaConnectionException):
            decrypt_instance(self.instance)

        self.instance.refresh_from_db()
        self.assertEqual(self.instance.xml, self.metadata_xml)
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.PENDING
        )

    def test_media_not_all_received(self):
        """Decryption waits for all media to be received."""
        self.instance.media_all_received = False
        self.instance.save()

        with self.assertRaises(NotAllMediaReceivedError) as exc_info:
            decrypt_instance(self.instance)

        self.assertEqual(
            str(exc_info.exception), "Not all media files have been received."
        )
        self.instance.refresh_from_db()
        self.assertEqual(
            self.instance.decryption_status, Instance.DecryptionStatus.PENDING
        )
        self.assertEqual(
            self.instance.json.get("_decryption_error"), "NOT_ALL_MEDIA_RECEIVED"
        )


class DisableXFormEncryptionTestCase(TestBase):
    """Tetss for `disable_xform_encryption`"""

    def setUp(self):
        super().setUp()

        self.org = self._create_organization(
            username="valigetta", name="Valigetta Inc", created_by=self.user
        )
        self.content_type = ContentType.objects.get_for_model(self.org)
        self.kms_key = KMSKey.objects.create(
            key_id="fake-key-id",
            description="Key-2025-04-03",
            public_key="fake-pub-key",
            content_type=self.content_type,
            object_id=self.org.pk,
            provider=KMSKey.KMSProvider.AWS,
        )
        self._publish_transportation_form()
        # Transfer xform to organization
        self.xform.user = self.org.user
        self.xform.save()

    def test_encryption_disabled(self):
        """Disabling XForm encryption works"""
        # Encrypt XForm
        self._encrypt_xform(self.xform, self.kms_key)
        self.xform.refresh_from_db()

        old_hash = self.xform.hash

        with patch("django.utils.timezone.now") as mock_now:
            mocked_now = datetime(2025, 4, 10, 10, 38, tzinfo=tz.utc)
            mock_now.return_value = mocked_now

            disable_xform_encryption(self.xform, disabled_by=self.user)

        self.xform.refresh_from_db()
        json_dict = self.xform.json_dict()
        survey = create_survey_element_from_dict(json_dict)

        self.assertIsNone(json_dict.get("public_key"))
        self.assertEqual(json_dict.get("version"), "202504101038")
        self.assertFalse(self.xform.encrypted)
        self.assertFalse(self.xform.is_managed)
        self.assertIsNone(self.xform.public_key)
        self.assertEqual(self.xform.version, "202504101038")
        self.assertEqual(self.xform.xml, survey.to_xml())
        self.assertNotEqual(self.xform.hash, old_hash)

        # New version is recorded
        xform_version_qs = self.xform.versions.filter(version="202504101038")

        self.assertTrue(xform_version_qs.exists())

        version = xform_version_qs.first()

        self.assertEqual(version.xml, self.xform.xml)
        self.assertEqual(version.created_by, self.user)

    def test_should_have_zero_submissions(self):
        """XForm should have zero submissions."""
        # Encrypt XForm
        self._encrypt_xform(self.xform, self.kms_key)

        self.xform.num_of_submissions = 90
        self.xform.save(update_fields=["num_of_submissions"])

        with self.assertRaises(EncryptionError) as exc_info:
            disable_xform_encryption(self.xform, disabled_by=self.user)

        self.assertEqual(str(exc_info.exception), "XForm already has submissions.")

    def test_should_be_encrypted(self):
        """Unencrypted XForm is ignored."""
        old_version = self.xform.version
        disable_xform_encryption(self.xform, disabled_by=self.user)

        self.xform.refresh_from_db()

        self.assertEqual(self.xform.version, old_version)

    def test_non_kms_encryption(self):
        """XForm not encrypted via managed keys rejected."""
        self.xform.public_key = "fake-public-key"
        self.xform.save()

        with self.assertRaises(EncryptionError) as exc_info:
            disable_xform_encryption(self.xform, disabled_by=self.user)

        self.assertEqual(
            str(exc_info.exception), "XForm encryption is not via managed keys."
        )

    def test_disabled_by_optional(self):
        """disabled_by is optional."""
        # Encrypt XForm
        self._encrypt_xform(self.xform, self.kms_key)

        with patch("django.utils.timezone.now") as mock_now:
            mocked_now = datetime(2025, 4, 10, 10, 38, tzinfo=tz.utc)
            mock_now.return_value = mocked_now

            disable_xform_encryption(self.xform)

        xform_version_qs = self.xform.versions.filter(version="202504101038")

        self.assertTrue(xform_version_qs.exists())

        version = xform_version_qs.first()

        self.assertIsNone(version.created_by)

    @patch("onadata.libs.kms.tools._invalidate_xform_list_cache")
    def test_xform_list_cache_invalidated(self, mock_invalidate_xform_list_cache):
        """FormList endpoint cache is invalidated."""
        # Encrypt XForm
        self._encrypt_xform(self.xform, self.kms_key)

        disable_xform_encryption(self.xform)

        mock_invalidate_xform_list_cache.assert_called_once_with(self.xform)

    def test_choice_filter_xml_after_disabling_encryption(self):
        """The XML after disabling encryption is correct for choice filters."""
        xls_path = os.path.join(
            self.this_directory,
            "fixtures",
            "cascading_selects",
            "new_cascading_select.xlsx",
        )
        self._publish_xls_file_and_set_xform(xls_path, user=self.org.user)
        self._encrypt_xform(self.xform, self.kms_key)
        self.xform.refresh_from_db()

        # Confirm that form was encrypted
        self.assertTrue(self.xform.encrypted)

        with patch("django.utils.timezone.now") as mock_now:
            mocked_now = datetime(2025, 8, 5, 17, tzinfo=tz.utc)
            mock_now.return_value = mocked_now

            disable_xform_encryption(self.xform)

        self.xform.refresh_from_db()
        # Confirm encryption was disabled
        self.assertFalse(self.xform.encrypted)
        expected_xml = """
<?xml version="1.0"?>
<h:html xmlns="http://www.w3.org/2002/xforms" xmlns:h="http://www.w3.org/1999/xhtml" xmlns:ev="http://www.w3.org/2001/xml-events" xmlns:xsd="http://www.w3.org/2001/XMLSchema" xmlns:jr="http://openrosa.org/javarosa" xmlns:orx="http://openrosa.org/xforms" xmlns:odk="http://www.opendatakit.org/xforms">
	<h:head>
		<h:title>cascading select test</h:title>
		<model odk:xforms-version="1.0.0">
			<instance>
				<data id="cascading_select_test" version="202508051700">
					<state/>
					<county/>
					<city/>
					<meta>
						<instanceID/>
					</meta>
				</data>
			</instance>
			<instance id="states">
				<root>
					<item>
						<name>texas</name>
						<label>Texas</label>
					</item>
					<item>
						<name>washington</name>
						<label>Washington</label>
					</item>
				</root>
			</instance>
			<instance id="counties">
				<root>
					<item>
						<name>king</name>
						<label>King</label>
						<state>washington</state>
					</item>
					<item>
						<name>pierce</name>
						<label>Pierce</label>
						<state>washington</state>
					</item>
					<item>
						<name>king</name>
						<label>King</label>
						<state>texas</state>
					</item>
					<item>
						<name>cameron</name>
						<label>Cameron</label>
						<state>texas</state>
					</item>
				</root>
			</instance>
			<instance id="cities">
				<root>
					<item>
						<name>dumont</name>
						<label>Dumont</label>
						<state>texas</state>
						<county>king</county>
					</item>
					<item>
						<name>finney</name>
						<label>Finney</label>
						<state>texas</state>
						<county>king</county>
					</item>
					<item>
						<name>brownsville</name>
						<label>brownsville</label>
						<state>texas</state>
						<county>cameron</county>
					</item>
					<item>
						<name>harlingen</name>
						<label>harlingen</label>
						<state>texas</state>
						<county>cameron</county>
					</item>
					<item>
						<name>seattle</name>
						<label>Seattle</label>
						<state>washington</state>
						<county>king</county>
					</item>
					<item>
						<name>redmond</name>
						<label>Redmond</label>
						<state>washington</state>
						<county>king</county>
					</item>
					<item>
						<name>tacoma</name>
						<label>Tacoma</label>
						<state>washington</state>
						<county>pierce</county>
					</item>
					<item>
						<name>puyallup</name>
						<label>Puyallup</label>
						<state>washington</state>
						<county>pierce</county>
					</item>
				</root>
			</instance>
			<bind nodeset="/data/state" type="string"/>
			<bind nodeset="/data/county" type="string"/>
			<bind nodeset="/data/city" type="string"/>
			<bind nodeset="/data/meta/instanceID" type="string" readonly="true()" jr:preload="uid"/>
		</model>
	</h:head>
	<h:body>
		<select1 ref="/data/state">
			<label>state</label>
			<itemset nodeset="instance(\'states\')/root/item">
				<value ref="name"/>
				<label ref="label"/>
			</itemset>
		</select1>
		<select1 ref="/data/county">
			<label>county</label>
			<itemset nodeset="instance(\'counties\')/root/item[state= /data/state ]">
				<value ref="name"/>
				<label ref="label"/>
			</itemset>
		</select1>
		<select1 ref="/data/city">
			<label>city</label>
			<itemset nodeset="instance(\'cities\')/root/item[state= /data/state  and county= /data/county ]">
				<value ref="name"/>
				<label ref="label"/>
			</itemset>
		</select1>
	</h:body>
</h:html>"""

        self.assertEqual(self._clean_xml(self.xform.xml), self._clean_xml(expected_xml))


class CleanPublicKeyTestCase(TestBase):
    """Tests for `clean_public_key`"""

    def setUp(self):
        super().setUp()

        self.public_key = """
-----BEGIN PUBLIC KEY-----
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAxNlbF920Dj7CYsKYrxcK
PL0PatubLO2OhcMCpHgdbpGZscbWVAcXNkdjhmPhTuVPXmOa2Wjwe4ZkRfXJW2Iv
lvPm//UIWXhXUsNQaB9P
X4yxLWC0fZQ9T3ito8PcZ1nS+B39HYMkRSn9K5r65zRi
SZhwvTkhcwq7Cea+wX3UT/pfEx62Z8GZ3E8iiYrIcNv2DM+x+0yYmQEboXq1tlKE
twkF965z9mUTyXYfinrrHVx7xXhz1jbiWyOvTpiY8aAC35EaV3h/MdNXKk7WznJi
xdM
nhMo+jI88L3qfm4/rtWKuQ9/a268phlNj34uQeoDDHuRViQo00L5meE/pFptm
7QIDAQAB
-----END PUBLIC KEY-----"""

        self.clean_key = """
MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAxNlbF920Dj7CYsKYrxcK
PL0PatubLO2OhcMCpHgdbpGZscbWVAcXNkdjhmPhTuVPXmOa2Wjwe4ZkRfXJW2Iv
lvPm//UIWXhXUsNQaB9P
X4yxLWC0fZQ9T3ito8PcZ1nS+B39HYMkRSn9K5r65zRi
SZhwvTkhcwq7Cea+wX3UT/pfEx62Z8GZ3E8iiYrIcNv2DM+x+0yYmQEboXq1tlKE
twkF965z9mUTyXYfinrrHVx7xXhz1jbiWyOvTpiY8aAC35EaV3h/MdNXKk7WznJi
xdM
nhMo+jI88L3qfm4/rtWKuQ9/a268phlNj34uQeoDDHuRViQo00L5meE/pFptm
7QIDAQAB"""

    def test_public_key_with_headers(self):
        """Clean public key with headers and footers works"""
        cleaned_key = clean_public_key(self.public_key)

        self.assertEqual(cleaned_key, self.clean_key.strip())

    def test_public_key_without_headers(self):
        """Clean public key without headers and footers works"""
        cleaned_key = clean_public_key(self.clean_key)

        self.assertEqual(cleaned_key, self.clean_key.strip())


@override_settings(
    KMS_GRACE_PERIOD_DURATION=timedelta(days=30),
    DEFAULT_FROM_EMAIL="test@example.com",
)
@patch("onadata.libs.kms.tools.send_mass_mail")
class SendKeyRotationReminderTestCase(TestBase):
    """Tests for `send_key_rotation_reminder`"""

    def setUp(self):
        super().setUp()

        self.org = self._create_organization(
            username="valigetta", name="Valigetta Inc", created_by=self.user
        )
        self.user.email = "bob@example.com"
        self.user.save()
        self.content_type = ContentType.objects.get_for_model(self.org)
        self.kms_key = KMSKey.objects.create(
            key_id="fake-key-id",
            description="Key-2025-04-29",
            public_key="fake-pub-key",
            content_type=self.content_type,
            object_id=self.org.pk,
            provider=KMSKey.KMSProvider.AWS,
            expiry_date=timezone.now() + timedelta(weeks=2),
        )
        self.friendly_date = lambda date: f"{date.strftime('%d %b, %Y %I:%M %p')} UTC"
        self.html_message = render_to_string(
            "organization/key_rotation_reminder.html",
            {
                "organization_name": self.org.name,
                "rotation_date": self.friendly_date(self.kms_key.expiry_date),
                "grace_end_date": self.friendly_date(
                    self.kms_key.expiry_date + timedelta(days=30)
                ),
                "deployment_name": "Ona",
            },
        )

    @override_settings(KMS_ROTATION_REMINDER_DURATION=timedelta(weeks=2))
    @patch("onadata.libs.kms.tools._get_org_owners_emails")
    def test_send_key_rotation_reminder(
        self, mock_get_org_owners_emails, mock_send_mass_mail
    ):
        """Send key rotation notification works"""
        alice = self._create_user("alice", "alice", False)
        alice.email = "alice@example.com"
        alice.save()

        mock_get_org_owners_emails.return_value = [self.user.email, alice.email]

        send_key_rotation_reminder()

        mass_mail_data = (
            (
                "Key Rotation for Organization: Valigetta Inc",
                strip_tags(self.html_message),
                self.html_message,
                "test@example.com",
                ["bob@example.com", "alice@example.com"],
            ),
        )

        mock_send_mass_mail.assert_called_once_with(mass_mail_data)

    @patch("onadata.libs.kms.tools._get_org_owners_emails")
    def test_no_organization_owners(
        self, mock_get_org_owners_emails, mock_send_mass_mail
    ):
        """Notification is not sent if no organization owners found."""
        mock_get_org_owners_emails.return_value = []

        send_key_rotation_reminder()

        mock_send_mass_mail.assert_not_called()

    def test_no_keys_to_notify(self, mock_send_mass_mail):
        """Notification is not sent if no keys to notify."""
        self.kms_key.expiry_date = timezone.now() - timedelta(days=1)
        self.kms_key.save()

        send_key_rotation_reminder()
        mock_send_mass_mail.assert_not_called()

    @patch("django.utils.timezone.now")
    def test_default_notification_duration(self, mock_now, mock_send_mass_mail):
        """Default notification duration is 2 weeks."""
        mock_now.return_value = datetime(2026, 6, 26, 1, 40, tzinfo=tz.utc)
        self.kms_key.expiry_date = mock_now.return_value + timedelta(weeks=2)
        self.kms_key.save()

        send_key_rotation_reminder()

        mock_send_mass_mail.assert_called_once()

    def test_custom_deployment_name(self, mock_send_mass_mail):
        """Custom deployment name is used."""
        with override_settings(DEPLOYMENT_NAME="ToolBox"):
            send_key_rotation_reminder()

        html_message = render_to_string(
            "organization/key_rotation_reminder.html",
            {
                "organization_name": self.org.name,
                "rotation_date": self.friendly_date(self.kms_key.expiry_date),
                "grace_end_date": self.friendly_date(
                    self.kms_key.expiry_date + timedelta(days=30)
                ),
                "deployment_name": "ToolBox",
            },
        )
        mass_mail_data = (
            (
                "Key Rotation for Organization: Valigetta Inc",
                strip_tags(html_message),
                html_message,
                "test@example.com",
                ["bob@example.com"],
            ),
        )
        mock_send_mass_mail.assert_called_once_with(mass_mail_data)

    def test_rotated_key_is_ignored(self, mock_send_mass_mail):
        """Already rotated key is ignored."""
        self.kms_key.rotated_at = timezone.now()
        self.kms_key.save()

        send_key_rotation_reminder()
        mock_send_mass_mail.assert_not_called()

    def test_disabled_key_is_ignored(self, mock_send_mass_mail):
        """Disabled key is ignored."""
        self.kms_key.disabled_at = timezone.now()
        self.kms_key.save()

        send_key_rotation_reminder()
        mock_send_mass_mail.assert_not_called()

    @override_settings(KMS_ROTATION_REMINDER_DURATION=timedelta(weeks=2))
    @patch("onadata.libs.kms.tools._get_org_owners_emails")
    def test_expiry_date_gt_duration(
        self, mock_get_org_owners_emails, mock_send_mass_mail
    ):
        """Notification not sent if expiry date > target date."""
        mock_get_org_owners_emails.return_value = [self.user.email]

        self.kms_key.expiry_date = timezone.now() + timedelta(weeks=2, days=1)
        self.kms_key.save()

        send_key_rotation_reminder()

        mock_send_mass_mail.assert_not_called()

    @override_settings(KMS_ROTATION_REMINDER_DURATION=timedelta(weeks=2))
    @patch("onadata.libs.kms.tools._get_org_owners_emails")
    def test_expiry_date_lt_duration(
        self, mock_get_org_owners_emails, mock_send_mass_mail
    ):
        """Notification not sent if expiry date < target date"""
        mock_get_org_owners_emails.return_value = [self.user.email]

        self.kms_key.expiry_date = timezone.now() + timedelta(weeks=1, days=6)
        self.kms_key.save()

        send_key_rotation_reminder()

        mock_send_mass_mail.assert_not_called()


@override_settings(DEFAULT_FROM_EMAIL="test@example.com")
@patch("onadata.libs.kms.tools.send_mass_mail")
class SendKeyGraceExpiryReminderTestCase(TestBase):
    """Tests for `send_key_grace_expiry_reminder`"""

    def setUp(self):
        super().setUp()

        self.org = self._create_organization(
            username="valigetta", name="Valigetta Inc", created_by=self.user
        )
        self.user.email = "bob@example.com"
        self.user.save()
        self.content_type = ContentType.objects.get_for_model(self.org)

        self.kms_key = KMSKey.objects.create(
            key_id="fake-key-id",
            description="Key-2025-04-29",
            public_key="fake-pub-key",
            content_type=self.content_type,
            object_id=self.org.pk,
            provider=KMSKey.KMSProvider.AWS,
            grace_end_date=timezone.now() + timedelta(days=1),
        )
        self.friendly_date = lambda date: f"{date.strftime('%d %b, %Y %I:%M %p')} UTC"
        self.html_message = render_to_string(
            "organization/key_grace_expiry_reminder.html",
            {
                "organization_name": self.org.name,
                "grace_end_date": self.friendly_date(self.kms_key.grace_end_date),
                "deployment_name": "Ona",
            },
        )

    @override_settings(KMS_GRACE_EXPIRY_REMINDER_DURATION=timedelta(days=1))
    @patch("onadata.libs.kms.tools._get_org_owners_emails")
    def test_key_grace_expiry_reminder(
        self, mock_get_org_owners_emails, mock_send_mass_mail
    ):
        """Key grace expiry reminder is sent."""
        mock_get_org_owners_emails.return_value = [self.user.email]

        send_key_grace_expiry_reminder()

        mass_mail_data = (
            (
                "Key Grace Period Expiry for Organization: Valigetta Inc",
                strip_tags(self.html_message),
                self.html_message,
                "test@example.com",
                ["bob@example.com"],
            ),
        )
        mock_send_mass_mail.assert_called_once_with(mass_mail_data)

    @patch("onadata.libs.kms.tools._get_org_owners_emails")
    def test_no_organization_owners(
        self, mock_get_org_owners_emails, mock_send_mass_mail
    ):
        """No email is sent if no organization owners are found."""
        mock_get_org_owners_emails.return_value = []

        send_key_grace_expiry_reminder()

        mock_send_mass_mail.assert_not_called()

    def test_no_keys_to_notify(self, mock_send_mass_mail):
        """Notification is not sent if no keys to notify."""
        self.kms_key.grace_end_date = timezone.now() - timedelta(days=1)
        self.kms_key.save()

        send_key_grace_expiry_reminder()
        mock_send_mass_mail.assert_not_called()

    @patch("django.utils.timezone.now")
    def test_default_notification_duration(self, mock_now, mock_send_mass_mail):
        """Default reminder notification duration is 1 day."""
        mock_now.return_value = datetime(2026, 6, 26, 1, 40, tzinfo=tz.utc)
        self.kms_key.grace_end_date = mock_now.return_value + timedelta(days=1)
        self.kms_key.save()

        send_key_grace_expiry_reminder()

        mock_send_mass_mail.assert_called_once()

    def test_disabled_key_is_ignored(self, mock_send_mass_mail):
        """Disabled key is ignored."""
        self.kms_key.disabled_at = timezone.now()
        self.kms_key.save()

        send_key_grace_expiry_reminder()
        mock_send_mass_mail.assert_not_called()

    @override_settings(KMS_GRACE_EXPIRY_REMINDER_DURATION=timedelta(weeks=2))
    @patch("onadata.libs.kms.tools._get_org_owners_emails")
    def test_expiry_date_gt_duration(
        self, mock_get_org_owners_emails, mock_send_mass_mail
    ):
        """Notification not sent if grace end date > target date."""
        mock_get_org_owners_emails.return_value = [self.user.email]

        self.kms_key.grace_end_date = timezone.now() + timedelta(weeks=2, days=1)
        self.kms_key.save()

        send_key_grace_expiry_reminder()

        mock_send_mass_mail.assert_not_called()

    @override_settings(KMS_GRACE_EXPIRY_REMINDER_DURATION=timedelta(weeks=2))
    @patch("onadata.libs.kms.tools._get_org_owners_emails")
    def test_expiry_date_lt_duration(
        self, mock_get_org_owners_emails, mock_send_mass_mail
    ):
        """Notification not sent if grace end date < target date"""
        mock_get_org_owners_emails.return_value = [self.user.email]

        self.kms_key.grace_end_date = timezone.now() + timedelta(weeks=1, days=6)
        self.kms_key.save()

        send_key_grace_expiry_reminder()

        mock_send_mass_mail.assert_not_called()

    @override_settings(
        KMS_GRACE_EXPIRY_REMINDER_DURATION=[timedelta(weeks=1), timedelta(days=1)]
    )
    @patch("onadata.libs.kms.tools._get_org_owners_emails")
    def test_multiple_notification_duration(
        self, mock_get_org_owners_emails, mock_send_mass_mail
    ):
        """Multiple notification duration is supported."""
        mock_get_org_owners_emails.return_value = [self.user.email]

        # Notification is sent 1 week prior to the grace end date
        self.kms_key.grace_end_date = timezone.now() + timedelta(weeks=1)
        self.kms_key.save()

        send_key_grace_expiry_reminder()

        mock_send_mass_mail.assert_called_once()

        mock_send_mass_mail.reset_mock()

        # Notification is sent 1 day prior to the grace end date
        self.kms_key.grace_end_date = timezone.now() + timedelta(days=1)
        self.kms_key.save()

        send_key_grace_expiry_reminder()

        mock_send_mass_mail.assert_called_once()


@patch("onadata.libs.kms.tools.rotate_key")
class RotateExpiredKeysTestCase(TestBase):
    """Test `rotate_expired_keys`"""

    def setUp(self):
        super().setUp()

        self.org = self._create_organization(
            username="valigetta", name="Valigetta Inc", created_by=self.user
        )
        self.content_type = ContentType.objects.get_for_model(self.org)
        self.kms_key = KMSKey.objects.create(
            key_id="fake-key-id",
            description="Key-2025-04-29",
            public_key="fake-pub-key",
            content_type=self.content_type,
            object_id=self.org.pk,
            provider=KMSKey.KMSProvider.AWS,
            expiry_date=timezone.now() - timedelta(days=1),
        )
        self.kms_key_2 = KMSKey.objects.create(
            key_id="fake-key-id-2",
            description="Key-2025-04-29",
            public_key="fake-pub-key-2",
            content_type=self.content_type,
            object_id=self.org.pk,
            provider=KMSKey.KMSProvider.AWS,
            expiry_date=timezone.now() - timedelta(days=1),
        )

    def test_key_rotation_is_triggered(self, mock_rotate_key):
        """Key rotation is triggered."""
        rotate_expired_keys()

        calls = [call(self.kms_key), call(self.kms_key_2)]
        mock_rotate_key.assert_has_calls(calls, any_order=True)

    def test_unexpired_key_is_not_rotated(self, mock_rotate_key):
        """Unexpired key is not rotated."""
        self.kms_key.expiry_date = timezone.now() + timedelta(days=1)
        self.kms_key.save()

        rotate_expired_keys()
        mock_rotate_key.assert_called_once_with(self.kms_key_2)

    def test_rotated_key_is_not_rotated_again(self, mock_rotate_key):
        """Rotated key is not rotated again."""
        self.kms_key.rotated_at = timezone.now()
        self.kms_key.save()

        rotate_expired_keys()
        mock_rotate_key.assert_called_once_with(self.kms_key_2)

    def test_disabled_key_is_not_rotated(self, mock_rotate_key):
        """Disabled key is not rotated."""
        self.kms_key.disabled_at = timezone.now()
        self.kms_key.save()

        rotate_expired_keys()
        mock_rotate_key.assert_called_once_with(self.kms_key_2)

    @patch("onadata.libs.kms.tools.logger.exception")
    def test_rotation_failure_is_logged(self, mock_logger_exception, mock_rotate_key):
        """Key rotation failure is logged."""
        # Rotate key fails only on the first key
        mock_rotate_key.side_effect = [EncryptionError, None]

        rotate_expired_keys()

        mock_logger_exception.assert_called_once_with(
            "Key rotation failed for key %s", self.kms_key.key_id
        )
        # Failure on the first key is logged, but rotation continues
        calls = [call(self.kms_key), call(self.kms_key_2)]
        mock_rotate_key.assert_has_calls(calls)


@patch("onadata.libs.kms.tools.disable_key")
class DisableExpiredKeysTestCase(TestBase):
    """Test `disable_expired_keys`"""

    def setUp(self):
        super().setUp()

        self.org = self._create_organization(
            username="valigetta", name="Valigetta Inc", created_by=self.user
        )
        self.user.email = "bob@example.com"
        self.user.save()
        self.content_type = ContentType.objects.get_for_model(self.org)
        self.kms_key = KMSKey.objects.create(
            key_id="fake-key-id",
            description="Key-2025-04-29",
            public_key="fake-pub-key",
            content_type=self.content_type,
            object_id=self.org.pk,
            provider=KMSKey.KMSProvider.AWS,
            expiry_date=timezone.now() - timedelta(days=2),
            grace_end_date=timezone.now() - timedelta(days=1),
        )
        self.kms_key_2 = KMSKey.objects.create(
            key_id="fake-key-id-2",
            description="Key-2025-04-29",
            public_key="fake-pub-key-2",
            content_type=self.content_type,
            object_id=self.org.pk,
            provider=KMSKey.KMSProvider.AWS,
            expiry_date=timezone.now() - timedelta(days=2),
            grace_end_date=timezone.now() - timedelta(days=1),
        )

    def test_expired_key_is_disabled(self, mock_disable_key):
        """Expired key is disabled."""
        disable_expired_keys()

        calls = [call(self.kms_key), call(self.kms_key_2)]
        mock_disable_key.assert_has_calls(calls, any_order=True)

    def test_grace_end_date_not_reached(self, mock_disable_key):
        """Grace end date not reached."""
        self.kms_key.grace_end_date = timezone.now() + timedelta(days=1)
        self.kms_key.save()

        disable_expired_keys()
        mock_disable_key.assert_called_once_with(self.kms_key_2)

    def test_already_disabled_key(self, mock_disable_key):
        """Already disabled key is not disabled again."""
        self.kms_key.disabled_at = timezone.now()
        self.kms_key.save()

        disable_expired_keys()
        mock_disable_key.assert_called_once_with(self.kms_key_2)

    @override_settings(DEFAULT_FROM_EMAIL="test@example.com")
    @patch("onadata.libs.kms.tools.send_mass_mail")
    @patch("onadata.libs.kms.tools._get_org_owners_emails")
    def test_notification_sent(
        self, mock_get_org_owners_emails, mock_send_mass_mail, mock_disable_key
    ):
        """Rotation completed notification is sent."""
        # Notification is not sent if key is not rotated
        self.kms_key.rotated_at = timezone.now()
        self.kms_key.save()

        mock_get_org_owners_emails.return_value = [self.user.email]

        disable_expired_keys()

        message = render_to_string(
            "organization/key_rotation_completed.html",
            {
                "organization_name": self.org.name,
                "deployment_name": "Ona",
            },
        )
        mass_mail_data = (
            (
                "Key Rotation Completed for Organization: Valigetta Inc",
                strip_tags(message),
                message,
                "test@example.com",
                ["bob@example.com"],
            ),
        )
        mock_send_mass_mail.assert_called_once_with(mass_mail_data)
        calls = [call(self.kms_key), call(self.kms_key_2)]
        mock_disable_key.assert_has_calls(calls, any_order=True)

    @override_settings(DEFAULT_FROM_EMAIL="test@example.com")
    @patch("onadata.libs.kms.tools.send_mass_mail")
    @patch("onadata.libs.kms.tools._get_org_owners_emails")
    def test_notification_not_sent_if_no_owners(
        self, mock_get_org_owners_emails, mock_send_mass_mail, mock_disable_key
    ):
        """Rotation completed notification is not sent if no owners found."""
        mock_get_org_owners_emails.return_value = []
        self.kms_key.rotated_at = timezone.now()
        self.kms_key.save()

        disable_expired_keys()

        mock_send_mass_mail.assert_not_called()
        mock_disable_key.assert_called()

    @patch("onadata.libs.kms.tools.logger.exception")
    def test_key_disable_failure_logged(self, mock_logger_exception, mock_disable_key):
        """Key disable failure is logged."""
        # Set the second key as disabled
        self.kms_key_2.disabled_at = timezone.now()
        self.kms_key_2.save()

        mock_disable_key.side_effect = Exception("Key disable failed")

        disable_expired_keys()

        mock_logger_exception.assert_called_once_with(
            "Key disable failed for key %s", self.kms_key.key_id
        )


@patch("onadata.libs.kms.tools.adjust_counter")
class AdjustXFormDecryptedSubmissionCountTestCase(TestBase):
    """Tests `adjust_xform_num_of_decrypted_submissions`"""

    def setUp(self):
        super().setUp()

        self._publish_transportation_form()

    def test_adjust_xform_num_of_decrypted_submissions(self, mock_adjust_counter):
        """`adjust_xform_num_of_decrypted_submissions` increments the count"""
        self.xform.is_managed = True
        self.xform.save()

        adjust_xform_num_of_decrypted_submissions(self.xform, delta=1)

        mock_adjust_counter.assert_called_once_with(
            pk=self.xform.pk,
            model=XForm,
            field_name="num_of_decrypted_submissions",
            delta=1,
            key_prefix="xfm-dec-submission-count-",
            tracked_ids_key="xfm-dec-submission-count-ids",
            created_at_key="xfm-dec-submission-count-ids-created-at",
            lock_key="xfm-dec-submission-count-ids-lock",
            failover_report_key="xfm-dec-submission-count-failover-report-sent",
            task_name="onadata.apps.logger.tasks.commit_cached_xform_num_of_decrypted_submissions_async",
        )

    def test_unmanaged_xform(self, mock_adjust_counter):
        """Unmanaged XForm is ignored."""
        self.xform.is_managed = False
        self.xform.save()

        adjust_xform_num_of_decrypted_submissions(self.xform, delta=1)
        mock_adjust_counter.assert_not_called()


class CommitCachedXFormDecryptedSubmissionCountTestCase(TestBase):
    """Tests `commit_cached_xform_num_of_decrypted_submissions`"""

    def setUp(self):
        super().setUp()

        self._publish_transportation_form()

    @patch("onadata.libs.kms.tools.commit_cached_counters")
    def test_commit_cached_xform_num_of_decrypted_submissions(
        self, mock_commit_cached_counters
    ):
        """`commit_cached_xform_num_of_decrypted_submissions` commits the count"""
        commit_cached_xform_num_of_decrypted_submissions()

        mock_commit_cached_counters.assert_called_once_with(
            model=XForm,
            field_name="num_of_decrypted_submissions",
            key_prefix="xfm-dec-submission-count-",
            tracked_ids_key="xfm-dec-submission-count-ids",
            lock_key="xfm-dec-submission-count-ids-lock",
            created_at_key="xfm-dec-submission-count-ids-created-at",
        )
