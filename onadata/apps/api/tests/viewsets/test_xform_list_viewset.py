# -*- coding: utf-8 -*-
"""
Test XFormListViewSet module.
"""

import gzip
import os
from builtins import open
from datetime import timedelta
from hashlib import md5
from unittest import skipIf
from unittest.mock import Mock, patch

from django.conf import settings
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import storages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from django_digest.test import Client as DigestClient
from django_digest.test import DigestAuth
from storages.backends.s3 import S3Storage

try:
    from storages.backends.azure_storage import AzureStorage
except ImportError:
    AzureStorage = None

from onadata.apps.api.tests.viewsets.test_abstract_viewset import TestAbstractViewSet
from onadata.apps.api.viewsets.project_viewset import ProjectViewSet
from onadata.apps.api.viewsets.xform_list_viewset import (
    PreviewXFormListViewSet,
    XFormListViewSet,
)
from onadata.apps.logger.models.entity_list import EntityList
from onadata.apps.main.models import FormMediaGzipCleanup, MetaData
from onadata.apps.main.tasks import (
    _save_gzip_companion,
    delete_superseded_form_media_gzip_async,
    store_form_csv_gzip_async,
)
from onadata.libs.models.share_project import ShareProject
from onadata.libs.permissions import DataEntryRole, OwnerRole, ReadOnlyRole
from onadata.libs.serializers.metadata_serializer import MetaDataSerializer
from onadata.libs.utils.cache_tools import (
    XFORM_LIST_CACHE,
    XFORM_MANIFEST_CACHE,
    XFORM_MANIFEST_CACHE_TTL,
    XFROM_LIST_CACHE_TTL,
    safe_cache_get_for_base_url,
    safe_cache_set_for_base_url,
)

TEST_HOSTS = ["testserver", "first.example.com", "second.example.com"]


