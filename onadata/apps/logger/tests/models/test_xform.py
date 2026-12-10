# -*- coding: utf-8 -*-
"""
Tests for module onadata.apps.logger.models.xform.py
"""

import os
from builtins import str as text
from io import BytesIO
from unittest.mock import call, patch

from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.utils import timezone

import reversion
from pyxform.builder import SurveyElementBuilder as RealBuilder
from pyxform.errors import PyXFormError
from reversion import revisions
from reversion.models import Version

from onadata.apps.logger.models import DataView, Instance, KMSKey, XForm
from onadata.apps.logger.models.kms import XFormKey
from onadata.apps.logger.models.xform import (
    DuplicateUUIDError,
    check_xform_uuid,
    get_survey_from_file_object,
    update_xform_uuid,
)
from onadata.apps.logger.xform_instance_parser import XLSFormError
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.utils.common_tools import get_abbreviated_xpath


class TestXForm(TestBase):
    """
    Test XForm model.
    """

    def test_submission_count(self):
        """
        Test submission count does not include deleted submissions.
        """
        self._publish_transportation_form_and_submit_instance()

        # update the xform object the num_submissions seems to be cached in
        # the in-memory xform object as zero
        xform = XForm.objects.get(pk=self.xform.id)
        self.assertEqual(xform.submission_count(), 1)
        instance = Instance.objects.get(xform=self.xform)
        instance.set_deleted()
        self.assertIsNotNone(instance.deleted_at)

        # update the xform object, the num_submissions seems to be cached in
        # the in-memory xform object as one
        xform = XForm.objects.get(pk=self.xform.id)
        self.assertEqual(xform.submission_count(), 0)

    def test_set_title_unicode_error(self):
        """
        Test title in xml does not error on unicode title.
        """
        xls_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "../..",
            "fixtures",
            "tutorial",
            "tutorial_arabic_labels.xlsx",
        )
        self._publish_xls_file_and_set_xform(xls_file_path)

        self.assertTrue(isinstance(self.xform.xml, str))

        # change title
        self.xform.title = "Random Title"

        self.assertNotIn(self.xform.title, self.xform.xml)

        # convert xml to str
        self.assertTrue(isinstance(self.xform.xml, text))

        # set title in xform xml
        self.xform._set_title()  # pylint: disable=W0212
        self.assertIn(self.xform.title, self.xform.xml)

    def test_version_number_title_not_treated_as_url(self):
        """A version number like '1.0' anywhere in a title is not a URL."""
        self._publish_transportation_form()

        # A version number is allowed wherever it appears in the title.
        for valid_title in ("Transport 1.0", "1.0 Transport", "Transport 1.0 Survey"):
            xform = XForm.objects.get(pk=self.xform.pk)
            xform.title = valid_title
            xform.save()
            self.assertEqual(XForm.objects.get(pk=xform.pk).title, valid_title)

        # A real URL anywhere in the title is still rejected.
        for url_title in ("deno.com", "Survey deno.com data"):
            xform = XForm.objects.get(pk=self.xform.pk)
            xform.title = url_title
            with self.assertRaises(XLSFormError) as err:
                xform.save()
            self.assertEqual(
                "Invalid title value; value shouldn't match a URL", str(err.exception)
            )

    def test_version_length(self):
        """Test Xform.version can store more than 12 chars"""
        self._publish_transportation_form_and_submit_instance()
        xform = XForm.objects.get(pk=self.xform.id)
        xform.version = "12345678901234567890"
        xform.save()

        self.assertTrue(len(xform.version) > 12)

    def test_soft_delete(self):
        """
        Test XForm soft delete.
        """
        self._publish_transportation_form_and_submit_instance()
        xform = XForm.objects.get(pk=self.xform.id)

        # deleted_at is None
        self.assertIsNone(xform.deleted_at)

        # is active
        self.assertTrue(xform.downloadable)

        # deleted-at suffix not present
        self.assertNotIn("-deleted-at-", xform.id_string)
        self.assertNotIn("-deleted-at-", xform.sms_id_string)

        # '&' should raise an XLSFormError exception when being changed, for
        # deletions this should not raise any exception however
        xform.title = "Trial & Error"

        xform.soft_delete(self.user)
        xform.refresh_from_db()

        # deleted_at is not None
        self.assertIsNotNone(xform.deleted_at)

        # is inactive, no submissions will be allowed
        self.assertFalse(xform.downloadable)

        # deleted-at suffix is present
        self.assertIn("-deleted-at-", xform.id_string)
        self.assertIn("-deleted-at-", xform.sms_id_string)
        self.assertEqual(xform.deleted_by.username, "bob")

        # Soft deleting an already soft deleted form is a no-op
        deleted_at = xform.deleted_at
        xform.soft_delete(self.user)
        xform.refresh_from_db()
        self.assertEqual(xform.deleted_at, deleted_at)

    def test_deleted_by_optional(self):
        """`deleted_by` is optional on soft delete"""
        md = """
        | survey |
        |        | type              | name   | label   |
        |        | select one fruits | fruit  | Fruit   |
        | choices |
        |         | list name         | name   | label  |
        |         | fruits            | orange | Orange |
        """
        dd = self._publish_markdown(md, self.user, id_string="fruits")
        xform = XForm.objects.get(pk=dd.pk)
        xform.soft_delete()
        xform.refresh_from_db()
        self.assertIsNotNone(xform.deleted_at)
        self.assertIsNone(xform.deleted_by)

    def test_str_includes_deletion_suffix(self):
        """String representation includes the deletion suffix if missing"""
        self._publish_transportation_form_and_submit_instance()
        xform = XForm.objects.get(pk=self.xform.id)
        long_id_string = "x" * 95
        xform.id_string = long_id_string

        xform.soft_delete(self.user)
        xform.refresh_from_db()

        suffix = xform.deleted_at.strftime("-deleted-at-%s")
        # Suffix missing from stored id_string is included
        self.assertEqual(str(xform), f"{long_id_string}{suffix}")
        # Suffix present in stored id_string is not duplicated
        deleted_xform = XForm(
            id_string=f"transportation{suffix}", deleted_at=xform.deleted_at
        )
        self.assertEqual(str(deleted_xform), f"transportation{suffix}")

    def test_get_survey_element(self):
        """
        Test XForm.get_survey_element()
        """
        markdown_xlsform = """
        | survey |
        |        | type                   | name   | label   |
        |        | begin group            | a      | Group A |
        |        | select one fruits      | fruita | Fruit A |
        |        | select one fruity      | fruity | Fruit Y |
        |        | end group              |        |         |
        |        | begin group            | b      | Group B |
        |        | select one fruits      | fruitz | Fruit Z |
        |        | select_multiple fruity | fruitb | Fruit B |
        |        | end group              |        |         |
        | choices |
        |         | list name | name   | label  |
        |         | fruits    | orange | Orange |
        |         | fruits    | mango  | Mango  |
        |         | fruity    | orange | Orange |
        |         | fruity    | mango  | Mango  |
        """
        kwargs = {"name": "favs", "title": "Fruits", "id_string": "favs"}
        survey = self.md_to_pyxform_survey(markdown_xlsform, kwargs)
        xform = XForm()
        xform._survey = survey  # pylint: disable=W0212

        # non existent field
        self.assertIsNone(xform.get_survey_element("non_existent"))

        # get fruita element by name
        fruita = xform.get_survey_element("fruita")
        self.assertEqual(get_abbreviated_xpath(fruita.get_xpath()), "a/fruita")
        self.assertEqual(xform.get_child_elements("NoneExistent"), [])

    def test_check_xform_uuid(self):
        """
        Test check_xform_uuid(new_uuid).
        """
        self._publish_transportation_form()
        with self.assertRaises(DuplicateUUIDError):
            check_xform_uuid(self.xform.uuid)

        # soft delete xform
        self.xform.soft_delete()

        try:
            check_xform_uuid(self.xform.uuid)
        except DuplicateUUIDError as e:
            self.fail("DuplicateUUIDError raised: %s" % e)

    def test_id_string_max_length_on_soft_delete(self):
        """Deletion suffix is not appended if it would exceed the max length"""
        self._publish_transportation_form_and_submit_instance()
        xform = XForm.objects.get(pk=self.xform.id)
        new_string = (
            "transportation_twenty_fifth_july_two_thousand_and_"
            "eleven_test_for_long_sms_id_string_and_id_string"
        )
        xform.id_string = new_string
        xform.sms_id_string = new_string

        # deleted_at is None
        self.assertIsNone(xform.deleted_at)

        # deleted-at suffix not present
        self.assertNotIn("-deleted-at-", xform.id_string)
        self.assertNotIn("-deleted-at-", xform.sms_id_string)

        # '&' should raise an XLSFormError exception when being changed, for
        # deletions this should not raise any exception however
        xform.title = "Trial & Error"

        xform.soft_delete(self.user)
        xform.refresh_from_db()

        # deleted_at is not None
        self.assertIsNotNone(xform.deleted_at)

        # is inactive, no submissions will be allowed
        self.assertFalse(xform.downloadable)

        # suffix is not appended since it would exceed the max length
        self.assertEqual(xform.id_string, new_string)
        self.assertEqual(xform.sms_id_string, new_string)
        self.assertEqual(xform.deleted_by.username, "bob")

    def test_soft_delete_suffix_applied_per_field(self):
        """Deletion suffix is applied independently per field"""
        self._publish_transportation_form_and_submit_instance()
        xform = XForm.objects.get(pk=self.xform.id)
        long_id_string = "x" * 95
        xform.id_string = long_id_string
        xform.sms_id_string = "transportation_sms"

        xform.soft_delete(self.user)
        xform.refresh_from_db()

        suffix = xform.deleted_at.strftime("-deleted-at-%s")
        self.assertEqual(xform.id_string, long_id_string)
        self.assertEqual(xform.sms_id_string, f"transportation_sms{suffix}")

    def test_id_string_length(self):
        """Test Xform.id_string cannot store more than 100 chars"""
        self._publish_transportation_form_and_submit_instance()
        xform = XForm.objects.get(pk=self.xform.id)
        new_string = (
            "transportation_twenty_fifth_july_two_thousand_and_"
            "eleven_test_for_long_sms_id_string_and_id_string_"
            "before_save"
        )
        xform.id_string = new_string
        xform.sms_id_string = new_string

        with self.assertRaises(XLSFormError):
            xform.save()

    def test_multiple_model_nodes(self):
        """
        Test XForm.set_uuid_in_xml() function is able to handle
        a form that has field named model which may match the XForm's
        top level node also named model.
        """
        md = """
        | survey  |
        |         | type              | name  | label   |
        |         | select one fruits | fruit | Fruit   |
        |         | text              | model | Model   |
        | choices |
        |         | list name         | name   | label  |
        |         | fruits            | orange | Orange |
        |         | fruits            | mango  | Mango  |
        """
        dd = self._publish_markdown(md, self.user, id_string="a")
        self.assertNotIn(
            "<formhub>\n            <uuid/>\n          </formhub>\n", dd.xml
        )
        dd.set_uuid_in_xml()
        self.assertIn("<formhub>\n            <uuid/>\n          </formhub>\n", dd.xml)

    def test_republish_id_string_of_soft_deleted(self):
        """id_string occupied by a soft-deleted form can be reused"""
        original_id_string = "x" * 95
        md = """
        | survey |
        |        | type              | name   | label   |
        |        | select one fruits | fruit  | Fruit   |
        | choices |
        |         | list name         | name   | label  |
        |         | fruits            | orange | Orange |
        """
        dd = self._publish_markdown(md, self.user, id_string=original_id_string)
        xform = XForm.objects.get(pk=dd.pk)
        xform.soft_delete(self.user)

        new_dd = self._publish_markdown(md, self.user, id_string=original_id_string)

        new_xform = XForm.objects.get(pk=new_dd.pk)
        self.assertIsNone(new_xform.deleted_at)
        self.assertEqual(new_xform.id_string, original_id_string)
        self.assertEqual(new_xform.sms_id_string, original_id_string)

    def test_restore_id_string_contains_deletion_marker(self):
        """id_string containing the deletion marker is restored intact"""
        md = """
        | survey |
        |        | type              | name   | label   |
        |        | select one fruits | fruit  | Fruit   |
        | choices |
        |         | list name         | name   | label  |
        |         | fruits            | orange | Orange |
        """
        dd = self._publish_markdown(md, self.user, id_string="trees-deleted-at-noon")
        xform = XForm.objects.get(pk=dd.pk)
        self.assertEqual(xform.id_string, "trees-deleted-at-noon")
        original_sms_id_string = xform.sms_id_string

        xform.soft_delete(self.user)
        xform.restore()

        xform.refresh_from_db()
        self.assertIsNone(xform.deleted_at)
        self.assertEqual(xform.id_string, "trees-deleted-at-noon")
        self.assertEqual(xform.sms_id_string, original_sms_id_string)

    def test_restore_truncated_id_string(self):
        """id_string truncated to max length on soft delete is restored"""
        original_id_string = "x" * 95
        md = """
        | survey |
        |        | type              | name   | label   |
        |        | select one fruits | fruit  | Fruit   |
        | choices |
        |         | list name         | name   | label  |
        |         | fruits            | orange | Orange |
        """
        dd = self._publish_markdown(md, self.user, id_string=original_id_string)
        xform = XForm.objects.get(pk=dd.pk)
        xform.soft_delete(self.user)
        xform.refresh_from_db()
        # Simulate a legacy soft delete which stored a truncated suffix
        suffix = xform.deleted_at.strftime("-deleted-at-%s")
        legacy_value = (original_id_string + suffix)[:100]
        XForm.objects.filter(pk=xform.pk).update(
            id_string=legacy_value, sms_id_string=legacy_value
        )
        xform.refresh_from_db()

        xform.restore()

        xform.refresh_from_db()
        self.assertIsNone(xform.deleted_at)
        self.assertEqual(xform.id_string, original_id_string)
        self.assertEqual(xform.sms_id_string, original_id_string)

    @patch("onadata.apps.logger.models.xform.clear_project_cache")
    def test_restore_deleted(self, mock_clear_project_cache):
        """Deleted XForm can be restored"""
        self._publish_transportation_form_and_submit_instance()
        xform = XForm.objects.get(pk=self.xform.id)
        # Create dataview for form
        data_view = DataView.objects.create(
            name="test_view",
            project=self.project,
            xform=xform,
            columns=["name", "age"],
        )
        # Create metadata for form
        metadata = xform.metadata_set.create(
            data_value="test",
            data_type="test",
            data_file="test",
            data_file_type="test",
        )
        xform.soft_delete(self.user)
        xform.refresh_from_db()
        data_view.refresh_from_db()
        metadata.refresh_from_db()

        # deleted_at is not None
        self.assertIsNotNone(xform.deleted_at)
        self.assertIsNotNone(data_view.deleted_at)
        self.assertIsNotNone(metadata.deleted_at)

        # is inactive, no submissions will be allowed
        self.assertFalse(xform.downloadable)

        # deleted-at suffix is present
        self.assertIn("-deleted-at-", xform.id_string)
        self.assertIn("-deleted-at-", xform.sms_id_string)
        self.assertEqual(xform.deleted_by.username, "bob")
        calls = [call(self.project.pk), call(self.project.pk)]
        mock_clear_project_cache.assert_has_calls(calls, any_order=True)
        mock_clear_project_cache.reset_mock()

        xform.restore()
        xform.refresh_from_db()
        data_view.refresh_from_db()
        metadata.refresh_from_db()

        # deleted_at is None
        self.assertIsNone(xform.deleted_at)
        self.assertIsNone(data_view.deleted_at)
        self.assertIsNone(metadata.deleted_at)

        # is active
        self.assertTrue(xform.downloadable)

        # deleted-at suffix not present
        self.assertNotIn("-deleted-at-", xform.id_string)
        self.assertNotIn("-deleted-at-", xform.sms_id_string)
        self.assertIsNone(xform.deleted_by)
        calls = [call(self.project.pk), call(self.project.pk)]
        mock_clear_project_cache.assert_has_calls(calls, any_order=True)

    @patch("onadata.apps.logger.models.xform.clear_project_cache")
    def test_restore_deleted_merged_xform(self, mock_clear_project_cache):
        """Deleted merged XForm can be restored"""
        merged_xf = self._create_merged_dataset()
        xform = XForm.objects.get(pk=merged_xf.pk)

        xform.soft_delete(self.user)
        xform.refresh_from_db()
        merged_xf.refresh_from_db()

        # deleted_at is not None
        self.assertIsNotNone(xform.deleted_at)
        self.assertIsNotNone(merged_xf.deleted_at)

        # is inactive, no submissions will be allowed
        self.assertFalse(xform.downloadable)

        # deleted-at suffix is present
        self.assertIn("-deleted-at-", xform.id_string)
        self.assertIn("-deleted-at-", xform.sms_id_string)
        self.assertEqual(xform.deleted_by.username, "bob")
        calls = [call(self.project.pk), call(self.project.pk)]
        mock_clear_project_cache.assert_has_calls(calls, any_order=True)
        mock_clear_project_cache.reset_mock()

        xform.restore()
        xform.refresh_from_db()
        merged_xf.refresh_from_db()

        # deleted_at is None
        self.assertIsNone(xform.deleted_at)
        self.assertIsNone(merged_xf.deleted_at)

        # is active
        self.assertTrue(xform.downloadable)

        # deleted-at suffix not present
        self.assertNotIn("-deleted-at-", xform.id_string)
        self.assertNotIn("-deleted-at-", xform.sms_id_string)
        self.assertIsNone(xform.deleted_by)
        calls = [call(self.project.pk), call(self.project.pk)]
        mock_clear_project_cache.assert_has_calls(calls, any_order=True)

    def test_update_num_of_decrypted_submissions_unmanaged(self):
        """update_num_of_decrypted_submissions() returns unmanaged form"""
        self._publish_transportation_form()
        self._make_submissions()

        result = self.xform.update_num_of_decrypted_submissions()
        self.xform.refresh_from_db()

        self.assertEqual(result, 0)
        self.assertEqual(self.xform.num_of_decrypted_submissions, 0)

    def test_update_num_of_decrypted_submissions_managed(self):
        """update_num_of_decrypted_submissions() returns for managed form

        Returns and updates the count for decrypted submissions only.
        """
        self._publish_managed_form_and_submit_instance()

        self.assertTrue(self.xform.is_managed)

        dec_instance = self._submit_decrypted_instance()

        result = self.xform.update_num_of_decrypted_submissions()
        self.xform.refresh_from_db()

        self.assertEqual(result, 1)
        self.assertEqual(self.xform.num_of_decrypted_submissions, 1)

        # Deleted Instances are excluded
        dec_instance.deleted_at = timezone.now()
        dec_instance.save()

        result = self.xform.update_num_of_decrypted_submissions()
        self.xform.refresh_from_db()

        self.assertEqual(result, 0)
        self.assertEqual(self.xform.num_of_decrypted_submissions, 0)

    def test_update_num_of_decrypted_submissions_with_lagging_replica(self):
        """The decrypted count drops when the replica hasn't replayed a delete"""
        self._publish_managed_form_and_submit_instance()
        dec_instance = self._submit_decrypted_instance()
        self.assertEqual(self.xform.update_num_of_decrypted_submissions(), 1)

        with lagging_replica():
            Instance.objects.filter(pk=dec_instance.pk).update(
                deleted_at=timezone.now()
            )
            self.assertIsNone(Instance.objects.get(pk=dec_instance.pk).deleted_at)

            result = self.xform.update_num_of_decrypted_submissions()

        self.xform.refresh_from_db()
        self.assertEqual(result, 0)
        self.assertEqual(self.xform.num_of_decrypted_submissions, 0)

    def test_merged_dataset_submission_count_with_lagging_replica(self):
        """A merged dataset's count follows its forms' counts on the primary"""
        merged_xf = self._create_merged_dataset()
        source_pks = list(merged_xf.xforms.values_list("pk", flat=True))
        XForm.objects.filter(pk__in=source_pks).update(num_of_submissions=1)
        xform = XForm.objects.get(pk=merged_xf.pk)
        self.assertEqual(xform.submission_count(force_update=True), 2)

        with lagging_replica():
            XForm.objects.filter(pk=source_pks[0]).update(num_of_submissions=0)
            self.assertEqual(XForm.objects.get(pk=source_pks[0]).num_of_submissions, 1)

            count = xform.submission_count(force_update=True)

        xform.refresh_from_db()
        self.assertEqual(count, 1)
        self.assertEqual(xform.num_of_submissions, 1)

    def test_update_num_of_decrypted_submissions_clears_cache(self):
        """update_num_of_decrypted_submissions() clears cached count"""
        self._publish_transportation_form()

        # Simulate cached count
        cache_key = f"xfm-dec-submission-count-{self.xform.pk}"
        cache.set(cache_key, 10)

        self.xform.update_num_of_decrypted_submissions()

        self.assertIsNone(cache.get(cache_key))

    def test_live_num_of_decrypted_submissions(self):
        """Test XForm.live_num_of_decrypted_submissions"""
        self._publish_transportation_form()

        # Simulate cached count
        cache_key = f"xfm-dec-submission-count-{self.xform.pk}"
        cache.set(cache_key, 10)

        self.xform.num_of_decrypted_submissions = 5
        self.xform.save(update_fields=["num_of_decrypted_submissions"])

        self.assertEqual(self.xform.live_num_of_decrypted_submissions, 15)

    def test_num_of_pending_decryption_submissions(self):
        """Test XForm.num_of_pending_decryption_submissions"""
        self._publish_transportation_form()
        self._make_submissions()

        # Simulate cached count
        cache_key = f"xfm-dec-submission-count-{self.xform.pk}"
        cache.set(cache_key, 10)

        # num_of_submissions is greater than num_of_decrypted_submissions
        self.xform.num_of_submissions = 20
        self.xform.save(update_fields=["num_of_submissions"])

        # Simulate decrypted submissions count committed to DB
        self.xform.num_of_decrypted_submissions = 5
        self.xform.save(update_fields=["num_of_decrypted_submissions"])
        self.xform.refresh_from_db()

        self.assertEqual(self.xform.num_of_pending_decryption_submissions, 5)

        # num_of_submissions is less than num_of_decrypted_submissions
        self.xform.num_of_submissions = 5
        self.xform.save(update_fields=["num_of_submissions"])
        self.xform.refresh_from_db()

        self.assertEqual(self.xform.num_of_pending_decryption_submissions, 0)

    def test_full_save_keeps_submission_count(self):
        """Saving an out-of-date copy keeps submissions made since it was loaded"""
        self._publish_transportation_form()
        stale_xform = XForm.objects.get(pk=self.xform.pk)

        self._make_submissions()
        stale_xform.title = "Transportation"
        stale_xform.save()

        self.xform.refresh_from_db()
        self.assertEqual(self.xform.num_of_submissions, 4)

    def test_full_save_keeps_last_submission_time(self):
        """Saving an out-of-date copy keeps the time of a later submission"""
        self._publish_transportation_form()
        stale_xform = XForm.objects.get(pk=self.xform.pk)

        self._make_submissions()
        stale_xform.title = "Transportation"
        stale_xform.save()

        self.xform.refresh_from_db()
        latest = self.xform.instances.latest("date_created").date_created
        self.assertEqual(self.xform.last_submission_time, latest)

    def test_full_save_keeps_num_of_decrypted_submissions(self):
        """Saving an out-of-date copy keeps a later decrypted count"""
        self._publish_managed_form_and_submit_instance()
        stale_xform = XForm.objects.get(pk=self.xform.pk)

        self._submit_decrypted_instance()
        XForm.objects.get(pk=self.xform.pk).update_num_of_decrypted_submissions()
        stale_xform.title = "Managed"
        stale_xform.save()

        self.xform.refresh_from_db()
        self.assertEqual(self.xform.num_of_decrypted_submissions, 1)

    def test_update_keeps_submission_count(self):
        """Updating an out-of-date copy keeps submissions made since it was loaded"""
        self._publish_transportation_form()
        stale_xform = XForm.objects.get(pk=self.xform.pk)

        self._make_submissions()
        stale_xform.update()

        self.xform.refresh_from_db()
        self.assertEqual(self.xform.num_of_submissions, 4)

    def test_full_save_leaves_deferred_fields_unloaded(self):
        """Saving a form loaded without some fields doesn't load them"""
        self._publish_transportation_form()
        xform = XForm.objects.defer("xls").get(pk=self.xform.pk)

        xform.title = "Transportation"
        xform.save()

        self.assertIn("xls", xform.get_deferred_fields())

    def test_time_of_last_submission_stores_missing_time(self):
        """A missing last submission time is filled in and stored"""
        self._publish_transportation_form()
        self._make_submissions()
        XForm.objects.filter(pk=self.xform.pk).update(last_submission_time=None)
        xform = XForm.objects.get(pk=self.xform.pk)
        latest = xform.instances.latest("date_created").date_created

        self.assertEqual(xform.time_of_last_submission(), latest)

        xform.refresh_from_db()
        self.assertEqual(xform.last_submission_time, latest)

    def test_get_media_survey_xpaths(self):
        """Test that get_media_survey_xpaths includes all media-type elements"""
        md = """
        | survey |
        |        | type            | name         | label        |
        |        | photo           | photo1       | Photo        |
        |        | audio           | audio1       | Audio        |
        |        | background-audio| bg_audio1    | Background Audio |
        |        | video           | video1       | Video        |
        |        | file            | file1        | File         |
        |        | image           | image1       | Image        |
        |        | audit           | audit        |              |
        """

        xform = self._publish_markdown(md, self.user, id_string="media_test")
        media_xpaths = xform.get_media_survey_xpaths()

        # Verify all media types are included
        self.assertIn("photo1", media_xpaths)
        self.assertIn("audio1", media_xpaths)
        self.assertIn("bg_audio1", media_xpaths)
        self.assertIn("video1", media_xpaths)
        self.assertIn("file1", media_xpaths)
        self.assertIn("image1", media_xpaths)
        self.assertIn("meta/audit", media_xpaths)

        # Verify background-audio is specifically detected
        bg_audio_elements = xform.get_survey_elements_of_type("background-audio")
        self.assertEqual(len(bg_audio_elements), 1)
        self.assertEqual(bg_audio_elements[0].name, "bg_audio1")

    def test_get_survey_from_file_object_file_pointer_reset(self):
        """Test that get_survey_from_file_object resets file pointer before reading"""
        # Create a simple XLS form content
        xls_file_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "../..",
            "fixtures",
            "tutorial",
            "tutorial.xlsx",
        )

        with open(xls_file_path, "rb") as f:
            file_content = f.read()

        # Create a BytesIO object and simulate that it has been read before
        file_object = BytesIO(file_content)
        file_object.name = "tutorial.xlsx"

        # Read some data to move the file pointer away from the beginning
        file_object.read(100)

        # Verify the file pointer is not at the beginning
        self.assertNotEqual(file_object.tell(), 0)

        # Call get_survey_from_file_object - it should work even with file pointer moved
        survey, workbook_json = get_survey_from_file_object(file_object)

        # Verify we got a valid survey object and workbook json
        self.assertIsNotNone(survey)
        self.assertTrue(hasattr(survey, "name"))
        self.assertIsNotNone(workbook_json)
        self.assertIsInstance(workbook_json, dict)

        # Test again with file pointer at arbitrary position
        file_object.seek(50)
        survey2, workbook_json2 = get_survey_from_file_object(file_object)

        # Should still work and produce the same result
        self.assertIsNotNone(survey2)
        self.assertEqual(survey.name, survey2.name)
        self.assertEqual(workbook_json["name"], workbook_json2["name"])

    def test_get_survey_fallback_on_trigger_error(self):
        """Test _get_survey falls back to XLS when trigger format error occurs."""

        self._publish_transportation_form()
        xform = XForm.objects.get(pk=self.xform.pk)

        # Store the original workbook_json for comparison
        original_workbook_json = xform.json.copy()

        # Set json to survey.to_json_dict() to simulate old format
        old_format_json = xform.survey.to_json_dict()
        XForm.objects.filter(pk=xform.pk).update(json=old_format_json)
        xform.refresh_from_db()

        # Clear cached survey
        if hasattr(xform, "_survey"):
            delattr(xform, "_survey")

        # Mock the builder to raise PyXFormError on first call only
        # Second call (from get_survey_from_file_object) should succeed
        call_count = [0]

        def side_effect_fn(json_data):
            call_count[0] += 1
            if call_count[0] == 1:
                # First call - simulate trigger error
                raise PyXFormError(
                    "Internal error: PyXForm expected processed trigger data as a tuple, "
                    "but received a type '<class 'str'>' with value '${assessor}'."
                )
            # Subsequent calls - use real implementation
            return RealBuilder().create_survey_element_from_dict(json_data)

        with patch(
            "onadata.apps.logger.models.xform.SurveyElementBuilder"
        ) as mock_builder_class:
            mock_builder = mock_builder_class.return_value
            mock_builder.create_survey_element_from_dict.side_effect = side_effect_fn

            # Should not raise - should fall back to XLS and persist workbook_json
            survey = xform.survey
            self.assertIsNotNone(survey)

        # Verify the JSON was updated to workbook_json format (not survey.to_json_dict())
        xform.refresh_from_db()
        self.assertIsInstance(xform.json, dict)
        # The json should now be workbook_json, not the old survey.to_json_dict() format
        self.assertEqual(xform.json, original_workbook_json)

    def test_get_survey_falls_back_to_stored_json_when_xlsform_is_rejected(self):
        """A stored string trigger is parsed when the XLSForm cannot be rebuilt.

        Forms published with older pyxform stored a ``trigger`` such as
        ``"${name}"``. Newer pyxform expects a tuple, and can also reject the
        form's XLSForm outright, for example over a reference to a removed
        question. The survey must then come from the stored json.
        """
        self._publish_transportation_form()
        xform = XForm.objects.get(pk=self.xform.pk)
        stored_json = xform.json.copy()
        trigger_source = next(
            child["name"]
            for child in stored_json["children"]
            if child.get("type") not in ("group", "repeat", "note")
            and child["name"] != "meta"
        )
        stored_json["children"] = [
            *stored_json["children"],
            {
                "type": "calculate",
                "name": "changed_at",
                "bind": {"calculate": "now()"},
                "trigger": f"${{{trigger_source}}}",
            },
        ]
        XForm.objects.filter(pk=xform.pk).update(json=stored_json)
        xform.refresh_from_db()
        if hasattr(xform, "_survey"):
            delattr(xform, "_survey")
        # Precondition: pyxform rejects the stored string trigger as it is
        with self.assertRaisesRegex(PyXFormError, "trigger data as a tuple"):
            RealBuilder().create_survey_element_from_dict(xform.json.copy())

        with patch.object(
            XForm,
            "get_survey_and_json_from_xlsform",
            side_effect=PyXFormError("Could not find the name 'block'."),
        ) as rebuild:
            survey = xform.survey

        rebuild.assert_called_once()
        xml = survey.to_xml()
        self.assertIn(f'ref="/{stored_json["name"]}/changed_at"', xml)
        self.assertIn("xforms-value-changed", xml)

    def test_get_survey_reraises_xlsform_error_for_itemset_errors(self):
        """An itemset error with an unusable XLSForm is not hidden."""
        self._publish_transportation_form()
        xform = XForm.objects.get(pk=self.xform.pk)
        if hasattr(xform, "_survey"):
            delattr(xform, "_survey")

        with (
            patch(
                "onadata.apps.logger.models.xform.SurveyElementBuilder"
            ) as builder_class,
            patch.object(
                XForm,
                "get_survey_and_json_from_xlsform",
                side_effect=PyXFormError("Could not find the name 'block'."),
            ),
        ):
            builder_class.return_value.create_survey_element_from_dict.side_effect = (
                PyXFormError(
                    "Arguments 'itemset' and 'list_name' must not both be None or empty"
                )
            )
            with self.assertRaisesRegex(PyXFormError, "block"):
                xform._get_survey()

    def _make_stale_managed_xform(self, public_key):
        """Publish a form and recreate a stale managed encrypted state.

        Managed (KMS) encryption injects the public key into the stored
        ``json`` after publishing; the XLSForm file has no record of it.
        Stored json that predates the pyxform 4.1.0 upgrade — a select
        question with inline children and no itemset — fails parsing,
        making ``_get_survey`` fall back to rebuilding from the XLSForm.
        Migration logger.0031 skipped encrypted forms, so such forms
        exist in production.
        """
        self._publish_transportation_form()
        xform = XForm.objects.get(pk=self.xform.pk)
        self.publish_time_workbook_json = xform.json.copy()
        stale_json = {
            "name": self.publish_time_workbook_json["name"],
            "title": xform.title,
            "id_string": xform.id_string,
            "sms_keyword": xform.id_string,
            "type": "survey",
            "default_language": "default",
            "public_key": public_key,
            "children": [
                {
                    "name": "fruit",
                    "type": "select one",
                    "label": "Fruit",
                    "children": [
                        {"name": "mango", "label": "Mango"},
                        {"name": "orange", "label": "Orange"},
                    ],
                },
                {
                    "name": "meta",
                    "type": "group",
                    "control": {"bodyless": True},
                    "children": [
                        {
                            "name": "instanceID",
                            "type": "calculate",
                            "bind": {"readonly": "true()", "jr:preload": "uid"},
                        }
                    ],
                },
            ],
        }
        XForm.objects.filter(pk=xform.pk).update(
            json=stale_json,
            encrypted=True,
            is_managed=True,
            public_key=public_key,
            # The form has data, so _set_public_key_field does not
            # re-inject the key on save
            num_of_submissions=1,
        )
        xform.refresh_from_db()
        return xform

    def test_save_preserves_managed_encryption_on_stale_json(self):
        """A full save keeps a managed form encrypted when its json is stale.

        The XLSForm-rebuilt survey must retain the injected public key,
        otherwise the save recomputes ``encrypted`` as False.
        """
        public_key = "fake-managed-public-key"
        xform = self._make_stale_managed_xform(public_key)

        xform.save()

        xform.refresh_from_db()
        self.assertTrue(xform.encrypted)

    def test_save_heals_stale_json_of_managed_form(self):
        """A full save persists the rebuilt json, key included.

        The stale json should be replaced by the XLSForm-rebuilt workbook
        json with the injected public key retained, so later saves do not
        re-parse the XLSForm.
        """
        public_key = "fake-managed-public-key"
        xform = self._make_stale_managed_xform(public_key)

        xform.save()

        xform.refresh_from_db()
        self.assertEqual(
            xform.json,
            {**self.publish_time_workbook_json, "public_key": public_key},
        )

    def test_is_was_managed_when_managed(self):
        """is_was_managed returns True when is_managed is True"""
        self._publish_transportation_form()
        self.xform.is_managed = True
        self.xform.save()

        self.assertTrue(self.xform.is_was_managed)

    def test_is_was_managed_when_not_managed_no_keys(self):
        """is_was_managed returns False when not managed and no KMS keys"""
        self._publish_transportation_form()
        self.assertFalse(self.xform.is_managed)
        self.assertFalse(self.xform.kms_keys.exists())

        self.assertFalse(self.xform.is_was_managed)

    def test_is_was_managed_with_kms_keys(self):
        """is_was_managed returns True when KMS keys exist even if not managed"""
        self._publish_transportation_form()
        self.assertFalse(self.xform.is_managed)

        ct = ContentType.objects.get_for_model(XForm)
        kms_key = KMSKey.objects.create(
            key_id="test-key",
            public_key="test-public-key",
            provider=KMSKey.KMSProvider.AWS,
            content_type=ct,
            object_id=self.xform.pk,
        )
        XFormKey.objects.create(
            xform=self.xform,
            kms_key=kms_key,
            version="1",
        )

        self.assertTrue(self.xform.is_was_managed)


