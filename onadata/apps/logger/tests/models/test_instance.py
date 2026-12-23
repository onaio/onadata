# -*- coding: utf-8 -*-
"""
Test Instance model.
"""

import os
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from unittest.mock import Mock, patch
from xml.etree.ElementTree import ParseError

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.http.request import HttpRequest
from django.test import TestCase, override_settings

from django_digest.test import DigestAuth

from onadata.apps.logger.models import (
    Attachment,
    Entity,
    EntityList,
    Instance,
    RegistrationForm,
    SubmissionReview,
    SurveyType,
    XForm,
)
from onadata.apps.logger.models.instance import (
    get_id_string_from_xml_str,
    numeric_checker,
    save_full_json,
)
from onadata.apps.logger.xform_instance_parser import InstanceFormatError
from onadata.apps.main.models.meta_data import MetaData
from onadata.apps.main.tests.test_base import TestBase
from onadata.apps.viewer.models.parsed_instance import (
    ParsedInstance,
    query_data,
    query_fields_data,
)
from onadata.libs.serializers.submission_review_serializer import (
    SubmissionReviewSerializer,
)
from onadata.libs.utils.common_tags import MONGO_STRFTIME, SUBMITTED_BY
from onadata.libs.utils.user_auth import get_user_default_project


class TestInstance(TestBase):
    def setUp(self):
        super().setUp()

    def test_stores_json(self):
        self._publish_transportation_form_and_submit_instance()
        instance = Instance.objects.first()

        self.assertEqual(
            instance.json,
            {
                "_id": instance.pk,
                "_tags": [],
                "_uuid": "5b2cc313-fc09-437e-8149-fcd32f695d41",
                "_notes": [],
                "image1": "1335783522563.jpg",
                "_edited": False,
                "_status": "submitted_via_web",
                "_version": "2014111",
                "_duration": "",
                "_xform_id": instance.xform.pk,
                "_attachments": [],
                "_geolocation": [None, None],
                "_media_count": 0,
                "_total_media": 1,
                "_submitted_by": "bob",
                "_last_edited_by": None,
                "_date_modified": instance.date_modified.isoformat(),
                "meta/instanceID": "uuid:5b2cc313-fc09-437e-8149-fcd32f695d41",
                "_submission_time": instance.date_created.isoformat(),
                "_xform_id_string": "transportation_2011_07_25",
                "_bamboo_dataset_id": "",
                "_media_all_received": False,
                "transport/available_transportation_types_to_referral_facility": "none",
            },
        )

    def test_save_full_json_skips_changed_xml(self):
        """Json built from XML that has changed since does not overwrite newer json"""
        self._publish_transportation_form_and_submit_instance()
        stale_instance = Instance.objects.first()
        instance = Instance.objects.get(pk=stale_instance.pk)
        instance.xml = instance.xml.replace(">none<", ">ambulance<")
        instance.checksum = sha256(instance.xml.encode("utf-8")).hexdigest()
        instance.save()

        save_full_json(stale_instance)

        instance.refresh_from_db()
        self.assertEqual(
            instance.json[
                "transport/available_transportation_types_to_referral_facility"
            ],
            "ambulance",
        )

    def test_save_with_update_fields_iterator_saves_every_field(self):
        """A partial save given a single-pass iterator saves the requested fields"""
        self._publish_transportation_form_and_submit_instance()
        instance = Instance.objects.first()
        instance.status = "updated"

        instance.save(update_fields=iter(["status"]))

        instance.refresh_from_db()
        self.assertEqual(instance.status, "updated")

    def test_soft_delete_attachments(self):
        """Unreferenced attachments are deleted.

        Earlier deleted attachments deleted_at unchanged.
        """
        self._publish_transportation_form_and_submit_instance()
        instance = Instance.objects.first()
        deleted_at = datetime.now(timezone.utc) - timedelta(days=1)

        def create_attachment(name, **kwargs):
            return Attachment.objects.create(
                instance=instance,
                name=name,
                mimetype="image/jpeg",
                media_file=SimpleUploadedFile(
                    name, b"fake-content", content_type="image/jpeg"
                ),
                **kwargs,
            )

        referenced = create_attachment("1335783522563.jpg")
        unreferenced = create_attachment("forest.jpg")
        deleted = create_attachment("sunset.jpg", deleted_at=deleted_at)

        instance.soft_delete_attachments()

        referenced.refresh_from_db()
        unreferenced.refresh_from_db()
        deleted.refresh_from_db()
        self.assertIsNone(referenced.deleted_at)
        self.assertIsNotNone(unreferenced.deleted_at)
        self.assertEqual(deleted.deleted_at, deleted_at)

    def test_updates_json_date_modified_on_save(self):
        """_date_modified in `json` field is updated on save"""
        old_mocked_now = datetime(2023, 9, 21, 8, 27, 0, tzinfo=timezone.utc)

        with patch("django.utils.timezone.now", Mock(return_value=old_mocked_now)):
            self._publish_transportation_form_and_submit_instance()

        instance = Instance.objects.first()
        self.assertEqual(instance.date_modified, old_mocked_now)
        self.assertEqual(
            instance.json.get("_date_modified"), old_mocked_now.isoformat()
        )

        # After saving the date_modified in json should update
        mocked_now = datetime(2023, 9, 21, 9, 3, 0, tzinfo=timezone.utc)

        with patch("django.utils.timezone.now", Mock(return_value=mocked_now)):
            instance.save()

        instance.refresh_from_db()
        self.assertEqual(instance.date_modified, mocked_now)
        self.assertEqual(instance.json.get("_date_modified"), mocked_now.isoformat())
        # date_created, _submission_time is not altered
        self.assertEqual(instance.date_created, old_mocked_now)
        self.assertEqual(
            instance.json.get("_submission_time"), old_mocked_now.isoformat()
        )

    @patch("django.utils.timezone.now")
    def test_json_stores_user_attribute(self, mock_time):
        mock_time.return_value = datetime.utcnow().replace(tzinfo=timezone.utc)
        self._publish_transportation_form()

        # make account require phone auth
        self.user.profile.require_auth = True
        self.user.profile.save()

        # submit instance with a request user
        path = os.path.join(
            self.this_directory,
            "fixtures",
            "transportation",
            "instances",
            self.surveys[0],
            self.surveys[0] + ".xml",
        )

        auth = DigestAuth(self.login_username, self.login_password)
        self._make_submission(path, auth=auth)

        instances = Instance.objects.filter(xform_id=self.xform).all()
        self.assertTrue(len(instances) > 0)

        for instance in instances:
            self.assertEqual(instance.json[SUBMITTED_BY], "bob")
            self.assertIsNone(instance.json.get("_last_edited_by"))
            # check that the parsed instance's to_dict_for_mongo also contains
            # the _user key, which is what's used by the JSON REST service
            pi = ParsedInstance.objects.get(instance=instance)
            self.assertEqual(pi.to_dict_for_mongo()[SUBMITTED_BY], "bob")
            self.assertIsNone(pi.to_dict_for_mongo().get("_last_edited_by"))

    def test_set_instances_with_geopoints_on_submission_false(self):
        self._publish_transportation_form()

        self.assertFalse(self.xform.instances_with_geopoints)

        self._make_submissions()
        xform = XForm.objects.get(pk=self.xform.pk)

        self.assertFalse(xform.instances_with_geopoints)

    def test_deleted_submission_recalculates_form_geopoints(self):
        """Deletion, geometry changes and full saves refresh the form flag."""
        self._publish_xls_file_and_set_xform(self._fixture_path("gps", "gps.xlsx"))
        self._make_submission(
            self._fixture_path("gps", "instances", "gps_1980-01-23_20-52-08.xml")
        )
        instance = self.xform.instances.get()
        instance.deleted_at = datetime.now(timezone.utc)
        for fields in (["deleted_at"], ["geom"], None):
            with self.subTest(update_fields=fields):
                XForm.objects.filter(pk=self.xform.pk).update(
                    instances_with_geopoints=True
                )
                instance.save(update_fields=fields)
                self.xform.refresh_from_db()
                self.assertFalse(self.xform.instances_with_geopoints)

    def test_instances_with_geopoints_in_repeats(self):
        xls_path = self._fixture_path("gps", "gps_in_repeats.xlsx")
        self._publish_xls_file_and_set_xform(xls_path)

        self.assertFalse(self.xform.instances_with_geopoints)

        instance_path = self._fixture_path("gps", "gps_in_repeats_submission.xml")
        self._make_submission(instance_path)
        xform = XForm.objects.get(pk=self.xform.pk)

        self.assertTrue(xform.instances_with_geopoints)

    def test_set_instances_with_geopoints_on_submission_true(self):
        xls_path = self._fixture_path("gps", "gps.xlsx")
        self._publish_xls_file_and_set_xform(xls_path)

        self.assertFalse(self.xform.instances_with_geopoints)

        self._make_submissions_gps()
        xform = XForm.objects.get(pk=self.xform.pk)

        self.assertTrue(xform.instances_with_geopoints)

    @patch("onadata.apps.logger.models.instance.get_values_matching_key")
    def test_instances_with_malformed_geopoints_dont_trigger_value_error(
        self, mock_get_values_matching_key
    ):
        mock_get_values_matching_key.return_value = "40.81101715564728"
        xls_path = self._fixture_path("gps", "gps.xlsx")
        self._publish_xls_file_and_set_xform(xls_path)

        self.assertFalse(self.xform.instances_with_geopoints)

        path = self._fixture_path("gps", "instances", "gps_1980-01-23_20-52-08.xml")
        self._make_submission(path)
        xform = XForm.objects.get(pk=self.xform.pk)
        self.assertFalse(xform.instances_with_geopoints)

    def test_get_id_string_from_xml_str(self):
        submission = """<?xml version="1.0" encoding="UTF-8" ?>
        <submission xmlns:orx="http://openrosa.org/xforms">
            <data>
                <id_string id="id_string">
                    <element>data</element>
                    <data>random</data>
                </id_string>
            </data>
        </submission>
        """
        id_string = get_id_string_from_xml_str(submission)
        self.assertEqual(id_string, "id_string")

    def test_query_data_sort(self):
        self._publish_transportation_form()
        self._make_submissions()
        latest = Instance.objects.filter(xform=self.xform).latest("pk").pk
        oldest = Instance.objects.filter(xform=self.xform).first().pk

        data = [i.get("_id") for i in query_data(self.xform, sort="-_id")]
        self.assertEqual(data[0], latest)
        self.assertEqual(data[len(data) - 1], oldest)

        # sort with a json field
        data = [i.get("_id") for i in query_data(self.xform, sort='{"_id": "-1"}')]
        self.assertEqual(data[0], latest)
        self.assertEqual(data[len(data) - 1], oldest)

        # sort with a json field
        data = [i.get("_id") for i in query_data(self.xform, sort='{"_id": -1}')]
        self.assertEqual(data[0], latest)
        self.assertEqual(data[len(data) - 1], oldest)

    def test_query_filter_by_integer(self):
        self._publish_transportation_form()
        self._make_submissions()
        oldest = Instance.objects.filter(xform=self.xform).first().pk

        data = [
            i.get("_id")
            for i in query_data(self.xform, query='[{"_id": %s}]' % (oldest))
        ]
        self.assertEqual(len(data), 1)
        self.assertEqual(data, [oldest])

        # with fields
        data = [
            i.get("_id")
            for i in query_fields_data(
                self.xform, query='{"_id": %s}' % (oldest), fields='["_id"]'
            )
        ]
        self.assertEqual(len(data), 1)
        self.assertEqual(data, [oldest])

        # mongo $gt
        data = [
            i.get("_id")
            for i in query_fields_data(
                self.xform, query='{"_id": {"$gt": %s}}' % (oldest), fields='["_id"]'
            )
        ]
        self.assertEqual(self.xform.instances.count(), 4)
        self.assertEqual(len(data), 3)

    def test_query_filter_by_datetime_field(self):
        self._publish_transportation_form()
        now = datetime(2014, 1, 1, tzinfo=timezone.utc)
        times = [
            now,
            now + timedelta(seconds=1),
            now + timedelta(seconds=2),
            now + timedelta(seconds=3),
        ]
        self._make_submissions()

        atime = None

        for i in self.xform.instances.all().order_by("-pk"):
            i.date_created = times.pop()
            i.save()
            if atime is None:
                atime = i.date_created.strftime(MONGO_STRFTIME)

        # mongo $gt
        data = [
            i.get("_submission_time")
            for i in query_fields_data(
                self.xform,
                query='{"_submission_time": {"$lt": "%s"}}' % (atime),
                fields='["_submission_time"]',
            )
        ]
        self.assertEqual(self.xform.instances.count(), 4)
        self.assertEqual(len(data), 3)
        self.assertNotIn(atime, data)

    def test_instance_json_updated_on_review(self):
        """
        Test:
            -no review comment or status on instance json
                before submission review
            -instance json review fields update on review save
            -instance review methods
        """
        self._publish_transportation_form_and_submit_instance()
        instance = Instance.objects.first()
        self.assertNotIn("_review_status", instance.json.keys())
        self.assertNotIn("_review_comment", instance.json.keys())
        self.assertFalse(instance.has_a_review)

        data = {"instance": instance.id, "status": SubmissionReview.APPROVED}
        request = HttpRequest()
        request.user = self.user

        serializer_instance = SubmissionReviewSerializer(
            data=data, context={"request": request}
        )
        serializer_instance.is_valid()
        serializer_instance.save()
        instance.refresh_from_db()
        instance_review = instance.get_latest_review()

        self.assertNotIn("_review_comment", instance.json.keys())
        self.assertIn("_review_status", instance.json.keys())
        self.assertIn("_review_date", instance.json.keys())
        self.assertEqual(SubmissionReview.APPROVED, instance.json["_review_status"])
        self.assertEqual(SubmissionReview.APPROVED, instance_review.status)
        comment = instance_review.get_note_text()
        self.assertEqual(None, comment)
        self.assertTrue(instance.has_a_review)

        data = {
            "instance": instance.id,
            "note": "Hey There",
            "status": SubmissionReview.APPROVED,
        }

        serializer_instance = SubmissionReviewSerializer(
            data=data, context={"request": request}
        )
        serializer_instance.is_valid()
        serializer_instance.save()
        instance.refresh_from_db()
        instance_review = instance.get_latest_review()

        self.assertIn("_review_comment", instance.json.keys())
        self.assertIn("_review_status", instance.json.keys())
        self.assertIn("_review_date", instance.json.keys())
        self.assertEqual(SubmissionReview.APPROVED, instance.json["_review_status"])
        self.assertEqual(SubmissionReview.APPROVED, instance_review.status)
        comment = instance_review.get_note_text()
        self.assertEqual("Hey There", comment)
        self.assertTrue(instance.has_a_review)

    def test_retrieve_non_existent_submission_review(self):
        """
        Test fetch submission review for instance when
        a submission review was never created for the submission
        """

        self._publish_transportation_form_and_submit_instance()
        instance = Instance.objects.first()
        self.assertNotIn("_review_status", instance.json.keys())
        self.assertNotIn("_review_comment", instance.json.keys())
        self.assertFalse(instance.has_a_review)

        # Update instance has_a_review field
        instance.has_a_review = True
        instance.save()
        instance.refresh_from_db()

        # Test that we return None for
        # instances when SubmissionReview.DoesNotExist
        self.assertIsNone(instance.get_latest_review())

        # Test instance json is not updated
        self.assertNotIn("_review_comment", instance.json.keys())
        self.assertNotIn("_review_status", instance.json.keys())
        self.assertNotIn("_review_date", instance.json.keys())

    def test_numeric_checker_with_negative_integer_values(self):
        # Evaluate negative integer values
        string_value = "-16"
        result = numeric_checker(string_value)
        self.assertEqual(result, -16)

        # Evaluate un-signed integer values
        string_value = "16"
        result = numeric_checker(string_value)
        self.assertEqual(result, 16)

        # Evaluate float values
        string_value = "36.23"
        result = numeric_checker(string_value)
        self.assertEqual(result, 36.23)

        # Evaluate nan values
        string_value = float("NaN")
        result = numeric_checker(string_value)
        self.assertEqual(result, 0)

        # Evaluate non-string values
        string_value = "Hello World"
        result = numeric_checker(string_value)
        self.assertEqual(result, "Hello World")

    @override_settings(ASYNC_POST_SUBMISSION_PROCESSING_ENABLED=True)
    @patch("onadata.apps.logger.tasks.save_full_json_async.apply_async")
    def test_light_tasks_synchronous(self, mock_json_async):
        """Metadata from light tasks is always processed synchronously"""
        self._publish_transportation_form_and_submit_instance()
        instance = Instance.objects.first()
        mock_json_async.assert_called()
        # _notes, _tags, _attachments should be missing since getting related
        # objects is performance intensive and should be handled async. Here
        # we mock the async task to simulate a failed async job
        self.assertEqual(
            instance.json,
            {
                "_id": instance.pk,
                "_uuid": "5b2cc313-fc09-437e-8149-fcd32f695d41",
                "image1": "1335783522563.jpg",
                "_edited": False,
                "_status": "submitted_via_web",
                "_version": "2014111",
                "_duration": "",
                "_xform_id": instance.xform.pk,
                "_geolocation": [None, None],
                "_media_count": 0,
                "_total_media": 1,
                "_submitted_by": "bob",
                "_last_edited_by": None,
                "_date_modified": instance.date_modified.isoformat(),
                "meta/instanceID": "uuid:5b2cc313-fc09-437e-8149-fcd32f695d41",
                "_submission_time": instance.date_created.isoformat(),
                "_xform_id_string": "transportation_2011_07_25",
                "_bamboo_dataset_id": "",
                "_media_all_received": False,
                "transport/available_transportation_types_to_referral_facility": "none",
            },
        )

    def test_create_entity(self):
        """An Entity is created from a submission"""
        self.project = get_user_default_project(self.user)
        xform = self._publish_registration_form(self.user)
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_registration" version="2022110901">'
            "<formhub><uuid>d156a2dce4c34751af57f21ef5c4e6cc</uuid></formhub>"
            "<location>-1.286905 36.772845 0 0</location>"
            "<species>purpleheart</species>"
            "<circumference>300</circumference>"
            "<intake_notes />"
            "<meta>"
            "<instanceID>uuid:9d3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>300cm purpleheart</instanceName>"
            '<entity create="1" dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        self.assertEqual(Entity.objects.count(), 1)

        entity = Entity.objects.first()
        entity_list = EntityList.objects.get(name="trees")

        self.assertEqual(entity.entity_list, entity_list)

        expected_json = {
            "species": "purpleheart",
            "geometry": "-1.286905 36.772845 0 0",
            "circumference_cm": 300,
            "label": "300cm purpleheart",
        }

        self.assertDictEqual(entity.json, expected_json)
        self.assertEqual(str(entity.uuid), "dbee4c32-a922-451c-9df7-42f40bf78f48")
        self.assertEqual(entity.history.count(), 1)

        entity_history = entity.history.first()
        registration_form = RegistrationForm.objects.get(xform=xform)

        self.assertEqual(entity_history.registration_form, registration_form)
        self.assertEqual(entity_history.instance, instance)
        self.assertEqual(entity_history.xml, instance.xml)
        self.assertDictEqual(entity_history.json, expected_json)
        self.assertEqual(entity_history.form_version, xform.version)
        self.assertEqual(entity_history.created_by, instance.user)

    def test_create_entity_false(self):
        """An Entity is not created if create_if evaluates to false"""
        project = get_user_default_project(self.user)
        md = """
        | survey   |
        |          | type               | name                                       | label                    | save_to                                    |
        |          | geopoint           | location                                   | Tree location            | geometry                                   |
        |          | select_one species | species                                    | Tree species             | species                                    |
        |          | integer            | circumference                              | Tree circumference in cm | circumference_cm                           |
        |          | text               | intake_notes                               | Intake notes             |                                            |
        | choices  |                    |                                            |                          |                                            |
        |          | list_name          | name                                       | label                    |                                            |
        |          | species            | wallaba                                    | Wallaba                  |                                            |
        |          | species            | mora                                       | Mora                     |                                            |
        |          | species            | purpleheart                                | Purpleheart              |                                            |
        |          | species            | greenheart                                 | Greenheart               |                                            |
        | settings |                    |                                            |                          |                                            |
        |          | form_title         | form_id                                    | version                  | instance_name                              |
        |          | Trees registration | trees_registration                         | 2022110901               | concat(${circumference}, "cm ", ${species})|
        | entities |                    |                                            |                          |                                            |
        |          | list_name          | label                                      | create_if                |                                            |
        |          | trees              | concat(${circumference}, "cm ", ${species})| false()                  |                                            |"""
        self._publish_markdown(
            md,
            self.user,
            project,
            id_string="trees_registration",
            title="Trees registration",
        )
        xform = XForm.objects.all().order_by("-pk").first()
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_registration" version="2022110901">'
            "<formhub><uuid>d156a2dce4c34751af57f21ef5c4e6cc</uuid></formhub>"
            "<location>-1.286905 36.772845 0 0</location>"
            "<species>purpleheart</species>"
            "<circumference>300</circumference>"
            "<intake_notes />"
            "<meta>"
            "<instanceID>uuid:9d3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>300cm purpleheart</instanceName>"
            '<entity create="false" dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        Instance.objects.create(xml=xml, user=self.user, xform=xform)

        self.assertEqual(Entity.objects.count(), 0)

    def test_create_entity_true(self):
        """An Entity is created if create_if evaluates to true"""
        project = get_user_default_project(self.user)
        md = """
        | survey   |
        |          | type               | name                                       | label                    | save_to                                    |
        |          | geopoint           | location                                   | Tree location            | geometry                                   |
        |          | select_one species | species                                    | Tree species             | species                                    |
        |          | integer            | circumference                              | Tree circumference in cm | circumference_cm                           |
        |          | text               | intake_notes                               | Intake notes             |                                            |
        | choices  |                    |                                            |                          |                                            |
        |          | list_name          | name                                       | label                    |                                            |
        |          | species            | wallaba                                    | Wallaba                  |                                            |
        |          | species            | mora                                       | Mora                     |                                            |
        |          | species            | purpleheart                                | Purpleheart              |                                            |
        |          | species            | greenheart                                 | Greenheart               |                                            |
        | settings |                    |                                            |                          |                                            |
        |          | form_title         | form_id                                    | version                  | instance_name                              |
        |          | Trees registration | trees_registration                         | 2022110901               | concat(${circumference}, "cm ", ${species})|
        | entities |                    |                                            |                          |                                            |
        |          | list_name          | label                                      | create_if                |                                            |
        |          | trees              | concat(${circumference}, "cm ", ${species})| true()                  |                                            |"""
        self._publish_markdown(
            md,
            self.user,
            project,
            id_string="trees_registration",
            title="Trees registration",
        )
        xform = XForm.objects.all().order_by("-pk").first()
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_registration" version="2022110901">'
            "<formhub><uuid>d156a2dce4c34751af57f21ef5c4e6cc</uuid></formhub>"
            "<location>-1.286905 36.772845 0 0</location>"
            "<species>purpleheart</species>"
            "<circumference>300</circumference>"
            "<intake_notes />"
            "<meta>"
            "<instanceID>uuid:9d3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>300cm purpleheart</instanceName>"
            '<entity create="true" dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        Instance.objects.create(xml=xml, user=self.user, xform=xform)

        self.assertEqual(Entity.objects.count(), 1)

    def test_registration_form_inactive(self):
        """When the RegistrationForm is inactive, Entity should not be created"""
        xform = self._publish_registration_form(self.user)
        registration_form = xform.registration_forms.first()
        # Deactivate registration form
        registration_form.is_active = False
        registration_form.save()
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_registration" version="2022110901">'
            "<formhub><uuid>d156a2dce4c34751af57f21ef5c4e6cc</uuid></formhub>"
            "<location>-1.286905 36.772845 0 0</location>"
            "<species>purpleheart</species>"
            "<circumference>300</circumference>"
            "<intake_notes />"
            "<meta>"
            "<instanceID>uuid:9d3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>300cm purpleheart</instanceName>"
            '<entity create="1" dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        Instance.objects.create(xml=xml, user=self.user, xform=xform)

        self.assertEqual(Entity.objects.count(), 0)

    def test_update_entity(self):
        """An Entity is updated from a submission"""
        self._simulate_existing_entity()
        xform = self._publish_entity_update_form(self.user)
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            "<instanceName>30cm dbee4c32-a922-451c-9df7-42f40bf78f48</instanceName>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48" update="1" baseVersion=""/>'
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)
        # Update XForm is a RegistrationForm
        self.assertEqual(RegistrationForm.objects.filter(xform=xform).count(), 1)
        # No new Entity created
        self.assertEqual(Entity.objects.count(), 1)

        entity = Entity.objects.first()
        expected_json = {
            "species": "purpleheart",
            "geometry": "-1.286905 36.772845 0 0",
            "latest_visit": "2024-05-28",
            "circumference_cm": 30,
            "label": "300cm purpleheart",
        }

        self.assertDictEqual(entity.json, expected_json)

        entity_history = entity.history.first()
        registration_form = RegistrationForm.objects.get(xform=xform)

        self.assertEqual(entity_history.registration_form, registration_form)
        self.assertEqual(entity_history.instance, instance)
        self.assertEqual(entity_history.xml, xml)
        self.assertDictEqual(entity_history.json, expected_json)
        self.assertEqual(entity_history.form_version, xform.version)
        self.assertEqual(entity_history.created_by, instance.user)
        self.assertEqual(entity_history.mutation_type, "update")
        # New property is part of EntityList properties
        self.assertTrue("latest_visit" in entity.entity_list.properties)

    def test_update_entity_label(self):
        """An Entity label is updated from a submission"""
        # Simulate existing Entity
        self._simulate_existing_entity()
        # Update Entity via submission
        md = """
        | survey  |
        |         | type                           | name          | label                    | save_to                                 |
        |         | select_one_from_file trees.csv | tree          | Select the tree          |                                         |
        |         | integer                        | circumference | Tree circumference in cm | circumference_cm                        |
        |         | date                           | today         | Today's date             | latest_visit                            |
        | settings|                                |               |                          |                                         |
        |         | form_title                     | form _id      | version                  | instance_name                           |
        |         | Trees update                   | trees_update  | 2024050801               | concat(${circumference}, "cm ", ${tree})|
        | entities| list_name                      | entity_id     | label                    |                                         |
        |         | trees                          | ${tree}       | concat(${circumference}, "cm updated")|                            |                                         |
        """
        self._publish_markdown(
            md,
            self.user,
            self.project,
            id_string="trees_update",
            title="Trees update",
        )
        updating_xform = XForm.objects.all().order_by("-pk").first()
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            "<instanceName>30cm dbee4c32-a922-451c-9df7-42f40bf78f48</instanceName>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48" update="1" baseVersion="">'
            "<label>30cm updated</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        Instance.objects.create(xml=xml, user=self.user, xform=updating_xform)

        self.entity.refresh_from_db()

        self.assertEqual(
            self.entity.json,
            {
                "species": "purpleheart",
                "geometry": "-1.286905 36.772845 0 0",
                "latest_visit": "2024-05-28",
                "circumference_cm": 30,
                "label": "30cm updated",
            },
        )

    def test_update_entity_false(self):
        """Entity not updated if update_if evaluates to false"""
        # Simulate existing Entity
        self._simulate_existing_entity()
        # If expression evaluates to false, Entity should not be updated
        md = """
        | survey  |
        |         | type                           | name          | label                    | save_to                                 |
        |         | select_one_from_file trees.csv | tree          | Select the tree          |                                         |
        |         | integer                        | circumference | Tree circumference in cm | circumference_cm                        |
        |         | date                           | today         | Today's date             | latest_visit                            |
        | settings|                                |               |                          |                                         |
        |         | form_title                     | form _id      | version                  | instance_name                           |
        |         | Trees update                   | trees_update  | 2024050801               | concat(${circumference}, "cm ", ${tree})|
        | entities| list_name                      | entity_id     | update_if                |                                         |
        |         | trees                          | ${tree}       | false()                  |                                         |
        """
        self._publish_markdown(
            md,
            self.user,
            self.project,
            id_string="trees_update",
            title="Trees update",
        )
        updating_xform = XForm.objects.all().order_by("-pk").first()
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            "<instanceName>30cm dbee4c32-a922-451c-9df7-42f40bf78f48</instanceName>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48" update="false" baseVersion=""/>'
            "</meta>"
            "</data>"
        )
        Instance.objects.create(xml=xml, user=self.user, xform=updating_xform)
        expected_json = self.entity.json
        self.entity.refresh_from_db()

        self.assertEqual(self.entity.json, expected_json)

    def test_update_entity_true(self):
        """Entity updated if update_if evaluates to true"""
        self._simulate_existing_entity()
        md = """
        | survey  |
        |         | type                           | name          | label                    | save_to                                 |
        |         | select_one_from_file trees.csv | tree          | Select the tree          |                                         |
        |         | integer                        | circumference | Tree circumference in cm | circumference_cm                        |
        |         | date                           | today         | Today's date             | latest_visit                            |
        | settings|                                |               |                          |                                         |
        |         | form_title                     | form _id      | version                  | instance_name                           |
        |         | Trees update                   | trees_update  | 2024050801               | concat(${circumference}, "cm ", ${tree})|
        | entities| list_name                      | entity_id     | update_if                |                                         |
        |         | trees                          | ${tree}       | true()                  |                                         |
        """
        self._publish_markdown(
            md,
            self.user,
            self.project,
            id_string="trees_update",
            title="Trees update",
        )
        updating_xform = XForm.objects.all().order_by("-pk").first()
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            "<instanceName>30cm dbee4c32-a922-451c-9df7-42f40bf78f48</instanceName>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48" '
            'update="true" baseVersion=""/>'
            "</meta>"
            "</data>"
        )
        Instance.objects.create(xml=xml, user=self.user, xform=updating_xform)
        expected_json = {
            "species": "purpleheart",
            "geometry": "-1.286905 36.772845 0 0",
            "latest_visit": "2024-05-28",
            "circumference_cm": 30,
            "label": "300cm purpleheart",
        }
        self.entity.refresh_from_db()

        self.assertDictEqual(self.entity.json, expected_json)

    def test_entity_create_update_true(self):
        """Both create_if and update_if evaluate to true"""
        self.project = get_user_default_project(self.user)
        md = """
        | survey  |
        |         | type                           | name          | label                    | save_to                                 |                                         |
        |         | select_one_from_file trees.csv | tree          | Select the tree          |                                         |                                         |
        |         | integer                        | circumference | Tree circumference in cm | circumference_cm                        |                                         |
        |         | date                           | today         | Today's date             | latest_visit                            |                                         |
        | settings|                                |               |                          |                                         |                                         |
        |         | form_title                     | form _id      | version                  | instance_name                           |                                         |
        |         | Trees update                   | trees_update  | 2024050801               | concat(${circumference}, "cm ", ${tree})|                                         |
        | entities| list_name                      | entity_id     | update_if                | create_if                               | label                                   |
        |         | trees                          | ${tree}       | true()                   | true()                                  | concat(${circumference}, "cm ", ${tree})|
        """
        self._publish_markdown(
            md,
            self.user,
            self.project,
            id_string="trees_update",
            title="Trees update",
        )
        xform = XForm.objects.all().order_by("-pk").first()
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            "<instanceName>30cm dbee4c32-a922-451c-9df7-42f40bf78f48</instanceName>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48" '
            'update="true" create="true" baseVersion="">'
            "<label>30cm dbee4c32-a922-451c-9df7-42f40bf78f48</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )

        # If Entity, does not exist, we create one
        Instance.objects.create(xml=xml, user=self.user, xform=xform)

        self.assertEqual(Entity.objects.count(), 1)

        entity = Entity.objects.first()
        expected_json = {
            "latest_visit": "2024-05-28",
            "circumference_cm": 30,
            "label": "30cm dbee4c32-a922-451c-9df7-42f40bf78f48",
        }
        self.assertDictEqual(entity.json, expected_json)

        # If Entity exists, we update
        Instance.objects.all().delete()
        Entity.objects.all().delete()
        # Simulate existsing Entity
        self._simulate_existing_entity()
        Instance.objects.create(xml=xml, user=self.user, xform=xform)
        expected_json = {
            "species": "purpleheart",
            "geometry": "-1.286905 36.772845 0 0",
            "latest_visit": "2024-05-28",
            "circumference_cm": 30,
            "label": "30cm dbee4c32-a922-451c-9df7-42f40bf78f48",
        }
        self.entity.refresh_from_db()
        # No new Entity should be created
        self.assertEqual(Entity.objects.count(), 1)
        self.assertDictEqual(self.entity.json, expected_json)

    def test_instance_edit_does_not_update_entity_again(self):
        """Editing an Instance does not change an Entity it already updated"""
        self._simulate_existing_entity()
        xform = self._publish_entity_update_form(self.user)
        # Update Entity via Instance creation
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            "<instanceName>30cm dbee4c32-a922-451c-9df7-42f40bf78f48</instanceName>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48" update="1" baseVersion=""/>'
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)
        entity = Entity.objects.first()
        expected_json = {
            "species": "purpleheart",
            "geometry": "-1.286905 36.772845 0 0",
            "latest_visit": "2024-05-28",
            "circumference_cm": 30,
            "label": "300cm purpleheart",
        }

        self.assertDictEqual(entity.json, expected_json)
        # Update Entity via Instance update
        instance = Instance.objects.get(
            pk=instance.pk
        )  # Get anew from DB to update Instance._parser
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>32</circumference>"  # Update to 32
            "<today>2024-06-19</today>"
            "<meta>"
            "<instanceID>uuid:fa6bcdce-e344-4dbd-9227-0f1cbdddb09c</instanceID>"
            "<instanceName>32cm dbee4c32-a922-451c-9df7-42f40bf78f48</instanceName>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48" update="1" baseVersion="">'
            "<label>32cm purpleheart</label>"
            "</entity>"
            "<deprecatedID>uuid:45d27780-48fd-4035-8655-9332649385bd</deprecatedID>"
            "</meta>"
            "</data>"
        )
        instance.xml = xml
        instance.uuid = "fa6bcdce-e344-4dbd-9227-0f1cbdddb09c"
        instance.save()
        entity.refresh_from_db()
        self.assertDictEqual(entity.json, expected_json)
        self.assertEqual(entity.history.count(), 1)

    def test_instance_edit_updates_entity_not_updated_before(self):
        """Editing an Instance updates an Entity it has not updated before"""
        self._simulate_existing_entity()
        other_entity = Entity.objects.create(
            entity_list=self.entity_list,
            json={"species": "wallaba", "circumference_cm": 100, "label": "wallaba"},
            uuid="b6a9f1b2-3c2d-4d6e-9f1a-2b3c4d5e6f70",
        )
        xform = self._publish_entity_update_form(self.user)
        instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )
        instance = Instance.objects.get(pk=instance.pk)
        instance.xml = instance.xml.replace(
            "dbee4c32-a922-451c-9df7-42f40bf78f48",
            "b6a9f1b2-3c2d-4d6e-9f1a-2b3c4d5e6f70",
        )
        instance.save()

        other_entity.refresh_from_db()
        self.assertEqual(other_entity.json["circumference_cm"], 30)
        self.assertEqual(other_entity.json["latest_visit"], "2024-05-28")
        self.assertEqual(other_entity.history.count(), 1)
        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 30)
        self.assertEqual(self.entity.history.count(), 1)

    def test_resave_does_not_overwrite_newer_update(self):
        """Re-saving an older Instance does not overwrite a newer Entity update"""
        self._simulate_existing_entity()
        xform = self._publish_entity_update_form(self.user)
        older_instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )
        self._create_entity_update_instance(
            xform, 32, "2024-06-19", "fa6bcdce-e344-4dbd-9227-0f1cbdddb09c"
        )

        Instance.objects.get(pk=older_instance.pk).save()

        self.entity.refresh_from_db()
        self.assertDictEqual(
            self.entity.json,
            {
                "species": "purpleheart",
                "geometry": "-1.286905 36.772845 0 0",
                "latest_visit": "2024-06-19",
                "circumference_cm": 32,
                "label": "300cm purpleheart",
            },
        )
        self.assertEqual(self.entity.history.count(), 2)

    def test_resave_after_create_does_not_update_entity(self):
        """Re-saving an Instance that created an Entity does not update the Entity"""
        xform = self._publish_entity_update_form(self.user)
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48" '
            'create="1" update="1" baseVersion="">'
            "<label>30cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)
        entity = Entity.objects.get()
        # A newer update made outside the submission
        entity.json = {**entity.json, "circumference_cm": 32}
        entity.save()

        Instance.objects.get(pk=instance.pk).save()

        entity.refresh_from_db()
        self.assertEqual(entity.json["circumference_cm"], 32)
        self.assertEqual(entity.history.count(), 1)

    def test_delete_does_not_reapply_entity_update(self):
        """Deleting an older Instance does not overwrite a newer Entity update"""
        self._simulate_existing_entity()
        xform = self._publish_entity_update_form(self.user)
        older_instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )
        self._create_entity_update_instance(
            xform, 32, "2024-06-19", "fa6bcdce-e344-4dbd-9227-0f1cbdddb09c"
        )
        ParsedInstance.objects.create(instance=older_instance)

        Instance.objects.get(pk=older_instance.pk).set_deleted()

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 32)
        self.assertEqual(self.entity.json["latest_visit"], "2024-06-19")
        self.assertEqual(self.entity.history.count(), 2)

    def test_delete_does_not_apply_update_for_entity_created_later(self):
        """Deleting an Instance whose Entity did not exist yet does not update it"""
        xform = self._publish_entity_update_form(self.user)
        older_instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )
        self._simulate_existing_entity()
        self._create_entity_update_instance(
            xform, 32, "2024-06-19", "fa6bcdce-e344-4dbd-9227-0f1cbdddb09c"
        )
        ParsedInstance.objects.create(instance=older_instance)

        Instance.objects.get(pk=older_instance.pk).set_deleted()

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 32)
        self.assertEqual(self.entity.json["latest_visit"], "2024-06-19")
        self.assertEqual(self.entity.history.count(), 1)

    def test_save_without_xml_does_not_update_entity(self):
        """Saving an Instance without its XML does not update the Entity"""
        xform = self._publish_entity_update_form(self.user)
        older_instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )
        self._simulate_existing_entity()
        self._create_entity_update_instance(
            xform, 32, "2024-06-19", "fa6bcdce-e344-4dbd-9227-0f1cbdddb09c"
        )

        Instance.objects.get(pk=older_instance.pk).save(
            update_fields=["json", "date_modified"]
        )

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 32)
        self.assertEqual(self.entity.json["latest_visit"], "2024-06-19")
        self.assertEqual(self.entity.history.count(), 1)

    def test_create_entity_exists(self):
        """Attempting to create an Entity that already exists fails"""
        self._simulate_existing_entity()
        xform = self._publish_registration_form(self.user)
        # Attempt to create an Entity whose uuid exists, with different data
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_registration" version="2022110901">'
            "<formhub><uuid>d156a2dce4c34751af57f21ef5c4e6cc</uuid></formhub>"
            "<location>-1.286905 36.772845 0 0</location>"
            "<species>wallaba</species>"
            "<circumference>54</circumference>"
            "<intake_notes />"
            "<meta>"
            "<instanceID>uuid:9d3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>54cm wallaba</instanceName>"
            '<entity create="1" dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48">'
            "<label>54cm wallaba</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        Instance.objects.create(xml=xml, user=self.user, xform=xform)
        # No new Entity should be created
        self.assertEqual(Entity.objects.count(), 1)
        # Existing Entity unchanged
        self.entity.refresh_from_db()
        self.assertEqual(
            self.entity.json,
            {
                "species": "purpleheart",
                "geometry": "-1.286905 36.772845 0 0",
                "circumference_cm": 300,
                "label": "300cm purpleheart",
            },
        )

    def test_submission_review_enabled_entity_create(self):
        """Submission review disables automatic creation of Entity"""
        self.project = get_user_default_project(self.user)
        xform = self._publish_registration_form(self.user)
        MetaData.submission_review(xform, "true")
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_registration" version="2022110901">'
            "<formhub><uuid>d156a2dce4c34751af57f21ef5c4e6cc</uuid></formhub>"
            "<location>-1.286905 36.772845 0 0</location>"
            "<species>purpleheart</species>"
            "<circumference>300</circumference>"
            "<intake_notes />"
            "<meta>"
            "<instanceID>uuid:9d3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>300cm purpleheart</instanceName>"
            '<entity create="1" dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )

        Instance.objects.create(xml=xml, user=self.user, xform=xform)

        self.assertEqual(Entity.objects.count(), 0)

    def test_submission_review_enabled_entity_update(self):
        """Submission review does not hold back an update of an Entity"""
        self._simulate_existing_entity()
        xform = self._publish_entity_update_form(self.user)
        MetaData.submission_review(xform, "true")

        self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )

        self.entity.refresh_from_db()
        self.assertDictEqual(
            self.entity.json,
            {
                "species": "purpleheart",
                "geometry": "-1.286905 36.772845 0 0",
                "latest_visit": "2024-05-28",
                "circumference_cm": 30,
                "label": "300cm purpleheart",
            },
        )
        self.assertEqual(self.entity.history.count(), 1)

    def test_submission_review_enabled_entity_upsert(self):
        """With review on, an upsert updates an Entity but waits to create one"""
        xform = self._publish_entity_update_form(self.user)
        MetaData.submission_review(xform, "true")
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48" '
            'create="1" update="1" baseVersion="">'
            "<label>30cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        Instance.objects.create(xml=xml, user=self.user, xform=xform)

        self.assertEqual(Entity.objects.count(), 0)

        self._simulate_existing_entity()
        Instance.objects.create(
            xml=xml.replace(
                "uuid:45d27780-48fd-4035-8655-9332649385bd",
                "uuid:fa6bcdce-e344-4dbd-9227-0f1cbdddb09c",
            ),
            user=self.user,
            xform=xform,
        )

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 30)
        self.assertEqual(self.entity.history.count(), 1)

    def test_submission_review_enabled_invalid_entity_id(self):
        """With review on, the server still refuses an update with an invalid ID"""
        xform = self._publish_entity_update_form(self.user)
        MetaData.submission_review(xform, "true")
        xml = (
            '<data id="trees_update" version="2024050801">'
            "<circumference>30</circumference>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            '<entity dataset="trees" id="12345" update="1"/>'
            "</meta>"
            "</data>"
        )

        with self.assertRaises(InstanceFormatError):
            Instance.objects.create(xml=xml, user=self.user, xform=xform)

    def test_submission_review_enabled_create_invalid_entity_id(self):
        """With review on, the server accepts a create with an invalid ID on receipt"""
        xform = self._publish_registration_form(self.user)
        MetaData.submission_review(xform, "true")
        xml = (
            '<data id="trees_registration" version="2022110901">'
            "<species>purpleheart</species>"
            "<meta>"
            "<instanceID>uuid:9d3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            '<entity create="1" dataset="trees" id="12345">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )

        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        self.assertTrue(Instance.objects.filter(pk=instance.pk).exists())
        self.assertEqual(Entity.objects.count(), 0)

    def test_parse_numbers(self):
        """Integers and decimals are parsed correctly"""
        md = """
        | survey |
        |        | type    | name        | label          |
        |        | integer | num_integer | I am an integer|
        |        | decimal | num_decimal | I am a decimal |
        """
        self._publish_markdown(md, self.user)
        xform = XForm.objects.order_by("-pk").first()
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="just_numbers" version="202401291157">'
            "<formhub>"
            "<uuid>bd4278ad2fd8418fba5e6a822e2623e7</uuid>"
            "</formhub>"
            "<num_integer>4</num_integer>"
            "<num_decimal>5.5</num_decimal>"
            "<meta>"
            "<instanceID>uuid:49d75027-405a-4e08-be71-db9a75c70fc2</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, xform=xform)
        instance.refresh_from_db()

        self.assertEqual(instance.json["num_integer"], 4)
        self.assertEqual(instance.json["num_decimal"], 5.5)

        # Test 0
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="just_numbers" version="202401291157">'
            "<formhub>"
            "<uuid>bd4278ad2fd8418fba5e6a822e2623e7</uuid>"
            "</formhub>"
            "<num_integer>0</num_integer>"
            "<num_decimal>0.0</num_decimal>"
            "<meta>"
            "<instanceID>uuid:59d75027-405a-4e08-be71-db9a75c70fc2</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, xform=xform)
        instance.refresh_from_db()
        self.assertEqual(instance.json["num_integer"], 0)
        self.assertEqual(instance.json["num_decimal"], 0.0)

        #  Test negatives
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="just_numbers" version="202401291157">'
            "<formhub>"
            "<uuid>bd4278ad2fd8418fba5e6a822e2623e7</uuid>"
            "</formhub>"
            "<num_integer>-1</num_integer>"
            "<num_decimal>-1.0</num_decimal>"
            "<meta>"
            "<instanceID>uuid:69d75027-405a-4e08-be71-db9a75c70fc2</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, xform=xform)
        instance.refresh_from_db()
        self.assertEqual(instance.json["num_integer"], -1)
        self.assertEqual(instance.json["num_decimal"], -1.0)

    def test_xml_entity_node_missing(self):
        """Entity node missing in submission XML"""
        self.project = get_user_default_project(self.user)
        xform = self._publish_registration_form(self.user)
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_registration" version="2022110901">'
            "<formhub><uuid>d156a2dce4c34751af57f21ef5c4e6cc</uuid></formhub>"
            "<location>-1.286905 36.772845 0 0</location>"
            "<species>purpleheart</species>"
            "<circumference>300</circumference>"
            "<intake_notes />"
            "<meta>"
            "<instanceID>uuid:9d3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>300cm purpleheart</instanceName>"
            "</meta>"
            "</data>"
        )
        Instance.objects.create(xml=xml, user=self.user, xform=xform)

        self.assertEqual(Entity.objects.count(), 0)

    @override_settings(KMS_AUTO_DECRYPT_INSTANCE=True)
    @patch("onadata.apps.logger.tasks.decrypt_instance_async.delay")
    def test_decrypt_instance_managed_encryption(self, mock_decrypt):
        """Instance is decrypted if encryption uses managed keys

        The encrypted submission json is stored while decryption is pending.
        """
        self._publish_managed_form()
        instance = self._submit_encrypted_instance()
        instance.refresh_from_db()

        mock_decrypt.assert_called_once_with(instance.pk)
        self.assertIn("encryptedXmlFile", instance.json)

    @override_settings(KMS_AUTO_DECRYPT_INSTANCE=True)
    @patch("onadata.apps.logger.tasks.decrypt_instance_async.delay")
    def test_decrypt_instance_media_all_received(self, mock_decrypt):
        """Instance is not decrypted if all media is not received"""
        self._publish_managed_form()
        metadata_xml = """
        <data xmlns="http://opendatakit.org/submissions" encrypted="yes"
            id="test_valigetta" version="202502131337">
            <base64EncryptedKey>fake-key</base64EncryptedKey>
            <meta xmlns="http://openrosa.org/xforms">
                <instanceID>uuid:a10ead67-7415-47da-b823-0947ab8a8ef0</instanceID>
            </meta>
            <media>
                <file>sunset.png.enc</file>
                <file>forest.mp4.enc</file>
            </media>
            <encryptedXmlFile>submission.xml.enc</encryptedXmlFile>
            <base64EncryptedElementSignature>fake-signature</base64EncryptedElementSignature>
        </data>
        """.strip()

        Instance.objects.create(
            xform=self.xform,
            xml=metadata_xml,
            user=self.user,
            survey_type=SurveyType.objects.create(slug="slug-foo"),
            media_all_received=False,
        )

        mock_decrypt.assert_not_called()

    @override_settings(KMS_AUTO_DECRYPT_INSTANCE=True)
    @patch("onadata.apps.logger.tasks.decrypt_instance_async.delay")
    def test_decrypt_instance_unmanaged_encryption(self, mock_decrypt):
        """Instance is not decrypted if encryption does not use managed keys"""
        metadata_xml = """
        <data xmlns="http://opendatakit.org/submissions" encrypted="yes"
            id="test_valigetta" version="202502131337">
            <base64EncryptedKey>fake-key</base64EncryptedKey>
            <meta xmlns="http://openrosa.org/xforms">
                <instanceID>uuid:a10ead67-7415-47da-b823-0947ab8a8ef0</instanceID>
            </meta>
            <media>
                <file>sunset.png.enc</file>
                <file>forest.mp4.enc</file>
            </media>
            <encryptedXmlFile>submission.xml.enc</encryptedXmlFile>
            <base64EncryptedElementSignature>fake-signature</base64EncryptedElementSignature>
        </data>
        """.strip()
        md = """
        | survey  |
        |         | type  | name   | label                |
        |         | photo | sunset | Take photo of sunset |
        |         | video | forest | Take a video of forest|
        """
        xform = self._publish_markdown(md, self.user, id_string="nature")
        survey_type = SurveyType.objects.create(slug="slug-foo")
        Instance.objects.create(
            xform=xform,
            xml=metadata_xml,
            user=self.user,
            survey_type=survey_type,
        )
        mock_decrypt.assert_not_called()

    @override_settings(
        KMS_AUTO_DECRYPT_INSTANCE=True, ASYNC_POST_SUBMISSION_PROCESSING_ENABLED=True
    )
    @patch("onadata.apps.logger.tasks.update_project_date_modified_async.apply_async")
    @patch("onadata.apps.logger.tasks.update_xform_submission_count_async.apply_async")
    @patch("onadata.apps.logger.tasks.save_full_json_async.apply_async")
    @patch("onadata.apps.logger.tasks.decrypt_instance_async.delay")
    def test_decrypt_instance_async_processing_skips_json_task(
        self, mock_decrypt, mock_save_full_json, *_mocks
    ):
        """Async processing queues decryption instead of the json task.

        Decryption's own save queues the json task once the XML is decrypted.
        Queuing both here lets a json task that loaded the encrypted XML
        overwrite the decrypted json.
        """
        self._publish_managed_form()
        instance = self._submit_encrypted_instance()

        mock_decrypt.assert_called_once_with(instance.pk)
        mock_save_full_json.assert_not_called()

    @override_settings(
        KMS_AUTO_DECRYPT_INSTANCE=True, ASYNC_POST_SUBMISSION_PROCESSING_ENABLED=True
    )
    @patch("onadata.apps.logger.tasks.update_project_date_modified_async.apply_async")
    @patch("onadata.apps.logger.tasks.update_xform_submission_count_async.apply_async")
    @patch("onadata.apps.logger.tasks.save_full_json_async.apply_async")
    @patch("onadata.apps.logger.tasks.decrypt_instance_async.delay")
    def test_unencrypted_instance_async_processing_queues_json_task(
        self, mock_decrypt, mock_save_full_json, *_mocks
    ):
        """Async processing queues the json task when there is nothing to decrypt"""
        self._publish_managed_form()
        instance = self._submit_decrypted_instance()

        mock_decrypt.assert_not_called()
        mock_save_full_json.assert_called_once_with(args=[instance.pk])

    def test_set_is_encrypted(self):
        """is_encrypted is set to True for encrypted Instance."""
        self._publish_managed_form()
        instance = self._submit_encrypted_instance()

        self.assertTrue(instance.is_encrypted)
        self.assertEqual(instance.decryption_status, Instance.DecryptionStatus.PENDING)

        # Encrypted Instance whose encryption is not by managed keys (custom encryption)
        md = """
        | survey |
        |        | type  | name   | label                |
        |        | photo | sunset | Take photo of sunset |
        """
        custom_xform = self._publish_markdown(md, self.user, id_string="custom")
        manifest_xml = """
        <data xmlns="http://opendatakit.org/submissions" encrypted="yes"
            id="test_valigetta" version="202502131337">
            <base64EncryptedKey>fake-key</base64EncryptedKey>
            <meta xmlns="http://openrosa.org/xforms">
                <instanceID>uuid:a10ead67-7415-47da-b823-0947ab8a8ef1</instanceID>
            </meta>
            <media>
                <file>sunset.png.enc</file>
                <file>forest.mp4.enc</file>
            </media>
            <encryptedXmlFile>submission.xml.enc</encryptedXmlFile>
            <base64EncryptedElementSignature>fake-signature</base64EncryptedElementSignature>
        </data>
        """.strip()
        survey_type, _ = SurveyType.objects.get_or_create(slug="slug-foo")
        instance = Instance.objects.create(
            xform=custom_xform,
            xml=manifest_xml,
            user=self.user,
            survey_type=survey_type,
        )

        self.assertTrue(instance.is_encrypted)
        self.assertEqual(
            instance.decryption_status, Instance.DecryptionStatus.UNMANAGED
        )

        # Unencrypted Instance
        self._publish_transportation_form_and_submit_instance()

        instance = Instance.objects.order_by("-pk").first()

        self.assertFalse(instance.is_encrypted)
        self.assertEqual(
            instance.decryption_status, Instance.DecryptionStatus.UNMANAGED
        )

    def test_decryption_pending_encryption_disabled(self):
        """decryption_status is PENDING for encrypted Instance received after
        managed encryption is disabled."""
        self._publish_managed_form()
        # Disabled encryption
        XForm.objects.filter(pk=self.xform.pk).update(encrypted=False, is_managed=False)
        self.xform.refresh_from_db()
        instance = self._submit_encrypted_instance()

        self.assertTrue(instance.is_encrypted)
        self.assertEqual(instance.decryption_status, Instance.DecryptionStatus.PENDING)

    def test_save_keeps_decryption_error_of_in_progress(self):
        """Saving a submission being decrypted keeps its last decryption error."""
        self._publish_managed_form()
        instance = self._submit_encrypted_instance()
        Instance.objects.filter(pk=instance.pk).update(
            decryption_status=Instance.DecryptionStatus.IN_PROGRESS,
            json={**instance.json, "_decryption_error": "MAX_RETRIES_EXCEEDED"},
        )
        instance.refresh_from_db()

        instance.save()

        instance.refresh_from_db()
        self.assertEqual(instance.json.get("_decryption_error"), "MAX_RETRIES_EXCEEDED")

    def test_save_keeps_decryption_error_of_pending(self):
        """Saving a submission pending decryption keeps its last decryption error."""
        self._publish_managed_form()
        instance = self._submit_encrypted_instance()
        Instance.objects.filter(pk=instance.pk).update(
            json={**instance.json, "_decryption_error": "MAX_RETRIES_EXCEEDED"}
        )
        instance.refresh_from_db()

        instance.save()

        instance.refresh_from_db()
        self.assertEqual(instance.decryption_status, Instance.DecryptionStatus.PENDING)
        self.assertEqual(instance.json.get("_decryption_error"), "MAX_RETRIES_EXCEEDED")

    @patch(
        "onadata.apps.logger.tasks.adjust_xform_num_of_decrypted_submissions_async.delay"
    )
    def test_soft_delete_xform_num_of_decrypted_submissions_decremented(
        self, mock_adjust
    ):
        """Soft deleting Instance decrements XForm `num_of_decrypted_submissions` counter."""
        self._publish_transportation_form()
        self._make_submissions()

        self.xform.is_managed = True
        self.xform.num_of_decrypted_submissions = 4
        self.xform.save(update_fields=["is_managed", "num_of_decrypted_submissions"])

        instance_qs = Instance.objects.filter(xform=self.xform)

        instance = instance_qs[0]
        instance.set_deleted()

        mock_adjust.assert_called_once_with(self.xform.pk, delta=-1)

    @patch(
        "onadata.apps.logger.tasks.adjust_xform_num_of_decrypted_submissions_async.delay"
    )
    def test_hard_delete_xform_num_of_decrypted_submissions_decremented(
        self, mock_adjust
    ):
        """Hard deleting Instance decrements XForm `num_of_decrypted_submissions` counter."""
        self._publish_transportation_form()
        self._make_submissions()

        self.xform.is_managed = True
        self.xform.num_of_decrypted_submissions = 4
        self.xform.save(update_fields=["is_managed", "num_of_decrypted_submissions"])

        instance_qs = Instance.objects.filter(xform=self.xform)

        instance = instance_qs[0]
        instance.delete()

        mock_adjust.assert_called_once_with(self.xform.pk, delta=-1)

    def test_dynamic_metadata_preserved(self):
        """Existing dynamic metadata is preserved when saving Instance"""
        self._publish_transportation_form_and_submit_instance()
        instance = Instance.objects.order_by("-pk").first()

        # Add dynamic metadata field for decryption error
        Instance.objects.filter(pk=instance.pk).update(
            decryption_status=Instance.DecryptionStatus.FAILED,
            json={**instance.json, "_decryption_error": "INVALID_SUBMISSION"},
        )
        instance.refresh_from_db()

        self.assertEqual(instance.json.get("_decryption_error"), "INVALID_SUBMISSION")

        # Re-saving Instance preserves dynamic metadata fields
        instance.save()
        instance.refresh_from_db()

        self.assertEqual(instance.json.get("_decryption_error"), "INVALID_SUBMISSION")

    def test_check_encrypted(self):
        """check_encrypted returns True if Instance encrypted"""
        self._publish_managed_form()
        instance = self._submit_encrypted_instance()

        self.assertTrue(instance.check_encrypted())

        # Unecrypted Instance returns False
        self._publish_transportation_form_and_submit_instance()
        instance = Instance.objects.order_by("-pk").first()

        self.assertFalse(instance.check_encrypted())

        # Returns False if XML invalid
        with patch("xml.etree.ElementTree.fromstring", side_effect=ParseError):
            self.assertFalse(instance.check_encrypted())


