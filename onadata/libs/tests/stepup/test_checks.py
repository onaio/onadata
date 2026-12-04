"""Tests for module onadata.libs.stepup.checks"""

from django.core.checks import run_checks
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from onadata.libs.stepup.checks import (
    STEP_UP_CHECK_TAG,
    check_federated_step_up_binds_by_email,
    check_federated_step_up_gates_email,
    check_federated_step_up_has_a_popup_origin,
    check_federated_step_up_has_a_server,
    check_oauth_approval_can_step_up,
    check_org_two_factor_requirement_is_guarded,
    check_removed_enrolment_password_setting,
    check_step_up_actions_are_known,
    check_step_up_has_two_factor_enabled,
    check_step_up_is_well_formed,
    check_step_up_mode_is_known,
    check_step_up_no_factor_policy_is_known,
    check_step_up_not_silently_bypassable,
    require_valid_step_up_settings,
)

ALL_CHECKS = (
    check_federated_step_up_binds_by_email,
    check_federated_step_up_gates_email,
    check_federated_step_up_has_a_popup_origin,
    check_federated_step_up_has_a_server,
    check_oauth_approval_can_step_up,
    check_org_two_factor_requirement_is_guarded,
    check_removed_enrolment_password_setting,
    check_step_up_actions_are_known,
    check_step_up_has_two_factor_enabled,
    check_step_up_is_well_formed,
    check_step_up_mode_is_known,
    check_step_up_no_factor_policy_is_known,
    check_step_up_not_silently_bypassable,
)


def _servers(**step_up):
    return {"idp": {"STEP_UP": {"REDIRECT_URI": "https://app.test/cb", **step_up}}}


def _complete_servers():
    """A provider whose ``STEP_UP`` block passes ona-oidc's ``oidc.E003``."""
    return {
        "idp": {
            "AUTHORIZATION_ENDPOINT": "https://idp.test/auth",
            "TOKEN_ENDPOINT": "https://idp.test/token",
            "STEP_UP": {
                "CLAIM": "acr",
                "MAX_AGE": 0,
                "REDIRECT_URI": "https://app.test/cb",
                "SATISFIED_BY": ["gold"],
            },
        }
    }


def _start_error():
    """The error that stops the start, or ``""``."""
    try:
        require_valid_step_up_settings()
    except ImproperlyConfigured as error:
        return str(error)
    return ""


class TestRequireValidStepUpSettings(SimpleTestCase):
    """The WSGI module calls this, because a WSGI server runs no checks."""

    @override_settings(STEP_UP={"ACTIONS": ["change-emial"], "MODE": "local"})
    def test_an_error_stops_the_start(self):
        """A step-up error, here an unknown action, raises ``ImproperlyConfigured``."""
        with self.assertRaisesMessage(ImproperlyConfigured, "stepup.E002"):
            require_valid_step_up_settings()

    @override_settings(
        STEP_UP={"ACTIONS": ["change-emial"], "MODE": "local"},
        SILENCED_SYSTEM_CHECKS=["stepup.E002"],
    )
    def test_a_silenced_error_does_not_stop_the_start(self):
        """An error listed in ``SILENCED_SYSTEM_CHECKS`` does not raise."""
        require_valid_step_up_settings()

    @override_settings(
        ENABLE_TWO_FACTOR=True,
        STEP_UP={
            "ACTIONS": ["change-email"],
            "MODE": "local",
            "NO_FACTOR_POLICY": "skip_gate",
        },
    )
    def test_a_warning_does_not_stop_the_start(self):
        """A warning such as ``stepup.W001`` is reported but does not raise."""
        ids = {message.id for message in run_checks(tags=[STEP_UP_CHECK_TAG])}
        self.assertIn("stepup.W001", ids)

        require_valid_step_up_settings()

    @override_settings(
        STEP_UP={"ACTIONS": ["change-email"], "MODE": "federated"},
        OPENID_CONNECT_AUTH_SERVERS={
            "idp": {"STEP_UP": {"REDIRECT_URI": "https://app.test/cb"}}
        },
        STEP_UP_POPUP_ORIGIN="https://app.test",
    )
    def test_an_error_in_the_providers_step_up_block_stops_the_start(self):
        """ona-oidc tags ``oidc.E003`` as a security check, not a step-up
        one."""
        step_up_ids = {m.id for m in run_checks(tags=[STEP_UP_CHECK_TAG])}
        self.assertNotIn("oidc.E003", step_up_ids)

        with self.assertRaisesMessage(ImproperlyConfigured, "oidc.E003"):
            require_valid_step_up_settings()

    @override_settings(
        STEP_UP={"ACTIONS": ["change-email"], "MODE": "federated"},
        OPENID_CONNECT_AUTH_SERVERS={},
    )
    def test_federated_step_up_with_no_server_stops_the_start(self):
        """Every gated action would answer 503."""
        with self.assertRaisesMessage(ImproperlyConfigured, "stepup.E004"):
            require_valid_step_up_settings()

    @override_settings(
        STEP_UP={"ACTIONS": ["change-email"], "MODE": "federated"},
        OPENID_CONNECT_AUTH_SERVERS=_complete_servers(),
    )
    def test_an_unusable_popup_origin_stops_the_start(self):
        """``stepup.W010`` sees only that ``STEP_UP_POPUP_ORIGIN`` is set.
        ona-oidc's ``oidc.E003`` reports a value that is not an origin."""
        with override_settings(STEP_UP_POPUP_ORIGIN="https://app.test"):
            self.assertEqual(_start_error(), "")

        with override_settings(STEP_UP_POPUP_ORIGIN="app.test"):
            self.assertEqual(check_federated_step_up_has_a_popup_origin(), [])
            error = _start_error()

        self.assertIn("oidc.E003", error)
        self.assertIn("STEP_UP_POPUP_ORIGIN must be an http or https origin", error)

    def test_every_step_up_check_carries_the_tag(self):
        """Each step-up check carries the tag, so the start-up check runs it."""
        for check in ALL_CHECKS:
            self.assertIn(STEP_UP_CHECK_TAG, check.tags, check.__name__)


