# -*- coding: utf-8 -*-
"""Tests for the DRF gate."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.db import connection, transaction
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext

from django_otp.plugins.otp_totp.models import TOTPDevice
from multidb.pinning import (
    pin_this_thread,
    this_thread_is_pinned,
    unpin_this_thread,
    use_master,
)
from oidc.stepup_grants import issue_grant
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from onadata.apps.api.models.organization_profile import OrganizationProfile
from onadata.libs.stepup.drf import RequiresStepUp, gated_section, lock_projects
from onadata.libs.test_utils.stepup import project_and_form_locks
from onadata.libs.tests.stepup.test_challenge import (
    FEDERATED,
    FEDERATED_SERVER,
    GATED,
)


class _View(RequiresStepUp):
    pass


class _GateHarness(TestCase):
    """Requests carry an explicit parser.

    The gate reads ``request.data``, and a request built without parsers
    raises UnsupportedMediaType instead of returning the grant.
    """

    def setUp(self):
        cache.clear()
        self.factory = APIRequestFactory()
        self.user = get_user_model().objects.create(
            username="ana", email="ana@example.org"
        )
        self.view = _View()

    def _request(self, data=None, **extra):
        request = Request(
            self.factory.post("/", data or {}, format="json", **extra),
            parsers=[JSONParser()],
        )
        request.user = self.user
        return request


class TestRequiresStepUp(_GateHarness):
    def _enrol(self):
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)

    @override_settings(STEP_UP=GATED)
    def test_an_enrolled_user_without_a_grant_is_challenged(self):
        """An enrolled user with no grant gets a 401 and a ``local-totp`` challenge
        header."""
        self._enrol()

        refusal = self.view.check_step_up(self._request(), "require-auth-toggle")

        self.assertIsNotNone(refusal)
        self.assertEqual(refusal.status_code, 401)
        self.assertEqual(refusal.data["error"], "step_up_required")
        self.assertEqual(
            refusal["WWW-Authenticate"],
            'StepUp error="step_up_required", audience="require-auth-toggle", '
            'dialect="local-totp"',
        )

    @override_settings(STEP_UP=GATED)
    def test_a_grant_for_this_action_passes(self):
        """A grant issued for the gated action lets the request through."""
        self._enrol()
        grant = issue_grant(self.user.pk, "require-auth-toggle")

        refusal = self.view.check_step_up(
            self._request({"grant": grant}), "require-auth-toggle"
        )

        self.assertIsNone(refusal)

    @override_settings(STEP_UP=GATED)
    def test_a_grant_for_a_different_action_does_not(self):
        """A grant issued for another action does not open this gate."""
        self._enrol()
        grant = issue_grant(self.user.pk, "disable")

        refusal = self.view.check_step_up(
            self._request({"grant": grant}), "require-auth-toggle"
        )

        self.assertEqual(refusal.status_code, 401)

    @override_settings(STEP_UP={"ACTIONS": set(), "MODE": "local"})
    def test_an_ungated_action_passes_untouched(self):
        """An action that ``ACTIONS`` does not list needs no grant, even from an
        enrolled user."""
        self._enrol()

        self.assertIsNone(
            self.view.check_step_up(self._request(), "require-auth-toggle")
        )

    @override_settings(STEP_UP={**GATED, "NO_FACTOR_POLICY": "skip_gate"})
    def test_a_user_with_no_factor_is_waved_through_under_skip_gate(self):
        """skip_gate is the default. The gate does not apply to a user who
        has not enrolled."""
        self.assertIsNone(
            self.view.check_step_up(self._request(), "require-auth-toggle")
        )

    @override_settings(STEP_UP={**GATED, "NO_FACTOR_POLICY": "deny_prompt_enrol"})
    def test_a_user_with_no_factor_is_refused_under_deny(self):
        """Under ``deny_prompt_enrol``, a user with no factor gets a 403 and no
        challenge header."""
        refusal = self.view.check_step_up(self._request(), "require-auth-toggle")

        self.assertEqual(refusal.status_code, 403)
        self.assertEqual(
            refusal.data,
            {"error": "enrol_required", "audience": "require-auth-toggle"},
        )
        self.assertFalse(refusal.has_header("WWW-Authenticate"))

    @override_settings(STEP_UP={**GATED, "NO_FACTOR_POLICY": "deny_prompt_enroll"})
    def test_a_misspelt_policy_refuses_rather_than_skips(self):
        """An unknown policy value fails closed and tells the user to enrol."""
        refusal = self.view.check_step_up(self._request(), "require-auth-toggle")

        self.assertEqual(refusal.status_code, 403)
        self.assertEqual(refusal.data["error"], "enrol_required")


@override_settings(
    ENABLE_TWO_FACTOR=True,
    STEP_UP={
        "ACTIONS": ["require-auth-toggle", "publish-data"],
        "MODE": "local",
        "NO_FACTOR_POLICY": "skip_gate",
    },
)
class TestOrganizationEnrolRequired(_GateHarness):
    """``denoinc`` is an organisation. ``self.user`` has no factor, so only
    an organisation's requirement refuses them."""

    def setUp(self):
        super().setUp()
        self.org_user = get_user_model().objects.create(username="denoinc")
        OrganizationProfile.objects.create(
            user=self.org_user,
            name="Dennis",
            creator=self.user,
            two_factor_required_actions=["publish-data"],
        )
        self.assertFalse(TOTPDevice.objects.filter(user=self.user).exists())

    def test_the_refusal_names_the_action_and_the_organisation(self):
        """The 403 names the action and the organisation requiring it."""
        self.assertIsNone(self.view.check_step_up(self._request(), "publish-data"))

        refusal = self.view.check_step_up(
            self._request(), "publish-data", owners=(self.org_user,)
        )

        self.assertEqual(refusal.status_code, 403)
        self.assertEqual(
            refusal.data,
            {
                "error": "enrol_required",
                "audience": "publish-data",
                "organization": "denoinc",
            },
        )

    def test_the_refusal_names_the_change_the_organisation_requires(self):
        """Of several gated changes, the one the organisation requires is
        named, not the first."""
        changes = (("require-auth-toggle", True), ("publish-data", True))
        self.assertIsNone(self.view.gated_change_refusal(self._request(), changes))

        refusal = self.view.gated_change_refusal(
            self._request(), changes, owners=(self.org_user,)
        )

        self.assertEqual(refusal.status_code, 403)
        self.assertEqual(refusal.data["audience"], "publish-data")
        self.assertEqual(refusal.data["organization"], "denoinc")


