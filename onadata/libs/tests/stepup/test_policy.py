# -*- coding: utf-8 -*-
"""Tests for which actions are gated, and how this deployment proves a factor."""

from django.test import SimpleTestCase, TestCase, override_settings

from onadata.libs.stepup.policy import (
    comparable_email,
    eu_consent_path,
    is_gated,
    mode,
    no_factor_policy,
)


@override_settings(STEP_UP={"ACTIONS": {"require-auth-toggle"}})
class TestPolicy(TestCase):
    def test_only_listed_actions_are_gated(self):
        """An action is gated only when ``ACTIONS`` lists it."""
        self.assertTrue(is_gated("require-auth-toggle"))
        self.assertFalse(is_gated("something-else"))

    @override_settings(STEP_UP={})
    def test_an_unconfigured_deployment_behaves_as_before(self):
        """A deployment that has not opted in gates nothing, uses the local
        dialect and lets users without a factor through."""
        self.assertFalse(is_gated("require-auth-toggle"))
        self.assertEqual(mode(), "local")
        self.assertEqual(no_factor_policy(), "skip_gate")

    @override_settings(
        STEP_UP={"ACTIONS": "change-email"},
        EU_CONSENT_METADATA_PATH="eu_citizen_consent",
    )
    def test_a_string_setting_is_one_entry_not_its_characters(self):
        """A string in ``ACTIONS`` or the consent path is one entry, not many
        characters."""
        self.assertTrue(is_gated("change-email"))
        self.assertFalse(is_gated("c"))
        self.assertEqual(eu_consent_path(), ("eu_citizen_consent",))

    @override_settings(STEP_UP={"ACTIONS": None})
    def test_actions_that_are_not_a_collection_gate_nothing(self):
        """The policy reads it as empty instead of raising, so the startup
        check can report it."""
        self.assertFalse(is_gated("change-email"))

    @override_settings(STEP_UP=["change-email"])
    def test_a_setting_that_is_not_a_dict_gates_nothing(self):
        """The policy reads it as unconfigured, and stepup.E001 reports it."""
        self.assertFalse(is_gated("change-email"))
        self.assertEqual(mode(), "local")

    @override_settings(STEP_UP={"ACTIONS": ["change-email", ["publish-data"]]})
    def test_entries_that_are_not_strings_are_skipped(self):
        """An unhashable entry would otherwise crash every gate."""
        self.assertTrue(is_gated("change-email"))
        self.assertFalse(is_gated("publish-data"))


class TestComparableEmail(SimpleTestCase):
    """``comparable_email`` folds an address as the ona-oidc binding does."""

    def test_ascii_case_does_not_count(self):
        """Login finds an account by address whatever its ASCII case."""
        self.assertEqual(comparable_email("Kim@Example.ORG"), "kim@example.org")
        self.assertEqual(comparable_email(None), "")

    def test_blanks_count(self):
        """The ona-oidc binding and login do not trim an address, so a stored
        address with a blank is not the same as the trimmed one."""
        self.assertNotEqual(
            comparable_email(" kim@example.org "), comparable_email("kim@example.org")
        )

    def test_only_ascii_letters_are_folded(self):
        """The ona-oidc binding folds only ASCII letters. ``str.lower`` also
        maps the Kelvin sign U+212A to ``k`` and U+00C4 to U+00E4, so it would
        call two addresses the same that the binding tells apart."""
        self.assertNotEqual(
            comparable_email("\u212aim@example.org"),
            comparable_email("kim@example.org"),
        )
        self.assertNotEqual(
            comparable_email("\u00c4nn@example.org"),
            comparable_email("\u00e4nn@example.org"),
        )
