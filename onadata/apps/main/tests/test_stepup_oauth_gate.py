# -*- coding: utf-8 -*-
"""
Tests for the step-up gate on approving, registering or redirecting an OAuth
application.
"""

import base64
import hashlib
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext, override_settings
from django.utils import timezone

from django_otp.plugins.otp_totp.models import TOTPDevice
from oauth2_provider.models import (
    AccessToken,
    Grant,
    get_application_model,
    get_device_grant_model,
)
from oidc.stepup_grants import issue_grant, spend_grant

AUTHORIZE_OAUTH_APP = "authorize-oauth-app"
STEP_UP_ON = {
    "MODE": "local",
    "ACTIONS": [AUTHORIZE_OAUTH_APP],
    "NO_FACTOR_POLICY": "skip_gate",
}
STEP_UP_OFF = {**STEP_UP_ON, "ACTIONS": []}

AUTHORIZE_URL = "/o/authorize/"
REGISTER_URL = "/o/applications/register/"
REDIRECT_URI = "https://client.example.test/oauth/callback"
OTHER_REDIRECT_URI = "https://elsewhere.example.test/oauth/callback"
VERIFIER = "v" * 43


def _challenge():
    digest = hashlib.sha256(VERIFIER.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _query(response):
    return parse_qs(urlparse(response["Location"]).query)


class StepUpOAuthTestCase(TestCase):
    """A logged-in user with a confirmed factor, and helpers for the OAuth
    pages."""

    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.user = user_model.objects.create_user(username="oauth-gate-user")
        cls.app_owner = user_model.objects.create_user(username="oauth-app-owner")

    def setUp(self):
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        self.client.force_login(self.user)

    def _application(self, **overrides):
        application_model = get_application_model()
        fields = {
            "user": self.app_owner,
            "name": "Third-party application",
            "client_type": application_model.CLIENT_PUBLIC,
            "authorization_grant_type": application_model.GRANT_AUTHORIZATION_CODE,
            "redirect_uris": REDIRECT_URI,
            **overrides,
        }
        return application_model.objects.create(**fields)

    @staticmethod
    def _authorization(application):
        return {
            "client_id": application.client_id,
            "redirect_uri": REDIRECT_URI,
            "response_type": "code",
            "scope": "read",
            "state": "safe-state",
            "code_challenge": _challenge(),
            "code_challenge_method": "S256",
        }

    def _approve(self, application, **extra):
        return self.client.post(
            AUTHORIZE_URL, {**self._authorization(application), "allow": True, **extra}
        )

    @staticmethod
    def _registration(**overrides):
        application_model = get_application_model()
        return {
            "name": "Registered application",
            "client_id": "registered-client",
            "client_type": application_model.CLIENT_PUBLIC,
            "authorization_grant_type": application_model.GRANT_AUTHORIZATION_CODE,
            "redirect_uris": OTHER_REDIRECT_URI,
            "post_logout_redirect_uris": "",
            "allowed_origins": "",
            "algorithm": "",
            **overrides,
        }

    def _update(self, application, **changes):
        """Post the update form as rendered, with ``changes``."""
        data = self._registration(
            name=application.name,
            client_id=application.client_id,
            client_secret=application.client_secret,
            hash_client_secret=application.hash_client_secret,
            client_type=application.client_type,
            authorization_grant_type=application.authorization_grant_type,
            redirect_uris=application.redirect_uris,
        )
        return self.client.post(
            f"/o/applications/{application.pk}/update/", {**data, **changes}
        )

    def _grant(self):
        return issue_grant(self.user.pk, AUTHORIZE_OAUTH_APP)

    def _codes(self, application):
        return Grant.objects.filter(application=application, user=self.user)


@override_settings(STEP_UP=STEP_UP_ON)
class TestApprovingAnOAuthApplication(StepUpOAuthTestCase):
    """Approving an application issues it a long-lived credential, so a
    stolen session alone must not be able to."""

    def test_approving_without_a_grant_is_refused(self):
        """The consent form shows, but an approval without a grant answers 403 and
        issues nothing."""
        application = self._application()
        consent = self.client.get(AUTHORIZE_URL, self._authorization(application))
        self.assertEqual(consent.status_code, 200)

        response = self._approve(application)

        self.assertEqual(response.status_code, 403)
        self.assertFalse(self._codes(application).exists())
        self.assertFalse(AccessToken.objects.filter(application=application).exists())

    def test_a_grant_lets_the_approval_through(self):
        """A grant in the form issues an authorization code and is spent."""
        application = self._application()
        grant = self._grant()

        response = self._approve(application, grant=grant)

        self.assertEqual(response.status_code, 302)
        self.assertIn("code", _query(response))
        self.assertTrue(self._codes(application).exists())
        self.assertFalse(spend_grant(self.user.pk, AUTHORIZE_OAUTH_APP, grant))

    def test_denying_is_not_challenged(self):
        """A denial needs no grant and redirects with ``access_denied``."""
        application = self._application()
        self.assertEqual(self._approve(application).status_code, 403)

        response = self.client.post(AUTHORIZE_URL, self._authorization(application))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(_query(response)["error"], ["access_denied"])
        self.assertFalse(self._codes(application).exists())

    def test_an_invalid_approval_keeps_the_grant(self):
        """The form validates first, so a tampered request does not spend it."""
        application = self._application()
        grant = self._grant()
        data = {**self._authorization(application), "allow": True, "grant": grant}
        del data["client_id"]

        response = self.client.post(AUTHORIZE_URL, data)

        self.assertNotEqual(response.status_code, 302)
        self.assertFalse(self._codes(application).exists())
        self.assertTrue(spend_grant(self.user.pk, AUTHORIZE_OAUTH_APP, grant))

    def test_skip_authorization_falls_back_to_the_consent_form(self):
        """An application with ``skip_authorization`` gets the consent form, not a
        code."""
        application = self._application(skip_authorization=True)
        self.assertTrue(application.skip_authorization)

        response = self.client.get(AUTHORIZE_URL, self._authorization(application))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="allow"')
        self.assertFalse(self._codes(application).exists())

    def test_a_head_request_does_not_approve_automatically(self):
        """Django sends HEAD to the GET handler."""
        application = self._application(skip_authorization=True)
        self.assertTrue(application.skip_authorization)

        response = self.client.head(AUTHORIZE_URL, self._authorization(application))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(self._codes(application).exists())

    def test_a_matching_token_falls_back_to_the_consent_form(self):
        """An ``approval_prompt=auto`` request with a live token gets the consent
        form."""
        application = self._application()
        AccessToken.objects.create(
            user=self.user,
            application=application,
            token="existing-access-token",
            expires=timezone.now() + timedelta(hours=1),
            scope="read",
        )
        data = {**self._authorization(application), "approval_prompt": "auto"}

        response = self.client.get(AUTHORIZE_URL, data)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="allow"')
        self.assertFalse(self._codes(application).exists())

    def test_a_header_grant_lets_auto_approval_through(self):
        """A grant in the header lets a ``skip_authorization`` GET issue a code."""
        application = self._application(skip_authorization=True)
        grant = self._grant()

        response = self.client.get(
            AUTHORIZE_URL,
            self._authorization(application),
            HTTP_X_STEP_UP_GRANT=grant,
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn("code", _query(response))
        self.assertFalse(spend_grant(self.user.pk, AUTHORIZE_OAUTH_APP, grant))


@override_settings(STEP_UP=STEP_UP_ON)
class TestRegisteringAnOAuthApplication(StepUpOAuthTestCase):
    """Registering an application, or pointing one at new redirect URIs,
    lets whoever holds the session collect the codes it is issued."""

    def _registered(self):
        return get_application_model().objects.filter(user=self.user)

    def test_registering_without_a_grant_is_refused(self):
        """Without a grant, the register page answers 403 and stores no application."""
        self.assertFalse(self._registered().exists())

        response = self.client.post(REGISTER_URL, self._registration())

        self.assertEqual(response.status_code, 403)
        self.assertFalse(self._registered().exists())

    def test_a_grant_lets_the_registration_through(self):
        """A grant lets the register page store the application and is spent."""
        grant = self._grant()

        response = self.client.post(REGISTER_URL, self._registration(grant=grant))

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            list(self._registered().values_list("redirect_uris", flat=True)),
            [OTHER_REDIRECT_URI],
        )
        self.assertFalse(spend_grant(self.user.pk, AUTHORIZE_OAUTH_APP, grant))

    def test_an_invalid_registration_keeps_the_grant(self):
        """Validation comes first, so a missing field does not spend it."""
        grant = self._grant()

        response = self.client.post(
            REGISTER_URL, self._registration(client_type="", grant=grant)
        )

        self.assertIn(response.status_code, (200, 400))
        self.assertFalse(self._registered().exists())
        self.assertTrue(spend_grant(self.user.pk, AUTHORIZE_OAUTH_APP, grant))

    def test_changing_redirect_uris_without_a_grant_is_refused(self):
        """Without a grant, new redirect URIs answer 403 and the old ones stay."""
        application = self._application(user=self.user)

        response = self._update(application, redirect_uris=OTHER_REDIRECT_URI)

        self.assertEqual(response.status_code, 403)
        application.refresh_from_db()
        self.assertEqual(application.redirect_uris, REDIRECT_URI)

    def test_renaming_is_not_challenged_for_reformatted_uris(self):
        """A browser posts a stored list of redirect URIs with CRLF line
        breaks and without its surrounding spaces. That is no change."""
        stored = f" {REDIRECT_URI}\n{OTHER_REDIRECT_URI} "
        posted = f"{REDIRECT_URI}\r\n{OTHER_REDIRECT_URI}"
        application = self._application(user=self.user, redirect_uris=stored)
        self.assertEqual(
            self._update(application, redirect_uris=REDIRECT_URI).status_code, 403
        )

        response = self._update(
            application, name="Renamed application", redirect_uris=posted
        )

        self.assertEqual(response.status_code, 302)
        application.refresh_from_db()
        self.assertEqual(application.name, "Renamed application")

    def test_changing_the_client_type_without_a_grant_is_refused(self):
        """Without a grant, a change from confidential to public answers 403."""
        application_model = get_application_model()
        application = self._application(
            user=self.user, client_type=application_model.CLIENT_CONFIDENTIAL
        )

        response = self._update(
            application, client_type=application_model.CLIENT_PUBLIC
        )

        self.assertEqual(response.status_code, 403)
        application.refresh_from_db()
        self.assertEqual(application.client_type, application_model.CLIENT_CONFIDENTIAL)

    def test_a_grant_lets_the_redirect_change_through(self):
        """A grant lets the update page store new redirect URIs and is spent."""
        application = self._application(user=self.user)
        grant = self._grant()

        response = self._update(
            application, redirect_uris=OTHER_REDIRECT_URI, grant=grant
        )

        self.assertEqual(response.status_code, 302)
        application.refresh_from_db()
        self.assertEqual(application.redirect_uris, OTHER_REDIRECT_URI)
        self.assertFalse(spend_grant(self.user.pk, AUTHORIZE_OAUTH_APP, grant))

    def test_changing_the_grant_type_without_a_grant_is_refused(self):
        """Every field but the name decides who gets a credential, or how."""
        application_model = get_application_model()
        application = self._application(user=self.user)

        response = self._update(
            application,
            authorization_grant_type=application_model.GRANT_CLIENT_CREDENTIALS,
        )

        self.assertEqual(response.status_code, 403)
        application.refresh_from_db()
        self.assertEqual(
            application.authorization_grant_type,
            application_model.GRANT_AUTHORIZATION_CODE,
        )

    def test_changing_the_allowed_origins_without_a_grant_is_refused(self):
        """Without a grant, a new allowed origin answers 403 and none is stored."""
        application = self._application(user=self.user)

        response = self._update(application, allowed_origins="https://evil.test")

        self.assertEqual(response.status_code, 403)
        application.refresh_from_db()
        self.assertEqual(application.allowed_origins, "")

    def test_changing_any_other_gated_field_without_a_grant_is_refused(self):
        """A change to one of these fields alone answers 403 and stores
        nothing."""
        application_model = get_application_model()
        changes = {
            "hash_client_secret": False,
            "algorithm": application_model.HS256_ALGORITHM,
            "client_id": "another-client-id",
            "post_logout_redirect_uris": OTHER_REDIRECT_URI,
        }
        for field, value in changes.items():
            with self.subTest(field=field):
                # HS256 is valid only for a confidential client whose secret is
                # not hashed, or the form refuses it before the gate.
                application = self._application(
                    user=self.user,
                    client_type=application_model.CLIENT_CONFIDENTIAL,
                    hash_client_secret=field != "algorithm",
                )
                stored = application_model.objects.values().get(pk=application.pk)
                self.assertNotEqual(stored[field], value)

                response = self._update(application, **{field: value})

                self.assertEqual(response.status_code, 403)
                self.assertEqual(
                    application_model.objects.values().get(pk=application.pk), stored
                )

    def test_a_new_client_secret_without_a_grant_is_refused(self):
        """Without a grant, a new client secret answers 403 and the old secret stays."""
        application = self._application(user=self.user)
        secret = application.client_secret

        response = self._update(application, client_secret="a-new-secret-value")

        self.assertEqual(response.status_code, 403)
        application.refresh_from_db()
        self.assertEqual(application.client_secret, secret)

    def test_a_posted_initial_secret_does_not_hide_a_new_secret(self):
        """The gate compares with the stored secret, not the posted initial one."""
        application = self._application(user=self.user)
        secret = application.client_secret
        new_secret = "a-new-secret-value"

        response = self._update(
            application,
            client_secret=new_secret,
            **{
                "initial-client_id": application.client_id,
                "initial-client_secret": new_secret,
            },
        )

        self.assertEqual(response.status_code, 403)
        application.refresh_from_db()
        self.assertEqual(application.client_secret, secret)

    def test_the_update_locks_the_application_before_the_comparison(self):
        """An edit that echoes the values it read cannot write back over a
        concurrent change."""
        application = self._application(user=self.user)

        with CaptureQueriesContext(connection) as queries:
            response = self._update(application, name="Renamed application")

        self.assertEqual(response.status_code, 302)
        row = f'"oauth2_provider_application"."id" = {application.pk}'
        self.assertTrue(
            any(
                'FROM "oauth2_provider_application"' in query["sql"]
                and row in query["sql"]
                and "FOR UPDATE" in query["sql"]
                for query in queries.captured_queries
            )
        )

    def test_renaming_is_not_challenged(self):
        """A new name needs no grant, but a redirect URI change does."""
        application = self._application(user=self.user)
        self.assertEqual(
            self._update(application, redirect_uris=OTHER_REDIRECT_URI).status_code, 403
        )

        response = self._update(application, name="Renamed application")

        self.assertEqual(response.status_code, 302)
        application.refresh_from_db()
        self.assertEqual(application.name, "Renamed application")
        self.assertEqual(application.redirect_uris, REDIRECT_URI)


@override_settings(STEP_UP=STEP_UP_ON)
class TestConfirmingAnOAuthDevice(StepUpOAuthTestCase):
    """Approving a device issues it a long-lived credential for the user, as
    approving an application does."""

    def setUp(self):
        super().setUp()
        self.application = self._application()
        self.device = get_device_grant_model().objects.create(
            user=self.user,
            device_code="device-code",
            user_code="USERCODE",
            client_id=self.application.client_id,
            expires=timezone.now() + timedelta(minutes=10),
        )

    def _confirm(self, action, **extra):
        return self.client.post(
            f"/o/device-confirm/{self.application.client_id}/USERCODE",
            {"action": action, **extra},
        )

    def _status(self):
        self.device.refresh_from_db()
        return self.device.status

    def test_accepting_without_a_grant_is_refused(self):
        """Without a grant, an accept answers 403 and the device stays pending."""
        response = self._confirm("accept")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(self._status(), self.device.AUTHORIZATION_PENDING)

    def test_a_grant_lets_the_device_through(self):
        """A grant authorizes the device and is spent."""
        grant = self._grant()

        response = self._confirm("accept", grant=grant)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._status(), self.device.AUTHORIZED)
        self.assertFalse(spend_grant(self.user.pk, AUTHORIZE_OAUTH_APP, grant))

    def test_a_used_device_keeps_the_grant(self):
        """An accept of a device that is no longer pending answers 404 and
        does not spend the grant."""
        self.assertEqual(self._confirm("deny").status_code, 302)
        self.assertEqual(self._status(), self.device.DENIED)
        grant = self._grant()

        response = self._confirm("accept", grant=grant)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._status(), self.device.DENIED)
        self.assertTrue(spend_grant(self.user.pk, AUTHORIZE_OAUTH_APP, grant))

    def test_an_expired_device_keeps_the_grant(self):
        """An accept of an expired device answers 404, does not authorize it,
        and does not spend the grant."""
        type(self.device).objects.filter(pk=self.device.pk).update(
            expires=timezone.now() - timedelta(seconds=1)
        )
        self.assertEqual(self._status(), self.device.AUTHORIZATION_PENDING)
        grant = self._grant()

        response = self._confirm("accept", grant=grant)

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self._status(), self.device.EXPIRED)
        self.assertTrue(spend_grant(self.user.pk, AUTHORIZE_OAUTH_APP, grant))

    def test_denying_is_not_challenged(self):
        """A deny needs no grant and marks the device denied."""
        self.assertEqual(self._confirm("accept").status_code, 403)

        response = self._confirm("deny")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self._status(), self.device.DENIED)


