# -*- coding: utf-8 -*-
"""
Tests for the step-up gate on turning on a form's public link from the
legacy form permissions page.
"""

from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test.utils import override_settings
from django.urls import reverse

from django_otp.plugins.otp_totp.models import TOTPDevice
from oidc.stepup_grants import issue_grant, spend_grant

from onadata.apps.main.models import MetaData
from onadata.apps.main.tests.test_base import TestBase
from onadata.apps.main.views import set_perm

PUBLISH_DATA = "publish-data"
User = get_user_model()


@override_settings(
    STEP_UP={
        "MODE": "local",
        "ACTIONS": [PUBLISH_DATA],
        "NO_FACTOR_POLICY": "skip_gate",
    }
)
class TestPublicLinkGate(TestBase):
    """A public link opens the form to anyone holding it, so a stolen session
    alone must not be able to turn it on."""

    def setUp(self):
        super().setUp()
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        self._publish_transportation_form()
        self.perm_url = reverse(
            set_perm,
            kwargs={"username": self.user.username, "id_string": self.xform.id_string},
        )

    def _set_link(self, for_user, **extra):
        return self.client.post(
            self.perm_url,
            {"perm_type": "link", "for_user": for_user, **extra},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

    def _link_is_on(self):
        return bool(MetaData.public_link(self.xform))

    def _turn_link(self, value):
        MetaData.public_link(self.xform, value)
        self.assertEqual(self._link_is_on(), value)

    def test_turning_the_link_on_without_a_grant_is_refused(self):
        """Without a grant, ``all`` and ``toggle`` answer 403 and the link stays off."""
        for for_user in ("all", "toggle"):
            with self.subTest(for_user=for_user):
                self._turn_link(False)

                response = self._set_link(for_user)

                self.assertEqual(response.status_code, 403)
                self.assertFalse(self._link_is_on())

    def test_a_grant_lets_the_link_on(self):
        """A grant turns the link on through ``all`` or ``toggle`` and is spent."""
        for for_user in ("all", "toggle"):
            with self.subTest(for_user=for_user):
                self._turn_link(False)
                grant = issue_grant(self.user.pk, PUBLISH_DATA)

                response = self._set_link(for_user, grant=grant)

                self.assertEqual(response.status_code, 200)
                self.assertTrue(self._link_is_on())
                self.assertFalse(spend_grant(self.user.pk, PUBLISH_DATA, grant))

    def test_turning_the_link_off_is_not_challenged(self):
        """Turning the link off needs no grant, but turning it on does."""
        for for_user in ("none", "toggle"):
            with self.subTest(for_user=for_user):
                self._turn_link(False)
                self.assertEqual(self._set_link("all").status_code, 403)
                self._turn_link(True)

                response = self._set_link(for_user)

                self.assertEqual(response.status_code, 200)
                self.assertFalse(self._link_is_on())

    def test_a_view_permission_for_the_anonymous_user_is_refused(self):
        """Signed-out requests act as that user, so the form's data would be
        readable without signing in."""
        anonymous = User.objects.get_or_create(
            username=settings.ANONYMOUS_DEFAULT_USERNAME
        )[0]
        alice = User.objects.create(username="alice")

        for user in (alice, anonymous):
            self.client.post(
                self.perm_url,
                {"perm_type": "view", "for_user": user.username},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        self.assertTrue(alice.has_perm("view_xform", self.xform))
        self.assertFalse(anonymous.has_perm("view_xform", self.xform))

    def test_turning_an_on_link_on_writes_nothing(self):
        """The request is waved through because the link is on. A write
        would turn it back on after a concurrent disable."""
        self._turn_link(True)

        with patch(
            "onadata.apps.main.views.MetaData.public_link",
            wraps=MetaData.public_link,
        ) as public_link:
            response = self._set_link("all")

        self.assertEqual(response.status_code, 200)
        public_link.assert_called_once_with(self.xform)


@override_settings(
    STEP_UP={
        "MODE": "local",
        "ACTIONS": [PUBLISH_DATA],
        "NO_FACTOR_POLICY": "skip_gate",
    }
)
class TestLegacyRemoveLinks(TestBase):
    """The remove links of the form page delete only the type they list. A
    public link row they deleted could uncover another one that is on."""

    def setUp(self):
        super().setUp()
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        self._publish_transportation_form()
        self.hiding, self.hidden = (
            MetaData.objects.create(
                content_object=self.xform, data_type="public_link", data_value=value
            )
            for value in ("False", "True")
        )
        self.assertFalse(MetaData.public_link(self.xform))

    def _url(self, name, row, param):
        return (
            reverse(
                name,
                kwargs={
                    "username": self.user.username,
                    "id_string": self.xform.id_string,
                    "data_id": row.pk,
                },
            )
            + f"?{param}=true"
        )

    def test_a_document_link_does_not_delete_a_public_link_row(self):
        """Each of the three delete-doc links."""
        for param in ("del", "map_name_del", "external_del"):
            with self.subTest(param=param):
                response = self.client.get(
                    self._url("delete-metadata", self.hiding, param)
                )

                self.assertEqual(response.status_code, 403)
                self.assertTrue(MetaData.objects.filter(pk=self.hiding.pk).exists())
                self.assertFalse(MetaData.public_link(self.xform))

    def test_the_media_link_does_not_delete_a_public_link_row(self):
        """The media delete link refuses a public link row, so no hidden link turns
        on."""
        response = self.client.get(self._url("download-media-data", self.hiding, "del"))

        self.assertEqual(response.status_code, 403)
        self.assertTrue(MetaData.objects.filter(pk=self.hiding.pk).exists())
        self.assertFalse(MetaData.public_link(self.xform))

    def test_a_map_layer_link_still_deletes_a_map_layer(self):
        """The link keeps working for the type it lists."""
        layer = MetaData.objects.create(
            content_object=self.xform, data_type="mapbox_layer", data_value="layer"
        )

        response = self.client.get(self._url("delete-metadata", layer, "map_name_del"))

        self.assertEqual(response.status_code, 302)
        self.assertFalse(MetaData.objects.filter(pk=layer.pk).exists())

    def test_an_external_export_link_still_deletes_an_external_export(self):
        """The link keeps working for the type it lists."""
        export = MetaData.objects.create(
            content_object=self.xform,
            data_type="external_export",
            data_value="template|https://exports.example.test/template",
        )

        response = self.client.get(self._url("delete-metadata", export, "external_del"))

        self.assertEqual(response.status_code, 302)
        self.assertFalse(MetaData.objects.filter(pk=export.pk).exists())

    def test_the_media_link_still_deletes_media(self):
        """The link keeps working for the type it lists."""
        media = MetaData.objects.create(
            content_object=self.xform,
            data_type="media",
            data_value="a.png",
            data_file="",
        )

        response = self.client.get(self._url("download-media-data", media, "del"))

        self.assertEqual(response.status_code, 302)
        self.assertFalse(MetaData.objects.filter(pk=media.pk).exists())

    def test_a_supporting_document_link_still_deletes_a_supporting_document(self):
        """The link keeps working for the type it lists."""
        document = MetaData.objects.create(
            content_object=self.xform,
            data_type="supporting_doc",
            data_value="a.pdf",
            data_file="docs/a.pdf",
        )

        response = self.client.get(self._url("delete-metadata", document, "del"))

        self.assertEqual(response.status_code, 302)
        self.assertFalse(MetaData.objects.filter(pk=document.pk).exists())
