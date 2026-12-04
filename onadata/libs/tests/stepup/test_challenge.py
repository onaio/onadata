# -*- coding: utf-8 -*-
"""Tests for the challenge body."""

import sys
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase, override_settings
from django.views.debug import SafeExceptionReporterFilter

from oidc.utils import CacheWriteFailed

from onadata.libs.stepup.challenge import build_challenge, challenge_header

GATED = {"ACTIONS": {"require-auth-toggle"}, "MODE": "local"}

FEDERATED = {"ACTIONS": {"require-auth-toggle"}, "MODE": "federated"}

FEDERATED_SERVER = {
    "kc": {
        "AUTHORIZATION_ENDPOINT": "https://idp.example/auth",
        "ISSUER": "https://idp.example",
        "CLIENT_ID": "app",
        "SCOPE": "openid email",
        "TOKEN_ENDPOINT": "https://idp.example/token",
        "JWKS_ENDPOINT": "https://idp.example/certs",
        "STEP_UP": {
            "CLAIM": "acr",
            "SATISFIED_BY": ["gold"],
            "MAX_AGE": 0,
            "REDIRECT_URI": "https://ona.example/api/v1/stepup/callback",
        },
    }
}


class TestChallenge(TestCase):
    @override_settings(STEP_UP=GATED)
    def test_local_mode_asks_for_a_code(self):
        """In local mode, the challenge names the ``local-totp`` dialect and the
        audience."""
        body = build_challenge("require-auth-toggle")

        self.assertEqual(body["error"], "step_up_required")
        self.assertEqual(body["dialect"], "local-totp")
        # A client echoes the audience to /totp/verify. Without it, the grant
        # it gets back cannot be spent on this action.
        self.assertEqual(body["audience"], "require-auth-toggle")


class TestChallengeHeader(TestCase):
    def test_values_are_quoted_strings(self):
        """Each value is a quoted string, with its quotes and backslashes escaped."""
        header = challenge_header(
            {"error": "step_up_required", "audience": 'a"b\\c', "dialect": "oidc"}
        )

        self.assertEqual(
            header,
            'StepUp error="step_up_required", audience="a\\"b\\\\c", '
            'dialect="oidc"',
        )

    def test_the_authorization_url_stays_out_of_the_header(self):
        """The header leaves out the ``authorizationUrl`` value of the body."""
        header = challenge_header(
            {
                "error": "step_up_required",
                "audience": "require-auth-toggle",
                "dialect": "oidc",
                "authorizationUrl": "https://idp.example/auth?state=s",
            }
        )

        self.assertNotIn("idp.example", header)


@override_settings(STEP_UP=FEDERATED, OPENID_CONNECT_AUTH_SERVERS=FEDERATED_SERVER)
class TestFederatedChallengeCannotBeBuilt(TestCase):
    """A gated request must answer even when the deployment is misconfigured.

    Raising here would return a 500 on an ordinary action instead of a
    challenge a client can report.
    """

    def setUp(self):
        self.user = get_user_model().objects.create(username="ana")

    def test_no_user_to_bind_the_state_to(self):
        """With no user to bind the state to, the body reports
        ``step_up_unavailable``."""
        body = build_challenge("require-auth-toggle", None)

        self.assertEqual(body["error"], "step_up_unavailable")

    def test_an_anonymous_user_to_bind_the_state_to(self):
        """An anonymous user cannot hold the state, so the body reports
        ``step_up_unavailable``."""
        body = build_challenge("require-auth-toggle", AnonymousUser())

        self.assertEqual(body["error"], "step_up_unavailable")

    def test_a_server_with_a_malformed_config(self):
        """A malformed server config gives ``step_up_unavailable`` and does not
        raise."""
        for error in (ImproperlyConfigured("no CLIENT_ID"), TypeError("bad")):
            with self.subTest(error=type(error).__name__), patch(
                "onadata.libs.stepup.challenge.start_step_up", side_effect=error
            ):
                body = build_challenge("require-auth-toggle", self.user)

                self.assertEqual(body["error"], "step_up_unavailable")

    def test_a_cache_that_does_not_store_the_state(self):
        """The gate answers 503 instead of a 500, as the start endpoint does."""
        with patch(
            "onadata.libs.stepup.challenge.start_step_up",
            side_effect=CacheWriteFailed("the cache did not store the state"),
        ):
            body = build_challenge("require-auth-toggle", self.user)

        self.assertEqual(body["error"], "step_up_unavailable")
        self.assertNotIn("authorizationUrl", body)

    def test_a_server_missing_its_endpoints(self):
        """A server with no authorization endpoint gives ``step_up_unavailable``."""
        with patch(
            "onadata.libs.stepup.challenge.start_step_up",
            side_effect=ValueError("no AUTHORIZATION_ENDPOINT"),
        ):
            body = build_challenge("require-auth-toggle", self.user)

        self.assertEqual(body["error"], "step_up_unavailable")


def _locals_at_return(function_name, call):
    """The locals of ``function_name`` as it returns from ``call()``, as an
    error report shows them."""
    frames = []

    def profile(frame, event, arg):  # pylint: disable=unused-argument
        if event == "return" and frame.f_code.co_name == function_name:
            frames.append(frame)

    earlier = sys.getprofile()
    sys.setprofile(profile)
    try:
        call()
    finally:
        sys.setprofile(earlier)
    return dict(
        SafeExceptionReporterFilter().get_traceback_frame_variables(None, frames[0])
    )


@override_settings(
    STEP_UP=FEDERATED, OPENID_CONNECT_AUTH_SERVERS=FEDERATED_SERVER, DEBUG=False
)
class TestFederatedChallengeErrorReport(TestCase):
    """An error report must not show the state that starts a step-up."""

    def test_the_url_and_state_are_hidden_and_the_action_is_not(self):
        """The body is hidden too, because it holds the URL at the end.

        No statement after the start can raise. Thus the test reads the frame
        as it returns, as a later error in it would show it. The filter does
        nothing while DEBUG is on.
        """
        user = get_user_model().objects.create(username="ana")
        state = "challenge-state-4b7a"
        with patch(
            "onadata.libs.stepup.challenge.start_step_up",
            return_value=(f"https://idp.example/auth?state={state}", state),
        ):
            reported = _locals_at_return(
                "build_challenge",
                lambda: build_challenge("require-auth-toggle", user),
            )

        self.assertEqual(reported["action"], "require-auth-toggle")
        for name in ("url", "_", "body"):
            self.assertIn(name, reported)
            self.assertEqual(
                reported[name], SafeExceptionReporterFilter.cleansed_substitute
            )
