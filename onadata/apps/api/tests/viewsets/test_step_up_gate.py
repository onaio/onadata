"""
Tests for the step-up gate on the routes in ``STEP_UP_ROUTES``.

Behaviour tests run on every live route a registry row matches, through that
route's own URL, unless the test says otherwise, so a subclass that overrides
a gated action is tested as it is served.
"""

import json
from dataclasses import dataclass
from typing import Callable
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError, transaction
from django.db.models import QuerySet
from django.db.models.deletion import Collector
from django.test import (
    Client,
    SimpleTestCase,
    TransactionTestCase,
    override_settings,
)
from django.urls import URLResolver, get_resolver, reverse
from django.views.debug import ExceptionReporter, SafeExceptionReporterFilter

from actstream.models import Action
from cryptography.fernet import Fernet
from django_otp.plugins.otp_static.models import StaticDevice
from multidb.pinning import (
    pin_this_thread,
    this_thread_is_pinned,
    unpin_this_thread,
    use_master,
)
from rest_framework.authtoken.models import Token
from rest_framework.exceptions import Throttled
from rest_framework.test import APIRequestFactory, force_authenticate
from rest_framework.viewsets import ViewSet

from onadata.apps.api.models.encrypted_totp_device import EncryptedTOTPDevice
from onadata.apps.api.models.temp_token import TempToken
from onadata.apps.api.step_up import GRANT_HEADER, StepUpMixin
from onadata.apps.api.step_up_routes import STEP_UP_ROUTES, StepUpRoute
from onadata.apps.api.tests.viewsets.test_abstract_viewset import TestAbstractViewSet
from onadata.apps.api.tests.viewsets.test_totp_viewset import (
    current_code,
    next_totp_window,
)
from onadata.apps.api.viewsets.connect_viewset import ConnectViewSet
from onadata.apps.api.viewsets.totp_viewset import (
    AUDIENCE_DISABLE,
    LIFECYCLE_AUDIENCES,
    TOTP_DEVICE_NAME,
    TOTPViewSet,
    _has_second_factor,
    _issue_grant,
    grant_is_live,
)
from onadata.libs.test_utils.lagging_replica import lagging_replica

CONNECT_VIEWSET = "onadata.apps.api.viewsets.connect_viewset.ConnectViewSet"


@dataclass(frozen=True)
class RouteCall:
    """How a test calls one gated route, and what a success changes."""

    method: str
    success: int
    state: Callable


def _api_token(user):
    return Token.objects.filter(user=user).values_list("key", flat=True).first()


#: Keyed by URL name. Every gated route must have a row.
ROUTE_CALLS = {
    "connect-regenerate-auth-token": RouteCall("get", 201, _api_token),
}


def _viewset_routes(patterns):
    """``(url name, viewset class, {method: action})`` for each viewset route."""
    for entry in patterns:
        if isinstance(entry, URLResolver):
            yield from _viewset_routes(entry.url_patterns)
            continue
        callback = entry.callback
        if getattr(callback, "actions", None):
            yield entry.name, callback.cls, callback.actions


def gated_routes():
    """``(row, url name, viewset class)`` for each live route a row gates."""
    return sorted(
        {
            (row, name, cls)
            for name, cls, actions in _viewset_routes(get_resolver().url_patterns)
            for row in STEP_UP_ROUTES
            for action in actions.values()
            if row.matches(cls, action)
        },
        key=lambda found: found[1],
    )