class GetExpectedMediaTestCase(TestBase):
    """Tests for `Instance.get_expected_media`"""

    def setUp(self):
        super().setUp()

        self._publish_managed_form()

    def test_encrypted_flag_off(self):
        """Ciphertext files are expected media when a managed form's encrypted flag is off."""
        XForm.objects.filter(pk=self.xform.pk).update(encrypted=False)
        self.xform.refresh_from_db()
        instance = self._submit_encrypted_instance()

        self.assertCountEqual(
            instance.get_expected_media(),
            ["submission.xml.enc", "sunset.png.enc", "forest.mp4.enc"],
        )

    def test_encryption_disabled(self):
        """Ciphertext files are expected media after managed encryption is disabled."""
        XForm.objects.filter(pk=self.xform.pk).update(encrypted=False, is_managed=False)
        self.xform.refresh_from_db()
        instance = self._submit_encrypted_instance()

        self.assertCountEqual(
            instance.get_expected_media(),
            ["submission.xml.enc", "sunset.png.enc", "forest.mp4.enc"],
        )

    def test_single_media_file(self):
        """A lone ciphertext media file is expected media when the encrypted flag is off."""
        XForm.objects.filter(pk=self.xform.pk).update(encrypted=False)
        self.xform.refresh_from_db()
        xml = f"""
        <data xmlns="http://opendatakit.org/submissions" encrypted="yes"
            id="{self.xform.id_string}" version="{self.xform.version}">
            <base64EncryptedKey>fake-key</base64EncryptedKey>
            <meta xmlns="http://openrosa.org/xforms">
                <instanceID>uuid:8780874c-fe70-4060-ab6e-c8e5228ed85f</instanceID>
            </meta>
            <media>
                <file>sunset.png.enc</file>
            </media>
            <encryptedXmlFile>submission.xml.enc</encryptedXmlFile>
            <base64EncryptedElementSignature>fake-signature</base64EncryptedElementSignature>
        </data>
        """.strip()
        survey_type, _ = SurveyType.objects.get_or_create(slug="slug-foo")
        instance = Instance.objects.create(
            xform=self.xform, xml=xml, user=self.user, survey_type=survey_type
        )

        self.assertCountEqual(
            instance.get_expected_media(), ["submission.xml.enc", "sunset.png.enc"]
        )


class InstanceIndexTestCase(TestCase):
    """Test the indexes Instance declares are present in the database."""

    def test_user_date_created_index_exists(self):
        """0047 uses SeparateDatabaseAndState, so state can drift from schema."""
        with connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT pg_get_indexdef(i.indexrelid)
                FROM pg_index i
                JOIN pg_class c ON c.oid = i.indexrelid
                JOIN pg_class t ON t.oid = i.indrelid
                JOIN pg_namespace n ON n.oid = t.relnamespace
                WHERE n.nspname = 'public'
                  AND t.relname = 'logger_instance'
                  AND c.relname = %s
                """,
                ["logger_inst_user_id_d0dd89_idx"],
            )
            row = cursor.fetchone()

        self.assertIsNotNone(row, "logger_inst_user_id_d0dd89_idx is missing")
        self.assertRegex(row[0], r"USING btree \(user_id, date_created\)$")
