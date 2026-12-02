# -*- coding: utf-8 -*-
"""Tests for an organisation requiring two-factor for its protected actions."""

from django.test import TestCase, override_settings

from django_otp.plugins.otp_totp.models import TOTPDevice

from onadata.libs.stepup.gate import (
    ENROL_REQUIRED,
    STEP_UP_REQUIRED,
    change_refusal,
    refusal_reason,
)
from onadata.libs.stepup.organizations import organization_requirement
from onadata.libs.stepup.policy import (
    GATE_GRANT_ORG_ADMIN,
    GATE_INVITE_PROJECT_ADMIN,
    GATE_ORG_TWO_FACTOR_POLICY,
    GATE_REMOVE_ORG_ADMIN,
    GATE_SHARE_FORM_ADMIN,
    GATE_SHARE_PROJECT_ADMIN,
    GATE_SHARE_TEAM_ADMIN,
    GATE_TRANSFER_PROJECT,
    KNOWN_ACTIONS,
    ORG_SCOPED_ACTIONS,
    requires_two_factor,
)
from onadata.libs.tests.stepup.test_organizations import OrgHarness

SKIP_GATE = {
    "MODE": "local",
    "NO_FACTOR_POLICY": "skip_gate",
    "ACTIONS": ["publish-data", "share-project-admin", "change-password"],
}

ACCOUNT_ONLY_ACTIONS = {
    "privacy-consent",
    "regenerate-api-key",
    "regenerate-odk-token",
    "change-email",
    "change-password",
    "change-username",
    "authorize-oauth-app",
}


class TestOrgScopedActions(TestCase):
    def test_account_only_actions_are_not_org_scoped(self):
        """Account only actions are not org scoped."""
        self.assertLessEqual(ACCOUNT_ONLY_ACTIONS, KNOWN_ACTIONS)
        self.assertFalse(ACCOUNT_ONLY_ACTIONS & ORG_SCOPED_ACTIONS)
        self.assertEqual(ORG_SCOPED_ACTIONS, KNOWN_ACTIONS - ACCOUNT_ONLY_ACTIONS)


class TestRequiresTwoFactor(TestCase):
    def test_a_listed_action_is_covered(self):
        """A listed action is covered."""
        self.assertTrue(requires_two_factor(["publish-data"], "publish-data"))
        self.assertFalse(requires_two_factor(["publish-data"], "rotate-org-key"))

    def test_all_covers_every_org_scoped_action(self):
        """``"all"`` covers every org scoped action."""
        for action in ORG_SCOPED_ACTIONS:
            self.assertTrue(requires_two_factor(["all"], action), action)

    def test_all_does_not_cover_account_actions(self):
        """``"all"`` does not cover account actions."""
        self.assertTrue(requires_two_factor(["all"], "publish-data"))
        for action in ACCOUNT_ONLY_ACTIONS:
            self.assertFalse(requires_two_factor(["all"], action), action)

    def test_any_requirement_covers_changing_itself_removing_owners_and_moving(
        self,
    ):
        """Any requirement covers changing itself, removing owners,
        transferring what it protects and appointing owners or managers."""
        for action in (
            GATE_ORG_TWO_FACTOR_POLICY,
            GATE_REMOVE_ORG_ADMIN,
            GATE_TRANSFER_PROJECT,
            GATE_GRANT_ORG_ADMIN,
            GATE_SHARE_PROJECT_ADMIN,
            GATE_SHARE_FORM_ADMIN,
            GATE_SHARE_TEAM_ADMIN,
            GATE_INVITE_PROJECT_ADMIN,
        ):
            with self.subTest(action=action):
                self.assertFalse(requires_two_factor([], action))
                self.assertTrue(requires_two_factor(["publish-data"], action))

    def test_a_malformed_value_covers_nothing(self):
        """The field is validated on write, but a value set elsewhere must
        not crash every gate."""
        self.assertTrue(requires_two_factor(["publish-data"], "publish-data"))
        for value in (None, "publish-data", "all", {"publish-data": True}, 3):
            self.assertFalse(requires_two_factor(value, "publish-data"), value)


