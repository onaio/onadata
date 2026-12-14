# -*- coding: utf-8 -*-
"""
Tests for the federated step-up endpoints a client's popup drives.
"""

import math
import time
from contextlib import contextmanager
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import Client, TestCase
from django.test.utils import override_settings
from django.urls import reverse
from django.views.debug import (
    SafeExceptionReporterFilter,
    get_exception_reporter_class,
)

from oidc.stepup_grants import spend_grant
from oidc.utils import CacheWriteFailed
from rest_framework.test import APIRequestFactory, force_authenticate

from onadata.apps.api.tests.viewsets.test_abstract_viewset import TestAbstractViewSet
from onadata.apps.api.viewsets.stepup_viewset import StepUpViewSet
from onadata.libs.stepup.federated import start_step_up

# Away from any frame the error report quotes source lines from.
CALLBACK_CODE = "authz-code-5f2c"

STEP_UP_FEDERATED = {
    "MODE": "federated",
    "ACTIONS": ["require-auth-toggle"],
}

SERVERS = {
    "kc": {
        "AUTHORIZATION_ENDPOINT": "https://idp.example/auth",
        "ISSUER": "https://idp.example",
        "CLIENT_ID": "app",
        "CLIENT_SECRET": "secret",
        "TOKEN_ENDPOINT": "https://idp.example/token",
        "JWKS_ENDPOINT": "https://idp.example/certs",
        "REDIRECT_URI": "https://ona.example/oidc/kc/callback",
        "SCOPE": "openid profile email",
        "USE_PKCE": True,
        "STEP_UP": {
            "CLAIM": "acr",
            "SATISFIED_BY": ["gold"],
            "MAX_AGE": 0,
            "MAX_AUTH_AGE_SECONDS": 300,
            "REQUIRE_AUTH_TIME": True,
            "SUBJECT_CLAIM": "email",
            "SUBJECT_FIELD": "email",
            "REDIRECT_URI": "https://ona.example/api/v1/stepup/callback",
        },
    }
}

SATISFYING = {"acr": "gold", "email": "ana@example.org", "email_verified": True}


def _reported_locals(error, function_name):
    """The locals of ``function_name`` in the traceback of ``error``, as an
    error report shows them."""
    traceback = error.__traceback__
    while traceback.tb_frame.f_code.co_name != function_name:
        traceback = traceback.tb_next
    return dict(
        SafeExceptionReporterFilter().get_traceback_frame_variables(
            None, traceback.tb_frame
        )
    )


class _FailingHookViewSet(StepUpViewSet):
    """A callback whose context hook fails, as a host bug would."""

    def verify_step_up_context(self, request, context):
        raise RuntimeError("context hook failed")


