# -*- coding: utf-8 -*-
"""Tests for what a deployment reports it can manage about credentials."""

from django.test import TestCase, override_settings

from onadata.libs.stepup.capabilities import (
    account_capabilities,
    onadata_manages_second_factor,
)

SERVERS = {"kc": {"STEP_UP": {"CLAIM": "acr"}}}

#: ENABLE_TWO_FACTOR is on, so the two-factor controls are off because the
#: provider owns the factor, not because two-factor is off.
FEDERATED = {
    "ENABLE_TWO_FACTOR": True,
    "STEP_UP": {"MODE": "federated"},
    "OPENID_CONNECT_AUTH_SERVERS": SERVERS,
    "STEP_UP_IDP_NAME": "",
}


@override_settings(STEP_UP={"MODE": "local"}, ENABLE_TWO_FACTOR=False)
class TestTwoFactorDisabled(TestCase):
    """A deployment that never enabled two-factor manages none of it.

    /api/v1/totp/* answers 404 there, so no two-factor control is available.
    """

    def test_the_two_factor_controls_are_all_unavailable(self):
        """Each control is off."""
        capabilities = account_capabilities()["twoFactor"]

        for control in ("enroll", "disable", "recoveryCodes", "verify"):
            with self.subTest(control=control):
                self.assertFalse(capabilities[control])

    def test_an_organisation_cannot_require_two_factor(self):
        """An organisation cannot require two-factor."""
        self.assertFalse(account_capabilities()["orgTwoFactorRequirement"])

    def test_changing_a_password_is_unaffected(self):
        """OnaData still owns the password when two-factor is off."""
        self.assertTrue(account_capabilities()["password"]["change"])


class TestAccountCapabilities(TestCase):
    # ENABLE_TWO_FACTOR is pinned because two-factor is off by default. This
    # case tests who manages two-factor, not whether it is on.
    @override_settings(STEP_UP={"MODE": "local"}, ENABLE_TWO_FACTOR=True)
    def test_onadata_owning_identity_can_manage_everything(self):
        """Local mode with two-factor on offers every control."""
        caps = account_capabilities()

        self.assertTrue(caps["password"]["change"])
        self.assertEqual(caps["twoFactor"]["managedBy"], "onadata")
        self.assertTrue(caps["twoFactor"]["enroll"])
        self.assertEqual(caps["identityProvider"], "")
        self.assertTrue(caps["orgTwoFactorRequirement"])

    @override_settings(**FEDERATED)
    def test_a_federated_deployment_manages_no_credentials(self):
        """There is no OnaData password to change and no factor to enrol.
        The provider is reported unnamed unless the deployment names it.
        """
        caps = account_capabilities()

        self.assertFalse(caps["password"]["change"])
        self.assertEqual(caps["twoFactor"]["managedBy"], "idp")
        self.assertFalse(caps["twoFactor"]["enroll"])
        self.assertFalse(caps["twoFactor"]["disable"])
        self.assertFalse(caps["twoFactor"]["recoveryCodes"])
        self.assertFalse(caps["twoFactor"]["verify"])
        self.assertEqual(caps["identityProvider"], "")
        self.assertFalse(caps["orgTwoFactorRequirement"])

    @override_settings(**FEDERATED)
    def test_an_organisation_cannot_require_two_factor_under_a_provider(self):
        """The provider checks the factor, so OnaData cannot enforce an
        organisation's requirement."""
        self.assertFalse(account_capabilities()["orgTwoFactorRequirement"])

    @override_settings(**{**FEDERATED, "STEP_UP_IDP_NAME": "Acme SSO"})
    def test_a_deployment_fronts_a_name_its_users_recognise(self):
        """``STEP_UP_IDP_NAME`` is what the client shows."""
        self.assertEqual(account_capabilities()["identityProvider"], "Acme SSO")


class TestOnaDataManagesSecondFactor(TestCase):
    """Only local mode with ``ENABLE_TWO_FACTOR`` on enrols and checks the
    factor in OnaData."""

    def test_each_deployment(self):
        """True only for local mode with two-factor on."""
        for step_up, enabled, expected in (
            ({"MODE": "local"}, True, True),
            ({"MODE": "local"}, False, False),
            ({"MODE": "federated"}, True, False),
            ({"MODE": "unknown"}, True, False),
        ):
            with self.subTest(step_up=step_up, enabled=enabled), override_settings(
                STEP_UP=step_up, ENABLE_TWO_FACTOR=enabled
            ):
                self.assertIs(onadata_manages_second_factor(), expected)

    @override_settings(STEP_UP={"MODE": "local"}, ENABLE_TWO_FACTOR=1)
    def test_a_truthy_setting_reads_as_true(self):
        """A truthy ``ENABLE_TWO_FACTOR`` that is not a bool reads as True,
        so clients receive a JSON boolean."""
        self.assertIs(onadata_manages_second_factor(), True)
        self.assertIs(account_capabilities()["orgTwoFactorRequirement"], True)
