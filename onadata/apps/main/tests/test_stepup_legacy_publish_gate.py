# -*- coding: utf-8 -*-
"""
Tests for the step-up gate on making a form or its data public from the
legacy form edit page.
"""

from unittest.mock import patch

from django.db import connection
from django.test.utils import CaptureQueriesContext, override_settings
from django.urls import reverse

from django_otp.plugins.otp_totp.models import TOTPDevice
from oidc.stepup_grants import issue_grant, spend_grant

from onadata.apps.logger.models import XForm
from onadata.apps.main.tests.test_base import TestBase
from onadata.apps.main.views import edit
from onadata.libs.test_utils.stepup import project_and_form_locks

PUBLISH_DATA = "publish-data"
SHARED_FLAGS = {"data": "shared_data", "form": "shared"}


@override_settings(
    STEP_UP={
        "MODE": "local",
        "ACTIONS": [PUBLISH_DATA],
        "NO_FACTOR_POLICY": "skip_gate",
    }
)
class TestLegacyPublishDataGate(TestBase):
    """Sharing a form or its data opens it to anyone, so a stolen session
    alone must not be able to."""

    def setUp(self):
        super().setUp()
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        self._publish_transportation_form()
        self.edit_url = reverse(
            edit,
            kwargs={"username": self.user.username, "id_string": self.xform.id_string},
        )

    def _toggle(self, target, **extra):
        return self.client.post(
            self.edit_url,
            {"toggle_shared": target, **extra},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

    def _flag(self, target):
        return getattr(XForm.objects.get(pk=self.xform.pk), SHARED_FLAGS[target])

    def _set_flag(self, target, value):
        XForm.objects.filter(pk=self.xform.pk).update(**{SHARED_FLAGS[target]: value})
        self.assertEqual(self._flag(target), value)

    def test_sharing_without_a_grant_is_refused(self):
        """Without a grant, sharing the form or its data answers 403 and the flag stays
        off."""
        for target in SHARED_FLAGS:
            with self.subTest(target=target):
                self._set_flag(target, False)

                response = self._toggle(target)

                self.assertEqual(response.status_code, 403)
                self.assertFalse(self._flag(target))

    def test_a_grant_lets_the_sharing_through(self):
        """A grant shares the form or its data and is spent."""
        for target in SHARED_FLAGS:
            with self.subTest(target=target):
                self._set_flag(target, False)
                grant = issue_grant(self.user.pk, PUBLISH_DATA)

                response = self._toggle(target, grant=grant)

                self.assertEqual(response.status_code, 200)
                self.assertTrue(self._flag(target))
                self.assertFalse(spend_grant(self.user.pk, PUBLISH_DATA, grant))

    def test_unsharing_is_not_challenged(self):
        """Turning a shared flag off needs no grant, but turning it on does."""
        for target in SHARED_FLAGS:
            with self.subTest(target=target):
                self._set_flag(target, False)
                self.assertEqual(self._toggle(target).status_code, 403)
                self._set_flag(target, True)

                response = self._toggle(target)

                self.assertEqual(response.status_code, 200)
                self.assertFalse(self._flag(target))

    def test_a_title_edit_writes_back_no_stale_visibility(self):
        """Another request can unpublish the data after this one reads the
        form. A title edit saves the title only."""
        stale = XForm.objects.get(pk=self.xform.pk)
        stale.shared_data = True
        self._set_flag("data", False)

        with patch.object(XForm.objects, "get", return_value=stale):
            response = self.client.post(
                self.edit_url,
                {"title": "renamed"},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(self._flag("data"))
        self.assertEqual(XForm.objects.get(pk=self.xform.pk).title, "renamed")

    def test_a_toggle_locks_the_form_before_its_check(self):
        """The check and the write see the same row."""
        self._set_flag("data", True)

        with CaptureQueriesContext(connection) as queries:
            response = self._toggle("data")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(self._flag("data"))
        statements = [query["sql"] for query in queries.captured_queries]
        locks = [
            index
            for index, sql in enumerate(statements)
            if 'FROM "logger_xform"' in sql and "FOR UPDATE" in sql
        ]
        writes = [
            index
            for index, sql in enumerate(statements)
            if sql.startswith('UPDATE "logger_xform"')
        ]
        self.assertTrue(locks, "The form row is not locked.")
        self.assertTrue(writes, "The form row is not written.")
        self.assertLess(locks[0], writes[0])

    def test_a_toggle_locks_the_project_before_the_form(self):
        """The form save writes its project's row, so the toggle takes the
        project first, as a project update does."""
        self._set_flag("data", True)

        with CaptureQueriesContext(connection) as queries:
            response = self._toggle("data")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            project_and_form_locks(queries),
            [
                ("logger_project", self.xform.project_id),
                ("logger_xform", self.xform.pk),
            ],
        )