class TestStepUpViewSet(TestAbstractViewSet):
    """Where the popup starts, and what comes back to it."""

    def _start(self, audience):
        view = StepUpViewSet.as_view({"post": "start"})
        return view(self.factory.post("/", {"audience": audience}, **self.extra))

    def test_start_accepts_only_post(self):
        """A GET from another site cannot start a flow. DRF checks CSRF on a
        POST only for a Django session. With the SSO cookie, the cookie's
        SameSite setting stops a POST from another site."""
        self.assertEqual(StepUpViewSet.start.mapping, {"post": "start"})

    def _callback(self, accept=None, **params):
        view = StepUpViewSet.as_view({"get": "callback"})
        extra = dict(self.extra)
        if accept:
            extra["HTTP_ACCEPT"] = accept
        return view(self.factory.get("/", params, **extra))

    @override_settings(STEP_UP={"MODE": "local", "ACTIONS": ["a"]})
    def test_start_refuses_when_the_factor_is_local(self):
        """Local mode checks the code against OnaData, so there is nothing to
        redirect to."""
        response = self._start("a")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["error"], "not_federated")

    @override_settings(STEP_UP=STEP_UP_FEDERATED)
    def test_start_refuses_an_audience_that_is_not_gated(self):
        """Otherwise any caller could mint a grant for an ungated action."""
        response = self._start("something-else")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["error"], "not_gated")

    @override_settings(STEP_UP=STEP_UP_FEDERATED)
    def test_start_returns_the_authorization_url(self):
        """For a gated audience, start answers 200 with the provider's authorization
        URL."""
        # Patched where the viewset looks it up, not where it is defined.
        with patch(
            "onadata.apps.api.viewsets.stepup_viewset.start_step_up",
            return_value=("https://idp.test/authorize?acr_values=mfa", "state-1"),
        ):
            response = self._start("require-auth-toggle")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.data["authorizationUrl"],
            "https://idp.test/authorize?acr_values=mfa",
        )

    @override_settings(STEP_UP=STEP_UP_FEDERATED)
    def test_start_answers_a_browser_accept_header_with_json(self):
        """An HTML body would not carry the URL."""
        self.client.force_login(self.user)
        with patch(
            "onadata.apps.api.viewsets.stepup_viewset.start_step_up",
            return_value=("https://idp.test/authorize?acr_values=mfa", "state-1"),
        ):
            response = self.client.post(
                reverse("stepup-start"),
                {"audience": "require-auth-toggle"},
                HTTP_ACCEPT="text/html,*/*;q=0.8",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["authorizationUrl"],
            "https://idp.test/authorize?acr_values=mfa",
        )

    @override_settings(STEP_UP=STEP_UP_FEDERATED)
    def test_start_refuses_an_html_only_accept_header(self):
        """An ``Accept`` header that allows only HTML gets a 406 in JSON."""
        self.client.force_login(self.user)
        with patch(
            "onadata.apps.api.viewsets.stepup_viewset.start_step_up",
            return_value=("https://idp.test/authorize?acr_values=mfa", "state-1"),
        ):
            response = self.client.post(
                reverse("stepup-start"),
                {"audience": "require-auth-toggle"},
                HTTP_ACCEPT="text/html",
            )

        self.assertEqual(response.status_code, 406)
        self.assertEqual(response["Content-Type"], "application/json")

    @override_settings(STEP_UP=STEP_UP_FEDERATED)
    def test_start_reports_a_deployment_with_nowhere_to_send_the_user(self):
        """A server without its endpoints is a deployment fault, not the
        user's. It must not end in a traceback."""
        with patch(
            "onadata.apps.api.viewsets.stepup_viewset.start_step_up",
            side_effect=ValueError("no AUTHORIZATION_ENDPOINT"),
        ):
            response = self._start("require-auth-toggle")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data["error"], "step_up_unavailable")

    @override_settings(STEP_UP=STEP_UP_FEDERATED)
    def test_start_reports_a_cache_that_did_not_store_the_state(self):
        """Without the state the callback cannot complete, so the user must
        not go to the provider. The answer names no detail of the fault."""
        with patch(
            "onadata.apps.api.viewsets.stepup_viewset.start_step_up",
            side_effect=CacheWriteFailed("the cache did not store the state"),
        ):
            response = self._start("require-auth-toggle")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data, {"error": "step_up_unavailable"})

    @override_settings(STEP_UP=STEP_UP_FEDERATED, DEBUG=False)
    def test_an_error_report_hides_the_url_and_state_in_start(self):
        """The authorization URL and the state are hidden in the ``start``
        frame, and the audience stays visible.

        The answer is made to fail after ``start_step_up`` returns, so the
        frame holds both values. The filter does nothing while DEBUG is on.
        """
        state = "start-state-9d1e"
        url = f"https://idp.test/authorize?state={state}"
        with patch(
            "onadata.apps.api.viewsets.stepup_viewset.start_step_up",
            return_value=(url, state),
        ), patch(
            "onadata.apps.api.viewsets.stepup_viewset.Response",
            side_effect=RuntimeError("the answer failed"),
        ):
            # Not assertRaises: it drops the traceback, and the frame is in it.
            try:
                self._start("require-auth-toggle")
            except RuntimeError as raised:
                error = raised
            else:
                self.fail("the answer should raise")

        reported = _reported_locals(error, "start")
        self.assertEqual(reported["audience"], "require-auth-toggle")
        for name in ("url", "_"):
            self.assertIn(name, reported)
            self.assertEqual(
                reported[name], SafeExceptionReporterFilter.cleansed_substitute
            )

    @override_settings(
        STEP_UP=STEP_UP_FEDERATED, STEP_UP_POPUP_ORIGIN="https://app.test"
    )
    def test_popup_posts_the_grant_only_to_this_deployments_origin(self):
        """The grant is a bearer credential. A ``*`` target hands it to anyone."""
        with patch(
            "onadata.apps.api.viewsets.stepup_viewset.StepUpViewSet.complete_step_up",
            return_value=("grant-42", None),
        ):
            response = self._callback(accept="text/html", code="c", state="s")

        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn('"https://app.test"', body)
        self.assertNotIn('"*"', body)
        self.assertIn("grant-42", body)

    @override_settings(
        STEP_UP=STEP_UP_FEDERATED, STEP_UP_POPUP_ORIGIN="https://app.test"
    )
    def test_a_cancelled_prompt_still_reports_back_to_the_opener(self):
        """The provider returns ``error`` and no code. A bare 400 would leave
        the opener waiting."""
        response = self._callback(accept="text/html", error="access_denied", state="s")

        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn("postMessage", body)
        self.assertIn('"error": "provider_error"', body)

    @override_settings(
        STEP_UP=STEP_UP_FEDERATED, STEP_UP_POPUP_ORIGIN="https://app.test"
    )
    def test_a_wildcard_html_accept_header_gets_the_popup_page(self):
        """The page follows DRF's content negotiation, not a substring of
        ``Accept``."""
        response = self._callback(accept="text/*", error="access_denied", state="s")

        self.assertEqual(response.status_code, 200)
        self.assertIn("postMessage", response.content.decode())

    @override_settings(
        STEP_UP=STEP_UP_FEDERATED, STEP_UP_POPUP_ORIGIN="https://app.test"
    )
    def test_a_popup_with_no_session_still_reports_back_to_the_opener(self):
        """The session can expire while the provider prompt is open. DRF then
        refuses the return before the callback runs, and a plain error page
        would leave the opener waiting. The refusal keeps its status, and the
        state stays unspent."""
        self.client.logout()
        with patch(
            "onadata.apps.api.viewsets.stepup_viewset.StepUpViewSet.complete_step_up",
        ) as complete_step_up:
            response = self.client.get(
                reverse("stepup-callback"),
                {"code": "c", "state": "s"},
                HTTP_ACCEPT="text/html",
            )

        self.assertEqual(response.status_code, 403)
        body = response.content.decode()
        self.assertIn("postMessage", body)
        self.assertIn('"error": "not_authenticated"', body)
        self.assertIn('"https://app.test"', body)
        complete_step_up.assert_not_called()
        self.assert_never_cached(response)

    @override_settings(
        STEP_UP=STEP_UP_FEDERATED, STEP_UP_POPUP_ORIGIN="https://app.test"
    )
    def test_a_popup_refused_by_the_csrf_check_reports_permission_denied(self):
        """A return by POST with the session cookie and no CSRF token is
        refused with ``PermissionDenied``. The page names that reason, and
        the state stays unspent."""
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        with patch(
            "onadata.apps.api.viewsets.stepup_viewset.StepUpViewSet.complete_step_up",
        ) as complete_step_up:
            response = client.post(
                reverse("stepup-callback"),
                {"code": "c", "state": "s"},
                HTTP_ACCEPT="text/html",
            )

        self.assertEqual(response.status_code, 403)
        body = response.content.decode()
        self.assertIn("postMessage", body)
        self.assertIn('"error": "permission_denied"', body)
        complete_step_up.assert_not_called()

    @override_settings(STEP_UP=STEP_UP_FEDERATED, STEP_UP_POPUP_ORIGIN="app.test")
    def test_a_refused_popup_with_no_usable_origin_stays_a_server_error(self):
        """Without a usable ``STEP_UP_POPUP_ORIGIN`` the page cannot post to
        the opener. The 500 tells the operator, so a refusal must not turn it
        into a 403."""
        self.client.logout()

        response = self.client.get(
            reverse("stepup-callback"),
            {"code": "c", "state": "s"},
            HTTP_ACCEPT="text/html",
        )

        self.assertEqual(response.status_code, 500)
        self.assertNotIn("postMessage", response.content.decode())

    @override_settings(STEP_UP=STEP_UP_FEDERATED)
    def test_a_json_callback_with_no_session_keeps_the_drf_error(self):
        """Only the popup page changes. A JSON caller still gets DRF's
        error body."""
        self.client.logout()
        response = self.client.get(
            reverse("stepup-callback"), {"code": "c", "state": "s"}
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["detail"].code, "not_authenticated")

    @override_settings(STEP_UP=STEP_UP_FEDERATED)
    def test_the_callback_accepts_the_django_session(self):
        """The popup returning from the provider carries cookies, not a
        token."""
        self.client.force_login(self.user)
        with patch(
            "onadata.apps.api.viewsets.stepup_viewset.StepUpViewSet.complete_step_up",
            return_value=("grant-7", None),
        ):
            response = self.client.get(
                reverse("stepup-callback"), {"code": "c", "state": "s"}
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["grant"], "grant-7")

    @override_settings(STEP_UP=STEP_UP_FEDERATED)
    def test_callback_rejects_a_request_with_no_code_or_state(self):
        """A callback with an empty code and state answers 400 ``invalid_request``."""
        response = self._callback(code="", state="")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["error"], "invalid_request")

    @override_settings(STEP_UP=STEP_UP_FEDERATED)
    def test_callback_rejects_a_json_body_that_is_not_an_object(self):
        """A POST callback with a JSON list as its body answers 400
        ``invalid_request``."""
        view = StepUpViewSet.as_view({"post": "callback"})
        request = self.factory.post(
            "/", ["code", "state"], format="json", **self.extra
        )

        response = view(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["error"], "invalid_request")

    @override_settings(STEP_UP=STEP_UP_FEDERATED)
    def test_a_refused_step_up_is_a_403_carrying_its_reason(self):
        """A 403, not a 200 a caller might read as success. It carries the
        reason code the popup would receive."""
        with patch(
            "onadata.apps.api.viewsets.stepup_viewset.StepUpViewSet.complete_step_up",
            return_value=(None, "auth_time_stale"),
        ):
            response = self._callback(code="c", state="s")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["error"], "step_up_failed")
        self.assertEqual(response.data["reason"], "auth_time_stale")

    @override_settings(STEP_UP=STEP_UP_FEDERATED)
    def test_a_completed_step_up_returns_the_grant(self):
        """A completed step-up returns the grant with ``Cache-Control: no-store``."""
        with patch(
            "onadata.apps.api.viewsets.stepup_viewset.StepUpViewSet.complete_step_up",
            return_value=("grant-42", None),
        ):
            response = self._callback(code="c", state="s")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"grant": "grant-42"})
        self.assert_never_cached(response)

    def assert_never_cached(self, response):
        """Django's page cache stores a response that has only ``no-store``.
        ``private`` and ``max-age=0`` keep it out of that cache."""
        directives = {d.strip() for d in response["Cache-Control"].split(",")}
        self.assertTrue(
            {"no-store", "no-cache", "private", "max-age=0"} <= directives,
            response["Cache-Control"],
        )