class UpdateXFormUUIDTestCase(TestBase):
    """Tests for update_xform_uuid"""

    def test_deleted_twin_ignored(self):
        """Only the active form with the id_string is updated"""
        original_id_string = "x" * 95
        md = """
        | survey |
        |        | type              | name   | label   |
        |        | select one fruits | fruit  | Fruit   |
        | choices |
        |         | list name         | name   | label  |
        |         | fruits            | orange | Orange |
        """
        dd = self._publish_markdown(md, self.user, id_string=original_id_string)
        deleted_xform = XForm.objects.get(pk=dd.pk)
        deleted_xform.soft_delete(self.user)
        new_dd = self._publish_markdown(md, self.user, id_string=original_id_string)
        active_xform = XForm.objects.get(pk=new_dd.pk)
        new_uuid = "d156a2dce4c34751af57f21ef5c4e6cc"

        update_xform_uuid(self.user.username, original_id_string, new_uuid)

        active_xform.refresh_from_db()
        self.assertEqual(active_xform.uuid, new_uuid)


class XFormReversionRegistrationTestCase(TestBase):
    """Test XForm is registered with django-reversion."""

    def test_xform_is_registered(self):
        """XForm is registered with django-reversion."""
        self.assertTrue(reversion.is_registered(XForm))

    def test_revision_recorded_and_read(self):
        """An XForm saved in a revision is recorded and readable."""
        self._publish_transportation_form()

        with revisions.create_revision():
            revisions.add_to_revision(self.xform)

        version = Version.objects.get_for_object(self.xform).first()
        self.assertIsNotNone(version)
        self.assertEqual(version.field_dict["id_string"], self.xform.id_string)
