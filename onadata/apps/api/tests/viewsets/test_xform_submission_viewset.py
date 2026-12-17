# -*- coding: utf-8 -*-
"""
Test XFormSubmissionViewSet module.
"""

import os
from builtins import open  # pylint: disable=redefined-builtin
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import InMemoryUploadedFile, SimpleUploadedFile
from django.http import UnreadablePostError
from django.test import TransactionTestCase, override_settings
from django.urls.exceptions import NoReverseMatch
from django.utils import timezone

import jwt
import simplejson as json
from django_digest.test import DigestAuth
from rest_framework import status
from rest_framework.reverse import reverse

from onadata.apps.api.tests.viewsets.test_abstract_viewset import (
    TestAbstractViewSet,
    add_uuid_to_submission_xml,
)
from onadata.apps.api.viewsets.xform_submission_viewset import XFormSubmissionViewSet
from onadata.apps.logger.models import Attachment, Instance, KMSKey, XForm
from onadata.apps.logger.models.instance import InstanceHistory
from onadata.apps.restservice.models import RestService
from onadata.apps.restservice.services.textit import ServiceDefinition
from onadata.libs.permissions import DataEntryRole
from onadata.libs.utils.common_tags import API_TOKEN
from onadata.libs.utils.common_tools import get_uuid


