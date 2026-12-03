# -*- coding: utf-8 -*-
"""
Tests for the step-up gates on an organisation's require_auth, its owner and
manager roles, and its encryption key.
"""

from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from django_otp.plugins.otp_totp.models import TOTPDevice
from multidb.pinning import use_master
from oidc.stepup_grants import issue_grant, spend_grant

from onadata.apps.api.models.organization_profile import (
    OrganizationProfile,
    get_organization_members_team,
)
from onadata.apps.api.tasks import share_project_async
from onadata.apps.api.tools import (
    get_organization_members,
    remove_user_from_organization,
)
from onadata.apps.api.viewsets.organization_profile_viewset import (
    OrganizationProfileViewSet,
)
from onadata.apps.api.viewsets.v2.organization_profile_viewset import (
    OrganizationProfileViewSet as OrganizationProfileViewSetV2,
)
from onadata.apps.logger.models.kms import KMSKey
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.models.share_team_project import ShareTeamProject
from onadata.libs.permissions import (
    EditorRole,
    ManagerRole,
    OwnerRole,
    ReadOnlyRole,
    get_team_project_default_permissions,
)
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.test_utils.stepup import (
    EDITOR_BECOMES_OWNER,
    StepUpGateTestCase,
    gating,
)

ORG_VIEWSET = "onadata.apps.api.viewsets.organization_profile_viewset"


@gating("require-auth-toggle")
class TestOrganisationRequireAuthGate(StepUpGateTestCase):
    """An organisation's profile is a UserProfile, so its require_auth is the
    same column the personal profile gates."""

    def setUp(self):
        super().setUp()
        self._org_create()

    def _patch_org(self, data, headers=None):
        view = OrganizationProfileViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/", data=data, format="json", **{**self.extra, **(headers or {})}
        )
        return view(request, user="denoinc")

    def _require_auth(self):
        return OrganizationProfile.objects.get(user__username="denoinc").require_auth

    def test_toggling_require_auth_is_challenged(self):
        """Without a grant, turning on ``require_auth`` answers 401 and the value stays
        off."""
        self.assertFalse(self._require_auth())

        response = self._patch_org({"require_auth": True})

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["audience"], "require-auth-toggle")
        self.assertFalse(self._require_auth())

    def test_a_grant_lets_the_toggle_through(self):
        """A grant in the header lets ``require_auth`` turn on."""
        grant = issue_grant(self.user.pk, "require-auth-toggle")

        response = self._patch_org(
            {"require_auth": True}, {"HTTP_X_STEP_UP_GRANT": grant}
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(self._require_auth())

    def test_other_changes_are_not_challenged(self):
        """A rename that leaves ``require_auth`` as it is needs no grant."""
        self.assertEqual(self._patch_org({"require_auth": True}).status_code, 401)

        response = self._patch_org({"name": "Dennis Inc", "require_auth": False})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            OrganizationProfile.objects.get(user__username="denoinc").name,
            "Dennis Inc",
        )

    def test_an_invalid_sibling_field_keeps_the_grant(self):
        """The whole request is validated before the gate, so a field the
        write would reject answers 400 and leaves the grant for the retry."""
        grant = issue_grant(self.user.pk, "require-auth-toggle")

        response = self._patch_org(
            {"require_auth": True, "name": "x" * 31}, {"HTTP_X_STEP_UP_GRANT": grant}
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("name", response.data)
        self.assertFalse(self._require_auth())
        self.assertTrue(spend_grant(self.user.pk, "require-auth-toggle", grant))

    def test_a_form_put_omitting_require_auth_is_gated(self):
        """A form-encoded PUT that leaves out a boolean writes it as false, so
        omitting the checkbox switches the setting off.

        The request renames the organisation. validate_org refuses the current
        name, and the request must otherwise be valid to reach the gate.
        """
        organization = OrganizationProfile.objects.get(user__username="denoinc")
        organization.require_auth = True
        organization.save()
        view = OrganizationProfileViewSet.as_view({"put": "update"})

        request = self.factory.put(
            "/",
            data={
                "org": "denoinc-renamed",
                "name": "Dennis",
                "email": "mail@mail-server.org",
            },
            format="multipart",
            **self.extra,
        )
        response = view(request, user="denoinc")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["audience"], "require-auth-toggle")
        self.assertTrue(self._require_auth())