class TestStepUpRoutes(SimpleTestCase):
    """The registry names live routes, and every class it reaches is gated."""

    def test_every_row_matches_a_live_route(self):
        """A renamed action or moved viewset leaves its row matching nothing."""
        matched = {row for row, _name, _cls in gated_routes()}
        for row in STEP_UP_ROUTES:
            with self.subTest(row=row):
                self.assertIn(row, matched)

    def test_every_gated_class_has_the_mixin(self):
        """A gated class without the mixin would serve the action ungated."""
        for _row, name, cls in gated_routes():
            with self.subTest(route=name):
                self.assertTrue(issubclass(cls, StepUpMixin))

    def test_every_gated_route_has_a_test_call(self):
        """The behaviour tests below reach a route only through its call."""
        for _row, name, _cls in gated_routes():
            with self.subTest(route=name):
                self.assertIn(name, ROUTE_CALLS)

    def test_no_row_uses_a_two_factor_audience(self):
        """A grant for turning two-factor off must not also pass a gate."""
        for row in STEP_UP_ROUTES:
            with self.subTest(row=row):
                self.assertNotIn(row.audience, LIFECYCLE_AUDIENCES)

    def test_a_row_gates_every_subclass_of_its_viewset(self):
        """A viewset that extends a gated one serves the gated action too."""
        row = StepUpRoute(CONNECT_VIEWSET, "expire", "x")
        subclass = type("SubConnectViewSet", (ConnectViewSet,), {})
        self.assertTrue(row.matches(subclass, "expire"))
        self.assertFalse(row.matches(ViewSet, "expire"))


TEST_ENCRYPTION_KEY = Fernet.generate_key().decode()
ENFORCED = frozenset(row.audience for row in STEP_UP_ROUTES)


