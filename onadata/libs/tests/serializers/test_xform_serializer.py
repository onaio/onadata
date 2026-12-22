# -*- coding: utf-8 -*-
"""
Test onadata.libs.serializers.xform_serializer
"""

from unittest.mock import MagicMock

from django.core.cache import cache
from django.db.models import F
from django.test import TestCase
from django.utils import timezone

from onadata.apps.logger.models import DataView, EntityList
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.serializers.xform_serializer import (
    XFormManifestSerializer,
    XFormMixin,
)
from onadata.libs.utils.cache_tools import XFORM_COUNT


class TestXFormMixin(TestCase, TestBase):
    """
    Test XFormMixin
    """

    def test_zero_submission_count_is_cached_until_a_submission(self):
        """A count of 0 is not looked up again until a submission clears it."""
        cache.clear()
        self._create_user_and_login()
        self._publish_transportation_form()
        mixin = XFormMixin()
        self.assertEqual(mixin.get_num_of_submissions(self.xform), 0)

        with self.assertNumQueries(0):
            self.assertEqual(mixin.get_num_of_submissions(self.xform), 0)

        with self.captureOnCommitCallbacks(execute=True):
            self._make_submissions()
        self.xform.refresh_from_db()
        self.assertEqual(
            mixin.get_num_of_submissions(self.xform), self.xform.instances.count()
        )
        self.assertGreater(self.xform.num_of_submissions, 0)

    def test_zero_submission_count_refilled_before_commit_is_cleared(self):
        """A read before the first submission commits caches 0 from the old count."""
        cache.clear()
        self._create_user_and_login()
        self._publish_transportation_form()
        key = f"{XFORM_COUNT}{self.xform.pk}"

        with self.captureOnCommitCallbacks(execute=True):
            self._make_submissions()
            cache.set(key, 0)
            self.assertEqual(cache.get(key), 0)

        self.assertIsNone(cache.get(key))


class TestXFormManifestSerializer(TestCase, TestBase):
    """
    Test XFormManifestSerializer
    """

    def test_get_filename_from_url(self):
        """
        Test get filename from a URL.
        """
        obj = MagicMock()
        serializer = XFormManifestSerializer()

        obj.data_value = "http://example.com/"
        self.assertEqual(serializer.get_filename(obj), "example.com")

        obj.data_value = "http://example.com/clinics.csv"
        self.assertEqual(serializer.get_filename(obj), "clinics.csv")

    # pylint: disable=C0103
    def test_get_filename_form_filtered_dataset(self):
        """
        Test get filename from data_value for a filtered dataset.
        """
        obj = MagicMock()
        serializer = XFormManifestSerializer()

        obj.data_value = "xform 1 clinics"
        obj.data_file = ""
        self.assertEqual(serializer.get_filename(obj), "clinics.csv")

    def test_get_hash(self):
        """
        Test get hash for filtered dataset and unchanged hash for other
        media files
        """
        # create xform and make submissions
        self._create_user_and_login()
        self._publish_transportation_form()
        self._make_submissions()

        # filtered dataset hash regenerated
        obj = MagicMock()
        serializer = XFormManifestSerializer()

        obj.data_value = "xform {} test_dataset".format(self.xform.id)

        obj.file_hash = "md5:b9cc8695c526f3c7aaa882234f3b9484"
        obj.data_file = ""
        self.assertNotEqual(serializer.get_hash(obj), obj.file_hash)

        # any other dataset with media files have their hashes unchanged
        obj.data_value = "an image upload.png"
        obj.data_file = "data file"
        self.assertEqual(serializer.get_hash(obj), obj.file_hash)

    def _linked_dataset_hashes(self):
        """Return the hashes of a linked form and of a linked filtered dataset."""
        data_view, _ = DataView.objects.get_or_create(
            name="transport",
            xform=self.xform,
            project=self.xform.project,
            defaults={"columns": ["_id"], "query": []},
        )
        serializer = XFormManifestSerializer()
        return [
            serializer.get_hash(
                MagicMock(data_value=data_value, data_file="", file_hash="")
            )
            for data_value in (
                f"xform {self.xform.pk} transport",
                f"dataview {data_view.pk} transport",
            )
        ]

    def _assert_linked_dataset_hashes_change(self, change):
        """Assert ``change`` alters stable hashes but not the last submission time."""
        self._create_user_and_login()
        self._publish_transportation_form()
        self._make_submissions()
        self.xform.refresh_from_db()
        last_submission_time = self.xform.last_submission_time
        old_hashes = self._linked_dataset_hashes()
        self.assertEqual(self._linked_dataset_hashes(), old_hashes)

        change()

        self.xform.refresh_from_db()
        self.assertEqual(self.xform.last_submission_time, last_submission_time)
        for old_hash, new_hash in zip(
            old_hashes, self._linked_dataset_hashes(), strict=True
        ):
            self.assertNotEqual(old_hash, new_hash)

    def test_linked_dataset_hash_changes_on_edit(self):
        """Hash changes when a submission of the linked form is edited."""
        self._assert_linked_dataset_hashes_change(
            lambda: self.xform.instances.first().save()
        )

    def test_linked_dataset_hash_changes_on_delete(self):
        """Hash changes when a submission of the linked form is deleted."""
        self._assert_linked_dataset_hashes_change(
            lambda: self.xform.instances.first().set_deleted(timezone.now(), self.user)
        )

    def test_entity_list_last_update_time_hash(self):
        """Hash changes when EntityList last_entity_update_time changes"""
        serializer = XFormManifestSerializer()
        self._create_user_and_login()
        # Publish registration form
        self._publish_registration_form(self.user)
        # Publish follow up form
        follow_up_xform = self._publish_follow_up_form(self.user)
        entity_list = EntityList.objects.get(name="trees")
        metadata = follow_up_xform.metadata_set.get(
            data_type="media",
            data_value=f"entity_list {entity_list.pk} {entity_list.name}",
        )
        old_hash = serializer.get_hash(metadata)
        entity_list.last_entity_update_time = timezone.now()
        entity_list.save()
        new_hash = serializer.get_hash(metadata)
        self.assertNotEqual(old_hash, new_hash)

    def test_entity_list_num_entities_hash(self):
        """Hash changes when EntityList num_entities changes"""
        serializer = XFormManifestSerializer()
        self._create_user_and_login()
        # Publish registration form
        self._publish_registration_form(self.user)
        # Publish follow up form
        follow_up_xform = self._publish_follow_up_form(self.user)
        entity_list = EntityList.objects.get(name="trees")
        entity_list.last_entity_update_time = timezone.now()
        entity_list.save()
        metadata = follow_up_xform.metadata_set.get(
            data_type="media",
            data_value=f"entity_list {entity_list.pk} {entity_list.name}",
        )
        old_hash = serializer.get_hash(metadata)
        entity_list.num_entities = F("num_entities") + 1
        entity_list.save()
        new_hash = serializer.get_hash(metadata)
        self.assertNotEqual(old_hash, new_hash)
