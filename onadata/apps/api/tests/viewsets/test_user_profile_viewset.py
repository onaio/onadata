# -*- coding: utf-8 -*-
"""
Tests the UserProfileViewSet.
"""

# pylint: disable=too-many-lines
import datetime
import json
import os
from unittest.mock import call, patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError
from django.db.models import signals
from django.test.utils import override_settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

import requests
from django_digest.test import DigestAuth
from django_otp.plugins.otp_totp.models import TOTPDevice
from httmock import HTTMock, all_requests
from oidc.stepup_grants import issue_grant, spend_grant
from registration.models import RegistrationProfile
from rest_framework.authtoken.models import Token
from reversion.models import Version
from six.moves.urllib.parse import parse_qs, urlparse

from onadata.apps.api.tests.viewsets.test_abstract_viewset import TestAbstractViewSet
from onadata.apps.api.viewsets.connect_viewset import ConnectViewSet
from onadata.apps.api.viewsets.user_profile_viewset import UserProfileViewSet
from onadata.apps.logger.models.instance import Instance
from onadata.apps.logger.models.project_invitation import ProjectInvitation
from onadata.apps.main.models import UserProfile
from onadata.apps.main.models.user_profile import set_kpi_formbuilder_permissions
from onadata.apps.messaging.viewsets import MessagingViewSet
from onadata.libs.authentication import DigestAuthentication
from onadata.libs.permissions import EditorRole
from onadata.libs.serializers.user_profile_serializer import _get_first_last_names
from onadata.libs.stepup.drf import RequiresStepUp
from onadata.libs.utils.cache_tools import USER_PROFILE_PREFIX

User = get_user_model()


def _profile_data():
    return {
        "username": "deno",
        "first_name": "Dennis",
        "last_name": "erama",
        "email": "deno@columbia.edu",
        "city": "Denoville",
        "country": "US",
        "organization": "Dono Inc.",
        "website": "deno.com",
        "twitter": "denoerama",
        "require_auth": False,
        "password": "denodeno1443$",
        "is_org": False,
        "name": "Dennis erama",
    }