class TestTwoFactorEnabled(SimpleTestCase):
    """Local step-up needs the two-factor endpoints that mint its grants."""

    @override_settings(
        ENABLE_TWO_FACTOR=False,
        STEP_UP={"ACTIONS": {"require-auth-toggle"}, "MODE": "local"},
    )
    def test_gating_with_two_factor_off_is_reported(self):
        """Local gates with ``ENABLE_TWO_FACTOR`` off give ``stepup.W004``."""
        warnings = check_step_up_has_two_factor_enabled()

        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0].id, "stepup.W004")

    @override_settings(
        ENABLE_TWO_FACTOR=True,
        STEP_UP={"ACTIONS": {"require-auth-toggle"}, "MODE": "local"},
    )
    def test_two_factor_on_is_silent(self):
        """Local gates with two-factor on give no warning."""
        self.assertEqual(check_step_up_has_two_factor_enabled(), [])

    @override_settings(
        ENABLE_TWO_FACTOR=False,
        STEP_UP={"ACTIONS": {"require-auth-toggle"}, "MODE": "federated"},
    )
    def test_federated_mode_is_not_reported(self):
        """Federated grants come from the provider, not /api/v1/totp."""
        self.assertEqual(check_step_up_has_two_factor_enabled(), [])

    @override_settings(
        ENABLE_TWO_FACTOR=False,
        STEP_UP={"ACTIONS": set(), "MODE": "local"},
    )
    def test_gating_nothing_is_silent(self):
        """An empty ``ACTIONS`` gives no warning, even with two-factor off."""
        self.assertEqual(check_step_up_has_two_factor_enabled(), [])


class TestModeIsKnown(SimpleTestCase):
    """MODE must name a topology, not a typo that silently picks federated."""

    @override_settings(STEP_UP={"MODE": "fedarated"})
    def test_an_unknown_mode_is_reported(self):
        """A misspelt ``MODE`` gives ``stepup.W003``, which names the bad value."""
        warnings = check_step_up_mode_is_known()

        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0].id, "stepup.W003")
        self.assertIn("fedarated", warnings[0].msg)

    @override_settings(STEP_UP={"MODE": "local"})
    def test_local_is_silent(self):
        """A ``MODE`` of ``local`` gives no warning."""
        self.assertEqual(check_step_up_mode_is_known(), [])

    @override_settings(STEP_UP={"MODE": "federated"})
    def test_federated_is_silent(self):
        """A ``MODE`` of ``federated`` gives no warning."""
        self.assertEqual(check_step_up_mode_is_known(), [])

    @override_settings(STEP_UP={"ACTIONS": set()})
    def test_the_default_mode_is_silent(self):
        """No MODE set falls back to 'local', which must not warn."""
        self.assertEqual(check_step_up_mode_is_known(), [])