# A private LocMem cache. Other settings may point the default at a shared
# Redis, which a test must not clear.
@override_settings(
    ENABLE_TWO_FACTOR=True,
    TWO_FACTOR_FIELD_ENCRYPTION_KEYS=[TEST_ENCRYPTION_KEY],
    TWO_FACTOR_STEP_UP_ENFORCED=ENFORCED,
    CACHES={
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "step-up-gate-tests",
        }
    },
)
class TestStepUpGate(TestAbstractViewSet):
    """A gated route asks an enrolled user for a grant, and spends it once."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.device = EncryptedTOTPDevice.objects.create(
            user=self.user, name=TOTP_DEVICE_NAME, confirmed=True
        )
        self.routes = gated_routes()
        self.assertTrue(self.routes)

    def _call(self, name, grant=None, client=None, method=None, path_suffix=""):
        """Call a gated route with the API token, unless a client is given."""
        headers = {} if client else dict(self.extra)
        if grant is not None:
            headers["HTTP_X_STEP_UP_TOKEN"] = grant
        send = getattr(client or Client(), method or ROUTE_CALLS[name].method)
        return send(reverse(name) + path_suffix, **headers)

    def _state(self, name):
        return ROUTE_CALLS[name].state(self.user)

    def _events(self):
        return [
            (action.verb, json.loads(action.description)["description"])
            for action in Action.objects.filter(verb__startswith="step_up_").order_by(
                "pk"
            )
        ]

    def assert_challenged(self, response, row):
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response["WWW-Authenticate"],
            f'StepUp error="step_up_required", audience="{row.audience}", '
            'dialect="local-totp"',
        )
        self.assertEqual(response["Cache-Control"], "no-store")
        if response.request["REQUEST_METHOD"] == "HEAD":
            return
        body = response.json()
        self.assertEqual(
            {key: body[key] for key in ("error", "audience", "dialect")},
            {
                "error": "step_up_required",
                "audience": row.audience,
                "dialect": "local-totp",
            },
        )
        self.assertEqual(set(body), {"error", "audience", "dialect", "detail"})
        self.assertNotIn("expired", body["detail"].lower())

    def test_a_request_with_no_grant_is_challenged(self):
        """Every credential is gated, and HEAD reaches the GET action."""
        temp_token, _created = TempToken.objects.get_or_create(user=self.user)
        credentials = {
            "token": None,
            "session": self.client,
            "temp token": Client(HTTP_AUTHORIZATION=f"TempToken {temp_token.key}"),
        }
        for row, name, _cls in self.routes:
            before = self._state(name)
            for label, client in credentials.items():
                with self.subTest(route=name, credential=label):
                    self.assert_challenged(self._call(name, client=client), row)
            if ROUTE_CALLS[name].method == "get":
                with self.subTest(route=name, method="head"):
                    self.assert_challenged(self._call(name, method="head"), row)
            self.assertEqual(self._state(name), before)

    def test_a_grant_passes_once(self):
        """A live grant passes, and the same grant is then challenged."""
        for row, name, _cls in self.routes:
            with self.subTest(route=name):
                grant = _issue_grant(self.user, row.audience)
                before = self._state(name)

                passed = self._call(name, grant=grant, client=self.client)

                self.assertEqual(passed.status_code, ROUTE_CALLS[name].success)
                self.assertEqual(passed["Cache-Control"], "no-store")
                after = self._state(name)
                self.assertNotEqual(after, before)
                self.assert_challenged(
                    self._call(name, grant=grant, client=self.client), row
                )
                self.assertEqual(self._state(name), after)

    def test_a_grant_it_cannot_spend_is_challenged(self):
        """A grant passes only for its own user and audience, in the header."""
        other = self._create_user("alice", "alicealice")
        EncryptedTOTPDevice.objects.create(
            user=other, name=TOTP_DEVICE_NAME, confirmed=True
        )
        for row, name, _cls in self.routes:
            cases = {
                "another user's": {"grant": _issue_grant(other, row.audience)},
                "another audience's": {"grant": _issue_grant(self.user, "disable")},
                "malformed": {"grant": "not a grant"},
                "in the query string": {
                    "path_suffix": f"?grant={_issue_grant(self.user, row.audience)}"
                },
            }
            before = self._state(name)
            bodies = set()
            late = AssertionError("refused late, not in initial()")
            with patch("onadata.apps.api.step_up._spend_grant", side_effect=late):
                for label, call in cases.items():
                    with self.subTest(route=name, grant=label):
                        response = self._call(name, **call)
                        self.assert_challenged(response, row)
                        bodies.add(response.content)
            self.assertEqual(len(bodies), 1, "every refusal has the same body")
            self.assertEqual(self._state(name), before)

    def test_a_refusal_is_not_a_failed_code(self):
        """Refusals never count toward the sign-in lockout or alert the
        owner, or a link from another site could lock the user out. Such a
        link sends the session cookie and no grant."""
        for row, name, _cls in self.routes:
            for _attempt in range(settings.MAX_LOGIN_ATTEMPTS + 1):
                for grant in (None, "x" * 43):
                    self.assert_challenged(
                        self._call(name, grant=grant, client=self.client), row
                    )
            with next_totp_window():
                verified = Client().post(
                    reverse("totp-verify"),
                    {"code": current_code(self.device.key), "audience": row.audience},
                    **self.extra,
                )
            with self.subTest(route=name):
                self.assertEqual(verified.status_code, 200)
                self.assertEqual(mail.outbox, [])

    def test_users_with_no_authenticator_pass(self):
        """Only a confirmed device of any kind named "default" is a factor."""
        cases = {
            "no device": (lambda: None, True),
            "unconfirmed device": (
                lambda: EncryptedTOTPDevice.objects.create(
                    user=self.user, name=TOTP_DEVICE_NAME, confirmed=False
                ),
                True,
            ),
            "device of another kind": (
                lambda: StaticDevice.objects.create(
                    user=self.user, name=TOTP_DEVICE_NAME, confirmed=True
                ),
                False,
            ),
        }
        for row, name, _cls in self.routes:
            for label, (make_device, passes) in cases.items():
                EncryptedTOTPDevice.objects.filter(user=self.user).delete()
                StaticDevice.objects.filter(user=self.user).delete()
                Action.objects.all().delete()
                make_device()
                with self.subTest(route=name, case=label):
                    response = self._call(name, client=self.client)
                    if passes:
                        self.assertEqual(
                            response.status_code, ROUTE_CALLS[name].success
                        )
                        self.assertEqual(
                            [verb for verb, _description in self._events()],
                            ["step_up_skipped"],
                        )
                    else:
                        self.assert_challenged(response, row)

    def test_the_gate_is_inert_when_no_audience_is_enforced(self):
        """No device query and no cache call until an audience is listed."""
        cases = {
            "empty list": {"TWO_FACTOR_STEP_UP_ENFORCED": frozenset()},
            "two-factor off": {"ENABLE_TWO_FACTOR": False},
        }
        for row, name, _cls in self.routes:
            for label, overrides in cases.items():
                with (
                    self.subTest(route=name, case=label),
                    override_settings(**overrides),
                    patch(
                        "onadata.apps.api.step_up._has_second_factor",
                        side_effect=AssertionError("device query"),
                    ),
                    patch(
                        "onadata.apps.api.step_up.grant_is_live",
                        side_effect=AssertionError("cache call"),
                    ),
                ):
                    response = self._call(name, client=self.client)
                    self.assertEqual(response.status_code, ROUTE_CALLS[name].success)
                    self.assertEqual(response["Cache-Control"], "no-store")
        self.assertEqual(self._events(), [])

    def test_anonymous_callers_are_not_challenged(self):
        """A caller with no credential gets DRF's own refusal, not a challenge."""
        for _row, name, _cls in self.routes:
            with self.subTest(route=name):
                response = self._call(name, client=Client())
                self.assertIn(response.status_code, (401, 403))
                self.assertNotIn("step_up_required", response.content.decode())
        self.assertEqual(self._events(), [])

    def test_events_hold_no_secret(self):
        """Each outcome is recorded with the audience, route and method only."""
        for row, name, _cls in self.routes:
            Action.objects.all().delete()
            grant = _issue_grant(self.user, row.audience)
            self._call(name, client=self.client)
            self._call(name, grant="x" * 43, client=self.client)
            self._call(name, grant=grant, client=self.client)
            description = {
                "audience": row.audience,
                "route": name,
                "method": ROUTE_CALLS[name].method.upper(),
            }
            with self.subTest(route=name):
                self.assertEqual(
                    self._events(),
                    [
                        ("step_up_required", description),
                        ("step_up_refused", description),
                        ("step_up_spent", description),
                    ],
                )
                stored = "".join(Action.objects.values_list("description", flat=True))
                self.assertNotIn(grant, stored)
                self.assertNotIn(self._state(name), stored)

    @override_settings(
        CORS_ALLOW_ALL_ORIGINS=False,
        CORS_ALLOWED_ORIGINS=["https://client.example"],
    )
    def test_a_browser_on_another_origin_may_send_the_grant_header(self):
        """The defaults stay allowed, because a bare list would drop
        ``authorization``."""
        for _row, name, _cls in self.routes:
            with self.subTest(route=name):
                response = Client().options(
                    reverse(name),
                    HTTP_ORIGIN="https://client.example",
                    HTTP_ACCESS_CONTROL_REQUEST_METHOD="GET",
                    HTTP_ACCESS_CONTROL_REQUEST_HEADERS=(
                        "authorization, x-csrftoken, x-step-up-token"
                    ),
                )
                allowed = response["access-control-allow-headers"]
                for header in ("authorization", "x-csrftoken", "x-step-up-token"):
                    self.assertIn(header, allowed)

    @override_settings(
        CORS_ALLOW_ALL_ORIGINS=False,
        CORS_ALLOWED_ORIGINS=["https://client.example"],
    )
    def test_a_browser_on_another_origin_may_read_the_challenge(self):
        """A HEAD challenge has no body, so the client reads the audience from
        ``WWW-Authenticate``."""
        for row, name, _cls in self.routes:
            method = ROUTE_CALLS[name].method
            method = "head" if method == "get" else method
            with self.subTest(route=name, method=method):
                response = getattr(Client(), method)(
                    reverse(name), HTTP_ORIGIN="https://client.example", **self.extra
                )
                self.assert_challenged(response, row)
                exposed = response.get("access-control-expose-headers", "")
                self.assertIn("www-authenticate", exposed.lower())

    def test_error_reports_hide_the_step_up_header(self):
        """Django's report filter cleanses the header by its name alone."""
        key = "HTTP_" + GRANT_HEADER.upper().replace("-", "_")
        request = APIRequestFactory().get("/", **{key: "secret-grant"})

        meta = SafeExceptionReporterFilter().get_safe_request_meta(request)

        self.assertIn(key, meta)
        self.assertNotEqual(meta[key], "secret-grant")

    def _report_frames(self, view, request, error=ConnectionError):
        """The error-report frames of a request that fails with ``error``,
        by default in the grant cache.

        Frames from this file are left out, because they hold the grant as a
        test local, and no deployed request runs them. An entry with no frame (a
        chained exception that has no traceback) holds no variables."""
        # Not assertRaises, because it drops the traceback.
        try:
            view(request)
        except error as raised:
            exc = raised
        else:
            self.fail(f"the {error.__name__} did not reach the caller")
        frames = ExceptionReporter(
            None, type(exc), exc, exc.__traceback__
        ).get_traceback_frames()
        return [
            frame
            for frame in frames
            if "filename" in frame and frame["filename"] != __file__
        ]

    def test_error_reports_hide_the_grant_in_every_frame(self):
        """A cache failure while the gate checks or spends a grant, or while a
        two-factor action spends one, shows the grant and the API key in no
        frame variable."""
        self.assertFalse(settings.DEBUG)
        regenerate = ConnectViewSet.as_view({"get": "regenerate_auth_token"})
        disable = TOTPViewSet.as_view({"post": "disable"})
        cases = {
            "gate check": ("get", regenerate, "grant_is_live"),
            "gate spend": ("delete", regenerate, "_spend_grant"),
            "two-factor spend": ("get", disable, "_spend_grant"),
        }
        api_key = Token.objects.get(user=self.user).key
        for label, (failing, view, holder) in cases.items():
            audience = "regenerate-api-key" if view is regenerate else AUDIENCE_DISABLE
            grant = _issue_grant(self.user, audience)
            if view is regenerate:
                request = APIRequestFactory().get("/", HTTP_X_STEP_UP_TOKEN=grant)
            else:
                request = APIRequestFactory().post("/", {"grant": grant}, format="json")
            force_authenticate(request, user=self.user)
            with (
                self.subTest(case=label),
                patch("onadata.apps.api.viewsets.totp_viewset.cache") as grant_cache,
            ):
                grant_cache.get.return_value = True
                getattr(grant_cache, failing).side_effect = ConnectionError("down")

                frames = self._report_frames(view, request)

                names = [frame["function"] for frame in frames]
                self.assertIn(holder, names)
                for frame in frames:
                    for secret in (grant, api_key):
                        self.assertNotIn(
                            secret, str(frame["vars"]), f"{frame['function']} shows it"
                        )

    def test_error_reports_hide_the_api_key_when_the_rotation_fails(self):
        """A database failure while the old key is deleted shows the key in no
        frame variable, Django's own deletion frames included."""
        self.assertFalse(settings.DEBUG)
        api_key = Token.objects.get(user=self.user).key
        grant = _issue_grant(self.user, "regenerate-api-key")
        request = APIRequestFactory().get("/", HTTP_X_STEP_UP_TOKEN=grant)
        force_authenticate(request, user=self.user)
        regenerate = ConnectViewSet.as_view({"get": "regenerate_auth_token"})
        with patch.object(Collector, "delete", side_effect=DatabaseError("down")):
            frames = self._report_frames(regenerate, request, DatabaseError)

        names = [frame["function"] for frame in frames]
        self.assertIn("regenerate_auth_token", names)
        self.assertIn("delete", names)
        for frame in frames:
            self.assertNotIn(
                api_key, str(frame["vars"]), f"{frame['function']} shows it"
            )

    def test_error_reports_hide_a_grant_being_issued(self):
        """A cache failure while a grant is stored shows it in no frame variable."""
        grant = "a-grant-that-was-never-stored"
        with (
            patch(
                "onadata.apps.api.viewsets.totp_viewset.secrets.token_urlsafe",
                return_value=grant,
            ),
            patch("onadata.apps.api.viewsets.totp_viewset.cache") as grant_cache,
        ):
            grant_cache.set.side_effect = ConnectionError("down")

            frames = self._report_frames(
                lambda _request: _issue_grant(self.user, AUDIENCE_DISABLE), None
            )

        self.assertIn("_issue_grant", [frame["function"] for frame in frames])
        for frame in frames:
            self.assertNotIn(grant, str(frame["vars"]), f"{frame['function']} shows it")

    def test_a_failed_token_rotation_keeps_the_grant(self):
        """The grant is spent late. A rotation that fails keeps its grant for
        the retry."""
        grant = _issue_grant(self.user, "regenerate-api-key")
        Token.objects.filter(user=self.user).delete()
        url = reverse("connect-regenerate-auth-token")

        failed = self.client.get(url, HTTP_X_STEP_UP_TOKEN=grant)

        self.assertEqual(failed.status_code, 400)
        self.assertTrue(grant_is_live(self.user, "regenerate-api-key", grant))
        Token.objects.create(user=self.user)
        passed = self.client.get(url, HTTP_X_STEP_UP_TOKEN=grant)
        self.assertEqual(passed.status_code, 201)

    def test_a_rotation_whose_new_key_fails_keeps_the_old_key(self):
        """The delete and the create are one transaction, so a database error
        while the new key is made leaves the old key in place."""
        old_key = _api_token(self.user)
        self.assertIsNotNone(old_key)
        grant = _issue_grant(self.user, "regenerate-api-key")
        request = APIRequestFactory().get("/", HTTP_X_STEP_UP_TOKEN=grant)
        force_authenticate(request, user=self.user)
        regenerate = ConnectViewSet.as_view({"get": "regenerate_auth_token"})

        with (
            patch.object(
                Token.objects, "get_or_create", side_effect=DatabaseError("down")
            ),
            self.assertRaises(DatabaseError),
        ):
            regenerate(request)

        self.assertEqual(_api_token(self.user), old_key)

    def test_a_lost_event_does_not_change_the_answer(self):
        """An event is a record. A failed write is logged, and the gate still
        challenges, passes or spends as it would. Each test runs inside a
        transaction, so a database error here is one inside an atomic block."""

        def database_error(**_kwargs):
            transaction.set_rollback(True)
            raise DatabaseError("insert failed")

        failures = {
            "broker down": RuntimeError("broker down"),
            "database error": database_error,
        }
        for row, name, _cls in self.routes:
            success = ROUTE_CALLS[name].success
            for failure, side_effect in failures.items():
                cases = {
                    "no grant": (True, None, 401),
                    "no authenticator": (False, None, success),
                    "live grant": (
                        True,
                        _issue_grant(self.user, row.audience),
                        success,
                    ),
                }
                for label, (enrolled, grant, expected) in cases.items():
                    EncryptedTOTPDevice.objects.filter(user=self.user).delete()
                    if enrolled:
                        EncryptedTOTPDevice.objects.create(
                            user=self.user, name=TOTP_DEVICE_NAME, confirmed=True
                        )
                    before = self._state(name)
                    with (
                        self.subTest(route=name, failure=failure, case=label),
                        patch(
                            "onadata.apps.api.step_up.send_message",
                            side_effect=side_effect,
                        ),
                        self.assertLogs("onadata.apps.api.step_up", "ERROR") as logs,
                    ):
                        response = self._call(name, grant=grant, client=self.client)
                        if expected == 401:
                            self.assert_challenged(response, row)
                            self.assertEqual(self._state(name), before)
                        else:
                            self.assertEqual(response.status_code, expected)
                            self.assertNotEqual(self._state(name), before)
                        if grant:
                            self.assertNotIn(grant, "".join(logs.output))

    def test_spending_outside_a_gated_action_is_an_error(self):
        """An action that reaches a gated action's body under another name
        cannot rotate with no grant."""

        class AliasViewSet(ConnectViewSet):
            def rotate(self, request, *args, **kwargs):
                return self.regenerate_auth_token(request, *args, **kwargs)

        request = APIRequestFactory().get("/")
        force_authenticate(request, user=self.user, token=None)
        before = _api_token(self.user)

        with self.assertRaises(ImproperlyConfigured):
            AliasViewSet.as_view({"get": "rotate"})(request)

        self.assertIsNotNone(before)
        self.assertEqual(_api_token(self.user), before)

    def test_a_rotation_that_another_finishes_first_keeps_its_key(self):
        """Two rotations can both find the old token. When the other one
        commits first, this one deletes only the token it found, so the key
        that the other caller got stays valid, and both get it."""
        old_key = _api_token(self.user)
        self.assertIsNotNone(old_key)
        grant = _issue_grant(self.user, "regenerate-api-key")
        request = APIRequestFactory().get("/", HTTP_X_STEP_UP_TOKEN=grant)
        force_authenticate(request, user=self.user)
        real_spend = StepUpMixin.spend_step_up
        other = {}

        def spend_then_other_rotation(view, spend_request):
            real_spend(view, spend_request)
            Token.objects.filter(user=self.user).delete()
            other["key"] = Token.objects.create(user=self.user).key

        with patch.object(StepUpMixin, "spend_step_up", spend_then_other_rotation):
            response = ConnectViewSet.as_view({"get": "regenerate_auth_token"})(request)

        self.assertEqual(response.status_code, 201)
        self.assertNotEqual(other["key"], old_key)
        self.assertEqual(response.data, other["key"])
        self.assertEqual(_api_token(self.user), other["key"])

    def test_a_rotation_that_races_another_answers_with_the_current_key(self):
        """Another rotation can insert a token between this one's delete and
        its create. The request must not fail after it spends its grant."""
        old_key = _api_token(self.user)
        self.assertIsNotNone(old_key)
        grant = _issue_grant(self.user, "regenerate-api-key")
        real_delete = QuerySet.delete

        def delete_then_race(queryset):
            result = real_delete(queryset)
            if queryset.model is Token:
                Token.objects.create(user=self.user)
            return result

        with patch.object(QuerySet, "delete", delete_then_race):
            response = self.client.get(
                reverse("connect-regenerate-auth-token"),
                HTTP_X_STEP_UP_TOKEN=grant,
            )

        self.assertEqual(response.status_code, 201)
        self.assertNotEqual(response.json(), old_key)
        self.assertEqual(Token.objects.filter(user=self.user).count(), 1)
        self.assertEqual(response.json(), _api_token(self.user))

    def test_a_grant_that_loses_the_spend_is_challenged(self):
        """Two requests can both find one grant live. Only the one whose delete
        removes it may pass."""
        for row, name, _cls in self.routes:
            Action.objects.all().delete()
            grant = _issue_grant(self.user, row.audience)
            before = self._state(name)
            with (
                self.subTest(route=name),
                patch("onadata.apps.api.viewsets.totp_viewset.cache") as grant_cache,
            ):
                grant_cache.get.return_value = True
                grant_cache.delete.return_value = 0

                response = self._call(name, grant=grant, client=self.client)

                grant_cache.delete.assert_called_once()
                self.assert_challenged(response, row)
                self.assertEqual(self._state(name), before)
                self.assertEqual(
                    [verb for verb, _description in self._events()],
                    ["step_up_refused"],
                )

    def test_reading_enrolment_leaves_the_pin_as_it_was(self):
        """_has_second_factor leaves the thread's pin as it found it, also
        inside an outer use_master, as when OperationalErrorMiddleware retries
        a request."""
        was_pinned = this_thread_is_pinned()
        self.addCleanup(pin_this_thread if was_pinned else unpin_this_thread)
        for pinned in (False, True):
            with self.subTest(pinned=pinned):
                (pin_this_thread if pinned else unpin_this_thread)()
                self.assertTrue(_has_second_factor(self.user))
                self.assertEqual(this_thread_is_pinned(), pinned)
        unpin_this_thread()
        with use_master:
            self.assertTrue(this_thread_is_pinned())
            self.assertTrue(_has_second_factor(self.user))
        self.assertFalse(this_thread_is_pinned())

    def test_the_gate_runs_after_the_throttle(self):
        """A throttled caller gets 429, with no challenge and no event."""
        for _row, name, cls in self.routes:
            with (
                self.subTest(route=name),
                patch.object(cls, "check_throttles", side_effect=Throttled()),
            ):
                response = self._call(name, client=self.client)
                self.assertEqual(response.status_code, 429)
        self.assertEqual(self._events(), [])


