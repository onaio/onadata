# -*- coding: utf-8 -*-
"""
Tests for the step-up gate on creating or redirecting a REST service.
"""

from django.conf import settings
from django.urls import reverse

from oidc.stepup_grants import issue_grant, spend_grant

from onadata.apps.api.tests.viewsets.test_merged_xform_viewset import MD
from onadata.apps.api.viewsets.merged_xform_viewset import MergedXFormViewSet
from onadata.apps.logger.models import XForm
from onadata.apps.main.models.meta_data import MetaData
from onadata.apps.restservice.models import RestService
from onadata.apps.restservice.views import add_service
from onadata.apps.restservice.viewsets.restservices_viewset import RestServicesViewSet
from onadata.libs.test_utils.stepup import (
    StepUpGateTestCase,
    gating,
)
from onadata.libs.utils.user_auth import get_user_default_project

CHANGE_WEBHOOK = "change-webhook"
SERVICE_URL = "https://example.com/hook"
OTHER_URL = "https://elsewhere.example.org/hook"


@gating(CHANGE_WEBHOOK)
class TestChangeWebhookGate(StepUpGateTestCase):
    """A webhook copies every submission to its URL, so a stolen session
    alone must not be able to add one or point one somewhere else."""

    def setUp(self):
        super().setUp()
        self.view = RestServicesViewSet.as_view(
            {
                "post": "create",
                "put": "update",
                "patch": "partial_update",
                "delete": "destroy",
            }
        )
        self._publish_xls_form_to_project()

    def _request(self, method, data=None, headers=None, **kwargs):
        request = getattr(self.factory, method)(
            "/", data=data, format="json", **{**self.extra, **(headers or {})}
        )
        return self.view(request, **kwargs)

    def _grant_header(self):
        return {"HTTP_X_STEP_UP_GRANT": issue_grant(self.user.pk, CHANGE_WEBHOOK)}

    def _new_service(self, **overrides):
        return {
            "name": "generic_json",
            "service_url": SERVICE_URL,
            "xform": self.xform.pk,
            **overrides,
        }

    def _service(self):
        return RestService.objects.create(
            xform=self.xform, name="generic_json", service_url=SERVICE_URL
        )

    def test_creating_a_webhook_without_a_grant_is_challenged(self):
        """Without a grant, a new webhook answers 401 and no service is stored."""
        self.assertFalse(RestService.objects.exists())

        response = self._request("post", self._new_service())

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["audience"], CHANGE_WEBHOOK)
        self.assertFalse(RestService.objects.exists())

    def test_a_grant_lets_the_webhook_be_created(self):
        """A grant in the header lets the new webhook be stored with its URL."""
        response = self._request("post", self._new_service(), self._grant_header())

        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            list(RestService.objects.values_list("service_url", flat=True)),
            [SERVICE_URL],
        )

    def test_an_invalid_webhook_keeps_the_grant(self):
        """Validation comes first, so a mistyped URL does not spend it."""
        grant = issue_grant(self.user.pk, CHANGE_WEBHOOK)

        response = self._request(
            "post",
            self._new_service(service_url="not a url"),
            {"HTTP_X_STEP_UP_GRANT": grant},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("service_url", response.data)
        self.assertFalse(RestService.objects.exists())
        self.assertTrue(spend_grant(self.user.pk, CHANGE_WEBHOOK, grant))

    def test_changing_the_url_without_a_grant_is_challenged(self):
        """Without a grant, a new ``service_url`` answers 401 and the old URL stays."""
        service = self._service()

        response = self._request("patch", {"service_url": OTHER_URL}, pk=service.pk)

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["audience"], CHANGE_WEBHOOK)
        service.refresh_from_db()
        self.assertEqual(service.service_url, SERVICE_URL)

    def test_changing_the_service_type_without_a_grant_is_challenged(self):
        """A change of the service type is gated as a URL change is, and the type
        stays."""
        service = self._service()

        response = self._request("patch", {"name": "generic_xml"}, pk=service.pk)

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["audience"], CHANGE_WEBHOOK)
        service.refresh_from_db()
        self.assertEqual(service.name, "generic_json")

    def test_a_grant_lets_the_url_change_through(self):
        """A grant in the header lets the service point to the new URL."""
        service = self._service()

        response = self._request(
            "patch", {"service_url": OTHER_URL}, self._grant_header(), pk=service.pk
        )

        self.assertEqual(response.status_code, 200)
        service.refresh_from_db()
        self.assertEqual(service.service_url, OTHER_URL)

    def test_an_invalid_url_change_keeps_the_grant(self):
        """A URL change that fails validation answers 400 and does not spend the
        grant."""
        service = self._service()
        grant = issue_grant(self.user.pk, CHANGE_WEBHOOK)

        response = self._request(
            "patch",
            {"service_url": "not a url"},
            {"HTTP_X_STEP_UP_GRANT": grant},
            pk=service.pk,
        )

        self.assertEqual(response.status_code, 400)
        service.refresh_from_db()
        self.assertEqual(service.service_url, SERVICE_URL)
        self.assertTrue(spend_grant(self.user.pk, CHANGE_WEBHOOK, grant))

    def test_a_put_echoing_the_destination_is_not_challenged(self):
        """A client saving the whole record sends the URL back unchanged."""
        service = self._service()
        self.assertTrue(service.active)
        refused = self._request(
            "put", self._new_service(service_url=OTHER_URL), pk=service.pk
        )
        self.assertEqual(refused.status_code, 401)

        response = self._request("put", self._new_service(active=False), pk=service.pk)

        self.assertEqual(response.status_code, 200)
        service.refresh_from_db()
        self.assertFalse(service.active)
        self.assertEqual(service.service_url, SERVICE_URL)

    def _textit_service(self):
        """A TextIt service sends to credentials kept in MetaData, not to
        ``service_url``."""
        data = {
            "name": "textit",
            "service_url": "https://textit.io",
            "xform": self.xform.pk,
            "auth_token": "token-A",
            "flow_uuid": "flow-A",
            "contacts": "contacts-A",
        }
        response = self._request("post", data, self._grant_header())
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self._textit_auth_token(), "token-A")
        return RestService.objects.get(name="textit", xform=self.xform)

    def _textit_auth_token(self):
        """The auth token stored in the form's TextIt MetaData."""
        stored = MetaData.textit(self.xform) or ""
        return stored.split(settings.METADATA_SEPARATOR)[0]

    def test_a_duplicate_textit_service_keeps_the_grant(self):
        """The same TextIt service cannot be added twice, so the request answers
        400 and does not spend the grant."""
        service = self._textit_service()
        grant = issue_grant(self.user.pk, CHANGE_WEBHOOK)

        response = self._request(
            "post",
            {
                "name": "textit",
                "service_url": service.service_url,
                "xform": self.xform.pk,
                "auth_token": "token-B",
                "flow_uuid": "flow-B",
                "contacts": "contacts-B",
            },
            {"HTTP_X_STEP_UP_GRANT": grant},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {"non_field_errors": ["The service already created for this form."]},
        )
        self.assertEqual(RestService.objects.filter(name="textit").count(), 1)
        self.assertEqual(self._textit_auth_token(), "token-A")
        self.assertTrue(spend_grant(self.user.pk, CHANGE_WEBHOOK, grant))

    def _textit_data(self, xform, service_url="https://textit.io"):
        return {
            "name": "textit",
            "service_url": service_url,
            "xform": xform.pk,
            "auth_token": "token-B",
            "flow_uuid": "flow-B",
            "contacts": "contacts-B",
        }

    def test_the_same_textit_url_on_another_form_is_allowed(self):
        """A duplicate is the same form, name and URL. One TextIt server for
        many forms is the usual case."""
        service = self._textit_service()
        other_form = self._publish_markdown(MD, self.user, id_string="other")

        response = self._request(
            "post",
            self._textit_data(other_form, service.service_url),
            self._grant_header(),
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(RestService.objects.filter(name="textit").count(), 2)

    def test_another_textit_url_on_the_same_form_is_allowed(self):
        """Another URL on the same form is another service."""
        self._textit_service()

        response = self._request(
            "post",
            self._textit_data(self.xform, "https://other.textit.io"),
            self._grant_header(),
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(RestService.objects.filter(name="textit").count(), 2)

    def test_an_update_onto_another_textit_service_keeps_the_grant(self):
        """A PUT that gives one TextIt service the URL of another on the same
        form answers 400 and does not spend the grant."""
        service = self._textit_service()
        RestService.objects.create(
            xform=self.xform, name="textit", service_url="https://other.textit.io"
        )
        grant = issue_grant(self.user.pk, CHANGE_WEBHOOK)

        response = self._request(
            "put",
            self._textit_data(self.xform, "https://other.textit.io"),
            {"HTTP_X_STEP_UP_GRANT": grant},
            pk=service.pk,
        )

        self.assertEqual(response.status_code, 400, response.data)
        service.refresh_from_db()
        self.assertEqual(service.service_url, "https://textit.io")
        self.assertEqual(self._textit_auth_token(), "token-A")
        self.assertTrue(spend_grant(self.user.pk, CHANGE_WEBHOOK, grant))

    def test_repointing_textit_credentials_without_a_grant_is_challenged(self):
        """Without a grant, a new TextIt auth token answers 401 and the old token
        stays."""
        service = self._textit_service()

        response = self._request(
            "patch", {"name": "textit", "auth_token": "attacker-token"}, pk=service.pk
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["audience"], CHANGE_WEBHOOK)
        self.assertEqual(self._textit_auth_token(), "token-A")

    def test_a_grant_lets_textit_credentials_change(self):
        """A grant in the header lets the TextIt auth token change."""
        service = self._textit_service()

        response = self._request(
            "patch",
            {"name": "textit", "auth_token": "new-token"},
            self._grant_header(),
            pk=service.pk,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._textit_auth_token(), "new-token")

    def _merged_dataset(self):
        """A merged dataset of two new forms, and those forms."""
        project = get_user_default_project(self.user)
        sources = [
            self._publish_markdown(MD, self.user, id_string=id_string)
            for id_string in ("a", "b")
        ]
        request = self.factory.post(
            "/",
            data={
                "xforms": [
                    f"http://testserver/api/v1/forms/{xform.pk}" for xform in sources
                ],
                "name": "Merged Dataset",
                "project": f"http://testserver/api/v1/projects/{project.pk}",
            },
            **self.extra,
        )
        response = MergedXFormViewSet.as_view({"post": "create"})(request)
        self.assertEqual(response.status_code, 201, response.data)
        return XForm.objects.get(pk=response.data["id"]), sources

    def _assert_a_merged_duplicate_keeps_the_grant(self, data):
        """A merged dataset copies a new service to its source forms. A
        source form with the same service would refuse the copy after the
        gate, so ``data`` answers 400 first and keeps the grant."""
        merged, (source, _other) = self._merged_dataset()
        RestService.objects.create(
            xform=source, name=data["name"], service_url=data["service_url"]
        )
        grant = issue_grant(self.user.pk, CHANGE_WEBHOOK)

        response = self._request(
            "post", {**data, "xform": merged.pk}, {"HTTP_X_STEP_UP_GRANT": grant}
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(RestService.objects.filter(xform=merged).exists())
        self.assertTrue(spend_grant(self.user.pk, CHANGE_WEBHOOK, grant))

    def test_a_service_a_merged_source_has_keeps_the_grant(self):
        """The generic service of a source form."""
        self._assert_a_merged_duplicate_keeps_the_grant(self._new_service())

    def test_a_textit_service_a_merged_source_has_keeps_the_grant(self):
        """The TextIt service of a source form."""
        self._assert_a_merged_duplicate_keeps_the_grant(
            {
                "name": "textit",
                "service_url": "https://textit.io",
                "auth_token": "token-A",
                "flow_uuid": "flow-A",
                "contacts": "contacts-A",
            }
        )

    def test_a_merged_dataset_whose_sources_lack_the_service_gets_it(self):
        """The positive half: with a grant, a service that no source form
        has is added to the merged dataset and copied to its sources."""
        merged, sources = self._merged_dataset()

        response = self._request(
            "post", self._new_service(xform=merged.pk), self._grant_header()
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            RestService.objects.filter(
                xform__in=[merged, *sources], service_url=SERVICE_URL
            ).count(),
            3,
        )

    def test_a_title_edit_keeps_the_settings_of_a_merged_source(self):
        """A merged dataset copies its TextIt settings to its source forms. A
        title edit sends nothing anywhere new, so it must not overwrite a
        source form that sends somewhere else."""
        merged, (source, _other) = self._merged_dataset()
        data = {
            "name": "textit",
            "service_url": "https://textit.io",
            "xform": merged.pk,
            "auth_token": "token-A",
            "flow_uuid": "flow-A",
            "contacts": "contacts-A",
        }
        self.assertEqual(
            self._request("post", data, self._grant_header()).status_code, 201
        )
        service = RestService.objects.get(name="textit", xform=merged)
        source_settings = "token-S|flow-S|contacts-S"
        MetaData.textit(source, data_value=source_settings)
        self.assertEqual(MetaData.textit(source), source_settings)

        response = self._request(
            "patch", {"name": "textit", "flow_title": "renamed"}, pk=service.pk
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["flow_title"], "renamed")
        self.assertEqual(MetaData.textit(source), source_settings)
        self.assertEqual(MetaData.textit(merged), "token-A|flow-A|contacts-A")


@gating(CHANGE_WEBHOOK)
class TestAddServicePageGate(StepUpGateTestCase):
    """The server-rendered page adds a webhook too, so it must not be a way
    around the API's gate."""

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.url = reverse(
            add_service,
            kwargs={"username": self.user.username, "id_string": self.xform.id_string},
        )

    def _post(self, data=None):
        return self.client.post(
            self.url,
            {
                "service_name": "generic_json",
                "service_url": SERVICE_URL,
                **(data or {}),
            },
        )

    def test_adding_a_service_without_a_grant_is_refused(self):
        """Without a grant, the page answers 403 and no service is stored."""
        self.assertFalse(RestService.objects.exists())

        response = self._post()

        self.assertEqual(response.status_code, 403)
        self.assertFalse(RestService.objects.exists())

    def test_a_grant_lets_the_service_be_added(self):
        """A grant sent as a form field lets the page store the new service."""
        grant = issue_grant(self.user.pk, CHANGE_WEBHOOK)

        response = self._post({"grant": grant})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(RestService.objects.values_list("service_url", flat=True)),
            [SERVICE_URL],
        )

    def test_a_duplicate_service_keeps_the_grant(self):
        """The same service cannot be added twice, so the grant is not
        spent on it."""
        RestService.objects.create(
            service_url=SERVICE_URL, name="generic_json", xform=self.xform
        )
        grant = issue_grant(self.user.pk, CHANGE_WEBHOOK)

        response = self._post({"grant": grant})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(RestService.objects.count(), 1)
        self.assertTrue(spend_grant(self.user.pk, CHANGE_WEBHOOK, grant))

    def test_an_invalid_service_keeps_the_grant(self):
        """A service URL that fails validation stores nothing and does not spend the
        grant."""
        grant = issue_grant(self.user.pk, CHANGE_WEBHOOK)

        response = self._post({"service_url": "not a url", "grant": grant})

        self.assertEqual(response.status_code, 200)
        self.assertFalse(RestService.objects.exists())
        self.assertTrue(spend_grant(self.user.pk, CHANGE_WEBHOOK, grant))