@override_settings(
    STEP_UP={**FEDERATED, "NO_FACTOR_POLICY": "skip_gate"},
    OPENID_CONNECT_AUTH_SERVERS=FEDERATED_SERVER,
)
class TestFederatedGate(_GateHarness):
    """A federated deployment has no local device to look up, so the gate
    challenges every user."""

    def test_a_user_with_no_local_device_is_still_challenged(self):
        """A user with no local device gets an ``oidc`` challenge with an authorization
        URL."""
        refusal = self.view.check_step_up(self._request(), "require-auth-toggle")

        self.assertIsNotNone(refusal)
        self.assertEqual(refusal.status_code, 401)
        self.assertEqual(refusal.data["dialect"], "oidc")
        self.assertIn("authorizationUrl", refusal.data)

    def test_the_challenge_header_names_the_audience_and_dialect(self):
        """The authorization URL stays in the body only."""
        refusal = self.view.check_step_up(self._request(), "require-auth-toggle")

        self.assertEqual(refusal.status_code, 401)
        self.assertEqual(
            refusal["WWW-Authenticate"],
            'StepUp error="step_up_required", audience="require-auth-toggle", '
            'dialect="oidc"',
        )
        self.assertIn("authorizationUrl", refusal.data)

    def test_a_valid_grant_still_lets_the_action_through(self):
        """The gate still honours a valid grant in federated mode."""
        grant = issue_grant(self.user.pk, "require-auth-toggle")

        refusal = self.view.check_step_up(
            self._request({"grant": grant}), "require-auth-toggle"
        )

        self.assertIsNone(refusal)


@override_settings(STEP_UP=FEDERATED, OPENID_CONNECT_AUTH_SERVERS={})
class TestUnavailableStepUp(_GateHarness):
    """A deployment with nowhere to send the user cannot be satisfied by the
    caller, so the gate answers as the start endpoint does."""

    def test_a_gate_that_cannot_build_a_challenge_answers_503(self):
        """With no auth server configured, the gate answers 503 and no challenge
        header."""
        refusal = self.view.check_step_up(self._request(), "require-auth-toggle")

        self.assertIsNotNone(refusal)
        self.assertEqual(refusal.status_code, 503)
        self.assertEqual(refusal.data, {"error": "step_up_unavailable"})
        self.assertFalse(refusal.has_header("WWW-Authenticate"))