@override_settings(
    ENABLE_TWO_FACTOR=True,
    TWO_FACTOR_FIELD_ENCRYPTION_KEYS=[TEST_ENCRYPTION_KEY],
    TWO_FACTOR_STEP_UP_ENFORCED=ENFORCED,
    CACHES={
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "step-up-gate-replica-tests",
        }
    },
)
class TestStepUpGateWithReplica(TransactionTestCase):
    """The gate reads enrolment on the primary. Needs a TransactionTestCase,
    because lagging_replica() cannot see a TestCase's uncommitted rows."""

    def test_a_device_the_replica_has_not_seen_is_still_challenged(self):
        """A device confirmed after the replica's snapshot still gets the challenge."""
        user = get_user_model().objects.create_user("bob", password="bobbobbob")
        token, _created = Token.objects.get_or_create(user=user)
        name = "connect-regenerate-auth-token"
        row = next(row for row, route, _cls in gated_routes() if route == name)
        url = reverse(name)

        with lagging_replica():
            EncryptedTOTPDevice.objects.create(
                user=user, name=TOTP_DEVICE_NAME, confirmed=True
            )
            self.assertFalse(
                EncryptedTOTPDevice.objects.filter(user=user).exists(),
                "the replica must not see the new device yet",
            )
            self.assertTrue(_has_second_factor(user))
            response = Client().get(url, HTTP_AUTHORIZATION=f"Token {token.key}")

        self.assertEqual(response.status_code, 401)
        self.assertIn(f'audience="{row.audience}"', response["WWW-Authenticate"])
        self.assertEqual(_api_token(user), token.key)

    def test_a_rotation_the_replica_has_not_seen_rotates_again(self):
        """A rotation reads the token on the primary. So a second rotation
        inside the replica's lag replaces the current key."""
        user = get_user_model().objects.create_user("bob", password="bobbobbob")
        EncryptedTOTPDevice.objects.create(
            user=user, name=TOTP_DEVICE_NAME, confirmed=True
        )
        first, _created = Token.objects.get_or_create(user=user)
        view = ConnectViewSet.as_view({"get": "regenerate_auth_token"})

        with lagging_replica():
            Token.objects.filter(user=user).delete()
            second = Token.objects.create(user=user)
            self.assertEqual(
                Token.objects.get(user=user).key,
                first.key,
                "the replica must still see the first token",
            )
            grant = _issue_grant(user, "regenerate-api-key")
            request = APIRequestFactory().get("/", HTTP_X_STEP_UP_TOKEN=grant)
            force_authenticate(request, user=user)
            response = view(request)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(Token.objects.filter(user=user).count(), 1)
        self.assertEqual(response.data, _api_token(user))
        self.assertNotIn(_api_token(user), (first.key, second.key))
        self.assertFalse(grant_is_live(user, "regenerate-api-key", grant))

    def test_a_token_the_replica_has_not_seen_is_rotated(self):
        """The token check reads the primary, so a token created inside the
        replica's lag is found and rotated."""
        user = get_user_model().objects.create_user("bob", password="bobbobbob")
        EncryptedTOTPDevice.objects.create(
            user=user, name=TOTP_DEVICE_NAME, confirmed=True
        )
        Token.objects.filter(user=user).delete()
        view = ConnectViewSet.as_view({"get": "regenerate_auth_token"})

        with lagging_replica():
            first = Token.objects.create(user=user)
            self.assertFalse(
                Token.objects.filter(user=user).exists(),
                "the replica must not see the token yet",
            )
            grant = _issue_grant(user, "regenerate-api-key")
            request = APIRequestFactory().get("/", HTTP_X_STEP_UP_TOKEN=grant)
            force_authenticate(request, user=user)
            response = view(request)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(Token.objects.filter(user=user).count(), 1)
        self.assertNotEqual(_api_token(user), first.key)
        self.assertFalse(grant_is_live(user, "regenerate-api-key", grant))

    def test_disable_removes_a_device_the_replica_has_not_seen(self):
        """disable deletes on the primary the device it decided on there."""
        user = get_user_model().objects.create_user(
            "bob", password="bobbobbob", email="bob@example.com"
        )
        view = TOTPViewSet.as_view({"post": "disable"})

        with lagging_replica():
            device = EncryptedTOTPDevice.objects.create(
                user=user, name=TOTP_DEVICE_NAME, confirmed=True
            )
            self.assertFalse(
                EncryptedTOTPDevice.objects.filter(user=user).exists(),
                "the replica must not see the new device yet",
            )
            request = APIRequestFactory().post(
                "/", {"code": current_code(device.key)}, format="json"
            )
            force_authenticate(request, user=user)
            response = view(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"enrolled": False})
        self.assertFalse(EncryptedTOTPDevice.objects.filter(user=user).exists())
        self.assertEqual(len(mail.outbox), 1)
