# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.pages."""

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings

from django_otp.plugins.otp_totp.models import TOTPDevice

from onadata.libs.stepup.pages import gated_profile_values, refuse_gated_changes
from onadata.libs.stepup.policy import (
    GATE_CHANGE_EMAIL,
    GATE_PRIVACY_CONSENT,
    GATE_REQUIRE_AUTH,
)

BEFORE = gated_profile_values(False, "ana@example.org", {})
AFTER = gated_profile_values(True, "new@example.org", {})


def _local(policy):
    return override_settings(
        STEP_UP={
            "MODE": "local",
            "ACTIONS": [GATE_CHANGE_EMAIL, GATE_REQUIRE_AUTH],
            "NO_FACTOR_POLICY": policy,
        }
    )


class TestGatedProfileValues(TestCase):
    """``gated_profile_values`` keys each value by the audience gating it."""

    def test_values_are_normalised_and_keyed_by_audience(self):
        """The ASCII case of the email does not count as a change."""
        metadata = {"eu_citizen_consent": {"given": True}}

        values = gated_profile_values(1, "Ana@Example.org", metadata)

        self.assertEqual(
            values,
            {
                GATE_REQUIRE_AUTH: True,
                GATE_CHANGE_EMAIL: "ana@example.org",
                GATE_PRIVACY_CONSENT: {"given": True},
            },
        )

    def test_a_unicode_look_alike_of_the_email_is_a_change(self):
        """Only ASCII case does not count, as for the API's email gate."""
        before = gated_profile_values(False, "kim@example.org", {})

        self.assertEqual(gated_profile_values(False, "KIM@example.org", {}), before)
        self.assertNotEqual(
            gated_profile_values(False, "\u212aim@example.org", {}), before
        )

    def test_the_consent_record_is_a_copy(self):
        """A later write to the profile does not change the snapshot."""
        metadata = {"eu_citizen_consent": {"given": True}}
        values = gated_profile_values(False, "", metadata)

        metadata["eu_citizen_consent"]["given"] = False

        self.assertEqual(values[GATE_PRIVACY_CONSENT], {"given": True})


class TestRefuseGatedChanges(TestCase):
    """``refuse_gated_changes`` on a page that changes two gated values."""

    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create(
            username="ana", email="ana@example.org"
        )
        self.request = RequestFactory().post("/")
        self.request.user = self.user

    @_local("skip_gate")
    def test_skip_gate_lets_a_user_with_no_factor_change_both(self):
        """Each gate alone lets this user through, so both together do too."""
        self.assertFalse(TOTPDevice.objects.filter(user=self.user).exists())

        self.assertIsNone(refuse_gated_changes(self.request, BEFORE, AFTER))

    @_local("skip_gate")
    def test_a_user_with_a_factor_changes_one_at_a_time(self):
        """One grant cannot cover two gates."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)

        response = refuse_gated_changes(self.request, BEFORE, AFTER)

        self.assertEqual(response.status_code, 403)
        self.assertIn(b"one protected setting at a time", response.content)

    @_local("deny_prompt_enrol")
    def test_deny_tells_a_user_with_no_factor_to_enrol(self):
        """The refusal names enrolment, not the number of changes."""
        response = refuse_gated_changes(self.request, BEFORE, AFTER)

        self.assertEqual(response.status_code, 403)
        self.assertIn(b"Set up two-factor authentication", response.content)
