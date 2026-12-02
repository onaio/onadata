# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.gate."""

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings

from django_otp.plugins.otp_totp.models import TOTPDevice

from onadata.libs.stepup.gate import (
    ENROL_REQUIRED,
    ONE_GATED_CHANGE_PER_REQUEST,
    STEP_UP_REQUIRED,
    change_refusal,
    changed_gated_actions,
)
from onadata.libs.stepup.policy import GATE_CHANGE_EMAIL, GATE_REQUIRE_AUTH

BOTH = (GATE_CHANGE_EMAIL, GATE_REQUIRE_AUTH)
BOTH_CHANGED = ((GATE_CHANGE_EMAIL, True), (GATE_REQUIRE_AUTH, True))


def _local(policy):
    return override_settings(
        STEP_UP={"MODE": "local", "ACTIONS": list(BOTH), "NO_FACTOR_POLICY": policy}
    )


class TestChangeRefusal(TestCase):
    """``change_refusal`` with two gated changes in one request."""

    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create(
            username="ana", email="ana@example.org"
        )
        self.request = RequestFactory().post("/")
        self.request.user = self.user

    @_local("skip_gate")
    def test_a_user_with_a_factor_is_refused_two_gated_changes(self):
        """One grant cannot cover two gates."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)

        reason, audiences = change_refusal(self.request, BOTH_CHANGED)

        self.assertEqual(reason, ONE_GATED_CHANGE_PER_REQUEST)
        self.assertEqual(audiences, list(BOTH))

    @_local("skip_gate")
    def test_skip_gate_lets_a_user_with_no_factor_make_two_gated_changes(self):
        """Each gate alone lets the user through, so both together do too."""
        self.assertFalse(TOTPDevice.objects.filter(user=self.user).exists())

        reason, _audiences = change_refusal(self.request, BOTH_CHANGED)

        self.assertIsNone(reason)

    @_local("deny_prompt_enrol")
    def test_deny_refuses_a_user_with_no_factor_with_enrol_required(self):
        """The user is told to enrol, which no single change would avoid."""
        self.assertFalse(TOTPDevice.objects.filter(user=self.user).exists())

        reason, _audiences = change_refusal(self.request, BOTH_CHANGED)

        self.assertEqual(reason, ENROL_REQUIRED)

    @_local("skip_gate")
    def test_one_gated_change_without_a_grant_is_challenged(self):
        """A single gated change asks for a grant."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)

        reason, audiences = change_refusal(
            self.request, ((GATE_CHANGE_EMAIL, True), (GATE_REQUIRE_AUTH, False))
        )

        self.assertEqual(reason, STEP_UP_REQUIRED)
        self.assertEqual(audiences, [GATE_CHANGE_EMAIL])

    @_local("skip_gate")
    def test_no_gated_change_proceeds(self):
        """Unchanged gated values need no grant."""
        reason, audiences = change_refusal(
            self.request, ((GATE_CHANGE_EMAIL, False), (GATE_REQUIRE_AUTH, False))
        )

        self.assertIsNone(reason)
        self.assertEqual(audiences, [])


class TestChangedGatedActions(TestCase):
    """``changed_gated_actions`` evaluates a change only for a gated action."""

    @override_settings(STEP_UP={"MODE": "local", "ACTIONS": [GATE_CHANGE_EMAIL]})
    def test_a_check_for_an_ungated_action_is_not_called(self):
        """A costly check runs only where the deployment gates the action."""
        calls = []

        def changed():
            calls.append(True)
            return True

        gated = changed_gated_actions(
            ((GATE_REQUIRE_AUTH, changed), (GATE_CHANGE_EMAIL, changed))
        )

        self.assertEqual(gated, [GATE_CHANGE_EMAIL])
        self.assertEqual(len(calls), 1)