@gating("grant-org-admin")
class TestOrganisationAdminRoleGate(StepUpGateTestCase):
    """An owner or manager can change every gated setting of the
    organisation with their own factor, so a stolen session must not be able
    to appoint one."""

    def setUp(self):
        super().setUp()
        self._org_create()
        self.alice = self._create_user("alice", "alice", create_profile=True)
        self.assertNotEqual(self.alice, self.user)
        self.assertFalse(OwnerRole.user_has_role(self.alice, self.organization))
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.organization))

    # pylint: disable=too-many-arguments,too-many-positional-arguments
    def _member_request(
        self,
        method,
        role,
        headers=None,
        username="alice",
        viewset=OrganizationProfileViewSet,
    ):
        view = viewset.as_view({method: "members"})
        request = getattr(self.factory, method)(
            "/",
            data={"username": username, "role": role},
            format="json",
            **{**self.extra, **(headers or {})},
        )
        return view(request, user="denoinc")

    def _add_member(self, role, headers=None):
        return self._member_request("post", role, headers)

    def _make_alice(self, role=None):
        self._add_user_to_organization(self.organization, self.alice, role)
        self.assertIn(self.alice, get_organization_members(self.organization))

    def test_appointing_an_owner_is_challenged(self):
        """Without a grant, a new owner answers 401 and the user gets no owner role."""
        response = self._add_member("owner")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["audience"], "grant-org-admin")
        self.assertFalse(OwnerRole.user_has_role(self.alice, self.organization))

    def test_a_grant_lets_the_owner_through(self):
        """A grant in the header makes the new member an owner."""
        grant = issue_grant(self.user.pk, "grant-org-admin")

        response = self._add_member("owner", {"HTTP_X_STEP_UP_GRANT": grant})

        self.assertEqual(response.status_code, 201)
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.organization))

    def test_a_member_change_locks_both_teams_before_it_checks(self):
        """A member change locks the members and Owners teams before the member
        check, and so before it writes. A removal that runs at the same time
        then commits before the check reads the members."""
        jane = self._create_user("jane", "jane", create_profile=True)
        for member, viewset in (
            (self.alice, OrganizationProfileViewSet),
            (jane, OrganizationProfileViewSetV2),
        ):
            with self.subTest(viewset=viewset.__module__):
                self._assert_teams_locked_before_the_check(member, viewset)

    def _assert_teams_locked_before_the_check(self, member, viewset):
        self.assertFalse(OwnerRole.user_has_role(member, self.organization))
        grant = issue_grant(self.user.pk, "grant-org-admin")
        check = viewset.member_role_refusal
        queries_at_check = []
        queries = CaptureQueriesContext(connection)

        def record(view, *args):
            queries_at_check.append(len(queries.captured_queries))
            return check(view, *args)

        with queries, patch.object(
            viewset, "member_role_refusal", autospec=True, side_effect=record
        ):
            response = self._member_request(
                "post",
                "owner",
                {"HTTP_X_STEP_UP_GRANT": grant},
                username=member.username,
                viewset=viewset,
            )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(OwnerRole.user_has_role(member, self.organization))
        self.assertFalse(spend_grant(self.user.pk, "grant-org-admin", grant))
        sql = [query["sql"] for query in queries.captured_queries]
        team_lock = [
            i
            for i, query in enumerate(sql)
            if "FOR UPDATE" in query
            and "denoinc#members" in query
            and "denoinc#Owners" in query
        ]
        first_join = next(
            i
            for i, query in enumerate(sql)
            if query.startswith('INSERT INTO "auth_user_groups"')
        )
        self.assertTrue(team_lock, "the member change locked no team row")
        self.assertEqual(len(queries_at_check), 1)
        self.assertLess(team_lock[0], queries_at_check[0])
        self.assertLess(team_lock[0], first_join)

    def test_other_roles_are_not_challenged(self):
        """A new editor member needs no grant, but a new owner does."""
        self.assertEqual(self._add_member("owner").status_code, 401)

        response = self._add_member("editor")

        self.assertEqual(response.status_code, 201)
        self.assertIn(self.alice, get_organization_members(self.organization))
        self.assertFalse(OwnerRole.user_has_role(self.alice, self.organization))

    @override_settings(STEP_UP={"MODE": "local", "ACTIONS": ["change-email"]})
    def test_a_member_add_skips_the_lookups_where_nothing_it_needs_is_gated(self):
        """The members team is read only for a gate that applies."""
        with patch(
            f"{ORG_VIEWSET}.get_organization_members_team",
            wraps=get_organization_members_team,
        ) as members_team:
            response = self._add_member("owner")

        self.assertEqual(response.status_code, 201)
        members_team.assert_not_called()
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.organization))

    def test_appointing_a_manager_through_v2_is_challenged(self):
        """The v2 members route gates a new manager as v1 does."""
        response = self._member_request(
            "post", "manager", viewset=OrganizationProfileViewSetV2
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["audience"], "grant-org-admin")
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.organization))

    def test_re_appointing_an_owner_is_not_challenged(self):
        """Adding an owner who already holds the role needs no grant."""
        self.assertEqual(self._add_member("owner").status_code, 401)
        self._make_alice("owner")
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.organization))

        response = self._add_member("owner")

        self.assertEqual(response.status_code, 201)
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.organization))

    def test_demoting_an_owner_to_manager_is_not_challenged(self):
        """A PUT that moves an owner down to manager needs no grant."""
        self.assertEqual(self._add_member("owner").status_code, 401)
        self._make_alice("owner")
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.organization))

        response = self._member_request("put", "manager")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.organization))
        self.assertFalse(OwnerRole.user_has_role(self.alice, self.organization))

    def test_an_unknown_username_keeps_the_grant(self):
        """The username is validated first, so a typo does not spend it."""
        grant = issue_grant(self.user.pk, "grant-org-admin")

        response = self._member_request(
            "post", "owner", {"HTTP_X_STEP_UP_GRANT": grant}, username="nobody"
        )

        self.assertEqual(response.status_code, 400)
        self.assertTrue(spend_grant(self.user.pk, "grant-org-admin", grant))

    def test_promoting_a_member_to_owner_through_v1_put_is_challenged(self):
        """A v1 PUT that makes a member an owner answers 401 without a grant."""
        self._make_alice()

        response = self._member_request("put", "owner")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["audience"], "grant-org-admin")
        self.assertFalse(OwnerRole.user_has_role(self.alice, self.organization))

    def test_a_grant_lets_the_owner_through_v2(self):
        """A grant lets the v2 members route make the new member an owner."""
        grant = issue_grant(self.user.pk, "grant-org-admin")

        response = self._member_request(
            "post",
            "owner",
            {"HTTP_X_STEP_UP_GRANT": grant},
            viewset=OrganizationProfileViewSetV2,
        )

        self.assertEqual(response.status_code, 201)
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.organization))