# pylint: disable=attribute-defined-outside-init,too-many-public-methods
# pylint: disable=invalid-name,missing-class-docstring,missing-function-docstring,
# pylint: disable=consider-using-f-string
class TestUserProfileViewSet(TestAbstractViewSet):
    def setUp(self):
        super().setUp()
        self.view = UserProfileViewSet.as_view(
            {
                "get": "list",
                "post": "create",
                "patch": "partial_update",
                "put": "update",
            }
        )

    def tearDown(self):
        """
        Specific to clear cache between tests
        """
        super().tearDown()
        cache.clear()

    def test_profiles_list(self):
        request = self.factory.get("/", **self.extra)
        response = self.view(request)
        self.assertNotEqual(response.get("Cache-Control"), None)
        self.assertEqual(response.status_code, 200)

        data = self.user_profile_data()
        del data["metadata"]

        self.assertEqual(response.data, [data])

    def test_user_profile_list(self):
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(_profile_data()),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)

        data = {"users": "bob,deno"}
        request = self.factory.get("/", data=data, **self.extra)
        response = self.view(request)

        deno_profile_data = _profile_data()
        deno_profile_data.pop("password", None)
        user_deno = User.objects.get(username="deno")
        deno_profile_data.update(
            {
                "id": user_deno.pk,
                "url": "http://testserver/api/v1/profiles/%s" % user_deno.username,
                "user": "http://testserver/api/v1/users/%s" % user_deno.username,
                "gravatar": user_deno.profile.gravatar,
                "joined_on": user_deno.date_joined,
            }
        )

        self.assertEqual(response.status_code, 200)

        user_profile_data = self.user_profile_data()
        del user_profile_data["metadata"]

        self.assertEqual(
            sorted([dict(d) for d in response.data], key=lambda x: x["id"]),
            sorted([user_profile_data, deno_profile_data], key=lambda x: x["id"]),
        )
        self.assertEqual(len(response.data), 2)

        # Inactive user not in list
        user_deno.is_active = False
        user_deno.save()
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertNotIn(user_deno.pk, [user["id"] for user in response.data])

    def test_user_profile_list_with_and_without_users_param(self):
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(_profile_data()),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)

        # anonymous user gets 401
        request = self.factory.get("/")
        response = self.view(request)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.data, {"detail": "Authentication credentials were not provided."}
        )

        # authenicated user without users query param only gets his/her profile
        request = self.factory.get("/", **self.extra)
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)

        user_profile_data = self.user_profile_data()
        del user_profile_data["metadata"]

        self.assertDictEqual(user_profile_data, response.data[0])

        # authenicated user with blank users query param only gets his/her
        # profile
        data = {"users": ""}
        request = self.factory.get("/", data=data, **self.extra)
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        self.assertDictEqual(user_profile_data, response.data[0])

        # authenicated user with comma separated usernames as users query param
        # value gets profiles of the usernames provided
        data = {"users": "bob,deno"}
        request = self.factory.get("/", data=data, **self.extra)
        response = self.view(request)
        deno_profile_data = _profile_data()
        deno_profile_data.pop("password", None)
        user_deno = User.objects.get(username="deno")
        deno_profile_data.update(
            {
                "id": user_deno.pk,
                "url": "http://testserver/api/v1/profiles/%s" % user_deno.username,
                "user": "http://testserver/api/v1/users/%s" % user_deno.username,
                "gravatar": user_deno.profile.gravatar,
                "joined_on": user_deno.date_joined,
            }
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 2)
        self.assertEqual(
            [dict(i) for i in response.data], [user_profile_data, deno_profile_data]
        )

    def test_profiles_get(self):
        """Test get user profile"""
        view = UserProfileViewSet.as_view({"get": "retrieve"})
        request = self.factory.get("/", **self.extra)
        response = view(request)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data, {"detail": "Expected URL keyword argument `user`."}
        )

        # by username
        response = view(request, user="bob")
        self.assertNotEqual(response.get("Cache-Control"), None)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, self.user_profile_data())

        # by username mixed case
        response = view(request, user="BoB")
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.get("Cache-Control"), None)
        self.assertEqual(response.data, self.user_profile_data())

        # by pk
        response = view(request, user=self.user.pk)
        self.assertNotEqual(response.get("Cache-Control"), None)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, self.user_profile_data())

    def test_profiles_get_anon(self):
        """Test that anonymous users are blocked from retrieving profiles"""
        view = UserProfileViewSet.as_view({"get": "retrieve"})
        request = self.factory.get("/")
        response = view(request, user="bob")
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.data, {"detail": "Authentication credentials were not provided."}
        )

    def test_profiles_get_org_anon(self):
        """Test that anonymous users are blocked from retrieving org profiles"""
        self._org_create()
        self.client.logout()
        view = UserProfileViewSet.as_view({"get": "retrieve"})
        request = self.factory.get("/")
        response = view(request, user=self.company_data["org"])
        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.data, {"detail": "Authentication credentials were not provided."}
        )

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    @override_settings(ENABLE_EMAIL_VERIFICATION=True)
    @patch(
        (
            "onadata.libs.serializers.user_profile_serializer."
            "send_verification_email.delay"
        )
    )
    def test_profile_create(self, mock_send_verification_email):
        request = self.factory.get("/", **self.extra)
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        data = _profile_data()
        del data["name"]
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        password = data["password"]
        del data["password"]
        profile = UserProfile.objects.get(user__username=data["username"])
        data["id"] = profile.user.pk
        data["gravatar"] = profile.gravatar
        data["url"] = "http://testserver/api/v1/profiles/deno"
        data["user"] = "http://testserver/api/v1/users/deno"
        data["metadata"] = {}
        data["metadata"]["last_password_edit"] = profile.metadata["last_password_edit"]
        data["joined_on"] = profile.user.date_joined
        data["name"] = "%s %s" % ("Dennis", "erama")
        self.assertEqual(response.data, data)

        self.assertTrue(mock_send_verification_email.called)
        user = User.objects.get(username="deno")
        self.assertTrue(user.is_active)
        self.assertTrue(user.check_password(password), password)

        # reversion: creating a profile records a version
        versions = Version.objects.get_for_object(profile)
        self.assertEqual(versions.count(), 1)
        self.assertEqual(versions[0].revision.user, self.user)

    @override_settings(DISABLE_CREATING_USERS=True)
    def test_block_profile_create(self):
        data = _profile_data()
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(
            str(response.data["detail"]), "You do not have permission to create user."
        )
        self.assertEqual(response.status_code, 403)

    def _create_user_using_profiles_endpoint(self, data):
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)

    @override_settings(ENABLE_EMAIL_VERIFICATION=True)
    @override_settings(VERIFIED_KEY_TEXT=None)
    def test_return_204_if_email_verification_variables_are_not_set(self):
        data = _profile_data()
        self._create_user_using_profiles_endpoint(data)

        view = UserProfileViewSet.as_view(
            {"get": "verify_email", "post": "send_verification_email"}
        )
        rp = RegistrationProfile.objects.get(user__username=data.get("username"))
        _data = {"verification_key": rp.activation_key}
        request = self.factory.get("/", data=_data, **self.extra)
        response = view(request)
        self.assertEqual(response.status_code, 204)

        data = {"username": data.get("username")}
        user = User.objects.get(username=data.get("username"))
        extra = {"HTTP_AUTHORIZATION": "Token %s" % user.auth_token}
        request = self.factory.post("/", data=data, **extra)
        response = view(request)
        self.assertEqual(response.status_code, 204)

    @override_settings(ENABLE_EMAIL_VERIFICATION=True)
    def test_verification_key_is_valid(self):
        data = _profile_data()
        self._create_user_using_profiles_endpoint(data)

        view = UserProfileViewSet.as_view({"get": "verify_email"})
        rp = RegistrationProfile.objects.get(user__username=data.get("username"))
        _data = {"verification_key": rp.activation_key}
        request = self.factory.get("/", data=_data)
        response = view(request)
        self.assertEqual(response.status_code, 200)
        self.assertIn("is_email_verified", response.data)
        self.assertIn("username", response.data)
        self.assertTrue(response.data.get("is_email_verified"))
        self.assertEqual(response.data.get("username"), data.get("username"))

        up = UserProfile.objects.get(user__username=data.get("username"))
        self.assertIn("is_email_verified", up.metadata)
        self.assertTrue(up.metadata.get("is_email_verified"))

    @override_settings(ENABLE_EMAIL_VERIFICATION=True)
    def test_verification_key_is_valid_with_redirect_url_set(self):
        data = _profile_data()
        self._create_user_using_profiles_endpoint(data)

        view = UserProfileViewSet.as_view({"get": "verify_email"})
        rp = RegistrationProfile.objects.get(user__username=data.get("username"))
        _data = {
            "verification_key": rp.activation_key,
            "redirect_url": "http://red.ir.ect",
        }
        request = self.factory.get("/", data=_data)
        response = view(request)

        self.assertEqual(response.status_code, 302)
        self.assertIn("is_email_verified", response.url)
        self.assertIn("username", response.url)

        string_query_params = urlparse(response.url).query
        dict_query_params = parse_qs(string_query_params)
        self.assertEqual(dict_query_params.get("is_email_verified"), ["True"])
        self.assertEqual(dict_query_params.get("username"), [data.get("username")])

        up = UserProfile.objects.get(user__username=data.get("username"))
        self.assertIn("is_email_verified", up.metadata)
        self.assertTrue(up.metadata.get("is_email_verified"))

    @override_settings(ENABLE_EMAIL_VERIFICATION=True)
    @patch(
        ("onadata.apps.api.viewsets.user_profile_viewset.send_verification_email.delay")
    )
    def test_sending_verification_email_succeeds(self, mock_send_verification_email):
        data = _profile_data()
        self._create_user_using_profiles_endpoint(data)

        data = {"username": data.get("username")}
        view = UserProfileViewSet.as_view({"post": "send_verification_email"})

        user = User.objects.get(username=data.get("username"))
        extra = {"HTTP_AUTHORIZATION": "Token %s" % user.auth_token}
        request = self.factory.post("/", data=data, **extra)
        response = view(request)
        self.assertTrue(mock_send_verification_email.called)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, "Verification email has been sent")

        user = User.objects.get(username=data.get("username"))
        self.assertFalse(user.profile.metadata.get("is_email_verified"))

    @override_settings(VERIFIED_KEY_TEXT=None)
    @override_settings(ENABLE_EMAIL_VERIFICATION=True)
    def test_sending_verification_email_fails(self):
        data = _profile_data()
        self._create_user_using_profiles_endpoint(data)

        view = UserProfileViewSet.as_view({"post": "send_verification_email"})

        # trigger permission error when username of requesting user is
        # different from username in post details
        request = self.factory.post("/", data={"username": "None"}, **self.extra)
        response = view(request)
        self.assertEqual(response.status_code, 403)

    @override_settings(REQUIRE_ODK_AUTHENTICATION=True)
    def test_profile_require_auth(self):
        """
        Test profile require_auth is True when REQUIRE_ODK_AUTHENTICATION is
        set to True.
        """
        request = self.factory.get("/", **self.extra)
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        data = _profile_data()
        del data["name"]
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data.get("require_auth"))

    def test_profile_create_without_last_name(self):
        data = {
            "username": "deno",
            "first_name": "Dennis",
            "email": "deno@columbia.edu",
            "password": "denopass123",
        }

        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)

    def test_disallow_profile_create_w_same_username(self):
        data = _profile_data()
        self._create_user_using_profiles_endpoint(data)

        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 400)
        self.assertTrue("deno already exists" in response.data["username"][0])

    def test_profile_create_with_malfunctioned_email(self):
        request = self.factory.get("/", **self.extra)
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        data = {
            "username": "nguyenquynh",
            "first_name": "Nguy\u1ec5n Th\u1ecb",
            "last_name": "Di\u1ec5m Qu\u1ef3nh",
            "email": "onademo0+nguyenquynh@gmail.com\ufeff",
            "city": "Denoville",
            "country": "US",
            "organization": "Dono Inc.",
            "website": "nguyenquynh.com",
            "twitter": "nguyenquynh",
            "require_auth": False,
            "password": "somerandompass453",
            "is_org": False,
        }

        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        password = data["password"]
        del data["password"]

        profile = UserProfile.objects.get(user__username=data["username"])
        data["id"] = profile.user.pk
        data["gravatar"] = profile.gravatar
        data["url"] = "http://testserver/api/v1/profiles/nguyenquynh"
        data["user"] = "http://testserver/api/v1/users/nguyenquynh"
        data["metadata"] = {}
        data["metadata"]["last_password_edit"] = profile.metadata["last_password_edit"]
        data["joined_on"] = profile.user.date_joined
        data["name"] = "%s %s" % ("Nguy\u1ec5n Th\u1ecb", "Di\u1ec5m Qu\u1ef3nh")
        self.assertEqual(response.data, data)

        user = User.objects.get(username="nguyenquynh")
        self.assertTrue(user.is_active)
        self.assertTrue(user.check_password(password), password)

    def test_profile_create_with_invalid_username(self):
        request = self.factory.get("/", **self.extra)
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        data = _profile_data()
        data["username"] = "de"
        del data["name"]
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data.get("username"),
            ["Ensure this field has at least 3 characters."],
        )

    def test_profile_create_anon(self):
        data = _profile_data()
        request = self.factory.post(
            "/api/v1/profiles", data=json.dumps(data), content_type="application/json"
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        del data["password"]
        del data["email"]
        profile = UserProfile.objects.get(user__username=data["username"])
        data["id"] = profile.user.pk
        data["gravatar"] = profile.gravatar
        data["url"] = "http://testserver/api/v1/profiles/deno"
        data["user"] = "http://testserver/api/v1/users/deno"
        data["metadata"] = {}
        data["metadata"]["last_password_edit"] = profile.metadata["last_password_edit"]
        data["joined_on"] = profile.user.date_joined
        self.assertEqual(response.data, data)
        self.assertNotIn("email", response.data)

    def test_profile_create_missing_name_field(self):
        request = self.factory.get("/", **self.extra)
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        data = _profile_data()
        del data["first_name"]
        del data["name"]
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        response.render()
        self.assertContains(
            response, "Either name or first_name should be provided", status_code=400
        )

    def test_split_long_name_to_first_name_and_last_name(self):
        name = (
            "(CPLTGL) Centre Pour la Promotion de la Liberte D'Expression "
            "et de la Tolerance Dans La Region de"
        )
        first_name, last_name = _get_first_last_names(name)
        self.assertEqual(first_name, "(CPLTGL) Centre Pour la Promot")
        self.assertEqual(last_name, "ion de la Liberte D'Expression")

    def test_partial_updates(self):
        self.assertEqual(self.user.profile.country, "US")
        version_count = Version.objects.get_for_object(self.user.profile).count()
        country = "KE"
        username = "george"
        metadata = {"computer": "mac"}
        json_metadata = json.dumps(metadata)
        data = {"username": username, "country": country, "metadata": json_metadata}
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(profile.country, country)
        self.assertEqual(profile.metadata, metadata)
        self.assertEqual(profile.user.username, username)

        # reversion: partial update records a new version
        versions = Version.objects.get_for_object(profile)
        self.assertEqual(versions.count(), version_count + 1)
        self.assertEqual(versions[0].revision.user, self.user)

    def test_profile_update_is_audit_logged(self):
        """Updating a profile is audit logged."""
        request = self.factory.patch(
            "/",
            data=json.dumps({"require_auth": True, "city": "Nairobi"}),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request, user=self.user.username)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["require_auth"])
        self.assertEqual(response.data["city"], "Nairobi")

        messaging_view = MessagingViewSet.as_view({"get": "list"})
        request = self.factory.get(
            "/messaging",
            {
                "target_type": "user",
                "target_id": self.user.pk,
                "verb": "profile_updated",
            },
            **self.extra,
        )
        response = messaging_view(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 1)
        message = response.data[0]
        self.assertEqual(message["user"], "bob")
        self.assertEqual(
            json.loads(message["message"]),
            {
                "id": [self.user.profile.pk],
                "description": {
                    "require_auth": {"old": False, "new": True},
                    "city": {"old": "Bobville", "new": "Nairobi"},
                },
            },
        )

    @override_settings(STEP_UP={"ACTIONS": {"require-auth-toggle"}, "MODE": "local"})
    def test_a_put_is_gated_like_a_patch(self):
        """The gate belongs to the change, not the verb.

        ``ModelViewSet`` routes PUT to ``update`` and PATCH to
        ``partial_update``. Both write require_auth, so gating only one leaves
        the other open.
        """
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        before = UserProfile.objects.get(user=self.user).require_auth
        view = UserProfileViewSet.as_view({"put": "update"})

        request = self.factory.put(
            "/",
            data={
                "username": self.user.username,
                "name": "Bob",
                "email": self.user.email,
                "password": self.login_password,
                "require_auth": not before,
            },
            **self.extra,
        )
        response = view(request, user=self.user.username)

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["error"], "step_up_required")
        self.assertEqual(UserProfile.objects.get(user=self.user).require_auth, before)

    @override_settings(STEP_UP={"ACTIONS": {"require-auth-toggle"}, "MODE": "local"})
    @patch(
        "onadata.libs.serializers.user_profile_serializer."
        "send_verification_email.delay"
    )
    def test_a_form_put_omitting_require_auth_is_gated(self, _send_verification):
        """A form-encoded PUT that leaves out a boolean writes it as false.

        DRF reads an absent checkbox that way, so omitting the field switches
        the setting off. The gate has to read it the same way.
        """
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        RegistrationProfile.objects.create_profile(self.user)
        profile = UserProfile.objects.get(user=self.user)
        profile.require_auth = True
        profile.save()
        view = UserProfileViewSet.as_view({"put": "update"})

        request = self.factory.put(
            "/",
            data={
                "username": self.user.username,
                "name": "Bob",
                "email": self.user.email,
                "password": self.login_password,
            },
            format="multipart",
            **self.extra,
        )
        response = view(request, user=self.user.username)

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["audience"], "require-auth-toggle")
        self.assertTrue(UserProfile.objects.get(user=self.user).require_auth)

    @override_settings(STEP_UP={"ACTIONS": {"require-auth-toggle"}, "MODE": "local"})
    @patch(
        "onadata.libs.serializers.user_profile_serializer."
        "send_verification_email.delay"
    )
    def test_a_json_put_omitting_require_auth_is_not_challenged(
        self, _send_verification
    ):
        """JSON has no checkbox semantics. An absent key leaves the setting
        alone, so there is nothing to gate."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        RegistrationProfile.objects.create_profile(self.user)
        profile = UserProfile.objects.get(user=self.user)
        profile.require_auth = True
        profile.save()
        refused = self.factory.patch("/", data={"require_auth": False}, **self.extra)
        self.assertEqual(self.view(refused, user=self.user.username).status_code, 401)
        view = UserProfileViewSet.as_view({"put": "update"})

        request = self.factory.put(
            "/",
            data={
                "username": self.user.username,
                "name": "Bob",
                "email": self.user.email,
                "password": self.login_password,
            },
            format="json",
            **self.extra,
        )
        response = view(request, user=self.user.username)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(UserProfile.objects.get(user=self.user).require_auth)

    @override_settings(STEP_UP={"ACTIONS": {"require-auth-toggle"}, "MODE": "local"})
    def test_echoing_require_auth_unchanged_is_not_challenged(self):
        """A full-profile write sends require_auth back unchanged. Gating on
        its presence would challenge a name or city edit. Only a change is
        gated."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        before = UserProfile.objects.get(user=self.user).require_auth
        refused = self.factory.patch(
            "/", data={"require_auth": not before}, **self.extra
        )
        self.assertEqual(self.view(refused, user=self.user.username).status_code, 401)

        request = self.factory.patch(
            "/", data={"require_auth": before, "city": "Nairobi"}, **self.extra
        )
        response = self.view(request, user=self.user.username)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(UserProfile.objects.get(user=self.user).city, "Nairobi")

    @override_settings(STEP_UP={"ACTIONS": {"require-auth-toggle"}, "MODE": "local"})
    def test_a_grant_lets_require_auth_change(self):
        """With a grant for the toggle the require_auth change lands."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        before = UserProfile.objects.get(user=self.user).require_auth
        grant = issue_grant(self.user.pk, "require-auth-toggle")

        request = self.factory.patch(
            "/", data={"require_auth": not before, "grant": grant}, **self.extra
        )
        response = self.view(request, user=self.user.username)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            UserProfile.objects.get(user=self.user).require_auth, not before
        )

    @override_settings(
        STEP_UP={"ACTIONS": {"privacy-consent"}, "MODE": "local"},
        EU_CONSENT_METADATA_PATH=("outer", "eu_citizen_consent"),
    )
    def test_overwrite_merge_cannot_change_nested_consent_without_step_up(self):
        """The overwrite=false merge writes keys by name anywhere in the tree.
        A top-level key that lands on a nested consent leaf must still be
        gated. A path-based check on the raw payload would miss it."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        profile = UserProfile.objects.get(user=self.user)
        profile.metadata = {"outer": {"eu_citizen_consent": "yes"}}
        profile.save()

        data = {
            "metadata": json.dumps({"eu_citizen_consent": "no"}),
            "overwrite": "false",
        }
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["error"], "step_up_required")
        self.assertEqual(response.data["audience"], "privacy-consent")
        self.assertEqual(
            UserProfile.objects.get(user=self.user).metadata,
            {"outer": {"eu_citizen_consent": "yes"}},
        )

    @override_settings(
        STEP_UP={"ACTIONS": {"privacy-consent"}, "MODE": "local"},
        EU_CONSENT_METADATA_PATH=("outer", "eu_citizen_consent"),
    )
    def test_overwrite_merge_leaving_consent_alone_is_not_challenged(self):
        """Consent is gated only when the merge changes it."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        profile = UserProfile.objects.get(user=self.user)
        profile.metadata = {"outer": {"eu_citizen_consent": "yes"}}
        profile.save()
        consent_change = {
            "metadata": json.dumps({"eu_citizen_consent": "no"}),
            "overwrite": "false",
        }
        refused = self.factory.patch("/", data=consent_change, **self.extra)
        self.assertEqual(self.view(refused, user=self.user.username).status_code, 401)

        data = {"metadata": json.dumps({"city": "Nairobi"}), "overwrite": "false"}
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            UserProfile.objects.get(user=self.user).metadata,
            {"outer": {"eu_citizen_consent": "yes"}, "city": "Nairobi"},
        )

    @override_settings(STEP_UP={"ACTIONS": {"require-auth-toggle"}, "MODE": "local"})
    def test_an_invalid_sibling_field_keeps_the_require_auth_grant(self):
        """The whole request is validated before the gate, so a field the
        write would reject answers 400 and leaves the grant for the retry."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        before = UserProfile.objects.get(user=self.user).require_auth
        grant = issue_grant(self.user.pk, "require-auth-toggle")

        request = self.factory.patch(
            "/",
            data={"require_auth": not before, "twitter": "not a handle!"},
            format="json",
            HTTP_X_STEP_UP_GRANT=grant,
            **self.extra,
        )
        response = self.view(request, user=self.user.username)

        self.assertEqual(response.status_code, 400)
        self.assertIn("twitter", response.data)
        self.assertEqual(UserProfile.objects.get(user=self.user).require_auth, before)
        self.assertTrue(spend_grant(self.user.pk, "require-auth-toggle", grant))

    @override_settings(STEP_UP={"ACTIONS": {"require-auth-toggle"}, "MODE": "local"})
    def test_a_patch_gates_once(self):
        """partial_update delegates to update. The gate must run in only one
        of them, or every check behind it runs twice. The request needs a
        grant, because a refusal returns before a second run could happen."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        before = UserProfile.objects.get(user=self.user).require_auth
        grant = issue_grant(self.user.pk, "require-auth-toggle")

        with patch.object(
            UserProfileViewSet,
            "gated_change_refusal",
            autospec=True,
            side_effect=RequiresStepUp.gated_change_refusal,
        ) as gate:
            request = self.factory.patch(
                "/",
                data={"require_auth": not before, "grant": grant},
                format="json",
                **self.extra,
            )
            response = self.view(request, user=self.user.username)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            UserProfile.objects.get(user=self.user).require_auth, not before
        )
        gate.assert_called_once()

    @override_settings(
        STEP_UP={"ACTIONS": {"privacy-consent"}, "MODE": "local"},
        EU_CONSENT_METADATA_PATH=("outer", "eu_citizen_consent"),
    )
    def test_a_grant_lets_an_overwrite_merge_change_consent(self):
        """With a grant, a merge that changes the nested consent value goes through."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        profile = UserProfile.objects.get(user=self.user)
        profile.metadata = {"outer": {"eu_citizen_consent": "yes"}}
        profile.save()
        grant = issue_grant(self.user.pk, "privacy-consent")

        data = {
            "metadata": json.dumps({"eu_citizen_consent": "no"}),
            "overwrite": "false",
            "grant": grant,
        }
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            UserProfile.objects.get(user=self.user).metadata,
            {"outer": {"eu_citizen_consent": "no"}},
        )

    @override_settings(
        STEP_UP={
            "ACTIONS": {"privacy-consent", "require-auth-toggle", "change-email"},
            "MODE": "local",
        }
    )
    def test_an_overwrite_merge_does_not_gate_values_it_does_not_write(self):
        """The merge writes metadata only, so a require_auth or email sent
        alongside is ignored rather than challenged."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        profile = UserProfile.objects.get(user=self.user)
        before = profile.require_auth
        old_email = self.user.email
        refused = self.factory.patch(
            "/", data={"require_auth": not before}, **self.extra
        )
        self.assertEqual(self.view(refused, user=self.user.username).status_code, 401)

        data = {
            "metadata": json.dumps({"city": "Nairobi"}),
            "overwrite": "false",
            "require_auth": not before,
            "email": "somewhere.else@example.org",
        }
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)

        self.assertEqual(response.status_code, 200)
        profile.refresh_from_db()
        self.assertEqual(profile.metadata.get("city"), "Nairobi")
        self.assertEqual(profile.require_auth, before)
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, old_email)

    def test_partial_updates_empty_metadata(self):
        profile = UserProfile.objects.get(user=self.user)
        profile.metadata = {}
        profile.save()
        metadata = {"zebra": {"key1": "value1", "key2": "value2"}}
        json_metadata = json.dumps(metadata)
        data = {"metadata": json_metadata, "overwrite": "false"}
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(profile.metadata, metadata)

    def test_partial_updates_too_long(self):
        # the max field length for username is 30 in django
        username = "a" * 31
        data = {"username": username}
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {"username": ["Ensure this field has no more than 30 characters."]},
        )
        self.assertNotEqual(profile.user.username, username)

    def test_partial_update_metadata_field(self):
        metadata = {"zebra": {"key1": "value1", "key2": "value2"}}
        json_metadata = json.dumps(metadata)
        data = {
            "metadata": json_metadata,
        }
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(profile.metadata, metadata)

        # create a new key/value object if it doesn't exist
        data = {"metadata": '{"zebra": {"key3": "value3"}}', "overwrite": "false"}
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            profile.metadata,
            {"zebra": {"key1": "value1", "key2": "value2", "key3": "value3"}},
        )

        # update an existing key/value object
        data = {"metadata": '{"zebra": {"key2": "second"}}', "overwrite": "false"}
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            profile.metadata,
            {"zebra": {"key1": "value1", "key2": "second", "key3": "value3"}},
        )

        # add a new key/value object if the key doesn't exist
        data = {"metadata": '{"animal": "donkey"}', "overwrite": "false"}
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            profile.metadata,
            {
                "zebra": {"key1": "value1", "key2": "second", "key3": "value3"},
                "animal": "donkey",
            },
        )

        # don't pass overwrite param
        data = {"metadata": '{"b": "caah"}'}
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(profile.metadata, {"b": "caah"})

        # pass 'overwrite' param whose value isn't false
        data = {"metadata": '{"b": "caah"}', "overwrite": "falsey"}
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(profile.metadata, {"b": "caah"})

    def test_partial_update_metadata_clears_cached_profile(self):
        """A metadata update with overwrite=false invalidates the cached profile"""
        profile = UserProfile.objects.get(user=self.user)
        profile.metadata = {}
        profile.save()
        retrieve_view = UserProfileViewSet.as_view({"get": "retrieve"})

        # prime the cache with a retrieve
        request = self.factory.get("/", **self.extra)
        response = retrieve_view(request, user=self.user.username)
        self.assertEqual(response.status_code, 200)
        cache_key = f"{USER_PROFILE_PREFIX}{self.user.username}{self.user.username}"
        self.assertIsNotNone(cache.get(cache_key))

        data = {"metadata": '{"a": {"key1": "value1"}}', "overwrite": "false"}
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)
        self.assertEqual(response.status_code, 200)

        # the cached profile is gone and the next retrieve returns fresh data
        self.assertIsNone(cache.get(cache_key))
        request = self.factory.get("/", **self.extra)
        response = retrieve_view(request, user=self.user.username)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["metadata"], {"a": {"key1": "value1"}})

    def test_put_update(self):
        data = _profile_data()
        # create profile
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)

        # edit username with existing different user's username
        data["username"] = "bob"
        request = self.factory.put(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request, user="deno")
        self.assertEqual(response.status_code, 400)

        # update
        data["username"] = "roger"
        data["city"] = "Nairobi"
        request = self.factory.put(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request, user="deno")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["city"], data["city"])

    def test_profile_create_mixed_case(self):
        request = self.factory.get("/", **self.extra)
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        data = _profile_data()
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        del data["password"]
        profile = UserProfile.objects.get(user__username=data["username"].lower())
        data["id"] = profile.user.pk
        data["gravatar"] = str(profile.gravatar)
        data["url"] = "http://testserver/api/v1/profiles/deno"
        data["user"] = "http://testserver/api/v1/users/deno"
        data["username"] = "deno"
        data["metadata"] = {}
        data["metadata"]["last_password_edit"] = profile.metadata["last_password_edit"]
        data["joined_on"] = profile.user.date_joined
        self.assertEqual(response.data, data)

        data["username"] = "deno"
        data["joined_on"] = str(profile.user.date_joined)
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 400)
        self.assertIn("%s already exists" % data["username"], response.data["username"])

    @override_settings(
        AUTH_PASSWORD_VALIDATORS=[
            {"NAME": "onadata.libs.utils.validators.PreviousPasswordValidator"}
        ]
    )
    def test_change_password(self):
        view = UserProfileViewSet.as_view({"post": "change_password"})
        current_password = "bobbob"
        new_password = "bobbob1"
        old_token = Token.objects.get(user=self.user).key

        # Assert missing or invalid password are rejected
        post_data = {"current_password": "wrongpass", "new_password": new_password}
        request = self.factory.post("/", data=post_data, **self.extra)
        response = view(request, user="bob")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data, {"error": "Invalid password. You have 9 attempts left."}
        )

        post_data = {"current_password": current_password, "new_password": ""}
        request = self.factory.post("/", data=post_data, **self.extra)
        response = view(request, user="bob")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {"error": "current_password and new_password fields cannot be blank"},
        )

        post_data = {"current_password": "", "new_password": new_password}
        request = self.factory.post("/", data=post_data, **self.extra)
        response = view(request, user="bob")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {"error": "current_password and new_password fields cannot be blank"},
        )

        # Assert new password can not be the same as the current password
        post_data = {
            "current_password": current_password,
            "new_password": current_password,
        }
        request = self.factory.post("/", data=post_data, **self.extra)
        response = view(request, user="bob")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data, {"errors": ["You cannot use a previously used password."]}
        )

        # Assert password is changed when current_password and new_password meet criteria
        post_data = {"current_password": current_password, "new_password": new_password}

        request = self.factory.post("/", data=post_data, **self.extra)
        response = view(request, user="bob")
        now = timezone.now().isoformat()
        user = User.objects.get(username__iexact=self.user.username)
        user_profile = UserProfile.objects.get(user_id=user.id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            type(parse_datetime(user_profile.metadata["last_password_edit"])),
            type(parse_datetime(now)),
        )
        self.assertTrue(user.check_password(new_password))
        self.assertIn("access_token", response.data)
        self.assertIn("temp_token", response.data)
        self.assertEqual(response.data["username"], self.user.username)
        self.assertNotEqual(response.data["access_token"], old_token)
        new_token = response.data["access_token"]

        # Assert requests made with the old tokens are rejected
        post_data = {"current_password": new_password, "new_password": "random"}
        request = self.factory.post("/", data=post_data, **self.extra)
        response = view(request, user="bob")
        self.assertEqual(response.status_code, 401)

        # Assert user can not set old password as their password
        post_data = {"current_password": new_password, "new_password": current_password}
        request = self.factory.post(
            "/", data=post_data, **{"HTTP_AUTHORIZATION": f"Token {new_token}"}
        )
        response = view(request, user="bob")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data, {"errors": ["You cannot use a previously used password."]}
        )

    def test_change_password_wrong_current_password(self):
        view = UserProfileViewSet.as_view({"post": "change_password"})
        current_password = "wrong_pass"
        new_password = "bobbob1"
        post_data = {"current_password": current_password, "new_password": new_password}

        request = self.factory.post("/", data=post_data, **self.extra)
        response = view(request, user="bob")
        user = User.objects.get(username__iexact=self.user.username)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data, {"error": "Invalid password. You have 9 attempts left."}
        )
        self.assertFalse(user.check_password(new_password))

    def test_profile_create_with_name(self):
        data = {
            "username": "deno",
            "name": "Dennis deno",
            "email": "deno@columbia.edu",
            "city": "Denoville",
            "country": "US",
            "organization": "Dono Inc.",
            "website": "deno.com",
            "twitter": "denoerama",
            "require_auth": False,
            "password": "denodeno123",
            "is_org": False,
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)

        self.assertEqual(response.status_code, 201)
        del data["password"]
        profile = UserProfile.objects.get(user__username=data["username"])
        data["id"] = profile.user.pk
        data["first_name"] = "Dennis"
        data["last_name"] = "deno"
        data["gravatar"] = profile.gravatar
        data["url"] = "http://testserver/api/v1/profiles/deno"
        data["user"] = "http://testserver/api/v1/users/deno"
        data["metadata"] = {}
        data["metadata"]["last_password_edit"] = profile.metadata["last_password_edit"]
        data["joined_on"] = profile.user.date_joined

        self.assertEqual(response.data, data)

        user = User.objects.get(username="deno")
        self.assertTrue(user.is_active)

    def test_twitter_username_validation(self):
        data = {
            "username": "deno",
            "name": "Dennis deno",
            "email": "deno@columbia.edu",
            "city": "Denoville",
            "country": "US",
            "organization": "Dono Inc.",
            "website": "deno.com",
            "twitter": "denoerama",
            "require_auth": False,
            "password": "denodeno123",
            "is_org": False,
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)

        self.assertEqual(response.status_code, 201)
        data["twitter"] = "denoerama"
        data = {
            "username": "deno",
            "name": "Dennis deno",
            "email": "deno@columbia.edu",
            "city": "Denoville",
            "country": "US",
            "organization": "Dono Inc.",
            "website": "deno.com",
            "twitter": "denoeramaddfsdsl8729320392ujijdswkp--22kwklskdsjs",
            "require_auth": False,
            "password": "denodeno123",
            "is_org": False,
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data["twitter"],
            ["Invalid twitter username {}".format(data["twitter"])],
        )

        user = User.objects.get(username="deno")
        self.assertTrue(user.is_active)

    def test_email_username(self):
        data = {
            "username": "deno@columbia.edu",
            "name": "Dennis deno",
            "email": "deno@columbia.edu",
            "city": "Denoville",
            "country": "US",
            "organization": "Dono Inc.",
            "website": "deno.com",
            "twitter": "denoerama",
            "require_auth": False,
            "password": "denodeno324$",
            "is_org": False,
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["username"], "deno@columbia.edu")

        data = {
            "username": "columbia.txt",
            "name": "Dennis deno",
            "email": "deno2@columbia.edu",
            "city": "Denoville",
            "country": "US",
            "organization": "Dono Inc.",
            "website": "deno.com",
            "twitter": "denoerama",
            "require_auth": False,
            "password": "denodeno435$",
            "is_org": False,
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["username"], "columbia.txt")

    def test_unicode_username(self):
        """Test that usernames with Unicode/accented characters are accepted"""
        unicode_usernames = [
            ("sangaré", "sangare@example.com"),
            ("müller", "muller@example.com"),
            ("françois", "francois@example.com"),
            ("josé", "jose@example.com"),
        ]

        for username, email in unicode_usernames:
            data = {
                "username": username,
                "name": "Test User",
                "email": email,
                "city": "TestCity",
                "country": "US",
                "organization": "Test Inc.",
                "password": "testpass123$",
                "is_org": False,
            }
            request = self.factory.post(
                "/api/v1/profiles",
                data=json.dumps(data),
                content_type="application/json",
                **self.extra,
            )
            response = self.view(request)

            self.assertEqual(
                response.status_code,
                201,
                f"Failed to create user with Unicode username '{username}': {response.data}",
            )
            self.assertEqual(response.data["username"], username)

    def test_emoji_username_rejected(self):
        """Test that usernames containing emojis are rejected"""
        emoji_usernames = [
            "user😀",
            "🎉party",
            "test❤user",
            "👍",
        ]

        for username in emoji_usernames:
            data = {
                "username": username,
                "name": "Test User",
                "email": "emojitest@example.com",
                "city": "TestCity",
                "country": "US",
                "organization": "Test Inc.",
                "password": "testpass123$",
                "is_org": False,
            }
            request = self.factory.post(
                "/api/v1/profiles",
                data=json.dumps(data),
                content_type="application/json",
                **self.extra,
            )
            response = self.view(request)

            self.assertEqual(
                response.status_code,
                400,
                f"Username with emoji '{username}' should be rejected but got: {response.data}",
            )
            self.assertIn("username", response.data)

    def test_username_with_blocked_file_extensions(self):
        """Test that usernames ending with blocked file extensions are rejected"""
        blocked_extensions = ["json", "csv", "xls", "xlsx", "kml"]

        for ext in blocked_extensions:
            data = {
                "username": f"username.{ext}",
                "name": "Test User",
                "email": f"test{ext}@example.com",
                "city": "TestCity",
                "country": "US",
                "organization": "Test Inc.",
                "password": "testpass123",
                "is_org": False,
            }
            request = self.factory.post(
                "/api/v1/profiles",
                data=json.dumps(data),
                content_type="application/json",
                **self.extra,
            )
            response = self.view(request)

            self.assertEqual(response.status_code, 400)
            self.assertIn("username", response.data)

    def test_username_with_forward_slash(self):
        """Test that usernames with forward slashes are rejected"""
        invalid_usernames = ["user/name", "path/to/user", "test/"]

        for username in invalid_usernames:
            data = {
                "username": username,
                "name": "Test User",
                "email": f"{username.replace('/', '')}@example.com",
                "city": "TestCity",
                "country": "US",
                "password": "testpass123",
                "is_org": False,
            }
            request = self.factory.post(
                "/api/v1/profiles",
                data=json.dumps(data),
                content_type="application/json",
                **self.extra,
            )
            response = self.view(request)

            self.assertEqual(response.status_code, 400)
            self.assertIn("username", response.data)

    def test_username_with_special_characters(self):
        """Test that valid usernames with special characters are accepted"""
        valid_usernames = [
            "user-name",
            "user_name",
            "user.name",
            "user.middle.name",
            "user123",
            "user-name_123.test",
        ]

        for idx, username in enumerate(valid_usernames):
            data = {
                "username": username,
                "name": "Test User",
                "email": f"test{idx}@example.com",
                "city": "TestCity",
                "country": "US",
                "password": "testpass123",
                "is_org": False,
            }
            request = self.factory.post(
                "/api/v1/profiles",
                data=json.dumps(data),
                content_type="application/json",
                **self.extra,
            )
            response = self.view(request)

            self.assertEqual(
                response.status_code, 201, f"Failed for username: {username}"
            )
            self.assertEqual(response.data["username"], username)

    def test_email_like_usernames(self):
        """Test various email-like username formats"""
        # Email with subdomain
        data = {
            "username": "user@mail.example.com",
            "name": "Test User",
            "email": "user@mail.example.com",
            "city": "TestCity",
            "country": "US",
            "password": "testpass123",
            "is_org": False,
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["username"], "user@mail.example.com")

        # Email with plus sign
        data = {
            "username": "user+tag@example.com",
            "name": "Test User Plus",
            "email": "user+tag@example.com",
            "city": "TestCity",
            "country": "US",
            "password": "testpass123",
            "is_org": False,
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["username"], "user+tag@example.com")

    def test_username_case_sensitivity(self):
        """Test that email usernames are normalized to lowercase"""
        data = {
            "username": "User@Example.COM",
            "name": "Test User",
            "email": "user@example.com",
            "city": "TestCity",
            "country": "US",
            "password": "testpass123",
            "is_org": False,
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)

        self.assertEqual(response.status_code, 201)
        # Username should be normalized to lowercase
        self.assertEqual(response.data["username"], "user@example.com")

    def test_profile_create_existing_username_case_insensitive(self):
        """A profile cannot be created when the username already exists in a
        different case."""
        User.objects.create(username="MixedUser")
        data = {
            "username": "mixeduser",
            "name": "Mixed User",
            "email": "mixed@example.com",
            "city": "TestCity",
            "country": "US",
            "password": "testpass123",
            "is_org": False,
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 400)
        self.assertIn("mixeduser already exists", response.data["username"])

    def test_username_boundary_cases(self):
        """Test boundary cases for username validation"""
        # Username ending with .tx (not blocked)
        data = {
            "username": "data.tx",
            "name": "Test User TX",
            "email": "datatx@example.com",
            "city": "TestCity",
            "country": "US",
            "password": "testpass123",
            "is_org": False,
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["username"], "data.tx")

        # Username like data.jsons (not exactly .json)
        data = {
            "username": "data.jsons",
            "name": "Test User JSONS",
            "email": "datajsons@example.com",
            "city": "TestCity",
            "country": "US",
            "password": "testpass123",
            "is_org": False,
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["username"], "data.jsons")

        # Username with dots but not ending in blocked extension
        data = {
            "username": "test.user.name",
            "name": "Test User Dots",
            "email": "testdots@example.com",
            "city": "TestCity",
            "country": "US",
            "password": "testpass123",
            "is_org": False,
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["username"], "test.user.name")

    def test_username_with_numbers_and_special_chars(self):
        """Test usernames with mixed numbers and special characters"""
        data = {
            "username": "test123-user_456.name",
            "name": "Test Mixed User",
            "email": "testmixed@example.com",
            "city": "TestCity",
            "country": "US",
            "password": "somerandompass453",
            "is_org": False,
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data["username"], "test123-user_456.name")

    def test_blocked_extension_case_insensitive(self):
        """Test that blocked extensions work case-insensitively"""
        # Note: The regex is case-sensitive, but Django normalizes usernames to lowercase
        # So username.JSON becomes username.json before validation
        data = {
            "username": "Username.JSON",
            "name": "Test User JSON Upper",
            "email": "testjsonupper@example.com",
            "city": "TestCity",
            "country": "US",
            "password": "testpass123",
            "is_org": False,
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)

        # Should be rejected after normalization to lowercase
        self.assertEqual(response.status_code, 400)
        self.assertIn("username", response.data)

    def test_put_patch_method_on_names(self):
        data = _profile_data()
        # create profile
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)

        # update
        data["first_name"] = "Tom"
        del data["name"]
        request = self.factory.put(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )

        response = self.view(request, user="deno")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["first_name"], data["first_name"])

        first_name = "Henry"
        last_name = "Thierry"

        data = {"first_name": first_name, "last_name": last_name}
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)
        self.assertEqual(response.status_code, 200)

        self.assertEqual(response.data["first_name"], data["first_name"])
        self.assertEqual(response.data["last_name"], data["last_name"])

    @patch("django.core.mail.EmailMultiAlternatives.send")
    def test_send_email_activation_api(self, mock_send_mail):
        request = self.factory.get("/", **self.extra)
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        data = _profile_data()
        del data["name"]
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        # Activation email not sent
        self.assertFalse(mock_send_mail.called)
        user = User.objects.get(username="deno")
        self.assertTrue(user.is_active)

    def test_partial_update_without_password_fails(self):
        data = {"email": "user@example.com"}
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            {
                "non_field_errors": [
                    "Your password is required when updating your email address."
                ]
            },
            response.data,
        )

    def test_partial_update_with_invalid_email_fails(self):
        data = {"email": "user@example"}
        request = self.factory.patch("/", data=data, **self.extra)
        response = self.view(request, user=self.user.username)
        self.assertEqual(response.status_code, 400)

    @patch(
        (
            "onadata.libs.serializers.user_profile_serializer."
            "send_verification_email.delay"
        )
    )
    def test_partial_update_email(self, mock_send_verification_email):
        profile_data = _profile_data()
        self._create_user_using_profiles_endpoint(profile_data)

        rp = RegistrationProfile.objects.get(
            user__username=profile_data.get("username")
        )
        deno_extra = {"HTTP_AUTHORIZATION": "Token %s" % rp.user.auth_token}

        data = {"email": "user@example.com", "password": "invalid_password"}
        request = self.factory.patch("/", data=data, **deno_extra)
        response = self.view(request, user=profile_data.get("username"))
        self.assertEqual(response.status_code, 400)

        data = {"email": "user@example.com", "password": profile_data.get("password")}
        request = self.factory.patch("/", data=data, **deno_extra)
        response = self.view(request, user=profile_data.get("username"))
        profile = UserProfile.objects.get(user=rp.user)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(profile.user.email, "user@example.com")

        rp = RegistrationProfile.objects.get(
            user__username=profile_data.get("username")
        )
        self.assertIn("is_email_verified", rp.user.profile.metadata)
        self.assertFalse(rp.user.profile.metadata.get("is_email_verified"))
        self.assertTrue(mock_send_verification_email.called)

    def test_update_first_last_name_password_not_affected(self):
        data = {"first_name": "update_first", "last_name": "update_last"}
        request = self.factory.patch(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request, user=self.user.username)

        self.assertEqual(response.status_code, 200)

        view = ConnectViewSet.as_view(
            {"get": "list"}, authentication_classes=(DigestAuthentication,)
        )

        auth = DigestAuth("bob@columbia.edu", "bobbob")
        request = self._get_request_session_with_auth(view, auth)

        response = view(request)
        self.assertEqual(response.status_code, 200)

    @patch(
        (
            "onadata.libs.serializers.user_profile_serializer."
            "send_verification_email.delay"
        )
    )
    def test_partial_update_unique_email_api(self, mock_send_verification_email):
        profile_data = {
            "username": "bobby",
            "first_name": "Bob",
            "last_name": "Blender",
            "email": "bobby@columbia.edu",
            "city": "Bobville",
            "country": "US",
            "organization": "Bob Inc.",
            "website": "bob.com",
            "twitter": "boberama",
            "require_auth": False,
            "password": "bobbob123",
            "is_org": False,
            "name": "Bob Blender",
        }
        self._create_user_using_profiles_endpoint(profile_data)

        rp = RegistrationProfile.objects.get(
            user__username=profile_data.get("username")
        )
        deno_extra = {"HTTP_AUTHORIZATION": "Token %s" % rp.user.auth_token}

        data = {"email": "example@gmail.com", "password": profile_data.get("password")}
        request = self.factory.patch(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **deno_extra,
        )
        response = self.view(request, user=rp.user.username)

        self.assertEqual(response.status_code, 200)

        rp = RegistrationProfile.objects.get(
            user__username=profile_data.get("username")
        )
        self.assertIn("is_email_verified", rp.user.profile.metadata)
        self.assertFalse(rp.user.profile.metadata.get("is_email_verified"))
        self.assertTrue(mock_send_verification_email.called)

        self.assertEqual(response.data["email"], data["email"])
        # create User
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(_profile_data()),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        user = User.objects.get(username="deno")
        # Update email
        request = self.factory.patch(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request, user=user.username)

        self.assertEqual(response.status_code, 400)

    def test_profile_create_fails_with_long_first_and_last_names(self):
        data = {
            "username": "machicimo",
            "email": "mike@columbia.edu",
            "city": "Denoville",
            "country": "US",
            "last_name": "undeomnisistenatuserrorsitvoluptatem",
            "first_name": "quirationevoluptatemsequinesciunt",
        }
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(
            response.data["first_name"][0],
            "Ensure this field has no more than 30 characters.",
        )
        self.assertEqual(
            response.data["last_name"][0],
            "Ensure this field has no more than 30 characters.",
        )
        self.assertEqual(response.status_code, 400)

    @all_requests
    def grant_perms_form_builder(
        self, url, request
    ):  # pylint: disable=no-self-use,unused-argument
        assert "X-ONADATA-KOBOCAT-AUTH" in request.headers

        response = requests.Response()
        response.status_code = 201
        setattr(
            response,
            "_content",
            {"detail": "Successfully granted default model level perms to user."},
        )
        return response

    def test_create_user_with_given_name(self):
        registered_functions = [r[1]() for r in signals.post_save.receivers]
        self.assertIn(set_kpi_formbuilder_permissions, registered_functions)
        with HTTMock(self.grant_perms_form_builder):
            with self.settings(KPI_FORMBUILDER_URL="http://test_formbuilder$"):
                extra_data = {"username": "rust"}
                self._login_user_and_profile(extra_post_data=extra_data)

    def test_get_monthly_submissions(self):
        """
        Test getting monthly submissions for a user
        """
        view = UserProfileViewSet.as_view({"get": "monthly_submissions"})
        # publish form and make submissions
        self._publish_xls_form_to_project()
        self._make_submissions()
        count1 = Instance.objects.filter(xform=self.xform).count()

        request = self.factory.get("/", **self.extra)
        response = view(request, user=self.user.username)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.xform.shared)
        self.assertEqual(response.data, {"private": count1})

        # publish another form, make submission and make it public
        self._publish_form_with_hxl_support()
        self.assertEqual(self.xform.id_string, "hxl_example")
        count2 = (
            Instance.objects.filter(xform=self.xform)
            .filter(date_created__year=datetime.datetime.now().year)
            .filter(date_created__month=datetime.datetime.now().month)
            .filter(date_created__day=datetime.datetime.now().day)
            .count()
        )

        self.xform.shared = True
        self.xform.save()
        request = self.factory.get("/", **self.extra)
        response = view(request, user=self.user.username)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"private": count1, "public": count2})

    def test_get_monthly_submissions_with_year_and_month_params(self):
        """
        Test passing both month and year params
        """
        view = UserProfileViewSet.as_view({"get": "monthly_submissions"})
        # publish form and make a submission dated 2013-02-18
        self._publish_xls_form_to_project()
        survey = self.surveys[0]
        submission_time = parse_datetime("2013-02-18 15:54:01Z")
        self._make_submission(
            os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                survey,
                survey + ".xml",
            ),
            forced_submission_time=submission_time,
        )
        count = (
            Instance.objects.filter(xform=self.xform)
            .filter(date_created__month=2)
            .filter(date_created__year=2013)
            .count()
        )

        # get submission count and assert the response is correct
        data = {"month": 2, "year": 2013}
        request = self.factory.get("/", data=data, **self.extra)
        response = view(request, user=self.user.username)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.xform.shared)
        self.assertEqual(response.data, {"private": count})

    def test_monthly_submissions_with_month_param(self):
        """
        Test that by passing only the value for month,
        the year is assumed to be the current year
        """
        view = UserProfileViewSet.as_view({"get": "monthly_submissions"})
        month = datetime.datetime.now().month
        year = datetime.datetime.now().year

        # publish form and make submissions
        self._publish_xls_form_to_project()
        self._make_submissions()
        count = (
            Instance.objects.filter(xform=self.xform)
            .filter(date_created__year=year)
            .filter(date_created__month=month)
            .count()
        )

        data = {"month": month}
        request = self.factory.get("/", data=data, **self.extra)
        response = view(request, user=self.user.username)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.xform.shared)
        self.assertEqual(response.data, {"private": count})

    def test_monthly_submissions_with_year_param(self):
        """
        Test that by passing only the value for year
        the month is assumed to be the current month
        """
        view = UserProfileViewSet.as_view({"get": "monthly_submissions"})
        month = datetime.datetime.now().month

        # publish form and make submissions dated the year 2013
        # and the current month
        self._publish_xls_form_to_project()
        survey = self.surveys[0]
        _time = parse_datetime("2013-" + str(month) + "-18 15:54:01Z")
        self._make_submission(
            os.path.join(
                self.main_directory,
                "fixtures",
                "transportation",
                "instances",
                survey,
                survey + ".xml",
            ),
            forced_submission_time=_time,
        )
        count = (
            Instance.objects.filter(xform=self.xform)
            .filter(date_created__year=2013)
            .filter(date_created__month=month)
            .count()
        )

        data = {"year": 2013}
        request = self.factory.get("/", data=data, **self.extra)
        response = view(request, user=self.user.username)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(self.xform.shared)
        self.assertEqual(response.data, {"private": count})

    @override_settings(ENABLE_EMAIL_VERIFICATION=True)
    @patch("onadata.apps.api.viewsets.user_profile_viewset.RegistrationProfile")
    def test_reads_from_master(self, mock_rp_class):
        """
        Test that on failure to retrieve a UserProfile in the first
        try a second query is run on the master database
        """
        data = _profile_data()
        self._create_user_using_profiles_endpoint(data)

        view = UserProfileViewSet.as_view({"get": "verify_email"})
        rp = RegistrationProfile.objects.get(user__username=data.get("username"))
        _data = {"verification_key": rp.activation_key}
        mock_rp_class.DoesNotExist = RegistrationProfile.DoesNotExist
        mock_rp_class.objects.select_related(
            "user", "user__profile"
        ).get.side_effect = [RegistrationProfile.DoesNotExist, rp]
        request = self.factory.get("/", data=_data)
        response = view(request)
        self.assertEqual(response.status_code, 200)
        self.assertIn("is_email_verified", response.data)
        self.assertIn("username", response.data)
        self.assertTrue(response.data.get("is_email_verified"))
        self.assertEqual(response.data.get("username"), data.get("username"))
        self.assertEqual(
            mock_rp_class.objects.select_related(
                "user", "user__profile"
            ).get.call_count,
            2,
        )

    def test_change_password_attempts(self):
        view = UserProfileViewSet.as_view({"post": "change_password"})

        # clear cache
        cache.delete("change_password_attempts-bob")
        cache.delete("lockout_change_password_user-bob")
        self.assertIsNone(cache.get("change_password_attempts-bob"))
        self.assertIsNone(cache.get("lockout_change_password_user-bob"))

        # first attempt
        current_password = "wrong_pass"
        new_password = "bobbob1"
        post_data = {"current_password": current_password, "new_password": new_password}
        request = self.factory.post("/", data=post_data, **self.extra)
        response = view(request, user="bob")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data, {"error": "Invalid password. You have 9 attempts left."}
        )
        self.assertEqual(cache.get("change_password_attempts-bob"), 1)

        # second attempt
        request = self.factory.post("/", data=post_data, **self.extra)
        response = view(request, user="bob")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data, {"error": "Invalid password. You have 8 attempts left."}
        )
        self.assertEqual(cache.get("change_password_attempts-bob"), 2)

        # check user is locked out
        request = self.factory.post("/", data=post_data, **self.extra)
        cache.set("change_password_attempts-bob", 9)
        self.assertIsNone(cache.get("lockout_change_password_user-bob"))
        response = view(request, user="bob")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {"error": "Too many password reset attempts. Try again in 30 minutes"},
        )
        self.assertEqual(cache.get("change_password_attempts-bob"), 10)
        self.assertIsNotNone(cache.get("lockout_change_password_user-bob"))
        lockout = datetime.datetime.strptime(
            cache.get("lockout_change_password_user-bob"), "%Y-%m-%dT%H:%M:%S"
        )
        self.assertIsInstance(lockout, datetime.datetime)

        # clear cache
        cache.delete("change_password_attempts-bob")
        cache.delete("lockout_change_password_user-bob")

    @patch("onadata.apps.main.signals.send_generic_email")
    @override_settings(ENABLE_ACCOUNT_ACTIVATION_EMAILS=True)
    def test_account_activation_emails(self, mock_send_mail):
        request = self.factory.get("/", **self.extra)
        response = self.view(request)
        self.assertEqual(response.status_code, 200)
        data = _profile_data()
        del data["name"]
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)

        # Account notification email sent
        self.assertTrue(mock_send_mail.called)
        self.assertEqual(mock_send_mail.call_count, 2)

        mock_send_mail.assert_has_calls(
            [
                call(
                    data["email"],
                    "\nHi deno,\n\nYour account has been "
                    "successfully created! Kindly wait till an "
                    "administrator activates your account."
                    "\n\nThank you for choosing Ona!\n"
                    "Please contact us with any questions, "
                    "we're always happy to help."
                    "\n\nThanks,\nThe Team at Ona",
                    "Ona account created - Pending activation",
                ),
                call(
                    data["email"],
                    "\nHi deno,\n\nYour account has been activated."
                    "\n\nThank you for choosing Ona!"
                    "\n\nThanks,\nThe Team at Ona",
                    "Ona account activated",
                ),
            ]
        )

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    @override_settings(ENABLE_EMAIL_VERIFICATION=True)
    @patch(
        (
            "onadata.libs.serializers.user_profile_serializer."
            "send_verification_email.delay"
        )
    )
    def test_accept_invitaton(self, mock_send_email):
        """An invitation is accepted successfuly"""
        self._project_create()
        invitation = ProjectInvitation.objects.create(
            email="janedoe@example.com",
            project=self.project,
            role="editor",
        )
        # user registers using same email as invitation email
        data = _profile_data()
        del data["name"]
        data["email"] = invitation.email
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        user = User.objects.get(username="deno")
        mock_send_email.assert_called_once()
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, ProjectInvitation.Status.ACCEPTED)
        self.assertTrue(EditorRole.user_has_role(user, self.project))

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    @override_settings(ENABLE_EMAIL_VERIFICATION=True)
    @override_settings(
        AUTH_PASSWORD_VALIDATORS=[
            {
                "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",  # noqa
            },
        ]
    )
    @patch(
        (
            "onadata.libs.serializers.user_profile_serializer."
            "send_verification_email.delay"
        )
    )
    def test_password_optional(self, mock_send_verification_email):
        """Field `password` is optional"""
        # password not provided
        data = _profile_data()
        del data["name"]
        del data["password"]
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        profile = UserProfile.objects.get(user__username=data["username"])
        data["id"] = profile.user.pk
        data["gravatar"] = profile.gravatar
        data["url"] = "http://testserver/api/v1/profiles/deno"
        data["user"] = "http://testserver/api/v1/users/deno"
        data["metadata"] = {}
        data["metadata"]["last_password_edit"] = profile.metadata["last_password_edit"]
        data["joined_on"] = profile.user.date_joined
        data["name"] = "%s %s" % ("Dennis", "erama")
        self.assertEqual(response.data, data)
        self.assertTrue(mock_send_verification_email.called)
        user = User.objects.get(username="deno")
        self.assertTrue(user.is_active)
        # password blank
        data = _profile_data()
        user.delete()
        del data["name"]
        data["password"] = ""
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        profile = UserProfile.objects.get(user__username=data["username"])
        data["id"] = profile.user.pk
        data["gravatar"] = profile.gravatar
        data["url"] = "http://testserver/api/v1/profiles/deno"
        data["user"] = "http://testserver/api/v1/users/deno"
        data["metadata"] = {}
        data["metadata"]["last_password_edit"] = profile.metadata["last_password_edit"]
        data["joined_on"] = profile.user.date_joined
        data["name"] = "%s %s" % ("Dennis", "erama")
        del data["password"]
        self.assertEqual(response.data, data)
        self.assertTrue(mock_send_verification_email.called)
        user = User.objects.get(username="deno")
        self.assertTrue(user.is_active)

    def test_cache_isolation_between_users_retrieve(self):
        """Test that user A's cached profile is not accessible to user B"""
        # Create user A
        user_a_data = _profile_data()
        user_a_data["username"] = "user_a"
        user_a_data["email"] = "user_a@example.com"
        user_a_data["first_name"] = "UserA"
        user_a_data["name"] = "UserA lastname"
        self._create_user_using_profiles_endpoint(user_a_data)
        user_a = User.objects.get(username="user_a")
        token_a = Token.objects.get(user=user_a)
        user_a_extra = {"HTTP_AUTHORIZATION": f"Token {token_a.key}"}

        # Create user B
        user_b_data = _profile_data()
        user_b_data["username"] = "user_b"
        user_b_data["email"] = "user_b@example.com"
        user_b_data["first_name"] = "UserB"
        user_b_data["name"] = "UserB lastname"
        self._create_user_using_profiles_endpoint(user_b_data)
        user_b = User.objects.get(username="user_b")
        token_b = Token.objects.get(user=user_b)
        user_b_extra = {"HTTP_AUTHORIZATION": f"Token {token_b.key}"}

        cache.clear()
        retrieve_view = UserProfileViewSet.as_view({"get": "retrieve"})

        # User A retrieves their own profile
        request_a = self.factory.get("/", **user_a_extra)
        response_a = retrieve_view(request_a, user="user_a")
        self.assertEqual(response_a.status_code, 200)
        self.assertEqual(response_a.data["first_name"], "UserA")
        self.assertEqual(response_a.data["email"], user_a_data["email"])

        # Verify user A's profile is cached with user A as requester
        cache_key_a = f"{USER_PROFILE_PREFIX}user_a{user_a.username}"
        cached_data_a = cache.get(cache_key_a)
        self.assertIsNotNone(cached_data_a)
        self.assertEqual(cached_data_a["first_name"], "UserA")
        self.assertEqual(cached_data_a["email"], user_a_data["email"])

        # User B retrieves user A's profile
        request_b = self.factory.get("/", **user_b_extra)
        response_b = retrieve_view(request_b, user="user_a")
        self.assertEqual(response_b.status_code, 200)
        self.assertEqual(response_b.data["first_name"], "UserA")
        self.assertTrue("email" not in response_b)

        # Verify user B profile cache for user A
        user_b_cache_key_of_user_a = f"{USER_PROFILE_PREFIX}user_a{user_b.username}"
        cache_b_a = cache.get(user_b_cache_key_of_user_a)
        self.assertIsNotNone(cache_b_a)
        self.assertEqual(cache_b_a["first_name"], "UserA")
        self.assertTrue("email" not in cache_b_a)

        # User B retrieves their own profile
        request_b_own = self.factory.get("/", **user_b_extra)
        response_b_own = retrieve_view(request_b_own, user="user_b")
        self.assertEqual(response_b_own.status_code, 200)
        self.assertEqual(response_b_own.data["first_name"], "UserB")
        self.assertEqual(response_b_own.data["email"], user_b_data["email"])

        # Verify user B's own profile cache
        cache_key_b_own = f"{USER_PROFILE_PREFIX}user_b{user_b.username}"
        cached_data_b_own = cache.get(cache_key_b_own)
        self.assertIsNotNone(cached_data_b_own)
        self.assertEqual(cached_data_b_own["first_name"], "UserB")
        self.assertEqual(cached_data_b_own["email"], user_b_data["email"])

    @override_settings(
        AUTH_PASSWORD_VALIDATORS=[
            {
                "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
                "OPTIONS": {"min_length": 9},
            },
        ]
    )
    def test_registration_rolls_back_on_password_validation_failure(self):
        """Failed registration should not leave behind orphaned DB records."""
        data = _profile_data()
        data["password"] = "abc"  # too short, will fail validation

        user_count = User.objects.count()
        reg_count = RegistrationProfile.objects.count()
        profile_count = UserProfile.objects.count()

        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 400)
        self.assertIn("password", response.data)

        self.assertEqual(User.objects.count(), user_count)
        self.assertEqual(RegistrationProfile.objects.count(), reg_count)
        self.assertEqual(UserProfile.objects.count(), profile_count)

    @patch(
        "onadata.libs.serializers.user_profile_serializer.UserProfile.objects.create",
        side_effect=IntegrityError("duplicate key"),
    )
    def test_registration_rolls_back_on_profile_creation_failure(self, mock_create):
        """User and RegistrationProfile are rolled back if UserProfile creation fails."""
        data = _profile_data()

        user_count = User.objects.count()
        reg_count = RegistrationProfile.objects.count()

        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        with self.assertRaises(IntegrityError):
            self.view(request)

        self.assertEqual(User.objects.count(), user_count)
        self.assertEqual(RegistrationProfile.objects.count(), reg_count)

    @override_settings(AUTO_ACTIVATE_NEW_USERS=True)
    def test_profile_create_user_active_by_default(self):
        """User is active when AUTO_ACTIVATE_NEW_USERS is True."""
        data = _profile_data()
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        user = User.objects.get(username=data["username"])
        self.assertTrue(user.is_active)

    @override_settings(AUTO_ACTIVATE_NEW_USERS=False)
    def test_profile_create_user_inactive_when_disabled(self):
        """User stays inactive when AUTO_ACTIVATE_NEW_USERS is False."""
        data = _profile_data()
        request = self.factory.post(
            "/api/v1/profiles",
            data=json.dumps(data),
            content_type="application/json",
            **self.extra,
        )
        response = self.view(request)
        self.assertEqual(response.status_code, 201)
        user = User.objects.get(username=data["username"])
        self.assertFalse(user.is_active)
