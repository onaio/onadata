# -*- coding: utf-8 -*-
"""
Tests the onadata.libs.utils.csv_import module
"""

from __future__ import unicode_literals

import os
import re
from builtins import open
from copy import deepcopy
from datetime import datetime
from io import BytesIO, StringIO
from unittest.mock import patch
from xml.etree.ElementTree import fromstring

from django.conf import settings
from django.test import override_settings

import unicodecsv as ucsv
from celery.backends.rpc import BacklogLimitExceeded
from openpyxl import Workbook

from onadata.apps.logger.models import Instance, XForm
from onadata.apps.logger.models.instance import update_xform_submission_count
from onadata.apps.main.models import MetaData
from onadata.apps.main.tests.test_base import TestBase
from onadata.apps.messaging.constants import (
    SUBMISSION_CREATED,
    SUBMISSION_EDITED,
    XFORM,
)
from onadata.libs.utils import csv_import
from onadata.libs.utils.common_tags import IMPORTED_VIA_CSV_BY
from onadata.libs.utils.csv_import import get_columns_by_type, get_submission_meta_dict
from onadata.libs.utils.user_auth import get_user_default_project


def strip_xml_uuid(s):
    return re.sub(b"\S*uuid\S*", b"", s.rstrip(b"\n"))  # noqa