@gating("grant-org-admin")
class TestMemberCheckReadsThePrimary(TestBase):
    """The member check runs after the member teams are locked on the
    primary, so it reads the primary too. A TransactionTestCase, as
    ``lagging_replica`` needs."""

    def setUp(self):
        super().setUp()
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        self.organization = self._create_organization("denoinc", "Dennis", self.user)
        self.alice = self._create_user("alice", "alice", create_profile=True)
        self._add_user_to_organization(self.organization, self.alice, OwnerRole.name)
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.organization))

    def test_an_owner_removed_on_the_primary_is_challenged(self):
        """The replica still shows alice as an owner. Adding her back as an
        owner appoints one, so the check must see her removed."""
        request = self.factory.post("/")
        request.user = self.user

        with lagging_replica():
            remove_user_from_organization(self.organization, self.alice)
            self.assertTrue(OwnerRole.user_has_role(self.alice, self.organization))
            with use_master:
                self.assertFalse(OwnerRole.user_has_role(self.alice, self.organization))
            refusal = OrganizationProfileViewSet().member_role_refusal(
                request, self.organization, {"username": "alice", "role": "owner"}
            )

        self.assertIsNotNone(refusal)
        self.assertEqual(refusal.status_code, 401)
        self.assertEqual(refusal.data["audience"], "grant-org-admin")