@override_settings(
    OPENID_CONNECT_AUTH_SERVERS=SERVERS,
    STEP_UP={"ACTIONS": {"require-auth-toggle"}, "MODE": "federated"},
)
class TestFederatedStepUp(TestCase):
    """OnaData's half of a federated step-up.

    ona-oidc owns and tests the protocol half. That covers the authorize URL,
    PKCE, claim matching and freshness. These tests cover what OnaData owns.
    The grant goes to the signed-in user, for the action they asked for, and
    to nobody else.
    """

    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create(
            username="ana", email="ana@example.org"
        )
        url, self.state = start_step_up("kc", "require-auth-toggle", self.user)
        self.nonce = parse_qs(urlparse(url).query)["nonce"][0]

    @contextmanager
    def _provider(self, claims):
        """The provider answers the code exchange with ``claims``. Yields the
        mock of the token request."""
        # A login in the second the flow started is refused as reused.
        auth_time = math.floor(time.time()) + 1
        claims = {"auth_time": auth_time, "nonce": self.nonce, **claims}
        with patch(
            "oidc.stepup.OpenIDClient.retrieve_tokens_using_auth_code",
            return_value={"id_token": "t"},
        ) as exchange, patch(
            "oidc.stepup.OpenIDClient.verify_and_decode_id_token", return_value=claims
        ):
            yield exchange

    def _complete(self, claims, user=None, state=None):
        with self._provider(claims):
            request = type("R", (), {"user": user or self.user})()
            return StepUpViewSet().complete_step_up(
                request, code="c", state=state or self.state, auth_server="kc"
            )

    def test_a_satisfying_token_yields_a_grant_for_that_audience(self):
        """A token with the required ``acr`` gives a grant the user can spend on the
        audience."""
        grant, reason = self._complete(SATISFYING)

        self.assertIsNone(reason)
        self.assertTrue(spend_grant(self.user.pk, "require-auth-toggle", grant))

    def test_state_belonging_to_another_user_is_refused(self):
        """A user who presents the state of another user gets no grant."""
        other = get_user_model().objects.create(username="bo", email="bo@example.org")

        grant, reason = self._complete(SATISFYING, user=other)

        self.assertIsNone(grant)
        self.assertEqual(reason, "state_user_mismatch")

    def _json_callback(self, claims):
        """The callback of a caller that wants JSON, after the provider
        answers with ``claims``."""
        request = APIRequestFactory().get(
            "/api/v1/stepup/callback", {"code": CALLBACK_CODE, "state": self.state}
        )
        force_authenticate(request, user=self.user)
        with self._provider(claims):
            return StepUpViewSet.as_view({"get": "callback"})(request)

    def test_a_code_that_is_not_a_string_leaves_the_state_unspent(self):
        """A JSON ``code`` that is not a string counts as absent. The callback
        answers 400 before the code exchange, so the state stays redeemable."""
        request = APIRequestFactory().post(
            "/api/v1/stepup/callback",
            {"code": {"a": 1}, "state": self.state},
            format="json",
        )
        force_authenticate(request, user=self.user)
        with self._provider(SATISFYING) as exchange:
            response = StepUpViewSet.as_view({"post": "callback"})(request)

        self.assertEqual(response.status_code, 400)
        exchange.assert_not_called()
        grant, reason = self._complete(SATISFYING)
        self.assertIsNone(reason)
        self.assertTrue(spend_grant(self.user.pk, "require-auth-toggle", grant))

    def test_a_state_that_is_not_a_string_counts_as_absent(self):
        """A JSON ``state`` that is not a string counts as absent. The callback
        answers 400 ``invalid_request`` before the code exchange."""
        request = APIRequestFactory().post(
            "/api/v1/stepup/callback",
            {"code": CALLBACK_CODE, "state": {"a": 1}},
            format="json",
        )
        force_authenticate(request, user=self.user)
        with self._provider(SATISFYING) as exchange:
            response = StepUpViewSet.as_view({"post": "callback"})(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["error"], "invalid_request")
        exchange.assert_not_called()

    def test_an_auth_server_that_is_not_a_string_counts_as_absent(self):
        """A JSON ``auth_server`` that is not a string is not turned into text."""
        request = APIRequestFactory().post(
            "/api/v1/stepup/callback",
            {"code": CALLBACK_CODE, "state": self.state, "auth_server": ["kc"]},
            format="json",
        )
        force_authenticate(request, user=self.user)
        with patch.object(
            StepUpViewSet, "complete_step_up", return_value=(None, "x")
        ) as complete:
            StepUpViewSet.as_view({"post": "callback"})(request)

        complete.assert_called_once()
        self.assertIsNone(complete.call_args.args[-1])

    def test_a_cache_that_did_not_store_the_grant_is_a_503(self):
        """A cache outage is a fault of the server, not a refused step-up. The
        caller gets 503 ``step_up_unavailable`` and can try again later."""
        with patch(
            "onadata.apps.api.viewsets.stepup_viewset.issue_grant",
            side_effect=CacheWriteFailed("the cache did not store the grant"),
        ) as issue:
            response = self._json_callback(SATISFYING)

        issue.assert_called_once()
        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.data,
            {"error": "step_up_unavailable", "reason": "storage_failed"},
        )

    def test_a_server_with_no_step_up_block_is_a_503(self):
        """With no auth server that carries a STEP_UP block, ona-oidc refuses
        with ``step_up_unavailable``. The server is at fault, so the caller
        gets 503, as ``start`` gives for the same case."""
        with patch.object(
            StepUpViewSet,
            "complete_step_up",
            return_value=(None, "step_up_unavailable"),
        ):
            response = self._json_callback(SATISFYING)

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.data,
            {"error": "step_up_unavailable", "reason": "step_up_unavailable"},
        )

    def test_client_or_claim_settings_that_are_not_valid_are_a_503(self):
        """ona-oidc refuses with ``client_unconfigured`` when it cannot read
        the client settings, and with ``claim_unconfigured`` when ``CLAIM``
        or ``SATISFIED_BY`` is not valid. The server is at fault, so the
        caller gets 503, not 403."""
        for reason in ("client_unconfigured", "claim_unconfigured"):
            with self.subTest(reason=reason), patch.object(
                StepUpViewSet, "complete_step_up", return_value=(None, reason)
            ):
                response = self._json_callback(SATISFYING)

                self.assertEqual(response.status_code, 503)
                self.assertEqual(
                    response.data,
                    {"error": "step_up_unavailable", "reason": reason},
                )

    def test_a_token_for_another_user_is_still_a_403(self):
        """Only a fault of the server is a 503. A token for another user is
        a refused step-up."""
        response = self._json_callback({**SATISFYING, "email": "eve@example.org"})

        self.assertEqual(response.status_code, 403)
        self.assertEqual(
            response.data, {"error": "step_up_failed", "reason": "subject_mismatch"}
        )

    def _popup_callback(self):
        request = APIRequestFactory().get(
            "/api/v1/stepup/callback",
            {"code": CALLBACK_CODE, "state": self.state},
            HTTP_ACCEPT="text/html",
        )
        force_authenticate(request, user=self.user)
        return StepUpViewSet.as_view({"get": "callback"})(request)

    def test_a_popup_callback_with_no_usable_origin_leaves_the_state_unspent(self):
        """The popup page cannot post a grant without a usable
        ``STEP_UP_POPUP_ORIGIN``. The callback answers 500 before it reads the
        state, so no code exchange runs and the state stays redeemable."""
        self.assertIsNone(getattr(settings, "STEP_UP_POPUP_ORIGIN", None))
        for origins in ({}, {"STEP_UP_POPUP_ORIGIN": "app.test"}):
            with self.subTest(**origins), override_settings(**origins):
                with self._provider(SATISFYING) as exchange:
                    response = self._popup_callback()

                self.assertEqual(response.status_code, 500)
                exchange.assert_not_called()

        grant, reason = self._complete(SATISFYING)

        self.assertIsNone(reason)
        self.assertTrue(spend_grant(self.user.pk, "require-auth-toggle", grant))

    @override_settings(STEP_UP_POPUP_ORIGIN="https://app.test")
    def test_a_popup_callback_with_a_usable_origin_posts_the_grant(self):
        """With a usable origin, the popup callback spends the state and
        posts the grant to that origin."""
        with self._provider(SATISFYING) as exchange:
            response = self._popup_callback()

        self.assertEqual(response.status_code, 200)
        exchange.assert_called_once()
        body = response.content.decode()
        self.assertIn('"https://app.test"', body)
        self.assertIn('"grant": "', body)
        self.assertEqual(self._complete(SATISFYING), (None, "state_unknown"))

    @override_settings(DEBUG=False)
    def test_an_error_report_hides_the_callback_code_and_state(self):
        """An error in the callback is reported without its code and state.

        This needs the reporter settings and ``sensitive_variables`` on the
        callback. The filter does nothing while DEBUG is on.
        """
        request = APIRequestFactory().get(
            "/api/v1/stepup/callback", {"code": CALLBACK_CODE, "state": self.state}
        )
        force_authenticate(request, user=self.user)
        view = _FailingHookViewSet.as_view({"get": "callback"})

        # Not assertRaises: it drops the traceback, and the report needs it.
        try:
            view(request)
        except RuntimeError as raised:
            error = raised
        else:
            self.fail("the context hook should raise")
        report = get_exception_reporter_class(request)(
            request, type(error), error, error.__traceback__
        ).get_traceback_html()
        self.assertIn("context hook failed", report)
        self.assertIn("verify_step_up_context", report)
        self.assertIn("********************", report)
        for secret in (CALLBACK_CODE, self.state):
            at = report.find(secret)
            # On failure, show where the report leaks it.
            self.assertEqual(at, -1, report[max(0, at - 1500) : at + 100])
