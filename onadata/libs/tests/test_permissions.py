# -*- coding: utf-8 -*-
"""
Tests onadata.libs.permissions module
"""
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser, Group
from django.test import SimpleTestCase, override_settings

from guardian.shortcuts import get_users_with_perms

from onadata.apps.api import tools
from onadata.apps.api.models.team import Team
from onadata.apps.main.models.user_profile import UserProfile
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.permissions import (
    CAN_ADD_XFORM_TO_PROFILE,
    DataEntryMinorRole,
    EditorRole,
    ManagerRole,
    NoRecordsPermission,
    OwnerRole,
    ReadOnlyRole,
    ReadOnlyRoleNoDownload,
    filter_queryset_xform_meta_perms_sql,
    get_object_users_with_permissions,
    is_anonymous_username,
    is_organization_admin,
)


def perms_for(user, obj):
    """
    Return user permissions for obj.
    """
    return get_users_with_perms(obj, attach_perms=True).get(user) or []


class TestPermissions(TestBase):
    """
    Tests for onadata.libs.permissions module
    """

    def test_manager_role_add(self):
        """
        Test adding ManagerRole
        """
        bob, _ = UserProfile.objects.get_or_create(user=self.user)
        alice = self._create_user("alice", "alice")
        self.assertFalse(alice.has_perm(CAN_ADD_XFORM_TO_PROFILE, bob))

        ManagerRole.add(alice, bob)

        self.assertTrue(alice.has_perm(CAN_ADD_XFORM_TO_PROFILE, bob))

    def test_manager_has_role(self):
        """
        Test manager has role
        """
        bob, _ = UserProfile.objects.get_or_create(user=self.user)
        alice = self._create_user("alice", "alice")

        self.assertFalse(ManagerRole.user_has_role(alice, bob))
        self.assertFalse(ManagerRole.has_role(perms_for(alice, bob), bob))

        ManagerRole.add(alice, bob)

        self.assertTrue(ManagerRole.user_has_role(alice, bob))
        self.assertTrue(ManagerRole.has_role(perms_for(alice, bob), bob))

    def test_reassign_role(self):
        """
        Test role reassignment.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice")

        self.assertFalse(ManagerRole.user_has_role(alice, self.xform))

        ManagerRole.add(alice, self.xform)

        self.assertTrue(ManagerRole.user_has_role(alice, self.xform))
        self.assertTrue(ManagerRole.has_role(perms_for(alice, self.xform), self.xform))

        ReadOnlyRole.add(alice, self.xform)

        self.assertFalse(ManagerRole.user_has_role(alice, self.xform))
        self.assertTrue(ReadOnlyRole.user_has_role(alice, self.xform))
        self.assertFalse(ManagerRole.has_role(perms_for(alice, self.xform), self.xform))
        self.assertTrue(ReadOnlyRole.has_role(perms_for(alice, self.xform), self.xform))

    # pylint: disable=C0103
    def test_reassign_role_owner_to_editor(self):
        """
        Test role reassignment owner to editor.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice")

        self.assertFalse(OwnerRole.user_has_role(alice, self.xform))

        OwnerRole.add(alice, self.xform)

        self.assertTrue(OwnerRole.user_has_role(alice, self.xform))
        self.assertTrue(OwnerRole.has_role(perms_for(alice, self.xform), self.xform))

        EditorRole.add(alice, self.xform)

        self.assertFalse(OwnerRole.user_has_role(alice, self.xform))
        self.assertTrue(EditorRole.user_has_role(alice, self.xform))
        self.assertFalse(OwnerRole.has_role(perms_for(alice, self.xform), self.xform))
        self.assertTrue(EditorRole.has_role(perms_for(alice, self.xform), self.xform))

    # pylint: disable=C0103
    def test_get_object_users_with_permission(self):
        """
        Test get_object_users_with_permissions()
        """
        alice = self._create_user("alice", "alice")
        UserProfile.objects.get_or_create(user=alice)
        org_user = tools.create_organization("modilabs", alice).user
        demo_grp = Group.objects.create(name="demo")
        alice.groups.add(demo_grp)
        self._publish_transportation_form()
        EditorRole.add(org_user, self.xform)
        EditorRole.add(demo_grp, self.xform)
        users_with_perms = get_object_users_with_permissions(
            self.xform, with_group_users=True
        )
        self.assertTrue(org_user in [d["user"] for d in users_with_perms])
        self.assertTrue(alice in [d["user"] for d in users_with_perms])
        users_with_perms_first_keys = list(users_with_perms[0])
        self.assertIn("first_name", users_with_perms_first_keys)
        self.assertIn("last_name", users_with_perms_first_keys)
        self.assertIn("user", users_with_perms_first_keys)
        self.assertIn("role", users_with_perms_first_keys)
        self.assertIn("gravatar", users_with_perms_first_keys)
        self.assertIn("metadata", users_with_perms_first_keys)
        self.assertIn("is_org", users_with_perms_first_keys)

    # pylint: disable=C0103
    def test_user_profile_exists_for_users_with_perms(self):
        """
        Test user profile exists when retrieving users with perms
        """
        alice = self._create_user("alice", "alice")
        # do not manually create user profile for alice, should be
        # handled by get_object_users_with_permissions()
        org_user = tools.create_organization("modilabs", alice).user
        demo_grp = Group.objects.create(name="demo")
        alice.groups.add(demo_grp)
        self._publish_transportation_form()
        EditorRole.add(org_user, self.xform)
        EditorRole.add(demo_grp, self.xform)
        users_with_perms = get_object_users_with_permissions(
            self.xform, with_group_users=True
        )
        self.assertTrue(org_user in [d["user"] for d in users_with_perms])
        self.assertTrue(alice in [d["user"] for d in users_with_perms])
        for d in users_with_perms:
            user_obj = d["user"]
            self.assertTrue(hasattr(user_obj, "profile"))

    # pylint: disable=C0103
    def test_exception_raised_for_missing_profiles(self):
        """
        Test UserProfile.DoesNotExit exception raised for
        missing user profiles
        """
        alice = self._create_user("alice", "alice")
        UserProfile.objects.get_or_create(user=alice)
        org_user = tools.create_organization("modilabs", alice).user
        demo_grp = Group.objects.create(name="demo")
        alice.groups.add(demo_grp)
        self._publish_transportation_form()
        EditorRole.add(org_user, self.xform)
        EditorRole.add(demo_grp, self.xform)

        # delete alice user profile
        alice.profile.delete()
        alice.refresh_from_db()

        # assert UserProfile.DoesNotExist is raised for alice
        with self.assertRaises(UserProfile.DoesNotExist):
            _ = alice.profile
            self.assertFalse(hasattr(alice, "profile"))

        # check if profile is created for alice
        # when get_object_users_with_permissions() is called
        users_with_perms = get_object_users_with_permissions(
            self.xform, with_group_users=True
        )
        self.assertEqual("alice", users_with_perms[2]["user"].username)
        self.assertTrue(hasattr(users_with_perms[2]["user"], "profile"))

    def test_readonly_no_downloads_has_role(self):
        """
        Test readonly no downloads role.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice")

        self.assertFalse(ReadOnlyRoleNoDownload.user_has_role(alice, self.xform))
        self.assertFalse(
            ReadOnlyRoleNoDownload.has_role(perms_for(alice, self.xform), self.xform)
        )

        ReadOnlyRoleNoDownload.add(alice, self.xform)

        self.assertTrue(ReadOnlyRoleNoDownload.user_has_role(alice, self.xform))
        self.assertTrue(
            ReadOnlyRoleNoDownload.has_role(perms_for(alice, self.xform), self.xform)
        )

    @patch("onadata.libs.permissions._check_meta_perms_enabled")
    def test_filter_queryset_xform_meta_perms_sql(self, check_meta_mock):
        """
        Test filter query by meta permissions.
        """
        self._publish_transportation_form()

        query = '{"_id": 1}'
        result = filter_queryset_xform_meta_perms_sql(self.xform, self.user, query)
        self.assertEqual(result, query)

        check_meta_mock.return_value = True
        alice = self._create_user("alice", "alice")

        # no records
        with self.assertRaises(NoRecordsPermission):
            filter_queryset_xform_meta_perms_sql(self.xform, alice, query)

        DataEntryMinorRole.add(alice, self.xform)

        # meta perms test
        result = filter_queryset_xform_meta_perms_sql(self.xform, alice, query)
        self.assertEqual(result, {"_submitted_by": "alice", "_id": 1})

        query = '[{"_id": 1}]'
        result = filter_queryset_xform_meta_perms_sql(self.xform, alice, query)
        self.assertEqual(result, {"_submitted_by": "alice", "_id": 1})

        result = filter_queryset_xform_meta_perms_sql(self.xform, alice, None)
        self.assertEqual(result, {"_submitted_by": "alice"})


class TestIsOrganizationAdmin(TestBase):
    """Tests for ``is_organization_admin``."""

    def setUp(self):
        super().setUp()
        self.organization = self._create_organization(
            username="modilabs", name="Modi Labs", created_by=self.user
        )
        self.alice = self._create_user("alice", "alice")

    def test_owner_is_admin(self):
        """Organization owners are admins, whether given the profile or its user."""
        self.assertTrue(is_organization_admin(self.user, self.organization))

        OwnerRole.add(self.alice, self.organization)
        self.assertTrue(is_organization_admin(self.alice, self.organization))

    def test_owners_team_member_is_admin(self):
        """Members of the organization's Owners team are admins."""
        owners_team = Team.objects.get(
            organization=self.organization.user, name="modilabs#Owners"
        )
        self.alice.groups.add(owners_team)

        self.assertTrue(is_organization_admin(self.alice, self.organization))

    def test_manager_is_admin(self):
        """Organization managers are admins."""
        ManagerRole.add(self.alice, self.organization)
        self.assertTrue(is_organization_admin(self.alice, self.organization))

    def test_member_is_not_admin(self):
        """Users without a role, or with a non-administrative role, are not admins."""
        self.assertFalse(is_organization_admin(self.alice, self.organization))

        EditorRole.add(self.alice, self.organization)
        self.assertFalse(is_organization_admin(self.alice, self.organization))

    def test_anonymous_is_not_admin(self):
        """Anonymous users are never admins."""
        self.assertFalse(is_organization_admin(AnonymousUser(), self.organization))


@override_settings(ANONYMOUS_DEFAULT_USERNAME="AnonymousUser")
class TestIsAnonymousUsername(SimpleTestCase):
    """Tests for ``is_anonymous_username``."""

    def test_the_anonymous_username_in_any_case(self):
        """The setting's username matches whatever its case."""
        for username in ("AnonymousUser", "anonymoususer", "ANONYMOUSUSER"):
            with self.subTest(username=username):
                self.assertTrue(is_anonymous_username(username))

    def test_other_usernames(self):
        """Any other value, including an empty one, does not match."""
        for username in ("alice", "AnonymousUser2", "", None):
            with self.subTest(username=username):
                self.assertFalse(is_anonymous_username(username))

    @override_settings(ANONYMOUS_DEFAULT_USERNAME="nobody")
    def test_follows_the_setting(self):
        """The username comes from ``ANONYMOUS_DEFAULT_USERNAME``."""
        self.assertTrue(is_anonymous_username("Nobody"))
        self.assertFalse(is_anonymous_username("AnonymousUser"))
