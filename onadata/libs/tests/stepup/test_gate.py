# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.gate."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.views.debug import get_exception_reporter_class

from django_otp.plugins.otp_totp.models import TOTPDevice

from onadata.libs.stepup.gate import (
    ENROL_REQUIRED,
    ONE_GATED_CHANGE_PER_REQUEST,
    STEP_UP_REQUIRED,
    _presented_grant,
    change_refusal,
    changed_gated_actions,
    refusal_reason,
)
from onadata.libs.stepup.policy import GATE_CHANGE_EMAIL, GATE_REQUIRE_AUTH

# Away from any frame the error report quotes source lines from.
PRESENTED_GRANT = "presented-grant-7c41"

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

        reason = change_refusal(self.request, BOTH_CHANGED)[0]

        self.assertIsNone(reason)

    @_local("deny_prompt_enrol")
    def test_deny_refuses_a_user_with_no_factor_with_enrol_required(self):
        """The user is told to enrol, which no single change would avoid."""
        self.assertFalse(TOTPDevice.objects.filter(user=self.user).exists())

        reason = change_refusal(self.request, BOTH_CHANGED)[0]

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


class TestGrantInErrorReport(TestCase):
    """An error report does not show the grant a gated request presents."""

    @override_settings(
        DEBUG=False,
        STEP_UP={"MODE": "federated", "ACTIONS": [GATE_REQUIRE_AUTH]},
    )
    def test_an_error_while_spending_the_grant_hides_it(self):
        """The filter does nothing while DEBUG is on. The report leaves out
        the request, whose body would show the grant anyway."""
        request = RequestFactory().post("/", {"grant": PRESENTED_GRANT})
        request.user = get_user_model().objects.create(username="ana")

        with patch(
            "onadata.libs.stepup.gate.spend_grant",
            side_effect=RuntimeError("cache down"),
        ):
            # Not assertRaises: it drops the traceback, and the report needs it.
            try:
                refusal_reason(request, GATE_REQUIRE_AUTH)
            except RuntimeError as raised:
                error = raised
            else:
                self.fail("spending the grant should raise")
        self._assert_report_hides_grant(error, "in _spend_presented_grant")

    @override_settings(DEBUG=False)
    def test_an_error_while_reading_the_grant_hides_it(self):
        """A body that fails as it is read still holds the grant.

        Called directly: under ``_spend_presented_grant`` its frame would be
        hidden by the caller's ``sensitive_variables`` alone."""
        request = RequestFactory().post("/")
        request.data = _FailingBody(grant=PRESENTED_GRANT)

        try:
            _presented_grant(request)
        except RuntimeError as raised:
            error = raised
        else:
            self.fail("reading the grant should raise")
        self._assert_report_hides_grant(error, "in _presented_grant")

    def _assert_report_hides_grant(self, error, frame):
        report = get_exception_reporter_class(None)(
            None, type(error), error, error.__traceback__
        ).get_traceback_html()

        self.assertIn(frame, report)
        at = report.find(PRESENTED_GRANT)
        self.assertEqual(at, -1, report[max(0, at - 1500) : at + 100])


class TestPresentedGrant(TestCase):
    """Which grant a request carries."""

    def test_a_body_grant_that_is_not_a_string_counts_as_absent(self):
        """A JSON ``grant`` that is not a string is not turned into text. The
        header grant is used instead."""
        request = RequestFactory().post("/", HTTP_X_STEP_UP_GRANT="header-grant")
        request.data = {"grant": {"a": 1}}

        self.assertEqual(_presented_grant(request), "header-grant")

    def test_a_body_grant_that_is_a_string_is_used(self):
        """A string ``grant`` in the body is used before the header grant."""
        request = RequestFactory().post("/", HTTP_X_STEP_UP_GRANT="header-grant")
        request.data = {"grant": " body-grant "}

        self.assertEqual(_presented_grant(request), "body-grant")


class _FailingBody(dict):
    """A request body whose reads fail, as a broken parser would."""

    def get(self, *args, **kwargs):
        raise RuntimeError("body read failed")