class TestNotSilentlyBypassable(SimpleTestCase):
    """skip_gate with gated actions lets users with no factor through. That
    is a valid rollout choice, but it must not be silent."""

    @override_settings(
        STEP_UP={
            "ACTIONS": {"require-auth-toggle"},
            "NO_FACTOR_POLICY": "skip_gate",
        }
    )
    def test_skip_gate_with_actions_is_reported(self):
        """``skip_gate`` with a gated action gives ``stepup.W001``, which names the
        action."""
        warnings = check_step_up_not_silently_bypassable()

        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0].id, "stepup.W001")
        self.assertIn("require-auth-toggle", warnings[0].msg)

    @override_settings(
        STEP_UP={
            "ACTIONS": {"require-auth-toggle"},
            "NO_FACTOR_POLICY": "deny_prompt_enrol",
        }
    )
    def test_deny_prompt_enrol_is_silent(self):
        """``deny_prompt_enrol`` lets no user past a gate, so it gives no warning."""
        self.assertEqual(check_step_up_not_silently_bypassable(), [])

    @override_settings(STEP_UP={"ACTIONS": set(), "NO_FACTOR_POLICY": "skip_gate"})
    def test_gating_nothing_is_silent(self):
        """``skip_gate`` with no gated action bypasses nothing, so it gives no
        warning."""
        self.assertEqual(check_step_up_not_silently_bypassable(), [])

    @override_settings(
        STEP_UP={
            "ACTIONS": {"require-auth-toggle"},
            "MODE": "federated",
            "NO_FACTOR_POLICY": "skip_gate",
        }
    )
    def test_federated_mode_is_silent(self):
        """Federated mode always challenges, so skip_gate bypasses nothing."""
        self.assertEqual(check_step_up_not_silently_bypassable(), [])


class TestFederatedStepUpGatesEmail(SimpleTestCase):
    """Federated step-up matches the provider's token to the account's email,
    so an ungated email change is a way around every gate."""

    @override_settings(STEP_UP={"MODE": "federated", "ACTIONS": ["regenerate-api-key"]})
    def test_an_ungated_email_change_is_reported(self):
        """Federated mode that does not gate ``change-email`` gives ``stepup.W006``."""
        warnings = check_federated_step_up_gates_email()

        self.assertEqual([w.id for w in warnings], ["stepup.W006"])

    @override_settings(
        STEP_UP={
            "MODE": "federated",
            "ACTIONS": ["regenerate-api-key", "change-email"],
        }
    )
    def test_a_gated_email_change_is_silent(self):
        """Federated mode that gates ``change-email`` gives no warning."""
        self.assertEqual(check_federated_step_up_gates_email(), [])

    @override_settings(STEP_UP={"MODE": "local", "ACTIONS": ["regenerate-api-key"]})
    def test_local_mode_is_silent(self):
        """Local mode does not match a token to the email, so it gives no warning."""
        self.assertEqual(check_federated_step_up_gates_email(), [])

    @override_settings(
        STEP_UP={"MODE": "federated", "ACTIONS": ["regenerate-api-key"]},
        OPENID_CONNECT_AUTH_SERVERS=_servers(SUBJECT_FIELD="username"),
    )
    def test_a_binding_to_another_field_is_silent(self):
        """``stepup.W007`` reports that binding instead."""
        self.assertEqual(check_federated_step_up_gates_email(), [])


