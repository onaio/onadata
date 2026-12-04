# -*- coding: utf-8 -*-
"""
TestBase - a TestCase base class.
"""

from __future__ import unicode_literals

import base64
import csv
import hashlib
import json
import os
import re
import socket
import subprocess
import warnings
from hashlib import md5
from io import BytesIO, StringIO
from tempfile import NamedTemporaryFile, TemporaryDirectory

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import InMemoryUploadedFile
from django.test import RequestFactory, TransactionTestCase, override_settings
from django.test.client import Client
from django.utils import timezone
from django.utils.encoding import smart_str

import boto3
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad
from django_digest.test import Client as DigestClient
from django_digest.test import DigestAuth
from pyxform.builder import create_survey_element_from_dict
from rest_framework.test import APIRequestFactory
from six.moves.urllib.error import URLError
from six.moves.urllib.request import urlopen

from onadata.apps.api.models import OrganizationProfile, Team
from onadata.apps.api.viewsets.xform_viewset import XFormViewSet
from onadata.apps.logger.models import (
    Entity,
    EntityList,
    Instance,
    KMSKey,
    MergedXForm,
    SurveyType,
    XForm,
    XFormVersion,
)
from onadata.apps.logger.views import submission
from onadata.apps.logger.xform_instance_parser import clean_and_parse_xml
from onadata.apps.main.models import UserProfile
from onadata.apps.viewer.models import DataDictionary
from onadata.libs.permissions import ROLES, OwnerRole, Role
from onadata.libs.test_utils.pyxform_test_case import PyxformMarkdown
from onadata.libs.utils.common_tools import (
    filename_from_disposition,
    get_response_content,
)
from onadata.libs.utils.user_auth import get_user_default_project

# pylint: disable=invalid-name
User = get_user_model()

warnings.simplefilter("ignore")