class TestXFormListViewSet(TestAbstractViewSet, TransactionTestCase):
    """
    Test XFormListViewSet module.
    """

    def setUp(self):
        super(self.__class__, self).setUp()
        self.view = XFormListViewSet.as_view({"get": "list"})
        self._publish_xls_form_to_project()

    def test_get_xform_list_query_count_is_constant(self):
        """Listing forms doesn't run queries per form"""
        md = """
        | survey |
        |        | type | name | label |
        |        | text | city | City? |
        """

        def list_forms():
            request = self.factory.get("/")
            response = self.view(request)
            auth = DigestAuth("bob", "bobbob")
            request.META.update(auth(request.META, response))
            with CaptureQueriesContext(connection) as queries:
                response = self.view(request, username="bob")
            self.assertEqual(response.status_code, 200)
            return len(queries), response.data

        list_forms()
        one_form_count, _ = list_forms()
        second_form = self._publish_markdown(
            md, self.user, project=self.project, id_string="second"
        )
        MetaData.objects.create(
            content_object=second_form, data_type="media", data_value="trees.csv"
        )
        two_forms_count, data = list_forms()

        self.assertEqual(two_forms_count, one_form_count)
        manifest_urls = {form["formID"]: form["manifestUrl"] for form in data}
        self.assertIsNone(manifest_urls[self.xform.id_string])
        self.assertIn(f"/xformsManifest/{second_form.pk}", manifest_urls["second"])

    def test_get_xform_list(self):
        request = self.factory.get("/")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        path = os.path.join(os.path.dirname(__file__), "..", "fixtures", "formList.xml")
        with open(path, encoding="utf-8") as f:
            form_list_xml = f.read().strip()
            data = {"hash": self.xform.hash, "pk": self.xform.pk}
            content = response.render().content.decode("utf-8")
            self.assertEqual(content, form_list_xml % data)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def test_get_xform_list_w_token_auth(self):
        request = self.factory.get("/", **self.extra)
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        path = os.path.join(os.path.dirname(__file__), "..", "fixtures", "formList.xml")
        with open(path, encoding="utf-8") as f:
            form_list_xml = f.read().strip()
            data = {"hash": self.xform.hash, "pk": self.xform.pk}
            content = response.render().content.decode("utf-8")
            self.assertEqual(content, form_list_xml % data)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def test_get_xform_list_xform_pk_filter_anon(self):
        """
        Test formList xform_pk filter for anonymous user.
        """
        request = self.factory.get("/")
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk + 10000
        )
        self.assertEqual(response.status_code, 404)

        # existing form is in result when xform_pk filter is in use.
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)

        path = os.path.join(os.path.dirname(__file__), "..", "fixtures", "formList.xml")

        with open(path, encoding="utf-8") as f:
            form_list_xml = f.read().strip()
            data = {"hash": self.xform.hash, "pk": self.xform.pk}
            content = response.render().content.decode("utf-8")
            self.assertEqual(content, form_list_xml % data)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def test_get_xform_list_form_id_filter(self):
        """
        Test formList formID filter
        """
        # Test unrecognized formID
        request = self.factory.get("/", {"formID": "unrecognizedID"})
        response = self.view(request, username=self.user.username)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])

        # Test a valid formID
        request = self.factory.get("/", {"formID": self.xform.id_string})
        response = self.view(request, username=self.user.username)
        self.assertEqual(response.status_code, 200)
        path = os.path.join(os.path.dirname(__file__), "..", "fixtures", "formList.xml")

        with open(path, encoding="utf-8") as f:
            form_list_xml = f.read().strip()
            data = {"hash": self.xform.hash, "pk": self.xform.pk}
            content = response.render().content.decode("utf-8")
            self.assertEqual(content, form_list_xml % data)

    def test_form_id_filter_for_non_require_auth_account(self):
        """
        Test formList formID filter for account that requires authentication
        """
        # Bob submit forms
        xls_path = os.path.join(
            settings.PROJECT_ROOT, "apps", "main", "tests", "fixtures", "tutorial.xlsx"
        )
        self._publish_xls_form_to_project(xlsform_path=xls_path)

        xls_file_path = os.path.join(
            settings.PROJECT_ROOT,
            "apps",
            "logger",
            "fixtures",
            "external_choice_form_v1.xlsx",
        )
        self._publish_xls_form_to_project(xlsform_path=xls_file_path)

        # Set require auth to true for this user
        self.user.profile.require_auth = True
        self.user.profile.save()

        # Ensure that anonymous users do not have access to private forms
        self.xform.shared = False
        self.xform.save()
        request = self.factory.get(
            f"/{self.user.username}/{self.xform.pk}/formList",
            {"formID": self.xform.id_string},
        )
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        self.assertEqual(response.status_code, 401)

        self.user.profile.require_auth = False
        self.user.profile.save()

        # make form public
        self.xform.shared = True
        self.xform.save()

        alice_data = {
            "username": "alice",
            "email": "alice@localhost.com",
            "password1": "alice",
            "password2": "alice",
        }
        self._create_user_profile(alice_data)

        auth = DigestAuth("alice", "alice")
        request = self.factory.get(
            f"/{self.user.username}/{self.xform.pk}/formList",
            {"formID": self.xform.id_string},
        )
        request.META.update(auth(request.META, response))
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        self.assertEqual(response.status_code, 200)

        # ensure anonymous users still have access
        # to the xform with id self.xform.pk
        request = self.factory.get(
            f"/{self.user.username}/{self.xform.pk}/formList",
            {"formID": self.xform.id_string},
        )
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        self.assertEqual(response.status_code, 200)

    def test_form_id_filter_for_require_auth_account(self):
        """
        Test formList formID filter for account that requires authentication
        """
        # Bob submit forms
        xls_path = os.path.join(
            settings.PROJECT_ROOT, "apps", "main", "tests", "fixtures", "tutorial.xlsx"
        )
        self._publish_xls_form_to_project(xlsform_path=xls_path)

        xls_file_path = os.path.join(
            settings.PROJECT_ROOT,
            "apps",
            "logger",
            "fixtures",
            "external_choice_form_v1.xlsx",
        )
        self._publish_xls_form_to_project(xlsform_path=xls_file_path)

        # Set require auth to true
        self.user.profile.require_auth = True
        self.user.profile.save()
        request = self.factory.get("/", {"formID": self.xform.id_string})
        response = self.view(request, username=self.user.username)
        self.assertEqual(response.status_code, 401)

        # Test for authenticated user but unrecognized formID
        auth = DigestAuth("bob", "bobbob")
        request = self.factory.get("/", {"formID": "unrecognizedID"})
        request.META.update(auth(request.META, response))
        response = self.view(request, username=self.user.username)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])

        # Test for authenticated user and valid formID
        request = self.factory.get("/", {"formID": self.xform.id_string})
        self.assertTrue(self.user.profile.require_auth)
        response = self.view(request, username=self.user.username)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(request, username=self.user.username)
        self.assertEqual(response.status_code, 200)

        path = os.path.join(
            os.path.dirname(__file__), "..", "fixtures", "formList2.xml"
        )

        with open(path, encoding="utf-8") as f:
            form_list = f.read().strip()
            data = {
                "hash": self.xform.hash,
                "pk": self.xform.pk,
                "version": self.xform.version,
            }
            content = response.render().content.decode("utf-8")
            self.assertEqual(content, form_list % data)

        # Test for shared forms
        # Create user Alice
        alice_data = {
            "username": "alice",
            "email": "alice@localhost.com",
            "password1": "alice",
            "password2": "alice",
        }
        alice_profile = self._create_user_profile(alice_data)

        # check that she can authenticate successfully
        request = self.factory.get("/")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("alice", "alice")
        request.META.update(auth(request.META, response))
        response = self.view(request)
        self.assertEqual(response.status_code, 200)

        self.assertFalse(ReadOnlyRole.user_has_role(alice_profile.user, self.project))

        # share Bob's project with Alice
        data = {"username": "alice", "role": ReadOnlyRole.name}
        request = self.factory.post("/", data=data, **self.extra)
        share_view = ProjectViewSet.as_view({"post": "share"})
        project_id = self.project.pk
        response = share_view(request, pk=project_id)
        self.assertEqual(response.status_code, 204)
        self.assertTrue(ReadOnlyRole.user_has_role(alice_profile.user, self.project))

        request = self.factory.get("/", {"formID": self.xform.id_string})
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("alice", "alice")
        request.META.update(auth(request.META, response))
        response = self.view(request, username="alice")
        self.assertEqual(response.status_code, 200)

        path = os.path.join(
            os.path.dirname(__file__), "..", "fixtures", "formList2.xml"
        )

        with open(path, encoding="utf-8") as f:
            form_list = f.read().strip()
            data = {
                "hash": self.xform.hash,
                "pk": self.xform.pk,
                "version": self.xform.version,
            }
            content = response.render().content.decode("utf-8")
            self.assertEqual(content, form_list % data)

        # Bob's profile
        bob_profile = self.user

        # Submit form as Alice
        self._login_user_and_profile(extra_post_data=alice_data)
        self.assertEqual(self.user.username, "alice")

        path = os.path.join(
            settings.PROJECT_ROOT,
            "apps",
            "main",
            "tests",
            "fixtures",
            "good_eats_multilang",
            "good_eats_multilang.xlsx",
        )
        self._publish_xls_form_to_project(xlsform_path=path)
        self.assertTrue(OwnerRole.user_has_role(alice_profile.user, self.xform))

        # Share Alice's form with Bob
        ReadOnlyRole.add(bob_profile, self.xform)
        self.assertTrue(ReadOnlyRole.user_has_role(bob_profile, self.xform))

        # Get unrecognized formID as bob
        request = self.factory.get("/", {"formID": "unrecognizedID"})
        response = self.view(request, username=bob_profile.username)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(request, username=bob_profile.username)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])

        # Get Alice's form as Bob
        request = self.factory.get("/", {"formID": "good_eats_multilang"})
        response = self.view(request, username=bob_profile.username)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(request, username=bob_profile.username)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["formID"], "good_eats_multilang")

    def test_get_xform_list_project_pk_filter(self):
        """
        Test formList project_pk filter for authenticated user.
        """
        self.user.profile.require_auth = True
        self.user.profile.save()
        request = self.factory.get("/")
        response = self.view(request, project_pk=self.project.pk)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))

        request = self.factory.get("/")
        response = self.view(request, project_pk=self.project.pk)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        # existing form is in result when xform_pk filter is in use.
        response = self.view(request, project_pk=self.project.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)

        path = os.path.join(os.path.dirname(__file__), "..", "fixtures", "formList.xml")

        with open(path, encoding="utf-8") as f:
            form_list_xml = f.read().strip()
            data = {"hash": self.xform.hash, "pk": self.xform.pk}
            content = response.render().content.decode("utf-8")
            self.assertEqual(content, form_list_xml % data)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def test_get_xform_list_project_pk_inactive_organization_returns_empty(self):
        self.xform.shared = True
        self.xform.save()
        self.project.organization.is_active = False
        self.project.organization.save()

        request = self.factory.get(f"/projects/{self.project.pk}/formList")
        response = self.view(request, project_pk=self.project.pk)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, [])

    def test_get_xform_list_xform_pk_filter(self):
        """
        Test formList xform_pk filter for authenticated user.
        """
        self.user.profile.require_auth = True
        self.user.profile.save()
        request = self.factory.get("/")
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk + 10000
        )
        self.assertEqual(response.status_code, 404)

        request = self.factory.get("/")
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        # existing form is in result when xform_pk filter is in use.
        response = self.view(
            request, username=self.user.username, xform_pk=self.xform.pk
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)

        path = os.path.join(os.path.dirname(__file__), "..", "fixtures", "formList.xml")

        with open(path, encoding="utf-8") as f:
            form_list_xml = f.read().strip()
            data = {"hash": self.xform.hash, "pk": self.xform.pk}
            content = response.render().content.decode("utf-8")
            self.assertEqual(content, form_list_xml % data)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def test_get_xform_list_xform_pk_inactive_organization_not_found(self):
        self.xform.shared = True
        self.xform.save()
        self.project.organization.is_active = False
        self.project.organization.save()

        request = self.factory.get(f"/forms/{self.xform.pk}/formList")
        response = self.view(request, xform_pk=self.xform.pk)

        self.assertEqual(response.status_code, 404)

    def test_get_xform_list_ignores_inactive_uploader(self):
        self._org_create()
        self._project_create(
            {
                "name": "organization_project",
                "owner": (
                    f"http://testserver/api/v1/users/{self.organization.user.username}"
                ),
            }
        )
        self._publish_xls_form_to_project()
        self.xform.shared = True
        self.xform.save()
        self.xform.created_by.is_active = False
        self.xform.created_by.save()

        request = self.factory.get(f"/{self.organization.user.username}/formList")
        response = self.view(request, username=self.organization.user.username)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.xform.project.organization.is_active)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["formID"], self.xform.id_string)

    def test_get_xform_list_of_logged_in_user_with_username_param(self):
        # publish 2 forms as bob
        xls_path = os.path.join(
            settings.PROJECT_ROOT, "apps", "main", "tests", "fixtures", "tutorial.xlsx"
        )
        self._publish_xls_form_to_project(xlsform_path=xls_path)

        xls_file_path = os.path.join(
            settings.PROJECT_ROOT,
            "apps",
            "logger",
            "fixtures",
            "external_choice_form_v1.xlsx",
        )
        self._publish_xls_form_to_project(xlsform_path=xls_file_path)

        # change one of bob's forms to public
        xform = self.user.xforms.first()
        xform.shared = True
        xform.save()
        xform_id_string = xform.id_string

        # check that bob still has 2 private forms
        self.assertEqual(self.user.xforms.filter(shared=False).count(), 2)

        request = self.factory.get("/")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(request, username="bob")
        # check that bob's request is succesful and it returns both public and
        # private forms that belong to bob
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 3)

        alice_data = {
            "username": "alice",
            "email": "alice@localhost.com",
        }
        self._login_user_and_profile(extra_post_data=alice_data)
        request = self.factory.get("/")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("alice", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(request, username="bob")
        # check that alice's request is succesful and it returns public forms
        # owned by bob
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0].get("formID"), xform_id_string)

    def test_get_xform_list_with_malformed_cookie(self):
        request = self.factory.get("/")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)

        request.COOKIES["__enketo"] = "hello"
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.data.get("detail"), "JWT DecodeError: Not enough segments"
        )

    @patch("onadata.apps.api.viewsets.project_viewset.send_mail")
    def test_read_only_users_get_non_empty_formlist_using_preview_formlist(
        self, mock_send_mail
    ):
        alice_data = {
            "username": "alice",
            "email": "alice@localhost.com",
            "password1": "alice",
            "password2": "alice",
        }
        alice_profile = self._create_user_profile(alice_data)

        self.assertFalse(ReadOnlyRole.user_has_role(alice_profile.user, self.project))

        # share bob's project with alice
        data = {
            "username": "alice",
            "role": ReadOnlyRole.name,
            "email_msg": "I have shared the project with you",
        }
        request = self.factory.post("/", data=data, **self.extra)
        share_view = ProjectViewSet.as_view({"post": "share"})
        projectid = self.project.pk
        response = share_view(request, pk=projectid)
        self.assertEqual(response.status_code, 204)
        self.assertTrue(mock_send_mail.called)
        self.assertTrue(ReadOnlyRole.user_has_role(alice_profile.user, self.project))

        # check that she can authenticate successfully
        request = self.factory.get("/")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("alice", "alice")
        request.META.update(auth(request.META, response))
        response = self.view(request, username="bob")
        self.assertEqual(response.status_code, 200)
        # check that alice gets an empty response when requesting bob's
        # formlist
        self.assertEqual(response.data, [])

        # set endpoint to preview formList
        self.view = PreviewXFormListViewSet.as_view({"get": "list"})

        request = self.factory.get("/")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        self.assertNotEqual(response.data, [])
        auth = DigestAuth("alice", "alice")
        request.META.update(auth(request.META, response))
        response = self.view(request, username="bob")
        self.assertEqual(response.status_code, 200)
        # check that alice does NOT get an empty response when requesting bob's
        # formlist when using the preview formlist endpoint
        self.assertNotEqual(response.data, [])

    @patch("onadata.apps.api.viewsets.project_viewset.send_mail")
    def test_get_xform_list_with_shared_forms(self, mock_send_mail):
        # create user alice
        alice_data = {
            "username": "alice",
            "email": "alice@localhost.com",
            "password1": "alice",
            "password2": "alice",
        }
        alice_profile = self._create_user_profile(alice_data)

        # check that she can authenticate successfully
        request = self.factory.get("/")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("alice", "alice")
        request.META.update(auth(request.META, response))
        response = self.view(request)
        self.assertEqual(response.status_code, 200)

        self.assertFalse(ReadOnlyRole.user_has_role(alice_profile.user, self.project))
        # share bob's project with her
        data = {
            "username": "alice",
            "role": ReadOnlyRole.name,
            "email_msg": "I have shared the project with you",
        }
        request = self.factory.post("/", data=data, **self.extra)
        share_view = ProjectViewSet.as_view({"post": "share"})
        projectid = self.project.pk
        response = share_view(request, pk=projectid)
        self.assertEqual(response.status_code, 204)
        self.assertTrue(mock_send_mail.called)
        self.assertTrue(ReadOnlyRole.user_has_role(alice_profile.user, self.project))

        request = self.factory.get("/")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("alice", "alice")
        request.META.update(auth(request.META, response))
        response = self.view(request, username="alice")
        self.assertEqual(response.status_code, 200)

        path = os.path.join(os.path.dirname(__file__), "..", "fixtures", "formList.xml")

        with open(path, encoding="utf-8") as f:
            form_list_xml = f.read().strip()
            data = {"hash": self.xform.hash, "pk": self.xform.pk}
            content = response.render().content.decode("utf-8")
            self.assertEqual(content, form_list_xml % data)
            download_url = (
                "<downloadUrl>http://testserver/%s/forms/%s/form.xml</downloadUrl>"
            ) % (self.user.username, self.xform.id)
            # check that bob's form exists in alice's formList
            self.assertTrue(download_url in content)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def test_get_xform_list_inactive_form(self):
        self.xform.downloadable = False
        self.xform.save()
        request = self.factory.get("/")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        auth = DigestAuth("bob", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(request)
        self.assertEqual(response.status_code, 200)

        xml = '<?xml version="1.0" encoding="utf-8"?>\n<xforms '
        xml += 'xmlns="http://openrosa.org/xforms/xformsList"></xforms>'
        content = response.render().content.decode("utf-8")
        self.assertEqual(content, xml)
        self.assertTrue(response.has_header("X-OpenRosa-Version"))
        self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def test_get_xform_list_anonymous_user(self):
        request = self.factory.get("/")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        response = self.view(request, username=self.user.username)
        self.assertEqual(response.status_code, 200)

        path = os.path.join(os.path.dirname(__file__), "..", "fixtures", "formList.xml")

        with open(path, encoding="utf-8") as f:
            form_list_xml = f.read().strip()
            data = {"hash": self.xform.hash, "pk": self.xform.pk}
            content = response.render().content.decode("utf-8")
            self.assertEqual(content, form_list_xml % data)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def test_get_xform_list_anonymous_user_require_auth(self):
        self.user.profile.require_auth = True
        self.user.profile.save()
        request = self.factory.get("/")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        response = self.view(request, username=self.user.username)
        self.assertEqual(response.status_code, 401)

    def test_get_xform_list_other_user_with_no_role(self):
        request = self.factory.get("/")
        response = self.view(request)
        alice_data = {"username": "alice", "email": "alice@localhost.com"}
        alice_profile = self._create_user_profile(alice_data)

        self.assertFalse(ReadOnlyRole.user_has_role(alice_profile.user, self.xform))

        auth = DigestAuth("alice", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        content = response.render().content.decode("utf-8")
        self.assertNotIn(self.xform.id_string, content)
        self.assertIn('<?xml version="1.0" encoding="utf-8"?>\n<xforms ', content)
        self.assertTrue(response.has_header("X-OpenRosa-Version"))
        self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def test_get_xform_list_other_user_with_readonly_role(self):
        request = self.factory.get("/")
        response = self.view(request)
        alice_data = {"username": "alice", "email": "alice@localhost.com"}
        alice_profile = self._create_user_profile(alice_data)

        ReadOnlyRole.add(alice_profile.user, self.xform)
        self.assertTrue(ReadOnlyRole.user_has_role(alice_profile.user, self.xform))

        auth = DigestAuth("alice", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        content = response.render().content.decode("utf-8")
        self.assertNotIn(self.xform.id_string, content)
        self.assertIn('<?xml version="1.0" encoding="utf-8"?>\n<xforms ', content)
        self.assertTrue(response.has_header("X-OpenRosa-Version"))
        self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def test_get_xform_list_other_user_with_dataentry_role(self):
        request = self.factory.get("/")
        response = self.view(request)
        alice_data = {"username": "alice", "email": "alice@localhost.com"}
        alice_profile = self._create_user_profile(alice_data)

        DataEntryRole.add(alice_profile.user, self.xform)

        self.assertTrue(DataEntryRole.user_has_role(alice_profile.user, self.xform))

        auth = DigestAuth("alice", "bobbob")
        request.META.update(auth(request.META, response))
        response = self.view(request)
        self.assertEqual(response.status_code, 200)

        path = os.path.join(os.path.dirname(__file__), "..", "fixtures", "formList.xml")

        with open(path, encoding="utf-8") as f:
            form_list_xml = f.read().strip()
            data = {"hash": self.xform.hash, "pk": self.xform.pk}
            content = response.render().content.decode("utf-8")
            self.assertEqual(content, form_list_xml % data)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def test_retrieve_xform_xml(self):
        self.view = XFormListViewSet.as_view({"get": "retrieve", "head": "retrieve"})
        request = self.factory.head("/")
        response = self.view(request, pk=self.xform.pk)
        auth = DigestAuth("bob", "bobbob")
        request = self.factory.get("/")
        request.META.update(auth(request.META, response))
        response = self.view(request, pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)

        path = os.path.join(
            os.path.dirname(__file__), "..", "fixtures", "Transportation Form.xml"
        )

        with open(path, encoding="utf-8") as f:
            form_xml = f.read().strip()
            data = {"form_uuid": self.xform.uuid}
            content = response.render().content.decode("utf-8").strip()
            content = content.replace(self.xform.version, "20141112071722")
            self.assertEqual(content, form_xml % data)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def test_retrieve_xform_xml_w_token_auth(self):
        self.view = XFormListViewSet.as_view({"get": "retrieve"})
        request = self.factory.get("/", **self.extra)
        response = self.view(request, pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)

        path = os.path.join(
            os.path.dirname(__file__), "..", "fixtures", "Transportation Form.xml"
        )

        with open(path, encoding="utf-8") as f:
            form_xml = f.read().strip()
            data = {"form_uuid": self.xform.uuid}
            content = response.render().content.decode("utf-8").strip()
            content = content.replace(self.xform.version, "20141112071722")
            self.assertEqual(content, form_xml % data)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def _load_metadata(self, xform=None):
        data_value = "screenshot.png"
        data_type = "media"
        fixture_dir = os.path.join(
            settings.PROJECT_ROOT, "apps", "main", "tests", "fixtures", "transportation"
        )
        path = os.path.join(fixture_dir, data_value)
        xform = xform or self.xform

        self._add_form_metadata(xform, data_type, data_value, path)

    def test_retrieve_xform_manifest(self):
        self._load_metadata(self.xform)
        self.view = XFormListViewSet.as_view({"get": "manifest", "head": "manifest"})
        request = self.factory.head("/")

        response = self.view(request, pk=self.xform.pk)
        auth = DigestAuth("bob", "bobbob")
        request = self.factory.get("/")
        request.META.update(auth(request.META, response))
        response = self.view(request, pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)

        hash = self.metadata.hash
        xform_pk = self.xform.pk
        metadata_pk = self.metadata.pk
        manifest_xml = (
            '<?xml version="1.0" encoding="utf-8"?><manifest xmlns="'
            'http://openrosa.org/xforms/xformsManifest">'
            f"<mediaFile><filename>screenshot.png</filename><hash>{hash}</hash>"
            f"<downloadUrl>http://testserver/bob/xformsMedia/{xform_pk}/{metadata_pk}.png"
            "</downloadUrl></mediaFile></manifest>"
        )
        content = "".join(
            [i.decode("utf-8").strip() for i in response.streaming_content]
        )
        self.assertEqual(content, manifest_xml)
        self.assertTrue(response.has_header("X-OpenRosa-Version"))
        self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")
        # Cache is set
        self.assertEqual(
            safe_cache_get_for_base_url(
                f"{XFORM_MANIFEST_CACHE}{self.xform.pk}", "http://testserver/"
            ),
            manifest_xml,
        )

    def test_retrieve_xform_manifest_cache(self):
        """Manifest cache is used if not empty"""
        self._load_metadata(self.xform)
        self.view = XFormListViewSet.as_view({"get": "manifest", "head": "manifest"})
        safe_cache_set_for_base_url(
            f"{XFORM_MANIFEST_CACHE}{self.xform.pk}",
            "http://testserver/",
            "<manifest>Test</manifest>",
            XFORM_MANIFEST_CACHE_TTL,
        )
        request = self.factory.head("/")
        response = self.view(request, pk=self.xform.pk)
        auth = DigestAuth("bob", "bobbob")
        request = self.factory.get("/")
        request.META.update(auth(request.META, response))
        response = self.view(request, pk=self.xform.pk)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.render().content.decode("utf-8"), "<manifest>Test</manifest>"
        )
        self.assertTrue(response.has_header("X-OpenRosa-Version"))
        self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def _get_manifest(self, host):
        request = self.factory.get("/", HTTP_HOST=host, **self.extra)
        response = self.view(request, pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)
        if response.streaming:
            content = b"".join(response.streaming_content)
        else:
            content = response.render().content
        return response, content.decode("utf-8")

    def _clear_manifest_cache(self):
        cache_key = f"{XFORM_MANIFEST_CACHE}{self.xform.pk}"
        cache.delete_many([cache_key, f"{cache_key}_lock"])
        return cache_key

    @override_settings(ALLOWED_HOSTS=TEST_HOSTS)
    def test_retrieve_xform_manifest_cache_is_per_host(self):
        """A manifest cached for one host is not served to another"""
        self._load_metadata(self.xform)
        self.view = XFormListViewSet.as_view({"get": "manifest"})
        cache_key = self._clear_manifest_cache()

        for host in ("first.example.com", "second.example.com"):
            response, manifest = self._get_manifest(host)
            self.assertTrue(response.streaming)
            self.assertIn(
                f"<downloadUrl>http://{host}/bob/xformsMedia/{self.xform.pk}/",
                manifest,
            )
            self.assertEqual(
                safe_cache_get_for_base_url(cache_key, f"http://{host}/"), manifest
            )

        response, manifest = self._get_manifest("first.example.com")
        self.assertFalse(response.streaming)
        self.assertIn(
            f"<downloadUrl>http://first.example.com/bob/xformsMedia/{self.xform.pk}/",
            manifest,
        )

    def test_retrieve_xform_manifest_is_cached_once_per_stream(self):
        """A streamed manifest is written to the cache once, when complete"""
        self._load_metadata(self.xform)
        self.view = XFormListViewSet.as_view({"get": "manifest"})
        cache_key = self._clear_manifest_cache()

        with patch.object(cache, "set", wraps=cache.set) as mock_cache_set:
            response, manifest = self._get_manifest("testserver")

        self.assertTrue(response.streaming)
        self.assertEqual(
            [c.args[0] for c in mock_cache_set.call_args_list].count(cache_key), 1
        )
        self.assertEqual(
            safe_cache_get_for_base_url(cache_key, "http://testserver/"), manifest
        )

    def test_retrieve_xform_manifest_w_token_auth(self):
        self._load_metadata(self.xform)
        self.view = XFormListViewSet.as_view({"get": "manifest"})
        request = self.factory.get("/", **self.extra)
        response = self.view(request, pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)

        manifest_xml = """<?xml version="1.0" encoding="utf-8"?><manifest xmlns="http://openrosa.org/xforms/xformsManifest"><mediaFile><filename>screenshot.png</filename><hash>%(hash)s</hash><downloadUrl>http://testserver/bob/xformsMedia/%(xform)s/%(pk)s.png</downloadUrl></mediaFile></manifest>"""  # noqa
        data = {
            "hash": self.metadata.hash,
            "pk": self.metadata.pk,
            "xform": self.xform.pk,
        }
        content = "".join(
            [i.decode("utf-8").strip() for i in response.streaming_content]
        )
        self.assertEqual(content, manifest_xml % data)
        self.assertTrue(response.has_header("X-OpenRosa-Version"))
        self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def test_retrieve_xform_manifest_media_url_with_dot_in_query(self):
        """Media download URL takes the extension from the URL path."""
        media = MetaData.objects.create(
            content_object=self.xform,
            data_type="media",
            data_value="https://example.com/plants.csv?v=1.184/",
        )
        self.view = XFormListViewSet.as_view({"get": "manifest"})
        request = self.factory.get("/", **self.extra)
        response = self.view(request, pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)
        content = "".join(
            [i.decode("utf-8").strip() for i in response.streaming_content]
        )
        self.assertIn(
            f"<downloadUrl>http://testserver/bob/xformsMedia/{self.xform.pk}"
            f"/{media.pk}.csv?",
            content,
        )

    def test_retrieve_xform_manifest_media_file_name_with_spaces(self):
        """Media download URL keeps the extension of a file name with spaces."""
        media = MetaData.objects.create(
            content_object=self.xform,
            data_type="media",
            data_value="Site photo 1.png",
            data_file=SimpleUploadedFile(
                "Site photo 1.png", b"image", content_type="image/png"
            ),
        )
        self.view = XFormListViewSet.as_view({"get": "manifest"})
        request = self.factory.get("/", **self.extra)
        response = self.view(request, pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)
        content = "".join(
            [i.decode("utf-8").strip() for i in response.streaming_content]
        )
        self.assertIn(
            f"<downloadUrl>http://testserver/bob/xformsMedia/{self.xform.pk}"
            f"/{media.pk}.png</downloadUrl>",
            content,
        )

    def test_retrieve_xform_manifest_anonymous_user(self):
        self._load_metadata(self.xform)
        self.view = XFormListViewSet.as_view({"get": "manifest"})
        request = self.factory.get("/")
        response = self.view(request, pk=self.xform.pk)
        self.assertEqual(response.status_code, 401)
        response = self.view(request, pk=self.xform.pk, username=self.user.username)
        self.assertEqual(response.status_code, 200)

        manifest_xml = """<?xml version="1.0" encoding="utf-8"?><manifest xmlns="http://openrosa.org/xforms/xformsManifest"><mediaFile><filename>screenshot.png</filename><hash>%(hash)s</hash><downloadUrl>http://testserver/bob/xformsMedia/%(xform)s/%(pk)s.png</downloadUrl></mediaFile></manifest>"""  # noqa
        data = {
            "hash": self.metadata.hash,
            "pk": self.metadata.pk,
            "xform": self.xform.pk,
        }
        content = "".join(
            [i.decode("utf-8").strip() for i in response.streaming_content]
        )
        self.assertEqual(content, manifest_xml % data)
        self.assertTrue(response.has_header("X-OpenRosa-Version"))
        self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
        self.assertTrue(response.has_header("Date"))
        self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    def test_retrieve_xform_manifest_anonymous_user_require_auth(self):
        self.user.profile.require_auth = True
        self.user.profile.save()
        self._load_metadata(self.xform)
        self.view = XFormListViewSet.as_view({"get": "manifest"})
        request = self.factory.get("/")
        response = self.view(request, pk=self.xform.pk)
        self.assertEqual(response.status_code, 401)
        response = self.view(request, pk=self.xform.pk, username=self.user.username)
        self.assertEqual(response.status_code, 401)

    def test_retrieve_xform_media(self):
        self._load_metadata(self.xform)
        self.view = XFormListViewSet.as_view({"get": "media", "head": "media"})
        request = self.factory.head("/")
        response = self.view(
            request, pk=self.xform.pk, metadata=self.metadata.pk, format="png"
        )
        auth = DigestAuth("bob", "bobbob")
        request = self.factory.get("/")
        request.META.update(auth(request.META, response))
        response = self.view(
            request, pk=self.xform.pk, metadata=self.metadata.pk, format="png"
        )
        self.assertEqual(response.status_code, 200)

    def test_retrieve_xform_media_w_token_auth(self):
        self._load_metadata(self.xform)
        self.view = XFormListViewSet.as_view({"get": "media", "head": "media"})
        request = self.factory.get("/", **self.extra)
        response = self.view(
            request, pk=self.xform.pk, metadata=self.metadata.pk, format="png"
        )
        self.assertEqual(response.status_code, 200)

    def test_retrieve_form_csv_with_gzip_negotiation(self):
        """Stream gzip locally when requested while preserving the CSV manifest."""
        content = b"name\nAlice\n"
        with self.captureOnCommitCallbacks(execute=True):
            MetaData.media_upload(
                self.xform, SimpleUploadedFile("people.csv", content, "text/csv")
            )
        metadata = MetaData.objects.get(
            object_id=self.xform.pk, data_value="people.csv"
        )
        storage = metadata.data_file.storage
        companion = f"{metadata.data_file.name}.gz"
        self.assertFalse(storage.exists(companion))
        self.assertEqual(metadata.file_hash, f"md5:{md5(content).hexdigest()}")
        manifest = XFormListViewSet.as_view({"get": "manifest"})
        manifest_response = manifest(
            self.factory.get("/", **self.extra), pk=self.xform.pk
        )
        manifest_body = b"".join(manifest_response.streaming_content)
        self.assertIn(b"<filename>people.csv</filename>", manifest_body)
        self.assertIn(f"<hash>{metadata.file_hash}</hash>".encode(), manifest_body)
        self.assertNotIn(b".csv.gz", manifest_body)
        view = XFormListViewSet.as_view({"get": "media", "head": "media"})

        for method, headers, compressed in (
            ("get", {"HTTP_ACCEPT_ENCODING": "gzip"}, True),
            ("get", {"HTTP_ACCEPT_ENCODING": "*;q=1"}, True),
            ("get", {"HTTP_ACCEPT_ENCODING": "gzip;q=0, *;q=1"}, False),
            ("get", {"HTTP_ACCEPT_ENCODING": "gzip", "HTTP_RANGE": "bytes=0-2"}, False),
            ("head", {"HTTP_ACCEPT_ENCODING": "gzip"}, False),
        ):
            with self.subTest(method=method, headers=headers):
                request = getattr(self.factory, method)("/", **headers, **self.extra)
                response = view(
                    request, pk=self.xform.pk, metadata=metadata.pk, format="csv"
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response["Content-Type"], "text/csv")
                self.assertIn("Accept-Encoding", response["Vary"])
                self.assertIn("Range", response["Vary"])
                body = b"".join(response.streaming_content) if method == "get" else None
                with patch("django.core.signals.request_finished.send"):
                    response.close()
                if compressed:
                    self.assertEqual(response["Content-Encoding"], "gzip")
                    self.assertNotIn("Content-Length", response)
                    body = gzip.decompress(body)
                else:
                    self.assertNotIn("Content-Encoding", response)
                    self.assertEqual(response["Content-Length"], str(len(content)))
                if method == "get":
                    self.assertEqual(body, content)
        self.assertFalse(storage.exists(companion))

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        }
    )
    def test_form_csv_gzip_companion_for_remote_storage(self):
        """Queue cloud compression and serve the CSV while the copy is pending."""
        content = b"name\nAlice\n"
        with patch.object(store_form_csv_gzip_async, "delay") as enqueue:
            with self.captureOnCommitCallbacks(execute=True):
                with transaction.atomic():
                    MetaData.media_upload(
                        self.xform,
                        SimpleUploadedFile("people.csv", content, "text/csv"),
                    )
                    enqueue.assert_not_called()
            enqueue.assert_called_once()
        metadata = MetaData.objects.get(
            object_id=self.xform.pk, data_value="people.csv"
        )
        storage = metadata.data_file.storage
        companion = f"{metadata.data_file.name}.gz"
        view = XFormListViewSet.as_view({"get": "media"})

        def verify_original():
            request = self.factory.get("/", HTTP_ACCEPT_ENCODING="gzip", **self.extra)
            response = view(
                request, pk=self.xform.pk, metadata=metadata.pk, format="csv"
            )
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("Content-Encoding", response)
            self.assertEqual(response["Content-Length"], str(len(content)))
            self.assertEqual(b"".join(response.streaming_content), content)
            with patch("django.core.signals.request_finished.send"):
                response.close()

        self.assertFalse(storage.exists(companion))
        verify_original()
        args = (metadata.pk, metadata.data_file.name, "default")
        self.assertEqual(enqueue.call_args.args, args)
        with patch.object(
            storage, "open", side_effect=[OSError(), storage.open(args[1])]
        ):
            store_form_csv_gzip_async.apply(args=args, throw=False).get()
        with patch.object(storage, "open") as open_file:
            store_form_csv_gzip_async(*args)
            open_file.assert_not_called()
        with storage.open(companion, "rb") as compressed:
            self.assertEqual(gzip.decompress(compressed.read()), content)

        with patch(
            "onadata.apps.api.tools.get_storages_media_download_url",
            return_value="https://storage.example/companion",
        ) as sign:
            request = self.factory.get("/", HTTP_ACCEPT_ENCODING="gzip", **self.extra)
            response = view(
                request, pk=self.xform.pk, metadata=metadata.pk, format="csv"
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(sign.call_args.args[0], companion)
        self.assertNotIn("Content-Encoding", response)

        exists = storage.exists

        def missing_companion(path):
            if path == companion:
                raise OSError("Storage could not find the gzip copy")
            return exists(path)

        with patch.object(storage, "exists", side_effect=missing_companion):
            with self.assertLogs("onadata.apps.api.tools", level="ERROR"):
                verify_original()

        original_path = metadata.data_file.name
        with patch("onadata.apps.api.tools.get_storages_media_download_url") as sign:
            sign.return_value = None
            with patch.object(storage, "open", wraps=storage.open) as open_file:
                verify_original()
                self.assertEqual(open_file.call_args.args[0], original_path)
                self.assertEqual(open_file.call_count, 1)

        def replace_csv():
            MetaData.media_upload(
                self.xform, SimpleUploadedFile("people.csv", b"name\nBob\n", "text/csv")
            )

        with patch.object(store_form_csv_gzip_async, "delay") as enqueue:
            with self.captureOnCommitCallbacks(execute=True), transaction.atomic():
                replace_csv()
                transaction.set_rollback(True)
            enqueue.assert_not_called()
        self.assertFalse(FormMediaGzipCleanup.objects.exists())
        self.assertTrue(storage.exists(companion))

        def replace_during_signing(*_args, **_kwargs):
            with self.captureOnCommitCallbacks(execute=True):
                replace_csv()
            return "https://storage.example/stale"

        with patch(
            "onadata.apps.api.tools.get_storages_media_download_url",
            side_effect=replace_during_signing,
        ):
            verify_original()

        metadata.refresh_from_db()
        with patch.object(storage, "open") as open_file:
            store_form_csv_gzip_async(*args)
            open_file.assert_not_called()
        self.assertTrue(storage.exists(companion))
        job = FormMediaGzipCleanup.objects.get(original_path=original_path)
        self.assertIsNotNone(job.date_created)
        self.assertIsNone(job.delete_after)
        now = timezone.now()
        clock = "onadata.apps.main.tasks.timezone.now"
        with patch(clock, return_value=now):
            delete_superseded_form_media_gzip_async()
        job.refresh_from_db()
        self.assertEqual(job.delete_after, now + timedelta(hours=1))
        with patch(clock, return_value=job.delete_after - timedelta(seconds=1)):
            delete_superseded_form_media_gzip_async()
        self.assertTrue(storage.exists(companion))
        with patch(clock, return_value=job.delete_after):
            with patch.object(
                storage, "delete", side_effect=OSError("Storage unavailable")
            ):
                with self.assertLogs("onadata.apps.main.tasks", level="ERROR"):
                    delete_superseded_form_media_gzip_async()
            self.assertTrue(FormMediaGzipCleanup.objects.filter(pk=job.pk).exists())
            delete_superseded_form_media_gzip_async()
        self.assertFalse(storage.exists(companion))
        self.assertFalse(FormMediaGzipCleanup.objects.filter(pk=job.pk).exists())

        companion = f"{metadata.data_file.name}.gz"
        self.assertTrue(storage.exists(companion))
        with self.captureOnCommitCallbacks(execute=True):
            metadata.delete()
        self.assertFalse(storage.exists(companion))

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        }
    )
    def test_supersede_csv_while_saving_gzip_copy(self):
        """Queue cleanup when a replacement commits during compression."""
        storage = storages["default"]
        save = storage.save
        superseded = []

        def save_and_replace(name, content, **kwargs):
            saved = save(name, content, **kwargs)
            if saved.endswith(".gz") and not superseded:
                superseded.append(saved)
                MetaData.media_upload(
                    self.xform,
                    SimpleUploadedFile("people.csv", b"name\nBob\n", "text/csv"),
                )
            return saved

        with patch.object(storage, "save", side_effect=save_and_replace):
            with self.captureOnCommitCallbacks(execute=True):
                MetaData.media_upload(
                    self.xform,
                    SimpleUploadedFile("people.csv", b"name\nAlice\n", "text/csv"),
                )

        self.assertEqual(
            FormMediaGzipCleanup.objects.get().original_path + ".gz",
            superseded[0],
        )
        self.assertTrue(storage.exists(superseded[0]))

    @override_settings(
        STORAGES={
            "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        }
    )
    def test_gzip_cleanup_queries_and_referenced_csv(self):
        """Skip unrelated saves and check references together before cleanup."""
        metadata = MetaData.objects.create(
            data_type="public_link", data_value="True", content_object=self.xform
        )
        with CaptureQueriesContext(connection) as queries:
            metadata.save()
        self.assertFalse(any("FOR UPDATE" in query["sql"] for query in queries))

        MetaData.media_upload(
            self.xform,
            SimpleUploadedFile("people.csv", b"name\nAlice\n", "text/csv"),
        )
        csv = MetaData.objects.get(object_id=self.xform.pk, data_value="people.csv")
        jobs = FormMediaGzipCleanup.objects
        jobs.create(original_path=csv.data_file.name)
        jobs.create(original_path="old.csv")

        with CaptureQueriesContext(connection) as queries:
            delete_superseded_form_media_gzip_async()
        self.assertEqual(
            sum('UPDATE "main_formmediagzipcleanup"' in q["sql"] for q in queries), 1
        )
        jobs.update(delete_after=timezone.now())
        with (
            CaptureQueriesContext(connection) as queries,
            patch.object(csv.data_file.storage, "delete") as delete,
        ):
            delete_superseded_form_media_gzip_async()
        self.assertEqual(
            sum('"main_metadata"."data_file" IN' in q["sql"] for q in queries), 1
        )
        delete.assert_called_once_with("old.csv.gz")
        self.assertFalse(jobs.exists())

    def test_s3_gzip_upload_sets_encoding_explicitly(self):
        """Set CSV and gzip headers on S3 without double compression."""
        data = gzip.compress(b"name\nAlice\n")
        name = "form-media/people.csv.gz"
        s3_parameters = {
            "ContentType": "application/octet-stream",
            "CacheControl": "private",
        }
        s3 = S3Storage(
            object_parameters=s3_parameters, gzip=True, gzip_content_types=("text/csv",)
        )
        bucket = Mock()
        upload = bucket.Object.return_value.upload_fileobj
        with patch.object(S3Storage, "bucket", bucket):
            _save_gzip_companion(s3, name, ContentFile(data))
        self.assertEqual(upload.call_args.args[0].read(), data)
        self.assertEqual(
            upload.call_args.kwargs["ExtraArgs"],
            {
                "ContentType": "text/csv",
                "ContentEncoding": "gzip",
                "CacheControl": "private",
            },
        )
        self.assertEqual(s3.object_parameters, s3_parameters)

    @skipIf(AzureStorage is None, "Azure storage SDK is unavailable")
    def test_azure_gzip_upload_sets_encoding_explicitly(self):
        """Set CSV and gzip headers on Azure while preserving other metadata."""
        data = gzip.compress(b"name\nAlice\n")
        name = "form-media/people.csv.gz"
        azure_parameters = {"content_encoding": None, "cache_control": "private"}
        azure = AzureStorage(object_parameters=azure_parameters)
        client = Mock()
        client.get_blob_client.return_value.exists.return_value = False
        with patch.object(AzureStorage, "client", client):
            _save_gzip_companion(azure, name, ContentFile(data))
        self.assertEqual(client.upload_blob.call_args.args[1].read(), data)
        headers = client.upload_blob.call_args.kwargs["content_settings"]
        self.assertEqual(headers.content_type, "text/csv")
        self.assertEqual(headers.content_encoding, "gzip")
        self.assertEqual(headers.cache_control, "private")
        self.assertEqual(azure.object_parameters, azure_parameters)

    def test_retrieve_xform_media_anonymous_user(self):
        self._load_metadata(self.xform)
        self.view = XFormListViewSet.as_view({"get": "media"})
        request = self.factory.get("/")
        response = self.view(
            request, pk=self.xform.pk, metadata=self.metadata.pk, format="png"
        )
        self.assertEqual(response.status_code, 401)

        response = self.view(
            request,
            pk=self.xform.pk,
            username=self.user.username,
            metadata=self.metadata.pk,
            format="png",
        )
        self.assertEqual(response.status_code, 200)

    def test_retrieve_xform_media_anonymous_user_require_auth(self):
        self.user.profile.require_auth = True
        self.user.profile.save()
        self._load_metadata(self.xform)
        self.view = XFormListViewSet.as_view({"get": "media"})
        request = self.factory.get("/")
        response = self.view(
            request, pk=self.xform.pk, metadata=self.metadata.pk, format="png"
        )
        self.assertEqual(response.status_code, 401)

    def test_retrieve_xform_manifest_lists_media_file_name_with_spaces(self):
        """Uploaded media file keeps its name when the name has spaces."""
        MetaData.objects.create(
            content_object=self.xform,
            data_type="media",
            data_value="Site photo 1.png",
            data_file=SimpleUploadedFile(
                "Site photo 1.png", b"image", content_type="image/png"
            ),
        )
        self.view = XFormListViewSet.as_view({"get": "manifest"})
        request = self.factory.get("/", **self.extra)
        response = self.view(request, pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)
        content = "".join(
            [i.decode("utf-8").strip() for i in response.streaming_content]
        )
        self.assertIn("<filename>Site photo 1.png</filename>", content)

    def test_retrieve_xform_manifest_linked_dataset_without_file_value(self):
        """Linked dataset stored with no file value is listed as a dataset."""
        media = MetaData.objects.create(
            content_object=self.xform,
            data_type="media",
            data_value=f"xform {self.xform.pk} transportation",
        )
        MetaData.objects.filter(pk=media.pk).update(data_file=None)
        self._make_submissions()
        self.xform.refresh_from_db()
        self.view = XFormListViewSet.as_view({"get": "manifest"})
        request = self.factory.get("/", **self.extra)
        response = self.view(request, pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)
        content = "".join(
            [i.decode("utf-8").strip() for i in response.streaming_content]
        )
        self.assertIn("<filename>transportation.csv</filename>", content)
        last_modified = self.xform.time_of_last_submission_update().isoformat()
        expected_hash = md5(f"v2-{last_modified}".encode("utf-8")).hexdigest()
        self.assertIn(f"<hash>md5:{expected_hash}</hash>", content)

    def test_retrieve_xform_media_linked_xform(self):
        data_type = "media"
        data_value = "xform {} transportation".format(self.xform.pk)
        self._add_form_metadata(self.xform, data_type, data_value)
        self._make_submissions()
        self.xform.refresh_from_db()

        self.view = XFormListViewSet.as_view({"get": "manifest", "head": "manifest"})
        request = self.factory.head("/")
        response = self.view(request, pk=self.xform.pk)
        auth = DigestAuth("bob", "bobbob")
        request = self.factory.get("/")
        request.META.update(auth(request.META, response))
        response = self.view(request, pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)

        manifest_xml = """<?xml version="1.0" encoding="utf-8"?><manifest xmlns="http://openrosa.org/xforms/xformsManifest"><mediaFile><filename>{}</filename><hash>{}</hash><downloadUrl>{}</downloadUrl></mediaFile></manifest>"""  # noqa
        expected_downloadUrl = f"http://testserver/bob/xformsMedia/{self.xform.pk}/{self.metadata.pk}.csv?group_delimiter=.&amp;repeat_index_tags=_,_"  # noqa
        last_modified = self.xform.time_of_last_submission_update().isoformat()
        expected_hash = md5(f"v2-{last_modified}".encode("utf-8")).hexdigest()
        expected_content = manifest_xml.format(
            "transportation.csv", f"md5:{expected_hash}", expected_downloadUrl
        )
        content = "".join(
            [i.decode("utf-8").strip() for i in response.streaming_content]
        )
        self.assertEqual(content, expected_content)

        self.view = XFormListViewSet.as_view({"get": "media", "head": "media"})
        request = self.factory.get("/")
        response = self.view(
            request, pk=self.xform.pk, metadata=self.metadata.pk, format="csv"
        )
        self.assertEqual(response.status_code, 401)

        request = self.factory.head("/")
        response = self.view(
            request, pk=self.xform.pk, metadata=self.metadata.pk, format="csv"
        )
        auth = DigestAuth("bob", "bobbob")
        request = self.factory.get("/")
        request.META.update(auth(request.META, response))
        response = self.view(
            request, pk=self.xform.pk, metadata=self.metadata.pk, format="csv"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Disposition"],
            "attachment; filename=\"download.csv\"; filename*=UTF-8''transportation.csv",
        )

    def test_retrieve_xform_media_linked_xform_delimiters(self):
        """Appropriate delimiters for group and repeat CSV headers are applied."""
        xls_path = os.path.join(
            settings.PROJECT_ROOT,
            "apps",
            "main",
            "tests",
            "fixtures",
            "transportation",
            "transportation_1.xlsx",
        )
        self._publish_xls_file_and_set_xform(xls_path)
        self._add_form_metadata(
            self.xform, "media", f"xform {self.xform.pk} transportation"
        )
        xml_submission_file_path = os.path.join(
            settings.PROJECT_ROOT,
            "apps",
            "main",
            "tests",
            "fixtures",
            "transportation",
            "transportation_w_nested_repeat_groups.xml",
        )
        self._make_submission(xml_submission_file_path)
        self.view = XFormListViewSet.as_view({"get": "media", "head": "media"})
        request = self.factory.get("/")
        response = self.view(
            request, pk=self.xform.pk, metadata=self.metadata.pk, format="csv"
        )
        self.assertEqual(response.status_code, 401)

        request = self.factory.head("/")
        response = self.view(
            request, pk=self.xform.pk, metadata=self.metadata.pk, format="csv"
        )
        auth = DigestAuth("bob", "bobbob")
        request = self.factory.get(
            "/",
            data={
                "group_delimiter": ".",
                "repeat_index_tags": "_,_",
            },
        )
        request.META.update(auth(request.META, response))
        response = self.view(
            request, pk=self.xform.pk, metadata=self.metadata.pk, format="csv"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Disposition"],
            "attachment; filename=\"download.csv\"; filename*=UTF-8''transportation.csv",
        )
        content = "".join([i.decode("utf-8") for i in response.streaming_content])
        first_line = content.split("\n")[0]
        expected_headers = (
            "hospital.name,"
            "hospital.hiv_medication.food.cake,"
            "hospital.hiv_medication.food.cheese,"
            "hospital.hiv_medication.food.ham,"
            "hospital.hiv_medication.food.vegetables,"
            "hospital.hiv_medication.have_hiv_medication,"
            "hospital.hiv_medication.person_repeat_1_.person.first_name,"
            "hospital.hiv_medication.person_repeat_1_.person.last_name,"
            "hospital.hiv_medication.person_repeat_1_.person.age,"
            "hospital.hiv_medication.person_repeat_2_.person.first_name,"
            "hospital.hiv_medication.person_repeat_2_.person.last_name,"
            "hospital.hiv_medication.person_repeat_2_.person.age,"
            "meta.instanceID,_id,_uuid,_submission_time,_date_modified,_tags,"
            "_notes,_version,_duration,_submitted_by,_last_edited_by,_total_media,"
            "_media_count,_media_all_received"
        )
        self.assertEqual(first_line, expected_headers)

    def test_retrieve_xform_media_linked_xform_no_permission(self):
        """Linked dataset is named when user lacks access to the linked form"""
        linked_xform = self.xform
        self._project_create({"name": "Linking project"})
        self._publish_xls_form_to_project(
            xlsform_path=os.path.join(
                settings.PROJECT_ROOT,
                "apps",
                "main",
                "tests",
                "fixtures",
                "transportation",
                "transportation_1.xlsx",
            )
        )
        self._add_form_metadata(
            self.xform, "media", f"xform {linked_xform.pk} transportation"
        )
        self._create_user_profile(
            {
                "username": "alice",
                "email": "alice@localhost.com",
                "password1": "alice",
                "password2": "alice",
            }
        )
        ShareProject(self.project, "alice", "readonly").save()
        client = DigestClient()
        client.set_authorization("alice", "alice", "Digest")

        response = client.get(
            f"/bob/xformsMedia/{self.xform.pk}/{self.metadata.pk}.csv"
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.json(),
            {
                "details": "You don't have permission to access the linked "
                'dataset "transportation".'
            },
        )

    def test_retrieve_xform_media_entity_list_dataset(self):
        """EntityList dataset is returned"""
        # Publish registration form and create "trees" Entitylist dataset
        self._publish_registration_form(self.user)
        entity_list = EntityList.objects.get(name="trees")
        metadata = MetaData.objects.create(
            content_object=self.xform,
            data_type="media",
            data_value=f"entity_list {entity_list.pk} {entity_list.name}",
        )
        self.view = XFormListViewSet.as_view({"get": "media", "head": "media"})
        request = self.factory.get("/")
        response = self.view(
            request, pk=self.xform.pk, metadata=metadata.pk, format="csv"
        )
        self.assertEqual(response.status_code, 401)

        request = self.factory.head("/")
        response = self.view(
            request, pk=self.xform.pk, metadata=metadata.pk, format="csv"
        )
        auth = DigestAuth("bob", "bobbob")
        request = self.factory.get("/")
        request.META.update(auth(request.META, response))
        response = self.view(
            request, pk=self.xform.pk, metadata=metadata.pk, format="csv"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Disposition"],
            "attachment; filename=\"download.csv\"; filename*=UTF-8''trees.csv",
        )

    def test_retrieve_xform_manifest_linked_form(self):
        # for linked forms check if manifest media download url for csv
        # has a group_delimiter param
        data_type = "media"
        data_value = "xform {} transportation".format(self.xform.pk)
        self._add_form_metadata(self.xform, data_type, data_value)

        self.view = XFormListViewSet.as_view({"get": "manifest", "head": "manifest"})

        # sign in bob
        request = self.factory.head("/")
        auth_response = self.view(request, pk=self.xform.pk)
        username = "bob"
        password = "bobbob"

        auth = DigestAuth(username, password)

        # set up bob's request
        request = self.factory.get("/xformsManifest")
        request.META.update(auth(request.META, auth_response))

        # make request
        response = self.view(request, pk=self.xform.pk)

        # test
        manifest_xml = """<?xml version="1.0" encoding="utf-8"?><manifest xmlns="http://openrosa.org/xforms/xformsManifest"><mediaFile><filename>{}</filename><hash>{}</hash><downloadUrl>{}</downloadUrl></mediaFile></manifest>"""  # noqa
        expected_downloadUrl = f"http://testserver/bob/xformsMedia/{self.xform.pk}/{self.metadata.pk}.csv?group_delimiter=.&amp;repeat_index_tags=_,_"  # noqa
        expected_content = manifest_xml.format(
            "transportation.csv", "md5:", expected_downloadUrl
        )
        content = "".join(
            [i.decode("utf-8").strip() for i in response.streaming_content]
        )
        self.assertEqual(content, expected_content)

        url = "/bob/xformsMedia/{}/{}.csv?group_delimiter=.".format(
            self.xform.pk, self.metadata.pk
        )

        client = DigestClient()
        client.set_authorization(username, password, "Digest")
        response = client.get(url)
        self.assertEqual(response.status_code, 200)

        # test same conditions for a user who is not form owner
        username = "alice"
        password = "alice"
        client = DigestClient()
        alice_data = {
            "username": "alice",
            "email": "alice@localhost.com",
            "password1": username,
            "password2": password,
        }
        self._create_user_profile(alice_data)

        client.set_authorization(username, password, "Digest")
        response = client.get(url)

        self.assertEqual(response.status_code, 403)

        data = {
            "project": self.xform.project,
            "username": "alice",
            "role": "dataentry",
        }

        share_project = ShareProject(**data)
        share_project.save()

        client = DigestClient()
        client.set_authorization(username, password, "Digest")
        response = client.get(url)
        self.assertEqual(response.status_code, 200)

        # update meta perms
        metadata = self.xform.metadata_set.get(data_type="xform_meta_perms")
        data_value = "dataentry-only|dataentry-only|readonly-no-download"
        serializer = MetaDataSerializer(
            metadata,
            data={
                "data_value": data_value,
                "data_type": "xform_meta_perms",
                "xform": self.xform.id,
            },
        )

        if serializer.is_valid():
            serializer.save()

        client = DigestClient()
        client.set_authorization(username, password, "Digest")
        response = client.get(url)
        self.assertEqual(response.status_code, 403)

        client = DigestClient()
        client.set_authorization(username, "wrong password", "Digest")
        response = client.get(url)
        self.assertEqual(response.status_code, 401)

    def test_xform_3gp_media_type(self):
        for fmt in ["png", "jpg", "mp3", "3gp", "wav"]:
            url = reverse(
                "xform-media",
                kwargs={"username": "bob", "pk": 1, "metadata": "1234", "format": fmt},
            )

            self.assertEqual(url, "/bob/xformsMedia/1/1234.{}".format(fmt))

    def test_get_xform_anonymous_user_xform_require_auth(self):
        self.view = XFormListViewSet.as_view({"get": "retrieve", "head": "retrieve"})
        request = self.factory.head("/")
        response = self.view(request, username="bob", pk=self.xform.pk)
        # no authentication prompted
        self.assertEqual(response.status_code, 200)

        self.assertFalse(self.xform.require_auth)
        self.assertFalse(self.user.profile.require_auth)

        self.xform.require_auth = True
        self.xform.save()

        request = self.factory.head("/")
        response = self.view(request, username="bob", pk=self.xform.pk)
        # authentication prompted
        self.assertEqual(response.status_code, 401)

        auth = DigestAuth("bob", "bobbob")
        request = self.factory.get("/")
        request.META.update(auth(request.META, response))
        response = self.view(request, username="bob", pk=self.xform.pk)
        # success with authentication
        self.assertEqual(response.status_code, 200)

    def test_manifest_url_tag_is_not_present_when_no_media(self):
        """
        Test that content does not contain a manifest url
        only when the form has no media
        """
        request = self.factory.get("/")
        view = XFormListViewSet.as_view({"get": "list"})
        response = view(request, username="bob", pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)
        content = response.render().content.decode("utf-8")
        manifest_url = "<manifestUrl></manifestUrl>"
        self.assertNotIn(manifest_url, content)

        # Add media and test that manifest url exists
        data_type = "media"
        data_value = "xform {} transportation".format(self.xform.pk)
        self._add_form_metadata(self.xform, data_type, data_value)
        response = view(request, username="bob", pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)
        content = response.render().content.decode("utf-8")
        manifest_url = (
            "<manifestUrl>http://testserver/%s/xformsManifest/%s</manifestUrl>"
        ) % (self.user.username, self.xform.id)
        self.assertTrue(manifest_url in content)

    def test_form_list_case_insensitivity(self):
        """
        Test that the <username>/formList endpoint utilizes the username in a
        case insensitive manner
        """
        request = self.factory.get(f"/{self.user.username}/formList", **self.extra)
        response = self.view(request, username=self.user.username)
        self.assertEqual(response.status_code, 200)

        request = self.factory.get(f"/{self.user.username.capitalize()}", **self.extra)
        response_2 = self.view(request, username=self.user.username.capitalize())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, response_2.data)

        request = self.factory.get(f"/{self.user.username.swapcase()}", **self.extra)
        response_3 = self.view(request, username=self.user.username.capitalize())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, response_3.data)

    def test_retrieve_form_using_pk(self):
        """
        Test formList endpoint utilizing primary key is able to retrieve
        a form properly
        """
        # Bob submit forms
        xls_path = os.path.join(
            settings.PROJECT_ROOT, "apps", "main", "tests", "fixtures", "tutorial.xlsx"
        )
        self._publish_xls_form_to_project(xlsform_path=xls_path)

        xls_file_path = os.path.join(
            settings.PROJECT_ROOT,
            "apps",
            "logger",
            "fixtures",
            "external_choice_form_v1.xlsx",
        )
        self._publish_xls_form_to_project(xlsform_path=xls_file_path)

        # Set require auth to true for form owner
        self.user.profile.require_auth = True
        self.user.profile.save()

        # Ensure that anonymous users do not have access to private forms
        self.xform.shared = False
        self.xform.save()
        request = self.factory.get(f"/enketo/{self.xform.pk}/formList")
        response = self.view(request, xform_pk=self.xform.pk)
        self.assertEqual(response.status_code, 401)

        # Set require auth to false for form owner
        self.user.profile.require_auth = False
        self.user.profile.save()

        # make form public
        self.xform.shared = True
        self.xform.save()

        # Ensure logged in users have access to the form
        alice_data = {
            "username": "alice",
            "email": "alice@localhost.com",
            "password1": "alice",
            "password2": "alice",
        }
        self._create_user_profile(alice_data)

        auth = DigestAuth("alice", "alice")
        request = self.factory.get(f"/enketo/{self.xform.pk}/formList")
        request.META.update(auth(request.META, response))
        response = self.view(request, xform_pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["formID"], self.xform.id_string)

        # Ensure anonymous users have access to public forms
        # when require_auth is False
        request = self.factory.get(f"/enketo/{self.xform.pk}/formList")
        response = self.view(request, xform_pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["formID"], self.xform.id_string)

    def test_retrieve_form_in_forms_formlist_endpoint(self):
        """
        Test formList `/forms` endpoint utilizing primary key is able to retrieve
        a form properly
        """
        # Bob submit forms
        xls_path = os.path.join(
            settings.PROJECT_ROOT, "apps", "main", "tests", "fixtures", "tutorial.xlsx"
        )
        self._publish_xls_form_to_project(xlsform_path=xls_path)

        xls_file_path = os.path.join(
            settings.PROJECT_ROOT,
            "apps",
            "logger",
            "fixtures",
            "external_choice_form_v1.xlsx",
        )
        self._publish_xls_form_to_project(xlsform_path=xls_file_path)

        # Set require auth to true for form owner
        self.user.profile.require_auth = True
        self.user.profile.save()

        # Ensure that anonymous users do not have access to private forms
        self.xform.shared = False
        self.xform.save()
        request = self.factory.get(f"/forms/{self.xform.pk}/formList")
        response = self.view(request, xform_pk=self.xform.pk)
        self.assertEqual(response.status_code, 401)

        # Set require auth to false for form owner
        self.user.profile.require_auth = False
        self.user.profile.save()

        # make form public
        self.xform.shared = True
        self.xform.save()

        # Ensure logged in users have access to the form
        alice_data = {
            "username": "alice",
            "email": "alice@localhost.com",
            "password1": "alice",
            "password2": "alice",
        }
        self._create_user_profile(alice_data)

        auth = DigestAuth("alice", "alice")
        request = self.factory.get(f"/forms/{self.xform.pk}/formList")
        request.META.update(auth(request.META, response))
        response = self.view(request, xform_pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["formID"], self.xform.id_string)

        # Ensure anonymous users have access to public forms
        # when require_auth is False
        request = self.factory.get(f"/forms/{self.xform.pk}/formList")
        response = self.view(request, xform_pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]["formID"], self.xform.id_string)

    def test_retrieve_forms_in_project(self):
        """
        Test formList endpoint utilizing project primary key is able to
        retrieve forms in a project properly
        """
        # Bob submit forms
        xls_path = os.path.join(
            settings.PROJECT_ROOT, "apps", "main", "tests", "fixtures", "tutorial.xlsx"
        )
        self._publish_xls_form_to_project(xlsform_path=xls_path)

        xls_file_path = os.path.join(
            settings.PROJECT_ROOT,
            "apps",
            "logger",
            "fixtures",
            "external_choice_form_v1.xlsx",
        )
        self._publish_xls_form_to_project(xlsform_path=xls_file_path)

        # Set require auth to true for form owner
        self.user.profile.require_auth = True
        self.user.profile.save()

        # Ensure that anonymous users do not have access to private forms
        self.xform.shared = False
        self.xform.save()
        request = self.factory.get(f"/projects/{self.project.pk}/formList")
        response = self.view(request, project_pk=self.project.pk)
        self.assertEqual(response.status_code, 401)

        # Set require auth to false for form owner
        self.user.profile.require_auth = False
        self.user.profile.save()

        # make form public
        self.xform.shared = True
        self.xform.save()
        # check that logged in user (bob) has access to forms
        auth = DigestAuth("bob", "bobbob")
        request = self.factory.get(f"/projects/{self.project.pk}/formList")
        request.META.update(auth(request.META, response))
        response = self.view(request, project_pk=self.project.pk)
        self.assertEqual(response.status_code, 200)
        # check number of forms returned in project are 3
        self.assertEqual(len(response.data), 3)

        # Ensure anonymous users have access to public forms
        # when require_auth is False
        request = self.factory.get(f"/projects/{self.project.pk}/formList")
        response = self.view(request, project_pk=self.project.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 3)

    def test_xform_list_cache_set(self):
        """XForm list cache is set if xform_pk or project_pk kwargs present"""
        # `xform_pk` anonymous user
        request = self.factory.get("/")
        response = self.view(request, xform_pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            safe_cache_get_for_base_url(
                f"{XFORM_LIST_CACHE}{self.xform.pk}-XForm-anon", "http://testserver/"
            ),
            [
                {
                    "formID": "transportation_2011_07_25",
                    "name": "transportation_2011_07_25",
                    "version": "2014111",
                    "hash": self.xform.hash,
                    "descriptionText": "",
                    "downloadUrl": f"http://testserver/bob/forms/{self.xform.pk}/form.xml",
                    "manifestUrl": None,
                }
            ],
        )

        # `xform_pk` authenticated user
        cache.clear()
        request = self.factory.get("/", **self.extra)
        response = self.view(request, xform_pk=self.xform.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            safe_cache_get_for_base_url(
                f"{XFORM_LIST_CACHE}{self.xform.pk}-XForm-owner", "http://testserver/"
            ),
            [
                {
                    "formID": "transportation_2011_07_25",
                    "name": "transportation_2011_07_25",
                    "version": "2014111",
                    "hash": self.xform.hash,
                    "descriptionText": "",
                    "downloadUrl": f"http://testserver/bob/forms/{self.xform.pk}/form.xml",
                    "manifestUrl": None,
                }
            ],
        )

        # `project_pk` anonymous user
        cache.clear()
        request = self.factory.get("/")
        response = self.view(request, project_pk=self.project.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            safe_cache_get_for_base_url(
                f"{XFORM_LIST_CACHE}{self.project.pk}-Project-anon",
                "http://testserver/",
            ),
            [
                {
                    "formID": "transportation_2011_07_25",
                    "name": "transportation_2011_07_25",
                    "version": "2014111",
                    "hash": self.xform.hash,
                    "descriptionText": "",
                    "downloadUrl": f"http://testserver/bob/forms/{self.xform.pk}/form.xml",
                    "manifestUrl": None,
                }
            ],
        )

        # `project_pk` authenticated user
        cache.clear()
        request = self.factory.get("/", **self.extra)
        response = self.view(request, project_pk=self.project.pk)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            safe_cache_get_for_base_url(
                f"{XFORM_LIST_CACHE}{self.project.pk}-Project-owner",
                "http://testserver/",
            ),
            [
                {
                    "formID": "transportation_2011_07_25",
                    "name": "transportation_2011_07_25",
                    "version": "2014111",
                    "hash": self.xform.hash,
                    "descriptionText": "",
                    "downloadUrl": f"http://testserver/bob/forms/{self.xform.pk}/form.xml",
                    "manifestUrl": None,
                }
            ],
        )

    def test_xform_list_cache_hit(self):
        """XForm list results returned from cache if available"""
        safe_cache_set_for_base_url(
            f"{XFORM_LIST_CACHE}{self.xform.pk}-XForm-anon",
            "http://testserver/",
            [
                {
                    "formID": "transportation_2011_07_25",
                    "name": "transportation_2011_07_25",
                    "version": "2014111",
                    "hash": self.xform.hash,
                    "descriptionText": "",
                    "downloadUrl": f"http://testserver/bob/forms/{self.xform.pk}/form.xml",
                    "manifestUrl": None,
                }
            ],
            XFROM_LIST_CACHE_TTL,
        )

        with patch.object(cache, "set") as mock_cache_set:
            request = self.factory.get("/")
            response = self.view(request, xform_pk=self.xform.pk)
            self.assertEqual(response.status_code, 200)
            # Cache set not called because results were returned from cache
            mock_cache_set.assert_not_called()

        path = os.path.join(os.path.dirname(__file__), "..", "fixtures", "formList.xml")

        with open(path, encoding="utf-8") as f:
            form_list_xml = f.read().strip()
            data = {"hash": self.xform.hash, "pk": self.xform.pk}
            content = response.render().content.decode("utf-8")
            self.assertEqual(content, form_list_xml % data)
            self.assertTrue(response.has_header("X-OpenRosa-Version"))
            self.assertTrue(response.has_header("X-OpenRosa-Accept-Content-Length"))
            self.assertTrue(response.has_header("Date"))
            self.assertEqual(response["Content-Type"], "text/xml; charset=utf-8")

    @override_settings(ALLOWED_HOSTS=TEST_HOSTS)
    def test_xform_list_cache_is_per_host(self):
        """A form list cached for one host is not served to another"""
        cache.delete(f"{XFORM_LIST_CACHE}{self.project.pk}-Project-anon")
        for host in ("first.example.com", "second.example.com"):
            request = self.factory.get("/", HTTP_HOST=host)
            response = self.view(request, project_pk=self.project.pk)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(
                response.data[0]["downloadUrl"],
                f"http://{host}/bob/forms/{self.xform.pk}/form.xml",
            )

        with patch.object(cache, "set") as mock_cache_set:
            request = self.factory.get("/", HTTP_HOST="first.example.com")
            response = self.view(request, project_pk=self.project.pk)
            mock_cache_set.assert_not_called()
        self.assertEqual(
            response.data[0]["downloadUrl"],
            f"http://first.example.com/bob/forms/{self.xform.pk}/form.xml",
        )