class TestFederatedStepUpBindsByEmail(SimpleTestCase):
    """Of the fields step-up can identify the user by, only the email is
    gated against change."""

    @override_settings(
        STEP_UP={"MODE": "federated", "ACTIONS": ["change-email"]},
        OPENID_CONNECT_AUTH_SERVERS=_servers(SUBJECT_FIELD="username"),
    )
    def test_a_username_binding_is_reported(self):
        """A server that binds by ``username`` gives ``stepup.W007`` when renames are
        ungated."""
        warnings = check_federated_step_up_binds_by_email()

        self.assertEqual([w.id for w in warnings], ["stepup.W007"])

    @override_settings(
        STEP_UP={"MODE": "federated", "ACTIONS": ["change-email"]},
        OPENID_CONNECT_AUTH_SERVERS=_servers(),
    )
    def test_the_default_email_binding_is_silent(self):
        """A server with the default email binding gives no warning."""
        self.assertEqual(check_federated_step_up_binds_by_email(), [])

    @override_settings(
        STEP_UP={"MODE": "federated", "ACTIONS": ["change-username"]},
        OPENID_CONNECT_AUTH_SERVERS=_servers(SUBJECT_FIELD="username"),
    )
    def test_a_username_binding_with_a_gated_rename_is_silent(self):
        """A rename needs a grant, so the binding cannot be repointed."""
        self.assertEqual(check_federated_step_up_binds_by_email(), [])

    @override_settings(
        STEP_UP={"MODE": "local", "ACTIONS": ["change-email"]},
        OPENID_CONNECT_AUTH_SERVERS=_servers(SUBJECT_FIELD="username"),
    )
    def test_local_mode_is_silent(self):
        """Local mode ignores the server binding, so it gives no warning."""
        self.assertEqual(check_federated_step_up_binds_by_email(), [])


class TestRemovedEnrolmentPasswordSetting(SimpleTestCase):
    """The removed opt-out does nothing. Enrolment always needs the password,
    so users without one cannot enrol."""

    @override_settings(TWO_FACTOR_ENROLMENT_REQUIRES_PASSWORD=False)
    def test_a_leftover_opt_out_is_reported(self):
        """A leftover ``TWO_FACTOR_ENROLMENT_REQUIRES_PASSWORD`` gives
        ``stepup.W005``."""
        warnings = check_removed_enrolment_password_setting()

        self.assertEqual(len(warnings), 1)
        self.assertEqual(warnings[0].id, "stepup.W005")

    def test_an_absent_setting_is_silent(self):
        """When the removed setting is absent, the check gives no warning."""
        self.assertEqual(check_removed_enrolment_password_setting(), [])


class TestStepUpIsWellFormed(SimpleTestCase):
    """A STEP_UP the policy cannot read gates nothing, so it is an error."""

    def _ids(self):
        return [message.id for message in check_step_up_is_well_formed()]

    def _every_check_runs(self):
        """No check may crash on the setting it exists to report."""
        return [message.id for check in ALL_CHECKS for message in check()]

    @override_settings(STEP_UP=["change-email"])
    def test_a_setting_that_is_not_a_dict_is_reported(self):
        """A list where the dict belongs reads as gating nothing."""
        self.assertEqual(self._ids(), ["stepup.E001"])
        self.assertIn("stepup.E001", self._every_check_runs())

    @override_settings(STEP_UP={"ACTIONS": None})
    def test_actions_that_are_not_a_collection_are_reported(self):
        """The checks report None instead of raising TypeError."""
        self.assertEqual(self._ids(), ["stepup.E001"])
        self.assertIn("stepup.E001", self._every_check_runs())

    @override_settings(STEP_UP={"ACTIONS": ["change-email", ["change-password"]]})
    def test_actions_that_are_not_strings_are_reported(self):
        """The policy skips a nested list because it is unhashable."""
        self.assertEqual(self._ids(), ["stepup.E001"])
        self.assertIn("stepup.E001", self._every_check_runs())

    @override_settings(STEP_UP={"ACTIONS": {"change-email": True}})
    def test_actions_given_as_a_dict_are_reported(self):
        """A dict would gate its keys, which is unlikely to be what was meant."""
        self.assertEqual(self._ids(), ["stepup.E001"])

    @override_settings(STEP_UP={"MODE": ["local"]})
    def test_an_unhashable_mode_is_reported_rather_than_raised(self):
        """Membership of a list in a frozenset raises TypeError."""
        self.assertEqual(
            [message.id for message in check_step_up_mode_is_known()],
            ["stepup.W003"],
        )

    @override_settings(STEP_UP={"ACTIONS": ["change-email"], "MODE": "local"})
    def test_a_list_of_actions_is_silent(self):
        """A well-formed setting is not reported."""
        self.assertEqual(self._ids(), [])

    @override_settings(STEP_UP={"ACTIONS": "change-email"})
    def test_a_single_action_as_a_string_is_silent(self):
        """The policy reads a bare string as one action."""
        self.assertEqual(self._ids(), [])

    @override_settings(STEP_UP=None)
    def test_an_unset_setting_is_silent(self):
        """A deployment that never configured step-up is not reported."""
        self.assertEqual(self._ids(), [])