@override_settings(STEP_UP=STEP_UP_OFF)
class TestOAuthGateOff(StepUpOAuthTestCase):
    """A deployment that has not opted in needs no grant."""

    def test_approving_needs_no_grant(self):
        """With the gate off, an approval issues a code without a grant."""
        application = self._application()

        response = self._approve(application)

        self.assertEqual(response.status_code, 302)
        self.assertIn("code", _query(response))

    def test_skip_authorization_still_approves_on_get(self):
        """With the gate off, a ``skip_authorization`` GET still issues a code."""
        application = self._application(skip_authorization=True)

        response = self.client.get(AUTHORIZE_URL, self._authorization(application))

        self.assertEqual(response.status_code, 302)
        self.assertIn("code", _query(response))

    def test_skip_authorization_still_approves_on_head(self):
        """With the gate off, a ``skip_authorization`` HEAD still issues a code."""
        application = self._application(skip_authorization=True)

        response = self.client.head(AUTHORIZE_URL, self._authorization(application))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(self._codes(application).exists())

    def test_registering_needs_no_grant(self):
        """With the gate off, the register page stores an application without a
        grant."""
        response = self.client.post(REGISTER_URL, self._registration())

        self.assertEqual(response.status_code, 302)
        self.assertTrue(get_application_model().objects.filter(user=self.user).exists())