@gating("share-team-admin")
class TestOrganisationMembersTeamGate(StepUpGateTestCase):
    """Adding a member shares every organisation project with them at the
    members team's role, and each form's meta permissions can turn that role
    into owner."""

    def setUp(self):
        super().setUp()
        self._org_create()
        org_url = f"http://testserver/api/v1/users/{self.organization.user.username}"
        self._project_create({"owner": org_url})
        members_team = get_organization_members_team(self.organization)
        ShareTeamProject(members_team, self.project, EditorRole.name).save()
        self._publish_xls_form_to_project()
        self.assertEqual(self.xform.user, self.organization.user)
        self.alice = self._create_user("alice", "alice", create_profile=True)

    def _add_member(self, headers=None, viewset=OrganizationProfileViewSet):
        view = viewset.as_view({"post": "members"})
        request = self.factory.post(
            "/",
            data={"username": "alice", "role": "editor"},
            format="json",
            **{**self.extra, **(headers or {})},
        )
        return view(request, user=self.organization.user.username)

    def _alice_owns_the_form(self):
        return OwnerRole.user_has_role(self.alice, self.xform)

    def test_adding_a_member_meta_perms_make_an_owner_is_challenged(self):
        """The 401 names the audience and leaves the user out."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)

        response = self._add_member()

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["audience"], "share-team-admin")
        self.assertNotIn(self.alice, get_organization_members(self.organization))
        self.assertFalse(self._alice_owns_the_form())

    def test_a_grant_lets_the_member_join(self):
        """With a grant the member joins and the meta permissions make them
        the form's owner."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        grant = issue_grant(self.user.pk, "share-team-admin")

        response = self._add_member({"HTTP_X_STEP_UP_GRANT": grant})

        self.assertEqual(response.status_code, 201)
        self.assertIn(self.alice, get_organization_members(self.organization))
        self.assertTrue(self._alice_owns_the_form())
        self.assertFalse(spend_grant(self.user.pk, "share-team-admin", grant))

    def test_adding_an_existing_member_again_is_challenged(self):
        """Adding a member again shares every project with them again."""
        self.assertEqual(self._add_member().status_code, 201)
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        self.assertFalse(self._alice_owns_the_form())

        response = self._add_member()

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["audience"], "share-team-admin")
        self.assertFalse(self._alice_owns_the_form())

    def test_adding_a_member_who_holds_every_shared_role_is_not_challenged(self):
        """Once the meta permissions have made a member the form's owner,
        adding them again hands out nothing new."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        self.assertEqual(self._add_member().status_code, 401)
        grant = issue_grant(self.user.pk, "share-team-admin")
        self._add_member({"HTTP_X_STEP_UP_GRANT": grant})
        self.assertTrue(self._alice_owns_the_form())

        response = self._add_member()

        self.assertEqual(response.status_code, 201)

    def _re_add_and_downgrade_before_the_shares_run(self, viewset):
        """Re-add alice once she owns the form. Patching ``delay`` holds back
        the shares the request queues, so the downgrade commits first."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        grant = issue_grant(self.user.pk, "share-team-admin")
        self.assertEqual(
            self._add_member({"HTTP_X_STEP_UP_GRANT": grant}).status_code, 201
        )
        self.assertTrue(self._alice_owns_the_form())

        with patch.object(share_project_async, "delay") as queued:
            response = self._add_member(viewset=viewset)

        self.assertEqual(response.status_code, 201)
        self.assertTrue(queued.called)
        ReadOnlyRole.add(self.alice, self.xform)
        self.assertFalse(self._alice_owns_the_form())
        for call in queued.call_args_list:
            share_project_async(*call.args, **call.kwargs)

    def test_a_waived_re_add_does_not_restore_a_revoked_role(self):
        """The queued share checks the role again and writes nothing."""
        self._re_add_and_downgrade_before_the_shares_run(OrganizationProfileViewSet)

        self.assertFalse(self._alice_owns_the_form())
        self.assertTrue(ReadOnlyRole.user_has_role(self.alice, self.xform))

    def test_a_waived_v2_re_add_does_not_restore_a_revoked_role(self):
        """The v2 members route queues the same checked share."""
        self._re_add_and_downgrade_before_the_shares_run(OrganizationProfileViewSetV2)

        self.assertFalse(self._alice_owns_the_form())
        self.assertTrue(ReadOnlyRole.user_has_role(self.alice, self.xform))

    def test_joining_a_members_team_with_a_promoting_form_role_is_challenged(self):
        """A role the members team holds on a form, outside any project
        share, counts too once the form's meta permissions apply."""
        members_team = get_organization_members_team(self.organization)
        ShareTeamProject(
            members_team, self.project, EditorRole.name, remove=True
        ).save()
        self.assertEqual(
            get_team_project_default_permissions(members_team, self.project), ""
        )
        EditorRole.add(members_team, self.xform)
        self._set_meta_perms(EDITOR_BECOMES_OWNER)

        response = self._add_member()

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["audience"], "share-team-admin")
        self.assertNotIn(self.alice, get_organization_members(self.organization))

    def test_the_default_meta_perms_are_not_challenged(self):
        """The default meta permissions leave the team's editors editors."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        self.assertEqual(self._add_member().status_code, 401)
        self._set_meta_perms("editor|dataentry|readonly")

        response = self._add_member()

        self.assertEqual(response.status_code, 201)
        self.assertIn(self.alice, get_organization_members(self.organization))
        self.assertFalse(self._alice_owns_the_form())


@gating("rotate-org-key")
@patch("onadata.libs.serializers.organization_serializer.rotate_key")
class TestOrganisationKeyRotationGate(StepUpGateTestCase):
    """Rotating the organisation's encryption key makes every device fetch
    the re-keyed forms, so a stolen session alone must not trigger it."""

    def setUp(self):
        super().setUp()
        self._org_create()
        self.content_type = ContentType.objects.get_for_model(OrganizationProfile)
        self.kms_key = self._key("fake-key-id")

    def _key(self, key_id):
        return KMSKey.objects.create(
            key_id=key_id,
            description="Key-2025-04-25",
            public_key="fake-pub-key",
            content_type=self.content_type,
            object_id=self.organization.pk,
            provider=KMSKey.KMSProvider.AWS,
        )

    def _rotate(self, key_id, headers=None):
        view = OrganizationProfileViewSet.as_view({"post": "rotate_key"})
        request = self.factory.post(
            "/", data={"id": key_id}, **{**self.extra, **(headers or {})}
        )
        return view(request, user="denoinc")

    def test_rotating_the_key_is_challenged(self, mock_rotate_key):
        """Without a grant, a key rotation answers 401 and the key does not rotate."""
        response = self._rotate(self.kms_key.id)

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data["audience"], "rotate-org-key")
        mock_rotate_key.assert_not_called()

    def test_a_grant_lets_the_rotation_through(self, mock_rotate_key):
        """A grant in the header lets the key rotate."""
        mock_rotate_key.return_value = self._key("new-key")
        grant = issue_grant(self.user.pk, "rotate-org-key")

        response = self._rotate(self.kms_key.id, {"HTTP_X_STEP_UP_GRANT": grant})

        self.assertEqual(response.status_code, 200)
        mock_rotate_key.assert_called_once()

    def test_an_invalid_key_keeps_the_grant(self, mock_rotate_key):
        """Validation comes first, so a mistyped key id does not spend it."""
        grant = issue_grant(self.user.pk, "rotate-org-key")

        response = self._rotate(0, {"HTTP_X_STEP_UP_GRANT": grant})

        self.assertEqual(response.status_code, 400)
        self.assertTrue(spend_grant(self.user.pk, "rotate-org-key", grant))
        mock_rotate_key.assert_not_called()