class TestStepUpActionsAreKnown(SimpleTestCase):
    """An action name no gate checks protects nothing, in either mode."""

    @override_settings(STEP_UP={"ACTIONS": ["change-emial"], "MODE": "local"})
    def test_an_unknown_action_is_reported_in_local_mode(self):
        """A typo leaves the intended action ungated."""
        errors = check_step_up_actions_are_known()

        self.assertEqual([e.id for e in errors], ["stepup.E002"])
        self.assertTrue(errors[0].is_serious())
        self.assertIn("change-emial", errors[0].msg)

    @override_settings(STEP_UP={"ACTIONS": ["change-emial"], "MODE": "federated"})
    def test_an_unknown_action_is_reported_in_federated_mode(self):
        """Federated mode has no other check that would catch it."""
        errors = check_step_up_actions_are_known()

        self.assertEqual([e.id for e in errors], ["stepup.E002"])

    @override_settings(
        STEP_UP={"ACTIONS": ["change-email", "publish-data"], "MODE": "federated"}
    )
    def test_known_actions_are_silent(self):
        """Real action names are not reported."""
        self.assertEqual(check_step_up_actions_are_known(), [])


class TestNoFactorPolicyIsKnown(SimpleTestCase):
    """An unrecognised NO_FACTOR_POLICY refuses users with no factor for a
    reason no one chose."""

    @override_settings(STEP_UP={"NO_FACTOR_POLICY": "deny"})
    def test_an_unknown_policy_is_reported(self):
        """A misspelt policy refuses users with no factor."""
        warnings = check_step_up_no_factor_policy_is_known()

        self.assertEqual([w.id for w in warnings], ["stepup.W008"])
        self.assertIn("deny", warnings[0].msg)

    @override_settings(STEP_UP={"NO_FACTOR_POLICY": "deny_prompt_enrol"})
    def test_deny_prompt_enrol_is_silent(self):
        """A known policy is not reported."""
        self.assertEqual(check_step_up_no_factor_policy_is_known(), [])

    @override_settings(STEP_UP={})
    def test_the_default_policy_is_silent(self):
        """An unset policy falls back to skip_gate, which is known."""
        self.assertEqual(check_step_up_no_factor_policy_is_known(), [])


class TestOAuthApprovalCanStepUp(SimpleTestCase):
    """The OAuth pages cannot run a challenge, so gating them refuses every
    approval the gate challenges."""

    @override_settings(STEP_UP={"ACTIONS": ["authorize-oauth-app"], "MODE": "local"})
    def test_gating_oauth_approval_is_reported(self):
        """A gate on ``authorize-oauth-app`` in local mode gives ``stepup.W009``."""
        warnings = check_oauth_approval_can_step_up()

        self.assertEqual([w.id for w in warnings], ["stepup.W009"])

    @override_settings(
        STEP_UP={"ACTIONS": ["authorize-oauth-app"], "MODE": "federated"}
    )
    def test_federated_mode_is_reported_too(self):
        """A gate on ``authorize-oauth-app`` in federated mode gives ``stepup.W009``
        too."""
        self.assertEqual(
            [w.id for w in check_oauth_approval_can_step_up()], ["stepup.W009"]
        )

    @override_settings(STEP_UP={"ACTIONS": ["change-email"], "MODE": "local"})
    def test_other_gates_are_silent(self):
        """Gates on other actions give no OAuth warning."""
        self.assertEqual(check_oauth_approval_can_step_up(), [])