class CSVImportTestCase(TestBase):
    """
    Tests the onadata.libs.utils.csv_import module
    """

    def setUp(self):
        super(CSVImportTestCase, self).setUp()
        self.fixtures_dir = os.path.join(
            settings.PROJECT_ROOT, "libs", "tests", "utils", "fixtures"
        )
        self.good_csv = open(os.path.join(self.fixtures_dir, "good.csv"), "rb")
        self.bad_csv = open(os.path.join(self.fixtures_dir, "bad.csv"), "rb")
        self.xls_file_path = os.path.join(self.fixtures_dir, "tutorial.xlsx")
        self.good_xls = open(os.path.join(self.fixtures_dir, "good.xlsx"), "rb")

    def test_get_submission_meta_dict(self):
        self._publish_xls_file(self.xls_file_path)
        xform = XForm.objects.get()
        meta = get_submission_meta_dict(xform, None)
        self.assertEqual(len(meta), 2)
        self.assertTrue("instanceID" in meta[0])
        self.assertEqual(meta[1], 0)

        instance_id = "uuid:9118a3fc-ab99-44cf-9a97-1bb1482d8e2b"
        meta = get_submission_meta_dict(xform, instance_id)
        self.assertTrue("instanceID" in meta[0])
        self.assertEqual(meta[0]["instanceID"], instance_id)
        self.assertEqual(meta[1], 0)

    def test_submit_csv_param_sanity_check(self):
        resp = csv_import.submit_csv("userX", XForm(), 123456)
        self.assertIsNotNone(resp.get("error"))

    @patch("onadata.libs.utils.csv_import.safe_create_instance")
    def test_submit_csv_xml_params(self, safe_create_instance):
        self._publish_xls_file(self.xls_file_path)
        self.xform = XForm.objects.get()

        safe_create_instance.return_value = {}
        single_csv = open(os.path.join(self.fixtures_dir, "single.csv"), "rb")
        csv_import.submit_csv(self.user.username, self.xform, single_csv)
        xml_file_param = BytesIO(
            open(os.path.join(self.fixtures_dir, "single.xml"), "rb").read()
        )
        safe_create_args = list(safe_create_instance.call_args[0])

        self.assertEqual(
            safe_create_args[0], self.user.username, "Wrong username passed"
        )
        self.assertEqual(
            strip_xml_uuid(safe_create_args[1].getvalue()),
            strip_xml_uuid(xml_file_param.getvalue()),
            "Wrong xml param passed",
        )
        self.assertEqual(safe_create_args[2], [], "Wrong media array param passed")
        self.assertEqual(
            safe_create_args[3], self.xform.uuid, "Wrong xform uuid passed"
        )
        self.assertNotEqual(safe_create_args[4], None)

    def test_submit_semicolon_delimited_csv(self):
        """Test importing a CSV that uses a semicolon delimiter."""
        self._publish_xls_file(self.xls_file_path)
        xform = XForm.objects.get()
        semicolon_csv = BytesIO()
        writer = ucsv.writer(semicolon_csv, delimiter=";")
        with open(os.path.join(self.fixtures_dir, "single.csv"), "rb") as source:
            writer.writerows(ucsv.reader(source, encoding="utf-8-sig"))
        semicolon_csv.seek(0)

        result = csv_import.submit_csv(self.user.username, xform, semicolon_csv)

        self.assertEqual(result.get("additions"), 1)
        self.assertEqual(Instance.objects.count(), 1)

    def test_delimiter_long_header(self):
        """Only the start of a long header is used to detect the delimiter"""
        header = "label;" + "é;" * 1000 + "\n"
        sniff = csv_import.csv.Sniffer().sniff

        # In bytes, the limit falls inside a two-byte character
        for csv_file in (StringIO(header), BytesIO(header.encode())):
            with self.subTest(csv_file=csv_file):
                with patch.object(
                    csv_import.csv.Sniffer, "sniff", side_effect=sniff
                ) as mock_sniff:
                    delimiter = csv_import.get_csv_delimiter(csv_file)

                self.assertEqual(delimiter, ";")
                self.assertLessEqual(len(mock_sniff.call_args.args[0]), 1024)
                self.assertEqual(csv_file.tell(), 0)

    @patch("onadata.libs.utils.csv_import.safe_create_instance")
    @patch("onadata.libs.utils.csv_import.dict2xmlsubmission")
    def test_submit_csv_xml_location_property_test(self, d2x, safe_create_instance):
        self._publish_xls_file(self.xls_file_path)
        self.xform = XForm.objects.get()
        safe_create_instance.return_value = [
            None,
        ]
        single_csv = open(os.path.join(self.fixtures_dir, "single.csv"), "rb")
        csv_import.submit_csv(self.user.username, self.xform, single_csv)

        test_location_val = "83.3595 -32.8601 0 1"
        test_location2_val = "21.22474 -10.5601 50000 200"

        self.assertNotEqual(d2x.call_args, None, "dict2xmlsubmission not called")

        call_dict = d2x.call_args[0][0]

        self.assertEqual(
            call_dict.get("test_location"), test_location_val, "Location prop test fail"
        )
        self.assertEqual(
            call_dict.get("test_location2"),
            test_location2_val,
            "Location2 prop test fail",
        )

    def test_submit_csv_and_rollback(self):
        xls_file_path = os.path.join(
            settings.PROJECT_ROOT, "apps", "main", "tests", "fixtures", "tutorial.xlsx"
        )
        self._publish_xls_file(xls_file_path)
        self.xform = XForm.objects.get()

        count = Instance.objects.count()
        self._create_user("tori", "tori")
        csv_import.submit_csv(self.user.username, self.xform, self.good_csv)
        self.assertEqual(Instance.objects.count(), count + 9, "submit_csv test Failed!")
        # Check that correct # of submissions belong to our user
        self.assertEqual(
            Instance.objects.filter(user=self.user).count(),
            count + 8,
            "submit_csv username check failed!",
        )
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.num_of_submissions, count + 9)

        # Test rollback on error and user feedback
        with patch(
            "onadata.libs.utils.csv_import.safe_create_instance"
        ) as safe_create_mock:
            safe_create_mock.side_effect = [AttributeError]
            initial_count = self.xform.num_of_submissions
            resp = csv_import.submit_csv(self.user.username, self.xform, self.good_csv)
            self.assertEqual(resp, {"job_status": "FAILURE"})
            self.xform.refresh_from_db()
            self.assertEqual(initial_count, self.xform.num_of_submissions)

    @override_settings(ASYNC_POST_SUBMISSION_PROCESSING_ENABLED=True)
    def test_submit_csv_count_with_delayed_async_processing(self):
        """Delayed count tasks do not double-count imported submissions."""
        self._publish_xls_file(self.xls_file_path)
        xform = XForm.objects.get()

        with (
            patch(
                "onadata.apps.logger.tasks.update_xform_submission_count_async."
                "apply_async"
            ) as count_task,
            patch("onadata.apps.logger.tasks.save_full_json_async.apply_async"),
            patch(
                "onadata.apps.logger.tasks.update_project_date_modified_async."
                "apply_async"
            ),
            patch.object(csv_import, "PROGRESS_BATCH_UPDATE", 1),
        ):
            with open(
                os.path.join(self.fixtures_dir, "single.csv"), "rb"
            ) as single_csv:
                csv_import.submit_csv(self.user.username, xform, single_csv)

        count_task.assert_called_once()
        xform.refresh_from_db()
        self.assertEqual(xform.instances.filter(deleted_at__isnull=True).count(), 1)
        self.assertEqual(xform.num_of_submissions, 0)

        instance_id = count_task.call_args.kwargs["args"][0]
        update_xform_submission_count(Instance.objects.get(pk=instance_id))
        xform.refresh_from_db()
        self.assertEqual(xform.num_of_submissions, 1)

    @override_settings(ASYNC_POST_SUBMISSION_PROCESSING_ENABLED=True)
    def test_submit_csv_overwrite_count_with_delayed_async_processing(self):
        """Overwrite recounts deletions before delayed creation increments."""
        self._publish_xls_file(self.xls_file_path)
        xform = XForm.objects.get()

        task_patches = (
            patch(
                "onadata.apps.logger.tasks.update_xform_submission_count_async."
                "apply_async"
            ),
            patch("onadata.apps.logger.tasks.save_full_json_async.apply_async"),
            patch(
                "onadata.apps.logger.tasks.update_project_date_modified_async."
                "apply_async"
            ),
        )

        with task_patches[0] as count_task, task_patches[1], task_patches[2]:
            with open(
                os.path.join(self.fixtures_dir, "single.csv"), "rb"
            ) as single_csv:
                csv_import.submit_csv(self.user.username, xform, single_csv)

            first_instance_id = count_task.call_args.kwargs["args"][0]
            update_xform_submission_count(Instance.objects.get(pk=first_instance_id))
            xform.refresh_from_db()
            self.assertEqual(xform.num_of_submissions, 1)

            count_task.reset_mock()
            with open(
                os.path.join(self.fixtures_dir, "single.csv"), "rb"
            ) as single_csv:
                csv_import.submit_csv(
                    self.user.username, xform, single_csv, overwrite=True
                )

        count_task.assert_called_once()
        xform.refresh_from_db()
        self.assertEqual(xform.instances.filter(deleted_at__isnull=True).count(), 1)
        self.assertEqual(xform.num_of_submissions, 0)

        instance_id = count_task.call_args.kwargs["args"][0]
        update_xform_submission_count(Instance.objects.get(pk=instance_id))
        xform.refresh_from_db()
        self.assertEqual(xform.num_of_submissions, 1)

    @override_settings(ASYNC_POST_SUBMISSION_PROCESSING_ENABLED=True)
    def test_failed_submit_csv_count_with_delayed_async_processing(self):
        """Rollback removes rows before their delayed count tasks run."""
        self._publish_xls_file(self.xls_file_path)
        xform = XForm.objects.get()

        with (
            patch(
                "onadata.apps.logger.tasks.update_xform_submission_count_async."
                "apply_async"
            ) as count_task,
            patch("onadata.apps.logger.tasks.save_full_json_async.apply_async"),
            patch(
                "onadata.apps.logger.tasks.update_project_date_modified_async."
                "apply_async"
            ),
            patch(
                "onadata.libs.utils.csv_import.MetaDataSerializer.save",
                side_effect=RuntimeError("metadata save failed"),
            ),
        ):
            with open(
                os.path.join(self.fixtures_dir, "single.csv"), "rb"
            ) as single_csv:
                result = csv_import.submit_csv(self.user.username, xform, single_csv)

        count_task.assert_called_once()
        instance_id = count_task.call_args.kwargs["args"][0]
        self.assertFalse(Instance.objects.filter(pk=instance_id).exists())
        xform.refresh_from_db()
        self.assertEqual(xform.num_of_submissions, 0)
        self.assertEqual(result["job_status"], "FAILURE")

    @patch("onadata.libs.utils.logger_tools.send_message")
    def test_submit_csv_edits(self, send_message_mock):
        xls_file_path = os.path.join(
            settings.PROJECT_ROOT, "apps", "main", "tests", "fixtures", "tutorial.xlsx"
        )
        self._publish_xls_file(xls_file_path)
        xform = XForm.objects.get()

        csv_import.submit_csv(self.user.username, xform, self.good_csv)
        self.assertEqual(
            Instance.objects.count(), 9, "submit_csv edits #1 test Failed!"
        )

        edit_csv = open(os.path.join(self.fixtures_dir, "edit.csv"))
        edit_csv_str = edit_csv.read()

        edit_csv = BytesIO(
            edit_csv_str.format(
                *[x.get("uuid") for x in Instance.objects.values("uuid")]
            ).encode("utf-8")
        )

        count = Instance.objects.count()
        csv_import.submit_csv(self.user.username, xform, edit_csv)
        self.assertEqual(
            Instance.objects.count(), count, "submit_csv edits #2 test Failed!"
        )
        # message sent upon submission edit
        self.assertTrue(send_message_mock.called)
        instance_id = xform.instances.filter().order_by("date_modified").last().pk
        send_message_mock.assert_called_with(
            instance_id=instance_id,
            target_id=xform.id,
            target_type=XFORM,
            message_verb=SUBMISSION_EDITED,
            message_description="imported_via_csv",
            user=self.user,
        )

    def test_import_non_utf8_csv(self):
        xls_file_path = os.path.join(self.fixtures_dir, "mali_health.xlsx")
        self._publish_xls_file(xls_file_path)
        self.xform = XForm.objects.get()

        count = Instance.objects.count()
        non_utf8_csv = open(os.path.join(self.fixtures_dir, "non_utf8.csv"), "rb")
        result = csv_import.submit_csv(self.user.username, self.xform, non_utf8_csv)
        self.assertEqual(
            result.get("error"),
            "CSV file must be utf-8 encoded",
            "Incorrect error message returned.",
        )
        self.assertEqual(
            Instance.objects.count(), count, "Non unicode csv import rollback failed!"
        )

    def test_reject_spaces_in_headers(self):
        xls_file_path = os.path.join(self.fixtures_dir, "space_in_header.xlsx")
        self._publish_xls_file(xls_file_path)
        self.xform = XForm.objects.get()

        non_utf8csv = open(os.path.join(self.fixtures_dir, "header_space.csv"), "rb")
        result = csv_import.submit_csv(self.user.username, self.xform, non_utf8csv)
        self.assertEqual(
            result.get("error"),
            "CSV file fieldnames should not contain spaces",
            "Incorrect error message returned.",
        )

    def test_nested_geo_paths_csv(self):
        self.xls_file_path = os.path.join(self.fixtures_dir, "tutorial-nested-geo.xlsx")
        self._publish_xls_file(self.xls_file_path)
        self.xform = XForm.objects.get()

        good_csv = open(os.path.join(self.fixtures_dir, "another_good.csv"), "rb")
        csv_import.submit_csv(self.user.username, self.xform, good_csv)
        self.assertEqual(
            Instance.objects.count(), 9, "submit_csv edits #1 test Failed!"
        )

    def test_csv_with_multiple_select_in_one_column(self):
        self.xls_file_path = os.path.join(
            self.fixtures_dir, "form_with_multiple_select.xlsx"
        )
        self._publish_xls_file(self.xls_file_path)
        self.xform = XForm.objects.get()

        good_csv = open(
            os.path.join(self.fixtures_dir, "csv_import_with_multiple_select.csv"), "rb"
        )
        csv_import.submit_csv(self.user.username, self.xform, good_csv)
        self.assertEqual(
            Instance.objects.count(), 1, "submit_csv edits #1 test Failed!"
        )

    def test_csv_imports_are_tracked(self):
        """
        Test that submissions created via CSV Import are tracked
        """
        self.xls_file_path = os.path.join(
            self.fixtures_dir, "form_with_multiple_select.xlsx"
        )
        self._publish_xls_file(self.xls_file_path)
        self.xform = XForm.objects.get()

        good_csv = open(
            os.path.join(self.fixtures_dir, "csv_import_with_multiple_select.csv"), "rb"
        )
        csv_import.submit_csv(self.user.username, self.xform, good_csv)
        self.assertEqual(Instance.objects.count(), 1)
        self.assertEqual(Instance.objects.first().status, "imported_via_csv")

    def test_csv_imports_initiator_stored(self):
        """
        Test that the user who imported data via CSV is tracked
        """
        xls_file_path = os.path.join(
            settings.PROJECT_ROOT, "apps", "main", "tests", "fixtures", "tutorial.xlsx"
        )
        self._publish_xls_file(xls_file_path)
        self.xform = XForm.objects.get()

        csv_import.submit_csv(self.user.username, self.xform, self.good_csv)
        self.assertEqual(
            Instance.objects.count(), 9, "submit_csv edits #1 test Failed!"
        )
        # Ensure bob user is tagged as the person who initiated the CSV Import
        metadata_qs = MetaData.objects.filter(data_type=IMPORTED_VIA_CSV_BY)
        self.assertEqual(metadata_qs.count(), 9)
        self.assertEqual(metadata_qs.first().data_value, self.user.username)

    def test_csv_with_repeats_import(self):
        self.xls_file_path = os.path.join(
            self.this_directory, "fixtures", "csv_export", "tutorial_w_repeats.xlsx"
        )
        repeats_csv = open(
            os.path.join(
                self.this_directory, "fixtures", "csv_export", "tutorial_w_repeats.csv"
            ),
            "rb",
        )
        self._publish_xls_file(self.xls_file_path)
        self.xform = XForm.objects.get()
        pre_count = self.xform.instances.count()
        csv_import.submit_csv(self.user.username, self.xform, repeats_csv)
        count = self.xform.instances.count()
        self.assertEqual(count, 1 + pre_count)

    def test_csv_with__more_than_4_repeats_import(self):
        self.xls_file_path = os.path.join(
            self.this_directory, "fixtures", "csv_export", "tutorial_w_repeats.xlsx"
        )
        repeats_csv = open(
            os.path.join(
                self.this_directory,
                "fixtures",
                "csv_export",
                "tutorial_w_repeats_import.csv",
            ),
            "rb",
        )
        self._publish_xls_file(self.xls_file_path)
        self.xform = XForm.objects.get()
        pre_count = self.xform.instances.count()
        csv_import.submit_csv(self.user.username, self.xform, repeats_csv)

        count = self.xform.instances.count()
        self.assertEqual(count, 1 + pre_count)

        instance = self.xform.instances.last()
        # repeats should be 6
        self.assertEqual(6, len(instance.json.get("children")))

    @patch("onadata.libs.utils.csv_import.AsyncResult")
    def test_get_async_csv_submission_status(self, AsyncResult):
        result = csv_import.get_async_csv_submission_status(None)
        self.assertEqual(result, {"error": "Empty job uuid", "job_status": "FAILURE"})

        class BacklogLimitExceededMockAsyncResult(object):
            def __init__(self):
                self.result = 0

            @property
            def state(self):
                raise BacklogLimitExceeded()

        AsyncResult.return_value = BacklogLimitExceededMockAsyncResult()
        result = csv_import.get_async_csv_submission_status("x-y-z")
        self.assertEqual(result, {"job_status": "PENDING"})

        class MockAsyncResult(object):
            def __init__(self):
                self.result = self.state = "SUCCESS"

            def get(self):
                return {"job_status": "SUCCESS"}

        AsyncResult.return_value = MockAsyncResult()
        result = csv_import.get_async_csv_submission_status("x-y-z")
        self.assertEqual(result, {"job_status": "SUCCESS"})

        class MockAsyncResult2(object):
            def __init__(self):
                self.result = self.state = "PROGRESS"
                self.info = {
                    "info": [],
                    "job_status": "PROGRESS",
                    "progress": 4000,
                    "total": 70605,
                }

        AsyncResult.return_value = MockAsyncResult2()
        result = csv_import.get_async_csv_submission_status("x-y-z")
        self.assertEqual(
            result,
            {"info": [], "job_status": "PROGRESS", "progress": 4000, "total": 70605},
        )

        class MockAsyncResultIOError(object):
            def __init__(self):
                self.result = IOError("File not found!")
                self.state = "FAILURE"

        AsyncResult.return_value = MockAsyncResultIOError()
        result = csv_import.get_async_csv_submission_status("x-y-z")
        self.assertEqual(result, {"error": "File not found!", "job_status": "FAILURE"})

        # shouldn't fail if info is not of type dict
        class MockAsyncResult2(object):
            def __init__(self):
                self.result = self.state = "PROGRESS"
                self.info = None

        AsyncResult.return_value = MockAsyncResult2()
        result = csv_import.get_async_csv_submission_status("x-y-z")
        self.assertEqual(result, {"job_status": "PROGRESS"})

    def test_submission_xls_to_csv(self):
        """Test that submission_xls_to_csv converts to csv"""
        c_csv_file = csv_import.submission_xls_to_csv(self.good_xls)

        c_csv_file.seek(0)
        c_csv_reader = ucsv.DictReader(c_csv_file, encoding="utf-8-sig")
        g_csv_reader = ucsv.DictReader(self.good_csv, encoding="utf-8-sig")

        self.assertEqual(g_csv_reader.fieldnames[10], c_csv_reader.fieldnames[10])

    @patch("onadata.libs.utils.csv_import.safe_create_instance")
    def test_submit_csv_instance_id_consistency(self, safe_create_instance):
        self._publish_xls_file(self.xls_file_path)
        self.xform = XForm.objects.get()

        safe_create_instance.return_value = {}
        single_csv = open(os.path.join(self.fixtures_dir, "single.csv"), "rb")
        csv_import.submit_csv(self.user.username, self.xform, single_csv)
        xml_file_param = BytesIO(
            open(os.path.join(self.fixtures_dir, "single.xml"), "rb").read()
        )
        safe_create_args = list(safe_create_instance.call_args[0])

        instance_xml = fromstring(safe_create_args[1].getvalue())
        single_instance_xml = fromstring(xml_file_param.getvalue())

        instance_id = [m.find("instanceID").text for m in instance_xml.findall("meta")][
            0
        ]
        single_instance_id = [
            m.find("instanceID").text for m in single_instance_xml.findall("meta")
        ][0]

        self.assertEqual(
            len(instance_id),
            len(single_instance_id),
            "Same uuid length in generated xml",
        )

    @patch("onadata.libs.utils.logger_tools.send_message")
    def test_data_upload(self, send_message_mock):
        """Data upload for submissions with no uuids"""
        self._publish_xls_file(self.xls_file_path)
        xform = XForm.objects.get()
        count = Instance.objects.count()
        single_csv = open(
            os.path.join(self.fixtures_dir, "single_data_upload.csv"), "rb"
        )
        csv_import.submit_csv(self.user.username, xform, single_csv)
        xform.refresh_from_db()
        self.assertEqual(xform.num_of_submissions, count + 1)
        instance_id = xform.instances.last().pk
        # message sent upon submission creation
        self.assertTrue(send_message_mock.called)
        send_message_mock.assert_called_with(
            instance_id=instance_id,
            target_id=xform.id,
            target_type=XFORM,
            message_verb=SUBMISSION_CREATED,
            message_description="imported_via_csv",
            user=self.user,
        )

    def test_excel_date_conversion(self):
        """Convert date from 01/01/1900 to 01-01-1900"""
        date_md_form = """
        | survey |
        |        | type     | name  | label |
        |        | today    | today | Today |
        |        | text     | name  | Name  |
        |        | date     | tdate | Date  |
        |        | start    | start |       |
        |        | end      | end   |       |
        |        | dateTime | now   | Now   |
        | choices |
        |         | list name | name   | label  |
        | settings |
        |          | form_title | form_id |
        |          | Dates      | dates   |
        """

        self._create_user_and_login()
        data = {"name": "data"}
        survey = self.md_to_pyxform_survey(date_md_form, kwargs=data)
        survey["sms_keyword"] = survey["id_string"]
        project = get_user_default_project(self.user)
        xform = XForm(
            created_by=self.user,
            user=self.user,
            xml=survey.to_xml(),
            json=survey.to_json(),
            project=project,
        )
        xform.save()
        date_csv = open(os.path.join(self.fixtures_dir, "date.csv"), "rb")
        date_csv.seek(0)

        csv_reader = ucsv.DictReader(date_csv, encoding="utf-8-sig")
        xl_dates = []
        xl_datetime = []
        # xl dates
        for row in csv_reader:
            xl_dates.append(row.get("tdate"))
            xl_datetime.append(row.get("now"))

        csv_import.submit_csv(self.user.username, xform, date_csv)
        # converted dates
        conv_dates = [
            instance.json.get("tdate")
            for instance in Instance.objects.filter(xform=xform).order_by(
                "date_created"
            )
        ]
        conv_datetime = [
            instance.json.get("now")
            for instance in Instance.objects.filter(xform=xform).order_by(
                "date_created"
            )
        ]

        self.assertEqual(xl_dates, ["3/1/2019", "2/26/2019"])
        self.assertEqual(
            xl_datetime, ["6/12/2020 13:20", "2019-03-11T16:00:51.147+02:00"]
        )
        self.assertEqual(
            conv_datetime, ["2020-06-12T13:20:00", "2019-03-11T16:00:51.147000+02:00"]
        )
        self.assertEqual(conv_dates, ["2019-03-01", "2019-02-26"])

    def test_enforces_data_type_and_rollback(self):
        """
        Test that data type constraints are enforced and instances created
        during the process are rolled back
        """
        # Test integer constraint is enforced
        xls_file_path = os.path.join(
            settings.PROJECT_ROOT, "apps", "main", "tests", "fixtures", "tutorial.xlsx"
        )
        self._publish_xls_file(xls_file_path)
        self.xform = XForm.objects.last()

        bad_data = open(os.path.join(self.fixtures_dir, "bad_data.csv"), "rb")
        count = Instance.objects.count()
        result = csv_import.submit_csv(self.user.username, self.xform, bad_data)

        expected_error = (
            "Invalid CSV data imported in row(s): {1: ['Unknown date format(s)"
            ": 2014-0903', 'Unknown datetime format(s): sdsa', "
            "'Unknown integer format(s): 21.53'], 2: ['Unknown integer format"
            "(s): 22.32'], 4: ['Unknown date format(s): 2014-0900'], "
            "5: ['Unknown date format(s): 2014-0901'], 6: ['Unknown "
            "date format(s): 2014-0902'], 7: ['Unknown date format(s):"
            " 2014-0903']}"
        )
        self.assertEqual(result.get("error"), expected_error)
        # Assert all created instances were rolled back
        self.assertEqual(count, Instance.objects.count())

    def test_csv_import_with_overwrite(self):
        self._publish_xls_file(self.xls_file_path)

        surveys = ["uuid1"]

        paths = [
            os.path.join(
                self.fixtures_dir, "tutorial", "instances", s, "submission.xml"
            )
            for s in surveys
        ]

        for path in paths:
            self._make_submission(path)

        self.xform = XForm.objects.last()
        count = self.xform.instances.all().count()

        self.assertEqual(count, 1)

        single_csv = open(os.path.join(self.fixtures_dir, "same_uuid.csv"), "rb")

        csv_import.submit_csv(
            self.user.username, self.xform, single_csv, overwrite=True
        )
        self.xform.refresh_from_db()
        count = self.xform.instances.filter(deleted_at=None).count()

        self.assertEqual(count, 1)
        self.assertEqual(self.xform.num_of_submissions, 1)

    def test_get_columns_by_type(self):
        """
        Test get_columns_by_type() returns columns in groups
        """
        self.xls_file_path = os.path.join(
            self.fixtures_dir, "form_with_multiple_select.xlsx"
        )
        self._publish_xls_file(self.xls_file_path)
        xform = XForm.objects.get()
        columns = get_columns_by_type(["date"], xform.json_dict())
        self.assertEqual(
            columns, ["section_A/date_of_survey", "section_B/year_established"]
        )
        good_csv = open(
            os.path.join(self.fixtures_dir, "csv_import_with_multiple_select.csv"), "rb"
        )
        csv_import.submit_csv(self.user.username, xform, good_csv)
        self.assertEqual(Instance.objects.count(), 1)
        submission = Instance.objects.first()
        self.assertEqual(submission.status, "imported_via_csv")
        self.assertEqual(submission.json["section_A/date_of_survey"], "2015-09-10")
        self.assertTrue(
            submission.json["section_B/year_established"].startswith("1890")
        )

    def _publish_nested_repeat_select_multiple(self):
        """Publish the nested repeat select-multiple test form."""
        md_xform = """
        | survey  |                          |              |                   |
        |         | type                     | name         | label             |
        |         | text                     | name         | Name              |
        |         | integer                  | age          | Age               |
        |         | begin group              | grp1         | Group 1           |
        |         | begin group              | grp2         | Group 2           |
        |         | begin repeat             | browser_use  | Browser Use       |
        |         | begin group              | grp3         | Group 3           |
        |         | begin group              | grp4         | Group 4           |
        |         | begin group              | grp5         | Group 5           |
        |         | integer                  | year         | Year              |
        |         | select_multiple browsers | browsers     | Browsers          |
        |         | end group                |              |                   |
        |         | end group                |              |                   |
        |         | end group                |              |                   |
        |         | end repeat               |              |                   |
        |         | end group                |              |                   |
        |         | end group                |              |                   |
        | choices |                          |              |                   |
        |         | list_name                | name         | label             |
        |         | browsers                 | firefox      | Firefox           |
        |         | browsers                 | chrome       | Chrome            |
        |         | browsers                 | ie           | Internet Explorer |
        |         | browsers                 | safari       | Safari            |"""
        return self._publish_markdown(md_xform, self.user, id_string="nested_split")

    @staticmethod
    def _use_legacy_inline_choices_json(xform):
        """Move browser choices inline to recreate the legacy JSON shape."""
        legacy_json = deepcopy(xform.json)
        choices = legacy_json["choices"].pop("browsers")

        elements = list(legacy_json["children"])
        while elements:
            element = elements.pop()
            if element.get("name") == "browsers":
                element["children"] = choices
                break
            elements.extend(element.get("children", []))
        else:
            raise AssertionError("Browsers question not found")

        XForm.objects.filter(pk=xform.pk).update(json=legacy_json)
        xform.refresh_from_db()
        if hasattr(xform, "_survey"):
            del xform._survey  # pylint: disable=protected-access
        return legacy_json

    def test_select_multiples_grouped_repeating_w_split(self):
        """Select multiple choices within group within repeat with split"""
        xform = self._publish_nested_repeat_select_multiple()

        with open(
            os.path.join(
                self.fixtures_dir, "csv_import_multiple_split_group_repeat.csv"
            ),
            "rb",
        ) as csv_file:
            csv_import.submit_csv(self.user.username, xform, csv_file)
            self.assertEqual(Instance.objects.count(), 1)
            submission = Instance.objects.first()
            self.assertEqual(
                submission.json["grp1/grp2/browser_use"],
                [
                    {
                        "grp1/grp2/browser_use/grp3/grp4/grp5/year": 2010,
                        "grp1/grp2/browser_use/grp3/grp4/grp5/browsers": "firefox safari",
                    },
                    {
                        "grp1/grp2/browser_use/grp3/grp4/grp5/year": 2011,
                        "grp1/grp2/browser_use/grp3/grp4/grp5/browsers": "firefox chrome",
                    },
                ],
            )

    def test_select_multiples_grouped_repeating_w_split_legacy_json(self):
        """CSV import handles legacy select-multiple choices being unavailable."""
        xform = self._publish_nested_repeat_select_multiple()
        legacy_json = self._use_legacy_inline_choices_json(xform)

        self.assertIsNone(xform.get_survey_element("browsers").choices)
        combined_header = "grp1/grp2/browser_use[1]/grp3/grp4/grp5/browsers"
        headers = xform.get_headers(repeat_iterations=1)
        self.assertIn(combined_header, headers)
        self.assertFalse(
            any(header.startswith(f"{combined_header}/") for header in headers)
        )

        with open(
            os.path.join(
                self.fixtures_dir,
                "csv_import_multiple_split_group_repeat.csv",
            ),
            "rb",
        ) as csv_file:
            csv_import.submit_csv(self.user.username, xform, csv_file)

        self.assertEqual(Instance.objects.count(), 1)
        submission = Instance.objects.first()
        repeat_path = "grp1/grp2/browser_use/grp3/grp4/grp5"
        self.assertEqual(
            submission.json["grp1/grp2/browser_use"],
            [
                {
                    f"{repeat_path}/year": 2010,
                    f"{repeat_path}/browsers": "firefox safari",
                },
                {
                    f"{repeat_path}/year": 2011,
                    f"{repeat_path}/browsers": "firefox chrome",
                },
            ],
        )
        xform.refresh_from_db()
        self.assertEqual(xform.json, legacy_json)

    def test_select_multiples_grouped_repeating_wo_split(self):
        """Select multiple choices within group within repeat without split"""
        md_xform = """
        | survey  |                          |              |                   |
        |         | type                     | name         | label             |
        |         | text                     | name         | Name              |
        |         | integer                  | age          | Age               |
        |         | begin group              | grp1         | Group 1           |
        |         | begin group              | grp2         | Group 2           |
        |         | begin repeat             | browser_use  | Browser Use       |
        |         | begin group              | grp3         | Group 3           |
        |         | begin group              | grp4         | Group 4           |
        |         | begin group              | grp5         | Group 5           |
        |         | integer                  | year         | Year              |
        |         | select_multiple browsers | browsers     | Browsers          |
        |         | end group                |              |                   |
        |         | end group                |              |                   |
        |         | end group                |              |                   |
        |         | end repeat               |              |                   |
        |         | end group                |              |                   |
        |         | end group                |              |                   |
        | choices |                          |              |                   |
        |         | list_name                | name         | label             |
        |         | browsers                 | firefox      | Firefox           |
        |         | browsers                 | chrome       | Chrome            |
        |         | browsers                 | ie           | Internet Explorer |
        |         | browsers                 | safari       | Safari            |"""
        xform = self._publish_markdown(md_xform, self.user, id_string="nested_split")

        with open(
            os.path.join(
                self.fixtures_dir, "csv_import_multiple_wo_split_group_repeat.csv"
            ),
            "rb",
        ) as csv_file:
            csv_import.submit_csv(self.user.username, xform, csv_file)
            self.assertEqual(Instance.objects.count(), 1)
            submission = Instance.objects.first()
            self.assertEqual(
                submission.json["grp1/grp2/browser_use"],
                [
                    {
                        "grp1/grp2/browser_use/grp3/grp4/grp5/year": 2010,
                        "grp1/grp2/browser_use/grp3/grp4/grp5/browsers": "firefox safari",
                    },
                    {
                        "grp1/grp2/browser_use/grp3/grp4/grp5/year": 2011,
                        "grp1/grp2/browser_use/grp3/grp4/grp5/browsers": "firefox chrome",
                    },
                ],
            )

    def test_submission_xls_to_csv_with_empty_date_cells(self):
        """Test that submission_xls_to_csv handles empty cells in date columns.

        Regression test for AttributeError when calling .isoformat() on None
        values in date columns.

        The date column detection logic in submission_xls_to_csv checks is_date
        on the row where it stops iterating (when value becomes None or reaches
        max_row-1). We structure the test data so that:
        - Rows 2 and 3 have dates (loop advances through both)
        - Row 3 is where is_date gets checked (since 3 < 4-1 is False)
        - Row 4 has an empty cell, which triggers the bug when iterating
        """
        # Create an Excel workbook with a date column containing empty cells
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "data"

        # Add headers
        sheet["A1"] = "name"
        sheet["B1"] = "date_field"
        sheet["C1"] = "age"

        # Row 2: first data row with valid date
        sheet["A2"] = "John"
        sheet["B2"] = datetime(2023, 5, 15)
        sheet["B2"].number_format = "YYYY-MM-DD"
        sheet["C2"] = 30

        # Row 3: second data row with valid date (is_date check happens here)
        sheet["A3"] = "Jane"
        sheet["B3"] = datetime(2023, 6, 20)
        sheet["B3"].number_format = "YYYY-MM-DD"
        sheet["C3"] = 25

        # Row 4: third data row with EMPTY date - triggers AttributeError
        sheet["A4"] = "Bob"
        sheet["B4"] = None  # Empty date cell - this causes AttributeError
        sheet["C4"] = 35

        # Save workbook to BytesIO
        xls_file = BytesIO()
        workbook.save(xls_file)
        xls_file.seek(0)

        # This should not raise AttributeError
        csv_file = csv_import.submission_xls_to_csv(xls_file)

        # Verify the CSV was created and contains the expected data
        csv_file.seek(0)
        csv_reader = ucsv.DictReader(csv_file, encoding="utf-8-sig")
        rows = list(csv_reader)

        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["name"], "John")
        self.assertEqual(rows[1]["name"], "Jane")
        self.assertEqual(rows[2]["name"], "Bob")

        # The empty date cell should remain as empty string or None representation
        self.assertIn(rows[2]["date_field"], ["", "None", None])

    def test_csv_import_duplicate_submission_no_crash(self):
        """
        Test that CSV import handles duplicate submissions gracefully.

        During CSV import, a plain HttpRequest() is created without META data.
        When a duplicate submission is detected, the code tries to call
        request.build_absolute_uri() which would raise KeyError('SERVER_NAME').
        This test verifies the import completes without crashing.

        This simulates a race condition where get_submission_meta_dict's
        duplicate check passes, but create_instance finds a duplicate.
        """
        self._publish_xls_file(self.xls_file_path)
        xform = XForm.objects.get()

        # First import - should succeed
        single_csv = open(os.path.join(self.fixtures_dir, "single.csv"), "rb")
        result = csv_import.submit_csv(self.user.username, xform, single_csv)
        self.assertEqual(result.get("additions"), 1)
        self.assertEqual(result.get("duplicates"), 0)
        self.assertEqual(Instance.objects.count(), 1)

        # Patch get_submission_meta_dict to bypass duplicate pre-check
        # This simulates a race condition where two workers process the same
        # submission and both pass the pre-check before either commits
        _original_func = csv_import.get_submission_meta_dict

        def patched_get_submission_meta_dict(xform, instance_id):
            # Return the original instance_id without checking for duplicates
            uuid_arg = instance_id or f"uuid:{__import__('uuid').uuid4()}"
            return [{"instanceID": uuid_arg}, 0]

        with patch.object(
            csv_import, "get_submission_meta_dict", patched_get_submission_meta_dict
        ):
            # Second import with same UUID - should handle duplicate without crashing
            single_csv = open(os.path.join(self.fixtures_dir, "single.csv"), "rb")
            result = csv_import.submit_csv(self.user.username, xform, single_csv)

        # Should report duplicate, not crash with KeyError
        self.assertEqual(result.get("additions"), 0)
        self.assertEqual(result.get("duplicates"), 1)
        self.assertEqual(Instance.objects.count(), 1)