# pylint: disable=W0201,R0904,C0103
class TestXFormSubmissionViewSet(TestAbstractViewSet, TransactionTestCase):
    """
    TestXFormSubmissionViewSet test class.
    """

    def setUp(self):
        super(TestXFormSubmissionViewSet, self).setUp()
        self.view = XFormSubmissionViewSet.as_view({"head": "create", "post": "create"})
        self._publish_xls_form_to_project()

    def test_unique_instanceid_per_form_only(self):
        """
        Test unique instanceID submissions per form.
        """
        self._make_submissions()
        alice_data = {"username": "alice", "email": "alice@localhost.com"}
        alice = self._create_user_profile(alice_data)
        self.user = alice.user
        self.extra = {"HTTP_AUTHORIZATION": "Token %s" % self.user.auth_token}
        self._publish_xls_form_to_project()
        self._make_submissions()

    def test_post_submission_anonymous(self):
        """
        Test anonymous user can make a submission.
        """
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                request = self.factory.post("/%s/submission" % self.user.username, data)
                request.user = AnonymousUser()
                response = self.view(request, username=self.user.username)
                self.assertContains(response, "Successful submission", status_code=201)
                self.assertTrue(response.has_header("X-OpenRosa-Version"))
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
                self.assertEqual(
                    response["Location"],
                    "http://testserver/%s/submission" % self.user.username,
                )

    def test_username_case_insensitive(self):
        """
        Test that the form owners username is matched without regards
        to the username case
        """
        # Change username to Bob
        self.user.username = "Bob"
        self.user.save()

        survey = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            survey,
            media_file,
        )
        form = XForm.objects.get(user=self.user)
        count = form.submission_count()
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                survey,
                survey + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                # Make submission to /bob/submission
                request = self.factory.post("/%s/submission" % "bob", data)
                request.user = AnonymousUser()
                response = self.view(request, username=self.user.username)

                # Submission should be submitted to the right form
                self.assertContains(response, "Successful submission", status_code=201)
                self.assertTrue(response.has_header("X-OpenRosa-Version"))
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
                self.assertEqual(count + 1, form.submission_count())

    def test_post_submission_authenticated(self):
        """
        Test authenticated user can make a submission.
        """
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                request = self.factory.post("/submission", data)
                response = self.view(request)
                self.assertEqual(response.status_code, 401)
                auth = DigestAuth("bob", "bobbob")
                request.META.update(auth(request.META, response))
                response = self.view(request, username=self.user.username)
                self.assertContains(response, "Successful submission", status_code=201)
                self.assertTrue(response.has_header("X-OpenRosa-Version"))
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
                self.assertEqual(response["Location"], "http://testserver/submission")

    def test_post_submission_uuid_other_user_username_not_provided(self):
        """
        Test submission without formhub/uuid done by a different user who has
        no permission to the form fails.
        """
        alice_data = {"username": "alice", "email": "alice@localhost.com"}
        self._create_user_profile(alice_data)
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            path = add_uuid_to_submission_xml(path, self.xform)

            with open(path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                request = self.factory.post("/submission", data)
                response = self.view(request)
                self.assertEqual(response.status_code, 401)
                auth = DigestAuth("alice", "bobbob")
                request.META.update(auth(request.META, response))
                response = self.view(request)
                self.assertEqual(response.status_code, 404)

    def test_post_submission_uuid_duplicate_no_username_provided(self):
        """
        Test submission to a duplicate of a form with a different uuid
        from the original is properly routed to the request users version of
        the form
        """
        alice_profile = self._create_user_profile(
            {"username": "alice", "email": "alice@localhost.com"}
        )
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            path = add_uuid_to_submission_xml(path, self.xform)

            with open(path, "rb") as sf:
                # Submits to the correct form
                count = XForm.objects.count()
                original_form_pk = self.xform.pk
                duplicate_form = self.xform
                duplicate_form.pk = None
                duplicate_form.uuid = get_uuid()
                duplicate_form.user = alice_profile.user
                duplicate_form.save()
                duplicate_form.refresh_from_db()

                self.assertNotEqual(original_form_pk, duplicate_form.pk)
                self.assertEqual(XForm.objects.count(), count + 1)

                request = self.factory.post(
                    "/submission", {"xml_submission_file": sf, "media_file": f}
                )
                response = self.view(request)
                self.assertEqual(response.status_code, 401)
                auth = DigestAuth("alice", "bobbob")
                request.META.update(auth(request.META, response))
                response = self.view(request)
                self.assertEqual(response.status_code, 201)
                duplicate_form.refresh_from_db()
                self.assertEqual(duplicate_form.instances.all().count(), 1)
                self.assertEqual(
                    XForm.objects.get(pk=original_form_pk).instances.all().count(), 0
                )

    def test_post_submission_authenticated_json(self):
        """
        Test authenticated user can make a JSON submission.
        """
        path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..",
            "fixtures",
            "transport_submission.json",
        )
        with open(path, encoding="utf-8") as f:
            data = json.loads(f.read())
            request = self.factory.post("/submission", data, format="json")
            response = self.view(request)
            self.assertEqual(response.status_code, 401)

            auth = DigestAuth("bob", "bobbob")
            request.META.update(auth(request.META, response))
            response = self.view(request)
            self.assertContains(response, "Successful submission", status_code=201)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "application/json")
            self.assertEqual(response["Location"], "http://testserver/submission")

    def test_post_submission_authenticated_bad_json_list(self):
        """
        Test authenticated user cannot make a badly formatted JSON list
        submision.
        """
        path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..",
            "fixtures",
            "transport_submission.json",
        )
        with open(path, encoding="utf-8") as f:
            data = json.loads(f.read())
            request = self.factory.post("/submission", [data], format="json")
            response = self.view(request)
            self.assertEqual(response.status_code, 401)

            auth = DigestAuth("bob", "bobbob")
            request.META.update(auth(request.META, response))
            response = self.view(request)
            self.assertContains(response, "Invalid data", status_code=400)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "application/json")
            self.assertEqual(response["Location"], "http://testserver/submission")

    def test_post_submission_authenticated_bad_json_submission_list(self):
        """
        Test authenticated user cannot make a badly formatted JSON submission
        list.
        """
        path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..",
            "fixtures",
            "transport_submission.json",
        )
        with open(path, encoding="utf-8") as f:
            data = json.loads(f.read())
            data["submission"] = [data["submission"]]
            request = self.factory.post("/submission", data, format="json")
            response = self.view(request)
            self.assertEqual(response.status_code, 401)

            auth = DigestAuth("bob", "bobbob")
            request.META.update(auth(request.META, response))
            response = self.view(request)
            self.assertContains(response, "Incorrect format", status_code=400)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "application/json")
            self.assertEqual(response["Location"], "http://testserver/submission")

    def test_post_submission_authenticated_bad_json(self):
        """
        Test authenticated user cannot make a badly formatted JSON submission.
        """
        path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "..",
            "fixtures",
            "transport_submission_bad.json",
        )
        with open(path, encoding="utf-8") as f:
            data = json.loads(f.read())
            request = self.factory.post("/submission", data, format="json")
            response = self.view(request)
            self.assertEqual(response.status_code, 401)

            request = self.factory.post("/submission", data, format="json")
            auth = DigestAuth("bob", "bobbob")
            request.META.update(auth(request.META, response))
            response = self.view(request)
            self.assertContains(response, "Received empty submission", status_code=400)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "application/json")
            self.assertEqual(response["Location"], "http://testserver/submission")

    def test_post_submission_require_auth(self):
        """
        Test require_auth on submission post.
        """
        self.user.profile.require_auth = True
        self.user.profile.save()
        submission = self.surveys[0]
        submission_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            submission,
            submission + ".xml",
        )
        with open(submission_path, "rb") as submission_file:
            data = {"xml_submission_file": submission_file}
            request = self.factory.post("/submission", data)
            response = self.view(request)
            self.assertEqual(response.status_code, 401)
            response = self.view(request, username=self.user.username)
            self.assertEqual(response.status_code, 401)
            auth = DigestAuth("bob", "bobbob")
            request.META.update(auth(request.META, response))
            response = self.view(request, username=self.user.username)
            self.assertContains(response, "Successful submission", status_code=201)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
            self.assertEqual(response["Location"], "http://testserver/submission")

    def test_post_submission_require_auth_anonymous_user(self):
        """
        Test anonymous user cannot make a submission if the form requires
        authentication.
        """
        self.user.profile.require_auth = True
        self.user.profile.save()
        count = Attachment.objects.count()
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                request = self.factory.post("/submission", data)
                response = self.view(request)
                self.assertEqual(response.status_code, 401)
                response = self.view(request, username=self.user.username)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(count, Attachment.objects.count())

    def test_post_submission_require_auth_other_user(self):
        """
        Test another authenticated user without permission to the form cannot
        make a submission if the form requires authentication.
        """
        self.user.profile.require_auth = True
        self.user.profile.save()

        alice_data = {"username": "alice", "email": "alice@localhost.com"}
        self._create_user_profile(alice_data)

        count = Attachment.objects.count()
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                request = self.factory.post("/submission", data)
                response = self.view(request)
                self.assertEqual(response.status_code, 401)
                response = self.view(request, username=self.user.username)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(count, Attachment.objects.count())
                auth = DigestAuth("alice", "bobbob")
                request.META.update(auth(request.META, response))
                response = self.view(request, username=self.user.username)
                self.assertContains(
                    response,
                    "alice is not allowed to make submissions to bob",
                    status_code=403,
                )

    def test_post_submission_require_auth_data_entry_role(self):
        """
        Test authenticated user with the DataEntryRole role can make
        submissions to a form with require_auth = True.
        """
        self.user.profile.require_auth = True
        self.user.profile.save()

        alice_data = {"username": "alice", "email": "alice@localhost.com"}
        alice_profile = self._create_user_profile(alice_data)
        DataEntryRole.add(alice_profile.user, self.xform)

        count = Attachment.objects.count()
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                request = self.factory.post("/submission", data)
                response = self.view(request)
                self.assertEqual(response.status_code, 401)
                response = self.view(request, username=self.user.username)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(count, Attachment.objects.count())
                auth = DigestAuth("alice", "bobbob")
                request.META.update(auth(request.META, response))
                response = self.view(request, username=self.user.username)
                self.assertContains(response, "Successful submission", status_code=201)

    def test_post_submission_json_without_submission_key(self):
        """
        Tesut JSON submission without the submission key fails.
        """
        data = {"id": "transportation_2011_07_25"}
        request = self.factory.post("/submission", data, format="json")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)

        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(request)
        self.assertContains(response, "No submission key provided.", status_code=400)

    def test_NaN_in_submission(self):
        """
        Test submissions with uuid as NaN are successful.
        """
        xlsform_path = os.path.join(
            settings.PROJECT_ROOT, "libs", "tests", "utils", "fixtures", "tutorial.xlsx"
        )

        self._publish_xls_form_to_project(xlsform_path=xlsform_path)

        path = os.path.join(
            settings.PROJECT_ROOT,
            "libs",
            "tests",
            "utils",
            "fixtures",
            "tutorial",
            "instances",
            "uuid_NaN",
            "submission.xml",
        )
        self._make_submission(path)

    def test_rapidpro_post_submission(self):
        """
        Test a Rapidpro Webhook POST submission.
        """
        # pylint: disable=C0301
        data = json.dumps(
            {
                "contact": {
                    "name": "Davis",
                    "urn": "tel:+12065551212",
                    "uuid": "23dae14f-7202-4ff5-bdb6-2390d2769968",
                },
                "flow": {
                    "name": "1166",
                    "uuid": "9da5e439-35af-4ecb-b7fc-2911659f6b04",
                },
                "results": {
                    "fruit_name": {"category": "All Responses", "value": "orange"},
                },
            }
        )

        request = self.factory.post(
            "/submission",
            data,
            content_type="application/json",
            HTTP_USER_AGENT="RapidProMailroom/5.2.0",
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        self.assertContains(response, "Successful submission", status_code=201)
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Location"], "http://testserver/submission")
        # InstanceID is returned as uuid:<uuid>.
        # Retrieving the uuid without the prefix in order to retrieve
        # the Instance object
        uuid = response.data.get("instanceID").split(":")[1]
        instance = Instance.objects.get(uuid=uuid)
        expected_xml = (
            f"<?xml version='1.0' ?><{self.xform.survey.name} id="
            "'transportation_2011_07_25'><fruit_name>orange"
            f"</fruit_name>\n<meta>\n  <instanceID>uuid:{uuid}"
            f"</instanceID>\n</meta></{self.xform.survey.name}>"
        )
        self.assertEqual(instance.xml, expected_xml)
        self.assertEqual(self.xform.survey.name, "data")

    def test_legacy_rapidpro_post_submission(self):
        """
        Test a Legacy Rapidpro Webhook POST submission.
        """
        # pylint: disable=C0301
        data = "run=76250&text=orange&flow_uuid=9da5e439-35af-4ecb-b7fc-2911659f6b04&phone=%2B12065550100&step=3b15df81-a0bd-4de7-8186-145ea3bb6c43&contact_name=Antonate+Maritim&flow_name=fruit&header=Authorization&urn=tel%3A%2B12065550100&flow=1166&relayer=-1&contact=fe4df540-39c1-4647-b4bc-1c93833e22e0&values=%5B%7B%22category%22%3A+%7B%22base%22%3A+%22All+Responses%22%7D%2C+%22node%22%3A+%228037c12f-a277-4255-b630-6a03b035767a%22%2C+%22time%22%3A+%222017-10-04T07%3A18%3A08.171069Z%22%2C+%22text%22%3A+%22orange%22%2C+%22rule_value%22%3A+%22orange%22%2C+%22value%22%3A+%22orange%22%2C+%22label%22%3A+%22fruit_name%22%7D%5D&time=2017-10-04T07%3A18%3A08.205524Z&steps=%5B%7B%22node%22%3A+%220e18202f-9ec4-4756-b15b-e9f152122250%22%2C+%22arrived_on%22%3A+%222017-10-04T07%3A15%3A17.548657Z%22%2C+%22left_on%22%3A+%222017-10-04T07%3A15%3A17.604668Z%22%2C+%22text%22%3A+%22Fruit%3F%22%2C+%22type%22%3A+%22A%22%2C+%22value%22%3A+null%7D%2C+%7B%22node%22%3A+%228037c12f-a277-4255-b630-6a03b035767a%22%2C+%22arrived_on%22%3A+%222017-10-04T07%3A15%3A17.604668Z%22%2C+%22left_on%22%3A+%222017-10-04T07%3A18%3A08.171069Z%22%2C+%22text%22%3A+%22orange%22%2C+%22type%22%3A+%22R%22%2C+%22value%22%3A+%22orange%22%7D%2C+%7B%22node%22%3A+%223b15df81-a0bd-4de7-8186-145ea3bb6c43%22%2C+%22arrived_on%22%3A+%222017-10-04T07%3A18%3A08.171069Z%22%2C+%22left_on%22%3A+null%2C+%22text%22%3A+null%2C+%22type%22%3A+%22A%22%2C+%22value%22%3A+null%7D%5D&flow_base_language=base&channel=-1"  # noqa
        request = self.factory.post(
            "/submission", data, content_type="application/x-www-form-urlencoded"
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        self.assertContains(response, "Successful submission", status_code=201)
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Location"], "http://testserver/submission")

    def _post_entity_updates(self, xform, second_id):
        xml = (
            '<data id="trees_update" version="2024050801">'
            f"<tree>{self.entity.uuid}</tree><circumference>400</circumference>"
            "<meta>"
            f"<instanceID>uuid:{get_uuid(hex_only=False)}</instanceID>"
            f'<entity dataset="trees" id="{self.entity.uuid}" update="1"/>'
            f'<entity dataset="trees" id="{second_id}" update="1"/>'
            "</meta></data>"
        )
        request = self.factory.post(
            f"/enketo/{xform.pk}/submission",
            {"xml_submission_file": SimpleUploadedFile("submission.xml", xml.encode())},
            **self.extra,
        )

        return self.view(request, xform_pk=xform.pk)

    def test_invalid_entity_id(self):
        """A malformed entity ID rejects the entire submission."""
        self._simulate_existing_entity()
        xform = self._publish_entity_update_form(self.user, self.project)
        original_json = self.entity.json.copy()

        for malformed_id in ("987654321012345", " "):
            with self.subTest(entity_id=malformed_id):
                response = self._post_entity_updates(xform, malformed_id)

                self.assertContains(
                    response, "Entity ID must be a valid UUID.", status_code=400
                )
                if malformed_id.strip():
                    self.assertNotIn(malformed_id.encode(), response.content)
                self.assertFalse(xform.instances.exists())
                self.entity.refresh_from_db()
                self.assertEqual(self.entity.json, original_json)
                self.assertFalse(self.entity.history.exists())

    def test_empty_entity_id(self):
        """An empty entity ID is skipped and the first update is saved."""
        self._simulate_existing_entity()
        xform = self._publish_entity_update_form(self.user, self.project)

        response = self._post_entity_updates(xform, "")

        self.assertEqual(response.status_code, 201)
        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 400)
        self.assertEqual(self.entity.history.count(), 1)

    def test_post_empty_submission(self):
        """
        Test empty submission fails.
        """
        request = self.factory.post("/%s/submission" % self.user.username, {})
        request.user = AnonymousUser()
        response = self.view(request, username=self.user.username)
        self.assertContains(response, "No XML submission file.", status_code=400)

    def test_auth_submission_head_request(self):
        """
        Test HEAD submission request.
        """
        request = self.factory.head("/submission")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(request, username=self.user.username)
        self.assertEqual(response.status_code, 204, response.data)
        self.assertTrue(response.has_header("X-OpenRosa-Version"))
        self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Location"], "http://testserver/submission")

    def test_head_submission_anonymous(self):
        """
        Test HEAD submission request for anonymous user.
        """
        request = self.factory.head("/%s/submission" % self.user.username)
        request.user = AnonymousUser()
        response = self.view(request, username=self.user.username)
        self.assertEqual(response.status_code, 204, response.data)
        self.assertTrue(response.has_header("X-OpenRosa-Version"))
        self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(
            response["Location"], "http://testserver/%s/submission" % self.user.username
        )

    def test_floip_format_submission(self):
        """
        Test receiving a row of FLOIP submission.
        """
        # pylint: disable=C0301
        data = '[["2017-05-23T13:35:37.119-04:00", 20394823948, 923842093, "ae54d3", "female", {"option_order": ["male", "female"]}]]'  # noqa
        request = self.factory.post(
            "/submission",
            data,
            content_type="application/vnd.org.flowinterop.results+json",
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        self.assertContains(response, "Successful submission", status_code=201)
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Location"], "http://testserver/submission")

    def test_floip_format_submission_missing_column(self):
        """
        Test receiving a row of FLOIP submission.
        """
        # pylint: disable=C0301
        data = '[["2017-05-23T13:35:37.119-04:00", 923842093, "ae54d3", "female", {"option_order": ["male", "female"]}]]'  # noqa
        request = self.factory.post(
            "/submission",
            data,
            content_type="application/vnd.org.flowinterop.results+json",
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        self.assertContains(
            response,
            "Wrong number of values (5) in row 0, " "expecting 6 values",
            status_code=400,
        )

    def test_floip_format_submission_not_list(self):
        """
        Test receiving a row of FLOIP submission.
        """
        # pylint: disable=C0301
        data = '{"option_order": ["male", "female"]}'  # noqa
        request = self.factory.post(
            "/submission",
            data,
            content_type="application/vnd.org.flowinterop.results+json",
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data, {"non_field_errors": ["Invalid format. Expecting a list."]}
        )

    def test_floip_format_submission_is_valid_json(self):
        """
        Test receiving a row of FLOIP submission.
        """
        # pylint: disable=C0301
        data = '"2017-05-23T13:35:37.119-04:00", 923842093, "ae54d3", "female", {"option_order": ["male", "female"]}'  # noqa
        request = self.factory.post(
            "/submission",
            data,
            content_type="application/vnd.org.flowinterop.results+json",
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        self.assertContains(response, "Extra data", status_code=400)

    def test_floip_format_multiple_rows_submission(self):
        """
        Test FLOIP multiple rows submission
        """
        # pylint: disable=C0301
        data = '[["2017-05-23T13:35:37.119-04:00", 20394823948, 923842093, "ae54d3", "female", {"option_order": ["male", "female"]}], ["2017-05-23T13:35:47.822-04:00", 20394823950, 923842093, "ae54d7", "chocolate", null ]]'  # noqa
        request = self.factory.post(
            "/submission",
            data,
            content_type="application/vnd.org.flowinterop.results+json",
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        self.assertContains(response, "Successful submission", status_code=201)
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Location"], "http://testserver/submission")

    def test_floip_format_multiple_rows_instance(self):
        """
        Test data responses exist in instance values.
        """
        # pylint: disable=C0301
        data = '[["2017-05-23T13:35:37.119-04:00", 20394823948, 923842093, "ae54d3", "female", {"option_order": ["male", "female"]}], ["2017-05-23T13:35:47.822-04:00", 20394823950, 923842093, "ae54d7", "chocolate", null ]]'  # noqa
        request = self.factory.post(
            "/submission",
            data,
            content_type="application/vnd.org.flowinterop.results+json",
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        instance_json = Instance.objects.last().json
        data_responses = [i[4] for i in json.loads(data)]
        self.assertTrue(any(i in data_responses for i in instance_json.values()))

    @patch(
        "onadata.apps.api.viewsets.xform_submission_viewset.SubmissionSerializer"
    )  # noqa
    def test_post_submission_unreadable_post_error(self, MockSerializer):
        """
        Test UnreadablePostError exception during submission..
        """
        MockSerializer.side_effect = UnreadablePostError()
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                request = self.factory.post("/%s/submission" % self.user.username, data)
                request.user = AnonymousUser()
                response = self.view(request, username=self.user.username)
                self.assertContains(
                    response, "Unable to read submitted file", status_code=400
                )
                self.assertTrue(response.has_header("X-OpenRosa-Version"))

    def test_post_submission_using_pk_while_anonymous(self):
        """
        Test that one is able to submit data using the enketo submission
        endpoint built for a particular form through it's primary key
        while anonymous
        """
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                request = self.factory.post(f"/enketo/{self.xform.pk}/submission", data)
                count = Instance.objects.filter(xform=self.xform).count()
                request.user = AnonymousUser()
                response = self.view(request, xform_pk=self.xform.pk)
                self.assertContains(response, "Successful submission", status_code=201)
                self.assertTrue(response.has_header("X-OpenRosa-Version"))
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
                self.assertEqual(
                    response["Location"],
                    f"http://testserver/enketo/{self.xform.pk}/submission",
                )
                self.assertEqual(
                    Instance.objects.filter(xform=self.xform).count(), count + 1
                )

    def test_post_submission_with_expired_enketo_jwt(self):
        """An expired raw Enketo JWT is rejected instead of treated anonymously."""
        payload = {
            API_TOKEN: self.user.auth_token.key,
            "exp": timezone.now() - timedelta(seconds=1),
        }
        cookie_jwt = jwt.encode(
            payload,
            settings.JWT_SECRET_KEY,
            algorithm=settings.JWT_ALGORITHM,
        )
        request = self.factory.post(f"/enketo/{self.xform.pk}/submission")
        request.COOKIES[settings.ENKETO_AUTH_COOKIE] = cookie_jwt
        count = Instance.objects.filter(xform=self.xform).count()

        response = self.view(request, xform_pk=self.xform.pk)

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(response.data, "Token expired")
        self.assertTrue(response.has_header("X-OpenRosa-Version"))
        self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(Instance.objects.filter(xform=self.xform).count(), count)

    def test_head_submission_request_w_no_auth(self):
        """
        Test enketo submission request with request method `HEAD`
        returns all headers when request is made with no auth provided.
        """
        # Enable requre_auth
        self.user.profile.require_auth = True
        self.user.profile.save()

        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb"):
                # When require_auth is enabled and
                # no auth is passed to the request should fail
                request = self.factory.head(f"/enketo/{self.xform.pk}/submission")
                response = self.view(request)
                self.assertEqual(response.status_code, 401)

                # When require_auth is enabled & no auth passed is ok
                request = self.factory.head(f"/enketo/{self.xform.pk}/submission")
                request.user = self.xform.user
                response = self.view(request, xform_pk=self.xform.pk)

                self.assertEqual(response.status_code, 401)
                self.assertTrue(response.has_header("X-OpenRosa-Version"))

                # Test Content-Length header is available
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(
                    response["Location"],
                    f"http://testserver/enketo/{self.xform.pk}/submission",
                )  # noqa

    def test_post_submission_using_pk_while_authenticated(self):
        """
        Test that one is able to submit data using the enketo
        submission endpoint built for a particular form through
        it's primary key while authenticated
        """
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                count = Instance.objects.filter(xform=self.xform).count()
                request = self.factory.post(f"/enketo/{self.xform.pk}/submission", data)
                response = self.view(request)
                self.assertEqual(response.status_code, 401)
                auth = DigestAuth("bob", "bobbob")
                request.META.update(auth(request.META, response))
                response = self.view(request, form_pk=self.xform.pk)
                self.assertContains(response, "Successful submission", status_code=201)
                self.assertTrue(response.has_header("X-OpenRosa-Version"))
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
                self.assertEqual(
                    response["Location"],
                    f"http://testserver/enketo/{self.xform.pk}/submission",
                )
                self.assertEqual(
                    Instance.objects.filter(xform=self.xform).count(), count + 1
                )

    def test_post_submission_using_form_pk_while_anonymous(self):
        """
        Test that one is able to submit data using the project submission
        endpoint built for a particular form through it's primary key
        while anonymous
        """
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                request = self.factory.post(f"/forms/{self.xform.pk}/submission", data)
                count = Instance.objects.filter(xform=self.xform).count()
                request.user = AnonymousUser()
                response = self.view(request, xform_pk=self.xform.pk)
                self.assertContains(response, "Successful submission", status_code=201)
                self.assertTrue(response.has_header("X-OpenRosa-Version"))
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
                self.assertEqual(
                    response["Location"],
                    f"http://testserver/forms/{self.xform.pk}/submission",
                )
                self.assertEqual(
                    Instance.objects.filter(xform=self.xform).count(), count + 1
                )

    def test_post_submission_using_form_pk_while_authenticated(self):
        """
        Test that one is able to submit data using the forms
        submission endpoint built for a particular form through
        it's primary key while authenticated
        """
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                count = Instance.objects.filter(xform=self.xform).count()
                request = self.factory.post(f"/forms/{self.xform.pk}/submission", data)
                response = self.view(request)
                self.assertEqual(response.status_code, 401)
                auth = DigestAuth("bob", "bobbob")
                request.META.update(auth(request.META, response))
                response = self.view(request, form_pk=self.xform.pk)
                self.assertContains(response, "Successful submission", status_code=201)
                self.assertTrue(response.has_header("X-OpenRosa-Version"))
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
                self.assertEqual(
                    response["Location"],
                    f"http://testserver/forms/{self.xform.pk}/submission",
                )
                self.assertEqual(
                    Instance.objects.filter(xform=self.xform).count(), count + 1
                )

    def test_post_submission_using_project_pk_while_anonymous(self):
        """
        Test that one is able to submit data using the project submission
        endpoint built for a particular form through it's primary key
        while anonymous
        """
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                request = self.factory.post(
                    f"/projects/{self.xform.project.pk}/submission", data
                )
                count = Instance.objects.filter(xform=self.xform).count()
                request.user = AnonymousUser()
                response = self.view(request, xform_pk=self.xform.pk)
                self.assertContains(response, "Successful submission", status_code=201)
                self.assertTrue(response.has_header("X-OpenRosa-Version"))
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
                self.assertEqual(
                    response["Location"],
                    f"http://testserver/projects/{self.xform.project.pk}/submission",
                )
                self.assertEqual(
                    Instance.objects.filter(xform=self.xform).count(), count + 1
                )

    def test_post_submission_using_project_pk_while_authenticated(self):
        """
        Test that one is able to submit data using the project
        submission endpoint built for a particular form through
        it's primary key while authenticated
        """
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                count = Instance.objects.filter(xform=self.xform).count()
                request = self.factory.post(
                    f"/projects/{self.xform.project.pk}/submission", data
                )
                response = self.view(request)
                self.assertEqual(response.status_code, 401)
                auth = DigestAuth("bob", "bobbob")
                request.META.update(auth(request.META, response))
                response = self.view(request, project_pk=self.project.pk)
                self.assertContains(response, "Successful submission", status_code=201)
                self.assertTrue(response.has_header("X-OpenRosa-Version"))
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
                self.assertEqual(
                    response["Location"],
                    f"http://testserver/projects/{self.xform.project.pk}/submission",
                )
                self.assertEqual(
                    Instance.objects.filter(xform=self.xform).count(), count + 1
                )

    def test_submission_by_anon_w_username_w_require_auth_on(self):
        """Submission by anon user using username with require auth on is rejected"""
        # Turn on user's require auth
        self.user.profile.require_auth = True
        self.user.profile.save()

        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                request = self.factory.post(f"/{self.user.username}/submission", data)
                request.user = AnonymousUser()
                response = self.view(request, username=self.user.username)

                self.assertContains(
                    response,
                    "Authentication credentials were not provided",
                    status_code=401,
                )
                self.assertTrue(response.has_header("X-OpenRosa-Version"))
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
                self.assertEqual(
                    response["Location"],
                    f"http://testserver/{self.user.username}/submission",
                )

    def test_submission_by_anon_w_form_pk_w_require_auth_on(self):
        """Submission by anon user using the xforms's pk with require auth on is rejected"""
        # Turn on forms's owner require auth
        owner_profile = self.xform.user.profile
        owner_profile.require_auth = True
        owner_profile.save()

        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                request = self.factory.post(f"/forms/{self.xform.pk}/submission", data)
                request.user = AnonymousUser()
                response = self.view(request, xform_pk=self.xform.pk)

                self.assertContains(
                    response,
                    "Authentication credentials were not provided",
                    status_code=401,
                )
                self.assertTrue(response.has_header("X-OpenRosa-Version"))
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
                self.assertEqual(
                    response["Location"],
                    f"http://testserver/forms/{self.xform.pk}/submission",
                )

    def test_submission_by_anon_w_project_pk_w_require_auth_on(self):
        """Submission by anon user using the project's pk with require auth on is rejected"""
        # Turn on project's owner require auth
        owner_profile = self.project.organization.profile
        owner_profile.require_auth = True
        owner_profile.save()

        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                request = self.factory.post(
                    f"/projects/{self.xform.project.pk}/submission", data
                )
                request.user = AnonymousUser()
                response = self.view(request, project_pk=self.project.pk)

                self.assertContains(
                    response,
                    "Authentication credentials were not provided",
                    status_code=401,
                )
                self.assertTrue(response.has_header("X-OpenRosa-Version"))
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
                self.assertEqual(
                    response["Location"],
                    f"http://testserver/projects/{self.xform.project.pk}/submission",
                )

    def test_project_creator_require_auth_status_ignored(self):
        """A project creator's require auth status is ignored

        If a different user other than the project's owner created the
        project, require auth status on their profile should not
        affect require auth status for the project
        """
        # Turn on project's owner require auth
        org_profile = self.project.organization.profile
        org_profile.require_auth = True
        org_profile.save()

        alice_data = {"username": "alice", "email": "alice@localhost.com"}
        alice_profile = self._create_user_profile(alice_data)
        alice = alice_profile.user
        # Alice created the project, but Bob is the owner
        self.project.created_by = alice
        self.project.save()

        # Project creator's require auth is disabled
        self.assertFalse(alice_profile.require_auth)

        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                request = self.factory.post(
                    f"/projects/{self.xform.project.pk}/submission", data
                )
                request.user = AnonymousUser()
                response = self.view(request, project_pk=self.project.pk)
                # Submission by anonymous user is rejected because the project's
                # require auth status is determined by the owner's require auth
                # status and not the project's creator's require auth status
                self.assertContains(
                    response,
                    "Authentication credentials were not provided",
                    status_code=401,
                )
                self.assertTrue(response.has_header("X-OpenRosa-Version"))
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
                self.assertEqual(
                    response["Location"],
                    f"http://testserver/projects/{self.xform.project.pk}/submission",
                )

    def test_post_submission_using_project_pk_exceptions(self):
        """
        Test that one is able to submit data using the project
        submission endpoint built for a particular form through
        it's primary key while authenticated
        """
        with self.assertRaises(NoReverseMatch):
            _url = reverse("submission", kwargs={"project_id": "mission"})
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )
        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}
                count = Instance.objects.filter(xform=self.xform).count()
                request = self.factory.post(
                    f"/projects/{self.xform.project.pk}hello/submission", data
                )
                response = self.view(request)
                self.assertEqual(response.status_code, 401)
                auth = DigestAuth("bob", "bobbob")
                request.META.update(auth(request.META, response))
                response = self.view(request, project_pk=f"{self.project.pk}hello")
                self.assertContains(response, "Invalid Project id.", status_code=400)
                self.assertTrue(response.has_header("X-OpenRosa-Version"))
                self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
                self.assertTrue(response.has_header("Date"))
                self.assertEqual(
                    Instance.objects.filter(xform=self.xform).count(), count
                )

    @patch.object(ServiceDefinition, "send")
    def test_new_submission_sent_to_rapidpro(self, mock_send):
        """Submission created is sent to RapidPro"""
        rest_service = RestService.objects.create(
            service_url="https://rapidpro.ona.io/api/v2/flow_starts.json",
            xform=self.xform,
            name="textit",
        )
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )

        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )

            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}

                with self.captureOnCommitCallbacks(execute=True):
                    # Ensure on commit callbacks are executed
                    request = self.factory.post("/submission", data)
                    response = self.view(request)
                    self.assertEqual(response.status_code, 401)
                    auth = DigestAuth("bob", "bobbob")
                    request.META.update(auth(request.META, response))
                    response = self.view(request, username=self.user.username)

                self.assertContains(response, "Successful submission", status_code=201)
                instance = Instance.objects.all().order_by("-pk")[0]
                mock_send.assert_called_once_with(rest_service.service_url, instance)

    @patch.object(ServiceDefinition, "send")
    def test_edit_submission_sent_to_rapidpro(self, mock_send):
        """Submission edited is sent to RapidPro"""
        rest_service = RestService.objects.create(
            service_url="https://rapidpro.ona.io/api/v2/flow_starts.json",
            xform=self.xform,
            name="textit",
        )
        s = self.surveys[0]
        media_file = "1335783522563.jpg"
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            s,
            media_file,
        )

        with open(path, "rb") as f:
            f = InMemoryUploadedFile(
                f, "media_file", media_file, "image/jpg", os.path.getsize(path), None
            )
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                f"{s}_edited.xml",
            )

            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "media_file": f}

                with self.captureOnCommitCallbacks(execute=True):
                    # Ensure on commit callbacks are executed
                    request = self.factory.post("/submission", data)
                    response = self.view(request)
                    self.assertEqual(response.status_code, 401)
                    auth = DigestAuth("bob", "bobbob")
                    request.META.update(auth(request.META, response))
                    response = self.view(request, username=self.user.username)

                self.assertContains(response, "Successful submission", status_code=201)
                new_uuid = "6b2cc313-fc09-437e-8139-fcd32f695d41"
                instance = Instance.objects.get(uuid=new_uuid)
                mock_send.assert_called_once_with(rest_service.service_url, instance)

    @override_settings(KMS_KEY_NOT_FOUND_ACCEPT_SUBMISSION=False)
    def test_encryption_key_not_found_reject(self):
        """Submission is rejected if encryption key not found."""
        xlsform_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "transportation_encrypted.xlsx",
        )
        self._publish_xls_form_to_project(xlsform_path=xlsform_path)
        self.xform.is_managed = True  # Mark XForm as encrypted using managed keys
        self.xform.save()
        submission_xml_enc_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances_encrypted",
            "submission.xml.enc",
        )

        with open(submission_xml_enc_path, "rb") as mf:
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances_encrypted",
                "submission.xml",
            )

            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "submission.xml.enc": mf}

                request = self.factory.post("/submission", data)
                response = self.view(request)
                self.assertEqual(response.status_code, 401)
                auth = DigestAuth("bob", "bobbob")
                request.META.update(auth(request.META, response))
                response = self.view(request, username=self.user.username)
                self.assertContains(
                    response,
                    "Encryption key does not exist or is disabled.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

    @override_settings(KMS_KEY_NOT_FOUND_ACCEPT_SUBMISSION=False)
    def test_encryption_key_disabled_reject(self):
        """Submission is rejected if encryption key is disabled."""
        xlsform_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "transportation_encrypted.xlsx",
        )
        self._publish_xls_form_to_project(xlsform_path=xlsform_path)
        self.xform.is_managed = True  # Mark XForm as encrypted using managed keys
        self.xform.save()
        # Create KMSKey
        content_type = ContentType.objects.get_for_model(self.xform)
        kms_key = KMSKey.objects.create(
            key_id="fake-key-id",
            public_key="fake-pub-key",
            content_type=content_type,
            object_id=self.xform.pk,
            provider=KMSKey.KMSProvider.AWS,
            disabled_at=timezone.now(),  # Disable key
        )
        submission_version = "2025051326"
        self.xform.kms_keys.create(version=submission_version, kms_key=kms_key)
        submission_xml_enc_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances_encrypted",
            "submission.xml.enc",
        )

        with open(submission_xml_enc_path, "rb") as mf:
            submission_path = os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances_encrypted",
                "submission.xml",
            )

            with open(submission_path, "rb") as sf:
                data = {"xml_submission_file": sf, "submission.xml.enc": mf}

                request = self.factory.post("/submission", data)
                response = self.view(request)
                self.assertEqual(response.status_code, 401)
                auth = DigestAuth("bob", "bobbob")
                request.META.update(auth(request.META, response))
                response = self.view(request, username=self.user.username)
                self.assertContains(
                    response,
                    "Encryption key does not exist or is disabled.",
                    status_code=status.HTTP_400_BAD_REQUEST,
                )

    @override_settings(KMS_KEY_NOT_FOUND_ACCEPT_SUBMISSION=True)
    def test_encryption_key_not_found_accept(self):
        """Submission is accepted if encryption key not found."""
        xlsform_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "transportation_encrypted.xlsx",
        )
        self._publish_xls_form_to_project(xlsform_path=xlsform_path)
        self.xform.is_managed = True  # Mark XForm as encrypted using managed keys
        self.xform.save()
        submission_xml_enc_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances_encrypted",
            "submission.xml.enc",
        )
        submission_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances_encrypted",
            "submission.xml",
        )

        with open(submission_xml_enc_path, "rb") as mf, open(
            submission_path, "rb"
        ) as sf:
            data = {"xml_submission_file": sf, "submission.xml.enc": mf}
            request = self.factory.post("/submission", data)
            response = self.view(request)
            self.assertEqual(response.status_code, 401)
            auth = DigestAuth("bob", "bobbob")
            request.META.update(auth(request.META, response))
            response = self.view(request, username=self.user.username)
            self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    @override_settings(KMS_KEY_NOT_FOUND_ACCEPT_SUBMISSION=True)
    def test_encryption_key_disabled_accept(self):
        """Submission is accepted if encryption key is disabled."""
        xlsform_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "transportation_encrypted.xlsx",
        )
        self._publish_xls_form_to_project(xlsform_path=xlsform_path)
        self.xform.is_managed = True  # Mark XForm as encrypted using managed keys
        self.xform.save()
        # Create KMSKey
        content_type = ContentType.objects.get_for_model(self.xform)
        kms_key = KMSKey.objects.create(
            key_id="fake-key-id",
            public_key="fake-pub-key",
            content_type=content_type,
            object_id=self.xform.pk,
            provider=KMSKey.KMSProvider.AWS,
            disabled_at=timezone.now(),  # Disable key
        )
        submission_version = "2025051326"
        self.xform.kms_keys.create(version=submission_version, kms_key=kms_key)
        submission_xml_enc_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances_encrypted",
            "submission.xml.enc",
        )
        submission_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances_encrypted",
            "submission.xml",
        )

        with open(submission_xml_enc_path, "rb") as mf, open(
            submission_path, "rb"
        ) as sf:
            data = {"xml_submission_file": sf, "submission.xml.enc": mf}
            request = self.factory.post("/submission", data)
            response = self.view(request)
            self.assertEqual(response.status_code, 401)
            auth = DigestAuth("bob", "bobbob")
            request.META.update(auth(request.META, response))
            response = self.view(request, username=self.user.username)
            self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_encryption_key_not_found_default_setting(self):
        """Submission is accepted if encryption key not found and setting missing."""
        xlsform_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "transportation_encrypted.xlsx",
        )
        self._publish_xls_form_to_project(xlsform_path=xlsform_path)
        self.xform.is_managed = True  # Mark XForm as encrypted using managed keys
        self.xform.save()
        submission_xml_enc_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances_encrypted",
            "submission.xml.enc",
        )
        submission_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances_encrypted",
            "submission.xml",
        )

        with open(submission_xml_enc_path, "rb") as mf, open(
            submission_path, "rb"
        ) as sf:
            data = {"xml_submission_file": sf, "submission.xml.enc": mf}
            request = self.factory.post("/submission", data)
            response = self.view(request)
            self.assertEqual(response.status_code, 401)
            auth = DigestAuth("bob", "bobbob")
            request.META.update(auth(request.META, response))
            response = self.view(request, username=self.user.username)
            self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_encryption_key_disabled_default_setting(self):
        """Submission is accepted if encryption key is disabled and setting missing."""
        xlsform_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "transportation_encrypted.xlsx",
        )
        self._publish_xls_form_to_project(xlsform_path=xlsform_path)
        self.xform.is_managed = True  # Mark XForm as encrypted using managed keys
        self.xform.save()
        # Create KMSKey
        content_type = ContentType.objects.get_for_model(self.xform)
        kms_key = KMSKey.objects.create(
            key_id="fake-key-id",
            public_key="fake-pub-key",
            content_type=content_type,
            object_id=self.xform.pk,
            provider=KMSKey.KMSProvider.AWS,
            disabled_at=timezone.now(),  # Disable key
        )
        submission_version = "2025051326"
        self.xform.kms_keys.create(version=submission_version, kms_key=kms_key)
        submission_xml_enc_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances_encrypted",
            "submission.xml.enc",
        )
        submission_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances_encrypted",
            "submission.xml",
        )

        with open(submission_xml_enc_path, "rb") as mf, open(
            submission_path, "rb"
        ) as sf:
            data = {"xml_submission_file": sf, "submission.xml.enc": mf}
            request = self.factory.post("/submission", data)
            response = self.view(request)
            self.assertEqual(response.status_code, 401)
            auth = DigestAuth("bob", "bobbob")
            request.META.update(auth(request.META, response))
            response = self.view(request, username=self.user.username)
            self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_duplicate_submission(self):
        """Submission is not duplicated if it already exists."""
        # Existing submission
        survey = self.surveys[0]
        submission_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            survey,
            survey + ".xml",
        )
        self._make_submission(submission_path)
        self.assertEqual(Instance.objects.count(), 1)

        # Duplicate submission
        with open(submission_path, "rb") as sf:
            data = {"xml_submission_file": sf}
            request = self.factory.post(f"/{self.user.username}/submission", data)
            response = self.view(request)
            self.assertEqual(response.status_code, 401)
            auth = DigestAuth("bob", "bobbob")
            request.META.update(auth(request.META, response))
            response = self.view(request, username=self.user.username)

        self.assertContains(
            response,
            "Duplicate submission",
            status_code=status.HTTP_202_ACCEPTED,
        )
        self.assertTrue(response.has_header("X-OpenRosa-Version"))
        self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
        self.assertEqual(
            response["Location"],
            f"http://testserver/{self.user.username}/submission",
        )
        self.assertEqual(Instance.objects.count(), 1)

    def test_duplicate_submission_extra_attachments(self):
        """Extra attachments from duplicate submission are saved."""
        # Existing submission
        survey = self.surveys[0]
        submission_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            survey,
            survey + ".xml",
        )
        media_path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            survey,
            "1335783522563.jpg",
        )
        self._make_submission_w_attachment(submission_path, media_path)
        self.assertEqual(Instance.objects.count(), 1)
        self.assertEqual(Attachment.objects.count(), 1)

        # Make duplicate submission
        # Extra attachment
        media_path_2 = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            survey,
            "1335783522564.JPG",
        )
        with open(submission_path, "rb") as sf, open(media_path, "rb") as mf, open(
            media_path_2, "rb"
        ) as mf2:
            data = {
                "xml_submission_file": sf,
                "media_file": mf,
                "media_file_2": mf2,
            }
            request = self.factory.post(f"/{self.user.username}/submission", data)
            response = self.view(request)
            self.assertEqual(response.status_code, 401)
            auth = DigestAuth("bob", "bobbob")
            request.META.update(auth(request.META, response))
            response = self.view(request, username=self.user.username)

        self.assertContains(
            response,
            "Duplicate submission",
            status_code=status.HTTP_202_ACCEPTED,
        )
        self.assertTrue(response.has_header("X-OpenRosa-Version"))
        self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
        self.assertEqual(
            response["Location"],
            f"http://testserver/{self.user.username}/submission",
        )
        self.assertEqual(Instance.objects.count(), 1)
        # The extra attachment is saved, then deleted as the XML doesn't name it
        self.assertEqual(Attachment.all_objects.count(), 2)
        self.assertTrue(Attachment.objects.filter(name="1335783522563.jpg").exists())
        self.assertTrue(
            Attachment.all_objects.filter(name="1335783522564.JPG").exists()
        )

        # Simulate duplicate submission with multiple attachments with the same name
        # which occurred in  versions < v5.2.0
        instance = Instance.objects.first()
        Attachment.objects.create(
            xform=self.xform,
            instance=instance,
            mimetype="image/jpeg",
            name="1335783522563.jpg",
            extension="jpg",
            user=self.user,
            media_file="1335783522563.jpg",
        )

        # Make duplicate submission
        with open(submission_path, "rb") as sf, open(media_path, "rb") as mf:
            data = {"xml_submission_file": sf, "media_file": mf}
            request = self.factory.post(f"/{self.user.username}/submission", data)
            response = self.view(request)
            self.assertEqual(response.status_code, 401)
            auth = DigestAuth("bob", "bobbob")
            request.META.update(auth(request.META, response))
            response = self.view(request, username=self.user.username)

        self.assertContains(
            response,
            "Duplicate submission",
            status_code=status.HTTP_202_ACCEPTED,
        )
        self.assertTrue(response.has_header("X-OpenRosa-Version"))
        self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
        self.assertEqual(
            response["Location"],
            f"http://testserver/{self.user.username}/submission",
        )
        self.assertEqual(Instance.objects.count(), 1)
        self.assertEqual(Attachment.all_objects.count(), 3)
        self.assertEqual(
            Attachment.all_objects.filter(name="1335783522563.jpg").count(), 2
        )

    def _post_enc_submission(
        self,
        deprecated_id=None,
        media_names=("submission.xml.enc",),
        instance_id=None,
        **extra,
    ):
        """POST an encrypted submission to the form-level Enketo endpoint.

        The submission is an edit when ``deprecated_id`` is given.
        """
        manifest_xml = self._enc_instance_manifest_xml()

        if instance_id:
            manifest_xml = manifest_xml.replace(
                "8780874c-fe70-4060-ab6e-c8e5228ed85f", instance_id
            )

        manifest_file = BytesIO(manifest_xml.encode("utf-8"))
        manifest_file.name = "xml_submission_file"
        data = {"xml_submission_file": manifest_file}

        for name in media_names:
            data[name] = InMemoryUploadedFile(
                file=BytesIO(b"fake-content"),
                field_name=name,
                name=name,
                content_type="application/octet-stream",
                size=len(b"fake-content"),
                charset=None,
            )

        if deprecated_id:
            extra["HTTP_X_OPENROSA_DEPRECATED_ID"] = deprecated_id

        request = self.factory.post(
            f"/enketo/{self.xform.pk}/submission", data, **extra
        )

        if "HTTP_AUTHORIZATION" not in extra:
            request.user = AnonymousUser()

        return self.view(request, xform_pk=self.xform.pk)

    def _assert_openrosa_response(self, response):
        self.assertTrue(response.has_header("X-OpenRosa-Version"))
        self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
        self.assertEqual(
            response["Location"],
            f"http://testserver/enketo/{self.xform.pk}/submission",
        )

    def test_submission_inactive_organization(self):
        """A submission to a form of an inactive organization is rejected."""
        self._publish_managed_form()
        organization = self.xform.project.organization
        organization.is_active = False
        organization.save(update_fields=["is_active"])

        response = self._post_enc_submission()

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertFalse(Instance.objects.exists())

    def test_edit_managed_submission_inactive_organization(self):
        """An edit of a submission of an inactive organization is rejected."""
        self._publish_managed_form()
        original_instance = self._submit_decrypted_instance()
        organization = self.xform.project.organization
        organization.is_active = False
        organization.save(update_fields=["is_active"])

        response = self._post_enc_submission(f"uuid:{original_instance.uuid}")

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        original_instance.refresh_from_db()
        self.assertEqual(original_instance.uuid, "a10ead67-7415-47da-b823-0947ab8a8ef0")
        self.assertFalse(
            InstanceHistory.objects.filter(xform_instance=original_instance).exists()
        )

    @override_settings(KMS_AUTO_DECRYPT_INSTANCE=True)
    @patch("onadata.apps.logger.tasks.decrypt_instance_async")
    def test_managed_submission_queued_for_decryption_once(self, mock_decrypt_async):
        """A managed form's submission is queued for decryption once."""
        self._publish_managed_form()

        with self.captureOnCommitCallbacks(execute=True):
            response = self._post_enc_submission(
                media_names=("submission.xml.enc", "sunset.png.enc", "forest.mp4.enc")
            )

        self.assertContains(response, "Successful submission", status_code=201)
        mock_decrypt_async.delay.assert_called_once_with(Instance.objects.get().pk)

    @override_settings(KMS_AUTO_DECRYPT_INSTANCE=True)
    @patch("onadata.apps.logger.tasks.decrypt_instance_async")
    def test_managed_submission_multi_request_queued_for_decryption_once(
        self, mock_decrypt_async
    ):
        """A managed form's submission sent in parts is queued for decryption once."""
        self._publish_managed_form()

        with self.captureOnCommitCallbacks(execute=True):
            response = self._post_enc_submission()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        mock_decrypt_async.delay.assert_not_called()

        with self.captureOnCommitCallbacks(execute=True):
            response = self._post_enc_submission(
                media_names=("sunset.png.enc", "forest.mp4.enc")
            )

        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        mock_decrypt_async.delay.assert_called_once_with(Instance.objects.get().pk)

    @override_settings(KMS_AUTO_DECRYPT_INSTANCE=True)
    @patch("onadata.apps.logger.tasks.decrypt_instance_async")
    def test_edit_managed_submission(self, mock_decrypt_async):
        """An edit of a managed form's submission replaces the original."""
        self._publish_managed_form()
        original_instance = self._submit_decrypted_instance()
        original_uuid = original_instance.uuid
        Attachment.objects.bulk_create(
            [
                Attachment(
                    instance=original_instance,
                    mimetype=mimetype,
                    name=name,
                    media_file=SimpleUploadedFile(
                        name, b"fake-content", content_type=mimetype
                    ),
                )
                for name, mimetype in [
                    ("sunset.jpg", "image/png"),
                    ("forest.mp4", "video/mp4"),
                ]
            ]
        )
        enc_names = ("submission.xml.enc", "sunset.png.enc", "forest.mp4.enc")

        with self.captureOnCommitCallbacks(execute=True):
            response = self._post_enc_submission(
                f"uuid:{original_uuid}", media_names=enc_names
            )

        self.assertContains(response, "Successful submission", status_code=201)
        self._assert_openrosa_response(response)
        edited_instance = Instance.objects.get()
        self.assertEqual(edited_instance.pk, original_instance.pk)
        self.assertEqual(edited_instance.uuid, "8780874c-fe70-4060-ab6e-c8e5228ed85f")
        self.assertTrue(edited_instance.is_encrypted)
        self.assertEqual(edited_instance.xml, self._enc_instance_manifest_xml())
        self.assertTrue(edited_instance.media_all_received)
        self.assertEqual(
            edited_instance.decryption_status, Instance.DecryptionStatus.PENDING
        )
        history = InstanceHistory.objects.get(xform_instance=edited_instance)
        self.assertEqual(history.uuid, original_uuid)
        self.assertEqual(history.xml, original_instance.xml)
        mock_decrypt_async.delay.assert_called_once_with(edited_instance.pk)
        self.assertEqual(
            sorted(
                Attachment.objects.filter(
                    instance=edited_instance, deleted_at__isnull=True
                ).values_list("name", flat=True)
            ),
            sorted(enc_names),
        )

    def test_edit_managed_submission_multi_request(self):
        """Media sent later for an edit of a managed form's submission is saved."""
        self._publish_managed_form()
        original_instance = self._submit_decrypted_instance()
        deprecated_id = f"uuid:{original_instance.uuid}"

        response = self._post_enc_submission(deprecated_id)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        response = self._post_enc_submission(
            deprecated_id, media_names=("sunset.png.enc",)
        )

        self.assertContains(
            response, "Duplicate submission", status_code=status.HTTP_202_ACCEPTED
        )
        self._assert_openrosa_response(response)
        self.assertEqual(Instance.objects.count(), 1)
        self.assertEqual(
            sorted(
                Attachment.objects.filter(
                    instance=original_instance, deleted_at__isnull=True
                ).values_list("name", flat=True)
            ),
            ["submission.xml.enc", "sunset.png.enc"],
        )
        self.assertEqual(
            InstanceHistory.objects.filter(xform_instance=original_instance).count(),
            1,
        )

    def test_edit_managed_submission_conflict(self):
        """A stale edit of a managed form's submission is rejected."""
        self._publish_managed_form()
        original_instance = self._submit_decrypted_instance()
        deprecated_id = f"uuid:{original_instance.uuid}"
        response = self._post_enc_submission(deprecated_id)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        response = self._post_enc_submission(
            deprecated_id, instance_id="0c4a8d4e-2f8b-4a44-9a57-0f6f3d0b8f11"
        )

        self.assertContains(
            response,
            "Submission has been modified since it was last fetched.",
            status_code=status.HTTP_409_CONFLICT,
        )
        self._assert_openrosa_response(response)
        edited_instance = Instance.objects.get()
        self.assertEqual(edited_instance.uuid, "8780874c-fe70-4060-ab6e-c8e5228ed85f")

    @override_settings(INSTANCE_EDIT_CONFLICT_RESOLUTION="last_write_wins")
    def test_edit_managed_submission_conflict_last_write_wins(self):
        """A stale edit of a managed form's submission wins if last write wins."""
        self._publish_managed_form()
        original_instance = self._submit_decrypted_instance()
        deprecated_id = f"uuid:{original_instance.uuid}"
        response = self._post_enc_submission(deprecated_id)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        response = self._post_enc_submission(
            deprecated_id, instance_id="0c4a8d4e-2f8b-4a44-9a57-0f6f3d0b8f11"
        )

        self.assertContains(response, "Successful submission", status_code=201)
        edited_instance = Instance.objects.get()
        self.assertEqual(edited_instance.pk, original_instance.pk)
        self.assertEqual(edited_instance.uuid, "0c4a8d4e-2f8b-4a44-9a57-0f6f3d0b8f11")
        self.assertEqual(
            sorted(
                InstanceHistory.objects.filter(
                    xform_instance=edited_instance
                ).values_list("uuid", flat=True)
            ),
            sorted([original_instance.uuid, "8780874c-fe70-4060-ab6e-c8e5228ed85f"]),
        )

    def test_edit_managed_submission_resent_after_later_edit(self):
        """A managed form's edit resent after a later edit is a duplicate."""
        self._publish_managed_form()
        original_instance = self._submit_decrypted_instance()
        response = self._post_enc_submission(f"uuid:{original_instance.uuid}")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        response = self._post_enc_submission(
            "uuid:8780874c-fe70-4060-ab6e-c8e5228ed85f",
            instance_id="0c4a8d4e-2f8b-4a44-9a57-0f6f3d0b8f11",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

        response = self._post_enc_submission(f"uuid:{original_instance.uuid}")

        self.assertContains(
            response, "Duplicate submission", status_code=status.HTTP_202_ACCEPTED
        )
        edited_instance = Instance.objects.get()
        self.assertEqual(edited_instance.uuid, "0c4a8d4e-2f8b-4a44-9a57-0f6f3d0b8f11")

    def test_edit_managed_submission_permission_denied(self):
        """A submit-only user cannot edit a managed form's submission."""
        self._publish_managed_form()
        original_instance = self._submit_decrypted_instance()
        self.org.user.profile.require_auth = True
        self.org.user.profile.save(update_fields=["require_auth"])
        alice_profile = self._create_user_profile(
            {"username": "alice", "email": "alice@localhost.com"}
        )
        DataEntryRole.add(alice_profile.user, XForm.objects.get(pk=self.xform.pk))

        response = self._post_enc_submission(
            f"uuid:{original_instance.uuid}",
            HTTP_AUTHORIZATION=f"Token {alice_profile.user.auth_token}",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self._assert_openrosa_response(response)
        original_instance.refresh_from_db()
        self.assertEqual(original_instance.uuid, "a10ead67-7415-47da-b823-0947ab8a8ef0")
        self.assertEqual(Instance.objects.count(), 1)

    def test_edit_managed_submission_of_another_form(self):
        """An edit on a managed form does not replace another form's submission."""
        survey = self.surveys[0]
        self._make_submission(
            os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                survey,
                f"{survey}.xml",
            )
        )
        other_instance = Instance.objects.get()
        other_uuid = other_instance.uuid
        self._publish_managed_form()

        response = self._post_enc_submission(f"uuid:{other_uuid}")

        self.assertContains(response, "Successful submission", status_code=201)
        other_instance.refresh_from_db()
        self.assertEqual(other_instance.uuid, other_uuid)
        self.assertFalse(
            InstanceHistory.objects.filter(xform_instance=other_instance).exists()
        )
        self.assertTrue(
            Instance.objects.filter(
                xform=self.xform, uuid="8780874c-fe70-4060-ab6e-c8e5228ed85f"
            ).exists()
        )

    @override_settings(KMS_KEY_NOT_FOUND_ACCEPT_SUBMISSION=True)
    def test_edit_managed_submission_encryption_key_not_found_accept(self):
        """A managed form's edit is accepted if its key is missing and allowed."""
        self._publish_managed_form()
        instance = self._submit_decrypted_instance()
        self.xform.kms_keys.all().delete()

        response = self._post_enc_submission(f"uuid:{instance.uuid}")

        self.assertContains(response, "Successful submission", status_code=201)
        self._assert_openrosa_response(response)
        edited_instance = Instance.objects.get()
        self.assertEqual(edited_instance.pk, instance.pk)
        self.assertEqual(edited_instance.uuid, "8780874c-fe70-4060-ab6e-c8e5228ed85f")

    @override_settings(KMS_KEY_NOT_FOUND_ACCEPT_SUBMISSION=True)
    def test_edit_managed_submission_encryption_key_disabled_accept(self):
        """A managed form's edit is accepted if its key is disabled and allowed."""
        self._publish_managed_form()
        instance = self._submit_decrypted_instance()
        xform_key = self.xform.kms_keys.first()
        xform_key.kms_key.disabled_at = timezone.now()
        xform_key.kms_key.save(update_fields=["disabled_at"])

        response = self._post_enc_submission(f"uuid:{instance.uuid}")

        self.assertContains(response, "Successful submission", status_code=201)
        self._assert_openrosa_response(response)
        edited_instance = Instance.objects.get()
        self.assertEqual(edited_instance.pk, instance.pk)
        self.assertEqual(edited_instance.uuid, "8780874c-fe70-4060-ab6e-c8e5228ed85f")