class TestFederatedStepUpHasAServer(SimpleTestCase):
    """Federated step-up needs a server with a ``STEP_UP`` block."""

    @override_settings(
        STEP_UP={"MODE": "federated", "ACTIONS": ["change-email"]},
        OPENID_CONNECT_AUTH_SERVERS={"idp": {"CLIENT_ID": "app"}},
    )
    def test_no_server_with_a_step_up_block_is_reported(self):
        """A server without the block does not count."""
        errors = check_federated_step_up_has_a_server()

        self.assertEqual([e.id for e in errors], ["stepup.E004"])

    @override_settings(
        STEP_UP={"MODE": "federated", "ACTIONS": ["change-email"]},
        OPENID_CONNECT_AUTH_SERVERS=_servers(),
    )
    def test_a_server_with_a_step_up_block_is_silent(self):
        """The gates can send the user to that server."""
        self.assertEqual(check_federated_step_up_has_a_server(), [])

    @override_settings(
        STEP_UP={"MODE": "local", "ACTIONS": ["change-email"]},
        OPENID_CONNECT_AUTH_SERVERS={},
    )
    def test_local_mode_is_silent(self):
        """Local mode needs no provider."""
        self.assertEqual(check_federated_step_up_has_a_server(), [])

    @override_settings(
        STEP_UP={"MODE": "federated", "ACTIONS": []},
        OPENID_CONNECT_AUTH_SERVERS={},
    )
    def test_gating_nothing_is_silent(self):
        """No gate sends anyone anywhere."""
        self.assertEqual(check_federated_step_up_has_a_server(), [])


class TestFederatedStepUpHasAPopupOrigin(SimpleTestCase):
    """The callback page hands the grant only to ``STEP_UP_POPUP_ORIGIN``."""

    @override_settings(
        STEP_UP={"MODE": "federated", "ACTIONS": ["change-email"]},
        STEP_UP_POPUP_ORIGIN="",
    )
    def test_a_missing_origin_is_reported(self):
        """A browser would get an error page and no grant."""
        warnings = check_federated_step_up_has_a_popup_origin()

        self.assertEqual([w.id for w in warnings], ["stepup.W010"])

    @override_settings(
        STEP_UP={"MODE": "federated", "ACTIONS": ["change-email"]},
        STEP_UP_POPUP_ORIGIN="https://app.test",
    )
    def test_a_set_origin_is_silent(self):
        """The page can post the grant to the opener."""
        self.assertEqual(check_federated_step_up_has_a_popup_origin(), [])

    @override_settings(
        STEP_UP={"MODE": "local", "ACTIONS": ["change-email"]},
        STEP_UP_POPUP_ORIGIN="",
    )
    def test_local_mode_is_silent(self):
        """Local mode opens no popup."""
        self.assertEqual(check_federated_step_up_has_a_popup_origin(), [])


#: Every action that any requirement covers.
ALWAYS_GUARDED = [
    "org-two-factor-policy",
    "remove-org-admin",
    "transfer-project",
    "grant-org-admin",
    "share-project-admin",
    "share-form-admin",
    "share-team-admin",
    "invite-project-admin",
]

#: An organisation action and every action that any requirement covers.
GUARDED = ["publish-data", *ALWAYS_GUARDED]


def _guarded_without(action):
    return [guarded for guarded in GUARDED if guarded != action]