@override_settings(STEP_UP=GATED)
class TestGateInputs(_GateHarness):
    """The default skip_gate policy lets a user with no factor through, so a
    refusal here comes from the input, not the policy."""

    def test_an_anonymous_request_is_challenged(self):
        """An anonymous request gets a 401 challenge, so ``skip_gate`` does not let it
        through."""
        request = self._request()
        request.user = AnonymousUser()

        refusal = self.view.check_step_up(request, "require-auth-toggle")

        self.assertEqual(refusal.status_code, 401)
        self.assertEqual(refusal.data["error"], "step_up_required")

    def test_a_malformed_grant_is_refused_with_a_challenge(self):
        """A value that cannot be a grant is refused, not an error."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        malformed = "not a grant/" + "x" * 300

        refusal = self.view.check_step_up(
            self._request(HTTP_X_STEP_UP_GRANT=malformed), "require-auth-toggle"
        )

        self.assertEqual(refusal.status_code, 401)
        self.assertEqual(refusal.data["error"], "step_up_required")


@override_settings(STEP_UP=GATED)
class TestGateAuditLog(_GateHarness):
    """Gate decisions reach the security audit log, without the grant."""

    def setUp(self):
        super().setUp()
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)

    def _check(self, request):
        with self.assertLogs("audit_logger", level="DEBUG") as captured:
            refusal = self.view.check_step_up(request, "require-auth-toggle")
        return refusal, captured.records

    def _assert_recorded(self, records, action, grant):
        matching = [r for r in records if getattr(r, "formhub_action", None) == action]
        self.assertEqual(len(matching), 1)
        self.assertEqual(matching[0].audit, {"audience": "require-auth-toggle"})
        for record in records:
            self.assertNotIn(grant, record.getMessage())
            self.assertNotIn(grant, str(record.audit))

    def test_a_spent_grant_is_recorded(self):
        """A spent grant writes one audit record that names the audience but not the
        grant."""
        grant = issue_grant(self.user.pk, "require-auth-toggle")

        refusal, records = self._check(self._request({"grant": grant}))

        self.assertIsNone(refusal)
        self._assert_recorded(records, "step-up-grant-spent", grant)

    def test_a_grant_for_another_action_is_recorded_as_rejected(self):
        """A grant for another action is logged as rejected, without its value."""
        grant = issue_grant(self.user.pk, "disable")

        refusal, records = self._check(self._request({"grant": grant}))

        self.assertEqual(refusal.status_code, 401)
        self._assert_recorded(records, "step-up-grant-rejected", grant)

    def test_a_replayed_grant_is_recorded_as_rejected(self):
        """A grant used a second time is logged as rejected, without its value."""
        grant = issue_grant(self.user.pk, "require-auth-toggle")
        self.assertIsNone(
            self.view.check_step_up(
                self._request({"grant": grant}), "require-auth-toggle"
            )
        )

        refusal, records = self._check(self._request({"grant": grant}))

        self.assertEqual(refusal.status_code, 401)
        self._assert_recorded(records, "step-up-grant-rejected", grant)

    @override_settings(STEP_UP={**GATED, "NO_FACTOR_POLICY": "deny_prompt_enrol"})
    def test_an_enrol_required_refusal_is_recorded(self):
        """A refusal that tells the user to enrol writes an audit record."""
        TOTPDevice.objects.filter(user=self.user).delete()

        refusal, records = self._check(self._request())

        self.assertEqual(refusal.data["error"], "enrol_required")
        actions = [getattr(r, "formhub_action", None) for r in records]
        self.assertIn("step-up-enrol-required", actions)

    def test_a_request_without_a_grant_records_no_rejection(self):
        """A request with no grant is challenged but writes no audit record."""
        with self.assertNoLogs("audit_logger", level="DEBUG"):
            refusal = self.view.check_step_up(self._request(), "require-auth-toggle")

        self.assertEqual(refusal.status_code, 401)


class TestLockProjects(TestCase):
    """Tests for ``lock_projects``."""

    def test_locks_each_project_once_in_primary_key_order(self):
        """One query locks them all. None is skipped, and a primary key given
        twice is locked once."""
        with transaction.atomic(), CaptureQueriesContext(connection) as queries:
            lock_projects(5, None, 2, 5)

        self.assertEqual(len(queries), 1)
        self.assertEqual(
            project_and_form_locks(queries),
            [("logger_project", 2), ("logger_project", 5)],
        )


class TestGatedSection(TestCase):
    """Tests for ``gated_section``. Each test starts unpinned."""

    def setUp(self):
        unpin_this_thread()
        self.addCleanup(unpin_this_thread)

    @override_settings(STEP_UP=GATED)
    def test_a_use_master_inside_the_section_leaves_the_thread_unpinned(self):
        """A section built on ``use_master`` would stay pinned here, since the
        inner ``use_master`` overwrites its saved state."""
        with gated_section():
            self.assertTrue(this_thread_is_pinned())
            with use_master:
                pass
            self.assertTrue(this_thread_is_pinned())

        self.assertFalse(this_thread_is_pinned())

    @override_settings(STEP_UP=GATED)
    def test_a_pinned_thread_stays_pinned(self):
        """The section leaves a pin it did not take."""
        pin_this_thread()

        with gated_section():
            pass

        self.assertTrue(this_thread_is_pinned())

    @override_settings(STEP_UP=GATED)
    def test_an_error_in_the_section_leaves_the_thread_unpinned(self):
        """Otherwise the next request on the thread reads the primary too.
        Depends on the ``finally`` in ``gated_section``."""
        self.assertRaises(ValueError, self._raise_in_a_section)
        self.assertFalse(this_thread_is_pinned())

    def _raise_in_a_section(self):
        with gated_section():
            self.assertTrue(this_thread_is_pinned())
            raise ValueError

    @override_settings(STEP_UP={"MODE": "local", "ACTIONS": []})
    def test_the_section_pins_nothing_where_nothing_is_gated(self):
        """Without a gate there is no check to read the primary for."""
        with gated_section():
            self.assertFalse(this_thread_is_pinned())