# pylint: disable=too-many-instance-attributes
class TestBase(PyxformMarkdown, TransactionTestCase):
    """
    A TransactionTestCase base class for test modules.
    """

    maxDiff = None
    surveys = [
        "transport_2011-07-25_19-05-49",
        "transport_2011-07-25_19-05-36",
        "transport_2011-07-25_19-06-01",
        "transport_2011-07-25_19-06-14",
    ]
    this_directory = os.path.abspath(os.path.dirname(__file__))

    @classmethod
    def _cleanup_test_media(cls):
        if cls._test_media_override is not None:
            cls._test_media_override.disable()
            cls._test_media_override = None
        if cls._test_media_directory is not None:
            cls._test_media_directory.cleanup()
            cls._test_media_directory = None

    @classmethod
    def _pre_setup(cls):
        cls._test_media_directory = None
        cls._test_media_override = None
        shared_media_root = os.path.join(settings.PROJECT_ROOT, "test_media")
        if os.path.normpath(settings.MEDIA_ROOT) == shared_media_root:
            # Parallel test workers have separate database clones but share
            # MEDIA_ROOT. Since the clones reuse primary keys, their files can
            # collide and one worker can delete another worker's files.
            cls._test_media_directory = TemporaryDirectory(prefix="onadata-test-media-")
            cls._test_media_override = override_settings(
                MEDIA_ROOT=f"{cls._test_media_directory.name}{os.sep}"
            )
            cls._test_media_override.enable()

        try:
            super()._pre_setup()
        except Exception:
            cls._cleanup_test_media()
            raise

    def _post_teardown(self):
        try:
            super()._post_teardown()
        finally:
            self.__class__._cleanup_test_media()

    def setUp(self):
        self.maxDiff = None
        self._create_user_and_login()
        self.base_url = "http://testserver"
        self.factory = RequestFactory()

    # pylint: disable=no-self-use
    def _fixture_path(self, *args):
        return os.path.join(os.path.dirname(__file__), "fixtures", *args)

    # pylint: disable=no-self-use
    def _create_user(self, username, password, create_profile=False):
        user, _created = User.objects.get_or_create(username=username)
        user.set_password(password)
        user.save()

        # create user profile and set require_auth to false for tests
        if create_profile:
            profile, _ = UserProfile.objects.get_or_create(user=user)
            profile.require_auth = False
            profile.save()

        return user

    def _create_organization(self, username, name, created_by):
        user = self._create_user(username, "", False)
        organization, _ = OrganizationProfile.objects.get_or_create(
            user=user, defaults={"name": name, "creator": created_by}
        )
        return organization

    # pylint: disable=no-self-use
    def _add_user_to_organization(self, organization, user, role=None):
        members_team, created = Team.objects.get_or_create(
            name=f"{organization.user.username}#members",
            organization=organization.user,
        )

        if created:
            # The organization's own user is a member of it
            organization.user.groups.add(members_team)

        user.groups.add(members_team)

        if role is not None:
            ROLES[role].add(user, organization)

        if role == OwnerRole.name:
            owners_team = Team.objects.get(
                organization=organization.user,
                name=f"{organization.user.username}#{Team.OWNER_TEAM_NAME}",
            )
            user.groups.add(owners_team)

    # pylint: disable=no-self-use
    def _remove_user_from_organization(self, organization, user):
        user.groups.remove(*Team.objects.filter(organization=organization.user))
        Role.remove_obj_permissions(user, organization)

    # pylint: disable=no-self-use
    def _login(self, username, password):
        client = Client()
        assert client.login(username=username, password=password)
        return client

    def _logout(self, client=None):
        if not client:
            client = self.client
        client.logout()

    def _create_user_and_login(self, username="bob", password="bob", factory=None):
        self.login_username = username
        self.login_password = password
        self.user = self._create_user(username, password, create_profile=True)

        if factory is None:
            self.client = self._login(username, password)
            self.anon = Client()

    def _publish_xls_file(self, path, user=None):
        user = user or self.user
        if not path.startswith(f"/{user.username}/"):
            path = os.path.join(self.this_directory, path)
        with open(path, "rb") as f:
            xls_file = InMemoryUploadedFile(
                f,
                "xls_file",
                os.path.abspath(os.path.basename(path)),
                "application/vnd.ms-excel",
                os.path.getsize(path),
                None,
            )
            if not hasattr(self, "project"):
                # pylint: disable=attribute-defined-outside-init
                self.project = get_user_default_project(user)

            DataDictionary.objects.create(
                created_by=user, user=user, xls=xls_file, project=self.project
            )

    def _publish_xlsx_file(self):
        path = os.path.join(self.this_directory, "fixtures", "exp.xlsx")
        pre_count = XForm.objects.count()
        TestBase._publish_xls_file(self, path)
        # make sure publishing the survey worked
        self.assertEqual(XForm.objects.count(), pre_count + 1)

    def _publish_xlsx_file_with_external_choices(self, form_version="v1"):
        path = os.path.join(
            self.this_directory, "fixtures", f"external_choice_form_{form_version}.xlsx"
        )
        pre_count = XForm.objects.count()
        TestBase._publish_xls_file(self, path)
        # make sure publishing the survey worked
        self.assertEqual(XForm.objects.count(), pre_count + 1)

    def _publish_xls_file_and_set_xform(self, path, user=None):
        count = XForm.objects.count()
        self._publish_xls_file(path, user)
        self.assertEqual(XForm.objects.count(), count + 1)
        # pylint: disable=attribute-defined-outside-init
        self.xform = XForm.objects.order_by("pk").reverse()[0]

    def _share_form_data(self, id_string="transportation_2011_07_25"):
        xform = XForm.objects.get(id_string=id_string)
        xform.shared_data = True
        xform.save()

    def _publish_transportation_form(self):
        xls_path = os.path.join(
            self.this_directory, "fixtures", "transportation", "transportation.xlsx"
        )
        count = XForm.objects.count()
        TestBase._publish_xls_file(self, xls_path)
        self.assertEqual(XForm.objects.count(), count + 1)
        # pylint: disable=attribute-defined-outside-init
        self.xform = XForm.objects.order_by("pk").reverse()[0]

    def _submit_transport_instance(self, survey_at=0):
        s = self.surveys[survey_at]
        self._make_submission(
            os.path.join(
                self.this_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
        )

    def _submit_transport_instance_w_uuid(self, name):
        self._make_submission(
            os.path.join(
                self.this_directory,
                "fixtures",
                "transportation",
                "instances_w_uuid",
                name,
                name + ".xml",
            )
        )

    def _submit_transport_instance_w_attachment(
        self, survey_at=0, delete_existing_attachments=True
    ):
        s = self.surveys[survey_at]
        media_file = "1335783522563.jpg"
        if delete_existing_attachments:
            try:
                # Use specific user and xform id_string instead of wildcards to avoid
                # deleting files from other tests running in parallel
                cmd = (
                    f"rm {settings.MEDIA_ROOT}"
                    f"{self.user.username}/attachments/{self.xform.id_string}/{media_file}"
                )
                subprocess.run(cmd, shell=True, check=True)
            except subprocess.CalledProcessError:
                pass

        self._make_submission_w_attachment(
            os.path.join(
                self.this_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            ),
            os.path.join(
                self.this_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                media_file,
            ),
        )
        success_xml = clean_and_parse_xml(self.response.content)
        submission_metadata = success_xml.getElementsByTagName("submissionMetadata")
        self.assertEqual(len(submission_metadata), 1)
        uuid = submission_metadata[0].getAttribute("instanceID").replace("uuid:", "")
        instance = Instance.objects.get(uuid=uuid)

        # pylint: disable=attribute-defined-outside-init
        self.attachment = instance.attachments.all()[0]
        self.attachment_media_file = self.attachment.media_file

    def _publish_transportation_form_and_submit_instance(self):
        self._publish_transportation_form()
        self._submit_transport_instance()

    def _make_submissions_gps(self):
        surveys = [
            "gps_1980-01-23_20-52-08",
            "gps_1980-01-23_21-21-33",
        ]
        for survey in surveys:
            path = self._fixture_path("gps", "instances", survey + ".xml")
            self._make_submission(path)

    # pylint: disable=too-many-arguments, too-many-positional-arguments,too-many-locals,unused-argument
    def _make_submission(
        self,
        path,
        username=None,
        add_uuid=False,
        forced_submission_time=None,
        auth=None,
        client=None,
    ):
        # store temporary file with dynamic uuid

        self.factory = APIRequestFactory()
        if auth is None:
            auth = DigestAuth(self.login_username, self.login_password)

        tmp_file = None

        if add_uuid:
            with NamedTemporaryFile(delete=False, mode="w") as tmp_file:
                split_xml = None

                with open(path, encoding="utf-8") as _file:
                    split_xml = re.split(r"(<transport>)", _file.read())

                split_xml[1:1] = [f"<formhub><uuid>{self.xform.uuid}</uuid></formhub>"]
                tmp_file.write("".join(split_xml))
                path = tmp_file.name

        with open(path, encoding="utf-8") as f:
            post_data = {"xml_submission_file": f}

            if username is None:
                username = self.user.username

            url_prefix = f"{username if username else ''}/"
            url = f"/{url_prefix}submission"

            request = self.factory.post(url, post_data)
            request.user = authenticate(
                request, username=auth.username, password=auth.password
            )

            # pylint: disable=attribute-defined-outside-init
            self.response = submission(request, username=username)

            if auth and self.response.status_code == 401:
                request.META.update(auth(request.META, self.response))
                self.response = submission(request, username=username)

        if forced_submission_time:
            instance = Instance.objects.order_by("-pk").all()[0]
            instance.date_created = forced_submission_time
            instance.json = instance.get_full_dict()
            instance.save()
            instance.parsed_instance.save()

        # remove temporary file if stored
        if add_uuid:
            os.unlink(tmp_file.name)

    def _make_submission_w_attachment(self, path, attachment_path):
        with open(path, encoding="utf-8") as f:
            data = {"xml_submission_file": f}
            if attachment_path is not None:
                if isinstance(attachment_path, list):
                    for index, item_path in enumerate(attachment_path):
                        # pylint: disable=consider-using-with
                        data[f"media_file_{index}"] = open(item_path, "rb")
                else:
                    # pylint: disable=consider-using-with
                    data["media_file"] = open(attachment_path, "rb")

            url = f"/{self.user.username}/submission"
            auth = DigestAuth(self.login_username, self.login_password)
            self.factory = APIRequestFactory()
            request = self.factory.post(url, data)
            request.user = authenticate(
                request, username=auth.username, password=auth.password
            )
            # pylint: disable=attribute-defined-outside-init
            self.response = submission(request, username=self.user.username)

            if auth and self.response.status_code == 401:
                request.META.update(auth(request.META, self.response))
                self.response = submission(request, username=self.user.username)

    def _make_submissions(self, username=None, add_uuid=False, should_store=True):
        """Make test fixture submissions to current xform.

        :param username: submit under this username, default None.
        :param add_uuid: add UUID to submission, default False.
        :param should_store: should submissions be save, default True.
        """

        paths = [
            os.path.join(
                self.this_directory,
                "fixtures",
                "transportation",
                "instances",
                s,
                s + ".xml",
            )
            for s in self.surveys
        ]
        pre_count = Instance.objects.count()

        for path in paths:
            self._make_submission(path, username, add_uuid)

        post_count = pre_count + len(self.surveys) if should_store else pre_count
        self.assertEqual(Instance.objects.count(), post_count)
        self.assertEqual(self.xform.instances.count(), post_count)
        xform = XForm.objects.get(pk=self.xform.pk)
        self.assertEqual(xform.num_of_submissions, post_count)
        self.assertEqual(xform.user.profile.num_of_submissions, post_count)

    def _check_url(self, url, timeout=1):
        try:
            with urlopen(url, timeout=timeout):
                return True
        except (URLError, socket.timeout):
            pass
        return False

    def _internet_on(self, url="http://74.125.113.99"):
        # default value is some google IP
        return self._check_url(url)

    def _set_auth_headers(self, username, password):
        return {
            "HTTP_AUTHORIZATION": "Basic "
            + base64.b64encode(f"{username}:{password}".encode("utf-8")).decode(
                "utf-8"
            ),
        }

    def _get_authenticated_client(
        self, url, username="bob", password="bob", extra=None
    ):
        client = DigestClient()
        extra = {} if extra is None else extra
        # request with no credentials
        req = client.get(url, {}, **extra)
        self.assertEqual(req.status_code, 401)
        # apply credentials
        client.set_authorization(username, password, "Digest")
        return client

    def _set_mock_time(self, mock_time):
        current_time = timezone.now()
        mock_time.return_value = current_time

    def _set_require_auth(self, auth=True):
        profile, _created = UserProfile.objects.get_or_create(user=self.user)
        profile.require_auth = auth
        profile.save()

    def _get_digest_client(self):
        self._set_require_auth(True)
        client = DigestClient()
        client.set_authorization("bob", "bob", "Digest")
        return client

    def _publish_submit_geojson(self, has_empty_geoms=False, only_geopoints=False):
        path = os.path.join(
            settings.PROJECT_ROOT,
            "apps",
            "main",
            "tests",
            "fixtures",
            "geolocation",
            (
                "GeoLocationFormNoPolylineOrPolygon.xlsx"
                if only_geopoints
                else "GeoLocationForm.xlsx"
            ),
        )

        self._publish_xls_file_and_set_xform(path)

        csv_sub = "empty_geoms" if has_empty_geoms else "2015_01_15_01_28_45"

        view = XFormViewSet.as_view({"post": "csv_import"})
        with open(
            os.path.join(
                settings.PROJECT_ROOT,
                "apps",
                "main",
                "tests",
                "fixtures",
                "geolocation",
                f"GeoLocationForm_{csv_sub}.csv",
            ),
            encoding="utf-8",
        ) as csv_import:
            post_data = {"csv_file": csv_import}
            request = self.factory.post("/", data=post_data, **self.extra)
            response = view(request, pk=self.xform.id)
            self.assertEqual(response.status_code, 200)

    def _publish_submit_geoms_in_repeats(self, geom_type):
        view = XFormViewSet.as_view({"post": "csv_import"})
        with open(
            os.path.join(
                settings.PROJECT_ROOT,
                "apps",
                "main",
                "tests",
                "fixtures",
                "geolocation",
                f"{geom_type}.csv",
            ),
            encoding="utf-8",
        ) as csv_import:
            post_data = {"csv_file": csv_import}
            request = self.factory.post("/", data=post_data, **self.extra)
            response = view(request, pk=self.xform.id)
            self.assertEqual(response.status_code, 200)

    def _publish_markdown(self, md_xlsform, user, project=None, **kwargs):
        """
        Publishes a markdown XLSForm.
        """
        kwargs["name"] = "data"
        survey, workbook_json = self.md_to_pyxform_survey_and_json(
            md_xlsform, kwargs=kwargs
        )
        survey["sms_keyword"] = survey["id_string"]
        workbook_json["sms_keyword"] = workbook_json["id_string"]

        if not project and not hasattr(self, "project"):
            project = get_user_default_project(user)
            self.project = project
        if not project and hasattr(self, "project"):
            project = self.project

        data_dict = DataDictionary(
            created_by=user,
            user=user,
            xml=survey.to_xml(),
            json=workbook_json,
            project=project,
            version=survey.get("version"),
        )
        data_dict.save()
        latest_form = XForm.objects.all().order_by("-pk").first()
        XFormVersion.objects.create(
            xform=latest_form,
            version=survey.get("version"),
            xml=data_dict.xml,
            json=json.dumps(workbook_json),
        )

        return data_dict

    def _test_csv_response(self, response, csv_file_path):
        headers = dict(response.items())
        self.assertEqual(headers["Content-Type"], "application/csv")
        content_disposition = headers["Content-Disposition"]
        filename = filename_from_disposition(content_disposition)
        __, ext = os.path.splitext(filename)
        self.assertEqual(ext, ".csv")

        data = get_response_content(response)
        reader = csv.DictReader(StringIO(data))
        data = list(reader)
        with open(csv_file_path, encoding="utf-8") as test_file:
            expected_csv_reader = csv.DictReader(test_file)
            for index, row in enumerate(expected_csv_reader):
                if None in row:
                    row.pop(None)
                self.assertLessEqual(row.items(), data[index].items())

    def _test_csv_files(self, csv_file, csv_file_path):
        reader = csv.DictReader(csv_file)
        data = list(reader)
        with open(csv_file_path, encoding="utf-8") as test_file:
            expected_csv_reader = csv.DictReader(test_file)
            for index, row in enumerate(expected_csv_reader):
                if None in row:
                    row.pop(None)
                self.assertLessEqual(row.items(), data[index].items())

    def _publish_registration_form(self, user, project=None):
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
        |          | list_name          | label                                      |                          |                                            |
        |          | trees              | concat(${circumference}, "cm ", ${species})|                          |                                            |"""
        self._publish_markdown(
            md,
            user,
            project,
            id_string="trees_registration",
            title="Trees registration",
        )
        latest_form = XForm.objects.all().order_by("-pk").first()

        return latest_form

    def _publish_follow_up_form(self, user, project=None):
        md = """
        | survey  |
        |         | type                           | name            | label                            | required |
        |         | select_one_from_file trees.csv | tree            | Select the tree you are visiting | yes      |
        | settings|                                |                 |                                  |          |
        |         | form_title                     | form_id         |  version                         |          |
        |         | Trees follow-up                | trees_follow_up |  2022111801                      |          |
        """
        self._publish_markdown(
            md,
            user,
            project,
            id_string="trees_follow_up",
            title="Trees follow-up",
        )
        latest_form = XForm.objects.all().order_by("-pk").first()

        return latest_form

    def _create_merged_dataset(self, make_submissions=False):
        md = """
        | survey  |
        |         | type              | name  | label   |
        |         | select one fruits | fruit | Fruit   |
        | choices |
        |         | list name         | name   | label  |
        |         | fruits            | orange | Orange |
        |         | fruits            | mango  | Mango  |
        """
        self._publish_markdown(md, self.user, id_string="a")
        self._publish_markdown(md, self.user, id_string="b")
        xf1 = XForm.objects.get(id_string="a")
        xf2 = XForm.objects.get(id_string="b")
        survey = create_survey_element_from_dict(xf1.json_dict())
        survey["id_string"] = "c"
        survey["sms_keyword"] = survey["id_string"]
        survey["title"] = "Merged XForm"
        merged_xf = MergedXForm.objects.create(
            id_string=survey["id_string"],
            sms_id_string=survey["id_string"],
            title=survey["title"],
            user=self.user,
            created_by=self.user,
            is_merged_dataset=True,
            project=self.project,
            xml=survey.to_xml(),
            json=survey.to_json(),
        )
        merged_xf.xforms.add(xf1)
        merged_xf.xforms.add(xf2)

        if make_submissions:
            # Make submission for form a
            xml = '<data id="a"><fruit>orange</fruit></data>'
            Instance(xform=xf1, xml=xml).save()
            # Make submission for form b
            xml = '<data id="b"><fruit>mango</fruit></data>'
            Instance(xform=xf2, xml=xml).save()

        return merged_xf

    def _publish_entity_update_form(self, user, project=None):
        md = """
        | survey  |
        |         | type                           | name          | label                    | save_to                                 |
        |         | select_one_from_file trees.csv | tree          | Select the tree          |                                         |
        |         | integer                        | circumference | Tree circumference in cm | circumference_cm                        |
        |         | date                           | today         | Today's date             | latest_visit                            |
        | settings|                                |               |                          |                                         |
        |         | form_title                     | form _id      | version                  | instance_name                           |
        |         | Trees update                   | trees_update  | 2024050801               | concat(${circumference}, "cm ", ${tree})|
        | entities| list_name                      | entity_id     |                          |                                         |
        |         | trees                          | ${tree}       |                          |                                         |
        """
        self._publish_markdown(
            md,
            user,
            project,
            id_string="trees_update",
            title="Trees update",
        )
        latest_form = XForm.objects.all().order_by("-pk").first()

        return latest_form

    def _simulate_existing_entity(self):
        if not hasattr(self, "project"):
            self.project = get_user_default_project(self.user)

        self.entity_list, _ = EntityList.objects.get_or_create(
            name="trees", project=self.project
        )
        self.entity = Entity.objects.create(
            entity_list=self.entity_list,
            json={
                "species": "purpleheart",
                "geometry": "-1.286905 36.772845 0 0",
                "circumference_cm": 300,
                "label": "300cm purpleheart",
            },
            uuid="dbee4c32-a922-451c-9df7-42f40bf78f48",
        )

    def _create_entity_update_instance(self, xform, circumference, today, instance_id):
        """Create an Instance that updates the existing Entity"""
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            f"<circumference>{circumference}</circumference>"
            f"<today>{today}</today>"
            "<meta>"
            f"<instanceID>uuid:{instance_id}</instanceID>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48" update="1" baseVersion=""/>'
            "</meta>"
            "</data>"
        )
        return Instance.objects.create(xml=xml, user=self.user, xform=xform)

    def _encrypt_xform(self, xform, kms_key, encrypted_by=None):
        version = timezone.now().strftime("%Y%m%d%H%M")

        survey, workbook_json = xform.get_survey_and_json_from_xlsform()
        survey.public_key = kms_key.public_key
        survey.version = version
        # Update cached survey for _set_encrypted_field()
        xform.set_survey(survey)

        workbook_json["public_key"] = kms_key.public_key
        workbook_json["version"] = version
        xform.json = workbook_json
        xform.xml = survey.to_xml()
        xform.version = version
        xform.public_key = kms_key.public_key
        xform.encrypted = True
        xform.is_managed = True
        xform.save()
        xform.kms_keys.create(
            version=version, kms_key=kms_key, encrypted_by=encrypted_by
        )

    def _clean_xml(self, xml):
        return re.sub(r">\s+<", "><", smart_str(xml.strip()))

    def _create_kms_key(self, org):
        return KMSKey.objects.create(
            key_id="fake-key-id",
            description="Key-2025-04-03",
            public_key="fake-pub-key",
            content_type=ContentType.objects.get_for_model(org),
            object_id=org.pk,
            provider=KMSKey.KMSProvider.AWS,
        )

    def _kms_encrypt(self, key_id, plain_text):
        """Encrypt data using AWS KMS.

        Requires @mock_aws decorator and appropriate AWS settings.

        :param key_id: The KMS key ID to use for encryption.
        :param plain_text: The plaintext bytes to encrypt.
        :returns: The encrypted ciphertext blob.
        """
        kms_client = boto3.client("kms", region_name="us-east-1")
        response = kms_client.encrypt(KeyId=key_id, Plaintext=plain_text)
        return response["CiphertextBlob"]

    def _get_submission_iv(
        self, instance_id: str, aes_key: bytes, iv_counter: int
    ) -> bytes:
        """Generates a 16-byte initialization vector (IV) for AES encryption.

        The IV is created by hashing the instance ID and AES key, then mutating
        the hash based on the iv_counter.

        :param instance_id: Unique instance ID from submission.xml
        :param aes_key: Symmetric key used for encryption
        :param iv_counter: Counter used for mutating the IV
        :return: A 16-byte initialization vector (IV)
        """
        md5_hash = hashlib.md5()
        md5_hash.update(instance_id.encode("utf-8"))
        md5_hash.update(aes_key)

        iv_seed_array = bytearray(md5_hash.digest())

        # Mutate IV based on iv_counter
        for i in range(iv_counter):
            iv_seed_array[i % 16] = (iv_seed_array[i % 16] + 1) % 256

        return bytes(iv_seed_array)

    def _encrypt_submission_file(self, dec_aes_key, instance_uuid, iv_counter, data):
        """Encrypt a file using AES-CFB for ODK encrypted submissions.

        :param dec_aes_key: The decrypted AES key (32 bytes).
        :param instance_uuid: The instance UUID for IV generation.
        :param iv_counter: The IV counter (1 for first file, 2 for second, etc).
        :param data: The plaintext data bytes to encrypt.
        :returns: A BytesIO containing the encrypted data.
        """
        iv = self._get_submission_iv(instance_uuid, dec_aes_key, iv_counter=iv_counter)
        cipher_aes = AES.new(dec_aes_key, AES.MODE_CFB, iv=iv, segment_size=128)
        padded_data = pad(data, AES.block_size)
        return BytesIO(cipher_aes.encrypt(padded_data))

    def _create_encrypted_signature(
        self,
        key_id,
        form_id,
        version,
        enc_aes_key,
        instance_uuid,
        dec_submission,
        dec_media=None,
    ):
        """Create an encrypted signature for an ODK encrypted submission.

        :param key_id: The KMS key ID for encrypting the signature.
        :param form_id: The XForm id_string.
        :param version: The XForm version.
        :param enc_aes_key: The encrypted AES key (bytes).
        :param instance_uuid: The instance UUID.
        :param dec_submission: The decrypted submission file (BytesIO).
        :param dec_media: Optional dict of media files {name: BytesIO}.
        :returns: The encrypted signature ciphertext blob.
        """

        def compute_file_md5(file):
            file.seek(0)
            return md5(file.read()).hexdigest().zfill(32)

        enc_key_b64 = base64.b64encode(enc_aes_key).decode("utf-8")
        signature_parts = [form_id, version, enc_key_b64, instance_uuid]

        # Add media files if present
        if dec_media:
            for media_name, media_file in dec_media.items():
                file_md5_hash = compute_file_md5(media_file)
                signature_parts.append(f"{media_name}::{file_md5_hash}")

        # Add submission file
        file_md5_hash = compute_file_md5(dec_submission)
        signature_parts.append(f"submission.xml::{file_md5_hash}")

        # Construct final signature string and encrypt
        signature_data = "\n".join(signature_parts) + "\n"
        signature_md5_digest = md5(signature_data.encode("utf-8")).digest()
        return self._kms_encrypt(key_id=key_id, plain_text=signature_md5_digest)

    def _create_encrypted_submission_manifest(
        self,
        form_id,
        version,
        enc_key_b64,
        instance_uuid,
        enc_signature_b64=None,
        media_files=None,
    ):
        """Create the metadata XML manifest for an encrypted submission.

        :param form_id: The XForm id_string.
        :param version: The XForm version.
        :param enc_key_b64: The base64-encoded encrypted AES key.
        :param instance_uuid: The instance UUID (with or without 'uuid:' prefix).
        :param enc_signature_b64: The base64-encoded encrypted signature. The
            signature is optional; omit it for an unsigned submission.
        :param media_files: Optional list of encrypted media file names.
        :returns: The metadata XML string.
        """
        media_xml = ""
        if media_files:
            media_entries = "".join(f"<file>{f}</file>" for f in media_files)
            media_xml = f"<media>{media_entries}</media>"

        signature_xml = ""
        if enc_signature_b64 is not None:
            signature_xml = (
                f"<base64EncryptedElementSignature>{enc_signature_b64}"
                f"</base64EncryptedElementSignature>"
            )

        return (
            f'<data xmlns="http://opendatakit.org/submissions" encrypted="yes" '
            f'id="{form_id}" version="{version}">'
            f"<base64EncryptedKey>{enc_key_b64}</base64EncryptedKey>"
            f'<orx:meta xmlns:orx="http://openrosa.org/xforms">'
            f"<orx:instanceID>{instance_uuid}</orx:instanceID>"
            f"</orx:meta>"
            f"{media_xml}"
            f"<encryptedXmlFile>submission.xml.enc</encryptedXmlFile>"
            f"{signature_xml}"
            f"</data>"
        )

    def _publish_managed_form(self, encrypted_by=None):
        if not hasattr(self, "org"):
            self.org = self._create_organization(
                username="valigetta", name="Valigetta Inc", created_by=self.user
            )

        md = """
        | survey  |
        |         | type  | name   | label                |
        |         | photo | sunset | Take photo of sunset |
        |         | video | forest | Take a video of forest|
        """
        self.xform = self._publish_markdown(md, self.org.user, id_string="nature")
        self._encrypt_xform(self.xform, self._create_kms_key(self.org), encrypted_by)

    def _enc_instance_manifest_xml(self):
        """Encrypted instance manifest XML"""
        manifest_xml = f"""
        <data xmlns="http://opendatakit.org/submissions" encrypted="yes"
            id="{self.xform.id_string}" version="{self.xform.version}">
            <base64EncryptedKey>fake-key</base64EncryptedKey>
            <meta xmlns="http://openrosa.org/xforms">
                <instanceID>uuid:8780874c-fe70-4060-ab6e-c8e5228ed85f</instanceID>
            </meta>
            <media>
                <file>sunset.png.enc</file>
            </media>
            <media>
                <file>forest.mp4.enc</file>
            </media>
            <encryptedXmlFile>submission.xml.enc</encryptedXmlFile>
            <base64EncryptedElementSignature>fake-signature</base64EncryptedElementSignature>
        </data>
        """.strip()
        return manifest_xml

    def _submit_encrypted_instance(self):
        """Create an encrypted Instance"""
        survey_type, _ = SurveyType.objects.get_or_create(slug="slug-foo")

        return Instance.objects.create(
            xform=self.xform,
            xml=self._enc_instance_manifest_xml(),
            user=self.user,
            survey_type=survey_type,
        )

    def _submit_decrypted_instance(self):
        """Create a decrypted Instance"""
        manifest_xml = f"""
        <data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx="http://openrosa.org/xforms"
            id="{self.xform.id_string}" version="{self.xform.version}">
            <formhub>
                <uuid>{self.xform.uuid}</uuid>
            </formhub>
            <sunset>sunset.png</sunset>
            <forest>forest.mp4</forest>
            <meta>
                <instanceID>uuid:a10ead67-7415-47da-b823-0947ab8a8ef0</instanceID>
            </meta>
        </data>
        """.strip()

        survey_type, _ = SurveyType.objects.get_or_create(slug="slug-foo")

        return Instance.objects.create(
            xform=self.xform, xml=manifest_xml, user=self.user, survey_type=survey_type
        )

    def _publish_managed_form_and_submit_instance(self):
        self._publish_managed_form()
        self._submit_encrypted_instance()

    def sort_by_keys(self, items, *keys):
        return sorted(
            items,
            key=lambda item: tuple(item[k] for k in keys),
        )