@override_settings(ENABLE_TWO_FACTOR=True)
class TestOrgTwoFactorRequirementIsGuarded(SimpleTestCase):
    """An organisation's two-factor requirement guards itself only when
    changing it, removing the owners it protects, transferring its projects
    and appointing owners or managers are gated. A configuration without all
    of these gates is an error where OnaData manages the second factor."""

    @override_settings(STEP_UP={"ACTIONS": ["publish-data"], "MODE": "local"})
    def test_gating_org_actions_without_the_policy_is_an_error(self):
        """Gating org actions without the policy is an error."""
        errors = check_org_two_factor_requirement_is_guarded()

        self.assertEqual([e.id for e in errors], ["stepup.E003"])
        self.assertTrue(errors[0].is_serious())

    @override_settings(STEP_UP={"ACTIONS": ["publish-data"], "MODE": "local"})
    def test_gating_org_actions_without_the_policy_stops_the_start(self):
        """Gating org actions without the policy stops the start."""
        with self.assertRaisesMessage(ImproperlyConfigured, "stepup.E003"):
            require_valid_step_up_settings()

    @override_settings(STEP_UP={"ACTIONS": GUARDED, "MODE": "local"})
    def test_gating_the_policy_too_lets_the_server_start(self):
        """Gating the policy too lets the server start."""
        require_valid_step_up_settings()

    @override_settings(
        STEP_UP={
            "ACTIONS": ["publish-data"],
            "MODE": "local",
            "NO_FACTOR_POLICY": "deny_prompt_enrol",
        }
    )
    def test_deny_prompt_enrol_is_silent(self):
        """``deny_prompt_enrol`` is silent."""
        self.assertEqual(check_org_two_factor_requirement_is_guarded(), [])

    @override_settings(STEP_UP={"ACTIONS": ["publish-data"], "MODE": "federated"})
    def test_federated_mode_is_silent(self):
        """Federated mode is silent."""
        self.assertEqual(check_org_two_factor_requirement_is_guarded(), [])

    @override_settings(STEP_UP={"ACTIONS": ["publish-data"], "MODE": "local"})
    def test_the_error_names_the_missing_actions(self):
        """The error names the missing actions."""
        (error,) = check_org_two_factor_requirement_is_guarded()

        for action in ALWAYS_GUARDED:
            self.assertIn(repr(action), error.hint)

    @override_settings(
        STEP_UP={"ACTIONS": _guarded_without("remove-org-admin"), "MODE": "local"}
    )
    def test_gating_the_policy_without_owner_removal_is_an_error(self):
        """An owner with no factor could otherwise remove every owner who
        has one."""
        (error,) = check_org_two_factor_requirement_is_guarded()

        self.assertEqual(error.id, "stepup.E003")
        self.assertIn("remove-org-admin", error.hint)
        self.assertNotIn("org-two-factor-policy", error.hint)
        self.assertNotIn("transfer-project", error.hint)

    @override_settings(
        STEP_UP={"ACTIONS": _guarded_without("transfer-project"), "MODE": "local"}
    )
    def test_gating_the_policy_without_transfers_is_an_error(self):
        """An owner with no factor could otherwise move a project to an
        organisation that requires nothing, and publish it there."""
        (error,) = check_org_two_factor_requirement_is_guarded()

        self.assertEqual(error.id, "stepup.E003")
        self.assertIn("transfer-project", error.hint)
        self.assertNotIn("org-two-factor-policy", error.hint)
        self.assertNotIn("remove-org-admin", error.hint)

    def test_gating_the_policy_without_an_appointment_is_an_error(self):
        """An owner with no factor could otherwise appoint an account that
        passes every gate with its own factor, and remove the owners who
        have one."""
        appointments = (
            "grant-org-admin",
            "share-project-admin",
            "share-form-admin",
            "share-team-admin",
            "invite-project-admin",
        )
        for action in appointments:
            with self.subTest(action=action), override_settings(
                STEP_UP={"ACTIONS": _guarded_without(action), "MODE": "local"}
            ):
                (error,) = check_org_two_factor_requirement_is_guarded()

                self.assertEqual(error.id, "stepup.E003")
                self.assertEqual(error.hint, f"Add {action!r} to STEP_UP['ACTIONS'].")

    @override_settings(STEP_UP={"ACTIONS": GUARDED, "MODE": "local"})
    def test_gating_the_policy_too_is_silent(self):
        """Gating the policy too is silent."""
        self.assertEqual(check_org_two_factor_requirement_is_guarded(), [])

    @override_settings(STEP_UP={"ACTIONS": ["change-email"], "MODE": "local"})
    def test_gating_only_account_actions_is_silent(self):
        """Gating only account actions is silent."""
        self.assertEqual(check_org_two_factor_requirement_is_guarded(), [])

    @override_settings(STEP_UP={"ACTIONS": ["remove-org-admin"], "MODE": "local"})
    def test_gating_only_owner_removal_is_an_error(self):
        """Owner removal is an organisation action, so the policy must be
        gated with it."""
        (error,) = check_org_two_factor_requirement_is_guarded()

        self.assertEqual(error.id, "stepup.E003")
        self.assertIn("org-two-factor-policy", error.hint)
        self.assertIn("transfer-project", error.hint)
        self.assertNotIn("remove-org-admin", error.hint)

    @override_settings(
        ENABLE_TWO_FACTOR=False,
        STEP_UP={"ACTIONS": ["publish-data"], "MODE": "local"},
    )
    def test_two_factor_off_is_silent(self):
        """No requirement applies there, so there is none to guard."""
        self.assertEqual(check_org_two_factor_requirement_is_guarded(), [])
