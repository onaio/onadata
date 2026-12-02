# -*- coding: utf-8 -*-
"""
Tests for the step-up gate on pages that write gated values.
"""

from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from django_otp.plugins.otp_totp.models import TOTPDevice
from oidc.stepup_grants import issue_grant, spend_grant

from onadata.apps.main import registration_views
from onadata.apps.main.models import UserProfile
from onadata.apps.main.tests.test_base import TestBase
from onadata.apps.main.views import profile_settings

GATED = {
    "MODE": "local",
    "ACTIONS": {"change-email", "require-auth-toggle", "change-password"},
    "NO_FACTOR_POLICY": "skip_gate",
}

EMAIL = "bob@example.org"
NEW_EMAIL = "somewhere.else@example.org"
NEW_PASSWORD = "Tr0ub4dor-and-3-horses"


@override_settings(STEP_UP=GATED)
class TestProfileSettingsPageGate(TestBase):
    """The settings page writes email and require_auth, so it must not be a
    way around the API's gates."""

    def setUp(self):
        super().setUp()
        # The form requires an email, and TestBase's user has none. Without
        # one, every post fails validation before it reaches the gate.
        self.user.email = EMAIL
        self.user.save()
        # Enrolled, because skip_gate lets a user with no factor through.
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        self.url = reverse(profile_settings, kwargs={"username": self.user.username})

    def _post(self, data):
        """Post the form as rendered. Each gated value keeps its stored value
        unless ``data`` changes it."""
        profile = UserProfile.objects.get(user=self.user)
        return self.client.post(
            self.url,
            {
                "name": "Bobby",
                "email": EMAIL,
                "require_auth": profile.require_auth,
                **data,
            },
        )

    def test_changing_the_email_without_a_grant_is_refused(self):
        """Without a grant, a new email answers 403 and the old email stays."""
        response = self._post({"email": NEW_EMAIL})

        self.assertEqual(response.status_code, 403)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, EMAIL)

    def test_changing_require_auth_without_a_grant_is_refused(self):
        """Without a grant, a flip of ``require_auth`` answers 403 and the value
        stays."""
        before = UserProfile.objects.get(user=self.user).require_auth

        response = self._post({"require_auth": not before})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(UserProfile.objects.get(user=self.user).require_auth, before)

    def test_two_gated_changes_are_refused_without_spending_the_grant(self):
        """The grant is for require-auth-toggle because the toggle is checked
        first. Checking one change at a time would spend it and then refuse
        the email."""
        before = UserProfile.objects.get(user=self.user).require_auth
        grant = issue_grant(self.user.pk, "require-auth-toggle")

        response = self._post(
            {"email": NEW_EMAIL, "require_auth": not before, "grant": grant}
        )

        self.assertEqual(response.status_code, 403)
        self.assertIn(b"Change one protected setting at a time.", response.content)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, EMAIL)
        self.assertTrue(spend_grant(self.user.pk, "require-auth-toggle", grant))

    def test_an_edit_changing_no_gated_value_is_saved(self):
        """A post that changes no gated value is saved, but an email change is not."""
        self.assertEqual(self._post({"email": NEW_EMAIL}).status_code, 403)

        response = self._post({"city": "Bobville"})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(UserProfile.objects.get(user=self.user).city, "Bobville")

    def test_the_gate_reads_the_locked_row_not_the_loaded_copy(self):
        """A change can commit after the page loads the profile. The gate
        and the save use the row as it is once locked."""
        stale = UserProfile.objects.get(user=self.user)
        UserProfile.objects.filter(pk=stale.pk).update(
            require_auth=not stale.require_auth
        )

        with patch.object(
            UserProfile.objects, "get_or_create", return_value=(stale, False)
        ):
            response = self._post({"require_auth": stale.require_auth})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            UserProfile.objects.get(pk=stale.pk).require_auth, not stale.require_auth
        )

    def test_a_grant_in_the_form_lets_the_email_change_through(self):
        """A grant sent as a form field lets the new email be saved."""
        grant = issue_grant(self.user.pk, "change-email")

        response = self._post({"email": NEW_EMAIL, "grant": grant})

        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, NEW_EMAIL)


@override_settings(STEP_UP=GATED)
class TestPasswordChangePageGate(TestBase):
    """The password page changes the password as the API's change_password
    does, so it is gated the same way."""

    def setUp(self):
        super().setUp()
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        self.url = reverse("auth_password_change")

    def _post(self, data=None):
        return self.client.post(
            self.url,
            {
                "old_password": self.login_password,
                "new_password1": NEW_PASSWORD,
                "new_password2": NEW_PASSWORD,
                **(data or {}),
            },
        )

    def test_changing_the_password_without_a_grant_is_refused(self):
        """Without a grant, the page answers 403 and the old password still works."""
        response = self._post()

        self.assertEqual(response.status_code, 403)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.login_password))

    def test_a_grant_lets_the_password_change_through(self):
        """A grant sets the new password and redirects to the done page."""
        grant = issue_grant(self.user.pk, "change-password")

        response = self._post({"grant": grant})

        self.assertRedirects(
            response,
            reverse("auth_password_change_done"),
            fetch_redirect_response=False,
        )
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))

    def test_a_password_change_saves_only_the_password(self):
        """An email change that commits while the page runs is not written
        back with the address the page loaded."""
        self.assertNotEqual(self.user.email, NEW_EMAIL)
        grant = issue_grant(self.user.pk, "change-password")
        gate = registration_views.refuse_page_action

        def gate_then_change_email(request, action):
            refusal = gate(request, action)
            get_user_model().objects.filter(pk=self.user.pk).update(email=NEW_EMAIL)
            return refusal

        with patch.object(
            registration_views, "refuse_page_action", gate_then_change_email
        ):
            response = self._post({"grant": grant})

        self.assertEqual(response.status_code, 302)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertEqual(self.user.email, NEW_EMAIL)

    @override_settings(MAX_LOGIN_ATTEMPTS=3)
    def test_repeated_wrong_old_passwords_lock_out_the_page(self):
        """The old-password check spends the login form's allowance, so the
        page is no way to guess the password around the lockout."""
        # The counter lives in the cache, which the test runner does not roll
        # back.
        cache.clear()
        self.addCleanup(cache.clear)
        grant = issue_grant(self.user.pk, "change-password")

        with patch(
            "onadata.libs.authentication.send_account_lockout_email.apply_async"
        ):
            first = self._post({"old_password": "not-my-password"})
            for _ in range(settings.MAX_LOGIN_ATTEMPTS - 1):
                self._post({"old_password": "not-my-password"})

            refused = self._post({"grant": grant})

        self.assertTrue(
            first.context["form"].has_error("old_password", "password_incorrect")
        )
        self.assertEqual(refused.status_code, 200)
        self.assertTrue(refused.context["form"].has_error("old_password", "locked_out"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(self.login_password))
        self.assertTrue(spend_grant(self.user.pk, "change-password", grant))