@override_settings(STEP_UP=SKIP_GATE)
class TestRefusalReasonWithOwners(OrgHarness):
    """``skip_gate`` lets a user with no factor through, unless an
    organisation owning the target requires two-factor for the action."""

    def test_a_requiring_organisation_refuses_a_user_with_no_factor(self):
        """A requiring organisation refuses a user with no factor."""
        self.assertIsNone(
            refusal_reason(self._request(), "publish-data", (self.org_user,))
        )
        self._require(["publish-data"])

        reason = refusal_reason(self._request(), "publish-data", (self.org_user,))

        self.assertEqual(reason, ENROL_REQUIRED)

    def test_the_refusal_is_audited(self):
        """The refusal is audited."""
        self._require(["publish-data"])

        with self.assertLogs("audit_logger", level="DEBUG") as captured:
            reason = refusal_reason(self._request(), "publish-data", (self.org_user,))

        self.assertEqual(reason, ENROL_REQUIRED)
        records = [
            r
            for r in captured.records
            if getattr(r, "formhub_action", None) == "step-up-enrol-required"
        ]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].audit, {"audience": "publish-data"})
        self.assertIn("denoinc", records[0].getMessage())

    def test_the_refusal_audits_the_action_the_organisation_requires(self):
        """A covered change that the organisation requires is the one
        audited, not the first gated change."""
        self._require(["share-project-admin"])

        with self.assertLogs("audit_logger", level="DEBUG") as captured:
            reason = refusal_reason(
                self._request(),
                "publish-data",
                (self.org_user,),
                covers=(("share-project-admin", True),),
            )

        self.assertEqual(reason, ENROL_REQUIRED)
        (record,) = [
            r
            for r in captured.records
            if getattr(r, "formhub_action", None) == "step-up-enrol-required"
        ]
        self.assertEqual(record.audit, {"audience": "share-project-admin"})
        self.assertIn("share-project-admin", record.getMessage())

    def test_an_action_the_organisation_does_not_list_proceeds(self):
        """An action the organisation does not list proceeds."""
        self._require(["share-project-admin"])
        self.assertEqual(
            refusal_reason(self._request(), "share-project-admin", (self.org_user,)),
            ENROL_REQUIRED,
        )

        self.assertIsNone(
            refusal_reason(self._request(), "publish-data", (self.org_user,))
        )

    def test_a_covered_change_the_organisation_requires_refuses(self):
        # One grant covers every gated change in such a request, but the
        # organisation's rule applies to each of them.
        """A covered change the organisation requires refuses."""
        self._require(["share-project-admin"])
        self.assertIsNone(
            refusal_reason(self._request(), "publish-data", (self.org_user,))
        )

        reason = refusal_reason(
            self._request(),
            "publish-data",
            (self.org_user,),
            covers=(("share-project-admin", True),),
        )

        self.assertEqual(reason, ENROL_REQUIRED)

    def test_a_covered_change_that_does_not_happen_is_ignored(self):
        """A covered change that does not happen is ignored."""
        self._require(["share-project-admin"])

        reason = refusal_reason(
            self._request(),
            "publish-data",
            (self.org_user,),
            covers=(("share-project-admin", False),),
        )

        self.assertIsNone(reason)

    def test_without_owners_nothing_changes(self):
        """Without owners nothing changes."""
        self._require(["all"])
        self.assertEqual(
            refusal_reason(self._request(), "publish-data", (self.org_user,)),
            ENROL_REQUIRED,
        )

        self.assertIsNone(refusal_reason(self._request(), "publish-data"))

    def test_all_leaves_account_actions_alone(self):
        """``"all"`` leaves account actions alone."""
        self._require(["all"])
        self.assertEqual(
            refusal_reason(self._request(), "publish-data", (self.org_user,)),
            ENROL_REQUIRED,
        )

        self.assertIsNone(
            refusal_reason(self._request(), "change-password", (self.org_user,))
        )

    def test_an_action_the_deployment_does_not_gate_proceeds(self):
        """The organisation setting applies only to actions the deployment
        gates."""
        self._require(["all"])
        self.assertEqual(
            refusal_reason(self._request(), "publish-data", (self.org_user,)),
            ENROL_REQUIRED,
        )

        self.assertIsNone(
            refusal_reason(self._request(), "transfer-project", (self.org_user,))
        )

    def test_a_user_with_a_factor_is_challenged_as_before(self):
        """A user with a factor is challenged as before."""
        self._require(["publish-data"])
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)

        reason = refusal_reason(self._request(), "publish-data", (self.org_user,))

        self.assertEqual(reason, STEP_UP_REQUIRED)

    def test_change_refusal_passes_owners_on(self):
        """Change refusal passes owners on."""
        self._require(["publish-data"])
        changes = (("publish-data", True), ("share-project-admin", False))
        self.assertEqual(
            change_refusal(self._request(), changes), (None, ["publish-data"])
        )

        reason, audiences = change_refusal(
            self._request(), changes, owners=(self.org_user,)
        )

        self.assertEqual(reason, ENROL_REQUIRED)
        self.assertEqual(audiences, ["publish-data"])

    def test_change_refusal_checks_every_change_of_a_user_with_no_factor(self):
        """A requirement on any of the changes refuses them all."""
        changes = (("publish-data", True), ("share-project-admin", True))
        self.assertEqual(
            change_refusal(self._request(), changes, owners=(self.org_user,)),
            (None, ["publish-data", "share-project-admin"]),
        )
        self._require(["share-project-admin"])

        reason, audiences = change_refusal(
            self._request(), changes, owners=(self.org_user,)
        )

        self.assertEqual(reason, ENROL_REQUIRED)
        self.assertEqual(audiences, ["publish-data", "share-project-admin"])

    @override_settings(STEP_UP={**SKIP_GATE, "NO_FACTOR_POLICY": "deny_prompt_enrol"})
    def test_deny_prompt_enrol_still_refuses_without_a_requirement(self):
        """``deny_prompt_enrol`` still refuses without a requirement."""
        self.assertIsNone(organization_requirement((self.org_user,), "publish-data"))

        reason = refusal_reason(self._request(), "publish-data", (self.org_user,))

        self.assertEqual(reason, ENROL_REQUIRED)


@override_settings(STEP_UP={**SKIP_GATE, "MODE": "federated"})
class TestFederatedModeIgnoresTheOrganisation(OrgHarness):
    """A federated deployment challenges every user and lets the identity
    provider decide, so the organisation setting does not change the
    answer."""

    def test_a_user_with_no_local_factor_is_challenged_not_refused(self):
        """A user with no local factor is challenged not refused."""
        self.assertEqual(
            refusal_reason(self._request(), "publish-data"), STEP_UP_REQUIRED
        )
        self._require(["all"])

        reason = refusal_reason(self._request(), "publish-data", (self.org_user,))

        self.assertEqual(reason, STEP_UP_REQUIRED)
