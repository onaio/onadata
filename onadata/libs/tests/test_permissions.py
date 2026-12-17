# -*- coding: utf-8 -*-
"""
Tests onadata.libs.permissions module
"""
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser, Group

from guardian.shortcuts import (
    assign_perm,
    get_group_perms,
    get_user_perms,
    get_users_with_perms,
    remove_perm,
)
from multidb.pinning import this_thread_is_pinned, unpin_this_thread, use_master

from onadata.apps.api import tools
from onadata.apps.api.models.team import Team
from onadata.apps.logger.models.xform import (
    XFormGroupObjectPermission,
    XFormUserObjectPermission,
)
from onadata.apps.main.models.user_profile import UserProfile
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.permissions import (
    CAN_ADD_XFORM_TO_PROFILE,
    CAN_CHANGE_XFORM,
    CAN_VIEW_XFORM,
    DataEntryMinorRole,
    EditorRole,
    ManagerRole,
    NoRecordsPermission,
    OwnerRole,
    ReadOnlyRole,
    ReadOnlyRoleNoDownload,
    filter_queryset_xform_meta_perms_sql,
    get_object_users_with_permissions,
    is_organization_admin,
)
from onadata.libs.test_utils.lagging_replica import lagging_replica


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

    def _role_add_access_trace(self, role, user_or_group, has_access):
        """
        Apply role to self.xform and return has_access() after each grant or
        removal that Role.add makes.
        """
        trace = []

        def assign_and_check(*args, **kwargs):
            result = assign_perm(*args, **kwargs)
            trace.append(has_access())
            return result

        def remove_and_check(*args, **kwargs):
            result = remove_perm(*args, **kwargs)
            trace.append(has_access())
            return result

        with (
            patch("onadata.libs.permissions.assign_perm", side_effect=assign_and_check),
            patch("onadata.libs.permissions.remove_perm", side_effect=remove_and_check),
        ):
            role.add(user_or_group, self.xform)

        return trace

    def _user_perm_row_ids(self, user):
        return set(
            XFormUserObjectPermission.objects.filter(
                user=user, content_object=self.xform
            ).values_list("pk", flat=True)
        )

    def _group_perm_row_ids(self, group):
        return set(
            XFormGroupObjectPermission.objects.filter(
                group=group, content_object=self.xform
            ).values_list("pk", flat=True)
        )

    def test_role_add_again_never_removes_access(self):
        """
        Giving a user the same role again writes nothing, so the user keeps
        view and change access throughout.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice")
        OwnerRole.add(alice, self.xform)
        self.assertTrue(OwnerRole.user_has_role(alice, self.xform))
        row_ids = self._user_perm_row_ids(alice)
        self.assertTrue(row_ids)

        trace = self._role_add_access_trace(
            OwnerRole,
            alice,
            lambda: alice.has_perms([CAN_VIEW_XFORM, CAN_CHANGE_XFORM], self.xform),
        )

        self.assertEqual(trace, [])
        self.assertEqual(self._user_perm_row_ids(alice), row_ids)
        self.assertTrue(OwnerRole.user_has_role(alice, self.xform))

    def test_role_add_change_keeps_shared_access(self):
        """
        Moving a user from one role to another keeps view access at every
        step, and leaves exactly the new role.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice")
        OwnerRole.add(alice, self.xform)

        trace = self._role_add_access_trace(
            ReadOnlyRole, alice, lambda: alice.has_perm(CAN_VIEW_XFORM, self.xform)
        )

        self.assertTrue(trace)
        self.assertNotIn(False, trace)
        self.assertEqual(
            set(get_user_perms(alice, self.xform)),
            set(ReadOnlyRole.class_to_permissions[type(self.xform)]),
        )

    def test_role_add_again_to_group_never_removes_access(self):
        """
        Giving a group the same role again writes nothing, so the group keeps
        view and change access throughout.
        """
        self._publish_transportation_form()
        group = Group.objects.create(name="role-add-group")
        OwnerRole.add(group, self.xform)
        self.assertIn(CAN_CHANGE_XFORM, get_group_perms(group, self.xform))
        row_ids = self._group_perm_row_ids(group)
        self.assertTrue(row_ids)

        trace = self._role_add_access_trace(
            OwnerRole,
            group,
            lambda: {CAN_VIEW_XFORM, CAN_CHANGE_XFORM}.issubset(
                set(get_group_perms(group, self.xform))
            ),
        )

        self.assertEqual(trace, [])
        self.assertEqual(self._group_perm_row_ids(group), row_ids)
        self.assertTrue(
            set(OwnerRole.class_to_permissions[type(self.xform)]).issubset(
                set(get_group_perms(group, self.xform))
            )
        )

    def test_role_add_gives_own_perms_despite_group_perms(self):
        """
        A user whose group already has some of the role's permissions still
        gets all of the role's permissions as their own.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice")
        group = Group.objects.create(name="role-add-readonly-group")
        alice.groups.add(group)
        ReadOnlyRole.add(group, self.xform)
        self.assertTrue(alice.has_perm(CAN_VIEW_XFORM, self.xform))

        OwnerRole.add(alice, self.xform)

        self.assertEqual(
            set(get_user_perms(alice, self.xform)),
            set(OwnerRole.class_to_permissions[type(self.xform)]),
        )

    def test_role_add_grants_and_removes_in_sorted_order(self):
        """
        Role.add grants and removes permissions in codename order, so two
        processes write the same rows in the same order.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice")

        with patch(
            "onadata.libs.permissions.assign_perm", wraps=assign_perm
        ) as mock_assign:
            OwnerRole.add(alice, self.xform)
        granted = [call.args[0] for call in mock_assign.call_args_list]

        with patch(
            "onadata.libs.permissions.remove_perm", wraps=remove_perm
        ) as mock_remove:
            ReadOnlyRole.add(alice, self.xform)
        removed = [call.args[0] for call in mock_remove.call_args_list]

        self.assertEqual(
            granted, sorted(set(OwnerRole.class_to_permissions[type(self.xform)]))
        )
        self.assertGreater(len(removed), 1)
        self.assertEqual(removed, sorted(removed))

    def test_role_add_failed_write_keeps_previous_perms(self):
        """
        A write that fails partway through Role.add leaves the user's
        permissions as they were. TestBase is a TransactionTestCase, so the
        first removal would stay committed without the transaction.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice")
        OwnerRole.add(alice, self.xform)
        owner_perms = set(get_user_perms(alice, self.xform))
        self.assertEqual(
            owner_perms, set(OwnerRole.class_to_permissions[type(self.xform)])
        )
        calls = []

        def remove_once_then_fail(*args):
            calls.append(args)
            if len(calls) > 1:
                raise RuntimeError("write failed")
            return remove_perm(*args)

        with patch(
            "onadata.libs.permissions.remove_perm", side_effect=remove_once_then_fail
        ):
            with self.assertRaises(RuntimeError):
                ReadOnlyRole.add(alice, self.xform)

        self.assertEqual(len(calls), 2)
        self.assertEqual(set(get_user_perms(alice, self.xform)), owner_perms)

    def test_role_add_reads_perms_from_primary(self):
        """
        Role.add gives back a permission that was removed on the primary but
        that a lagging replica still shows.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice")
        OwnerRole.add(alice, self.xform)

        with lagging_replica():
            remove_perm(CAN_CHANGE_XFORM, alice, self.xform)
            self.assertIn(CAN_CHANGE_XFORM, get_user_perms(alice, self.xform))
            OwnerRole.add(alice, self.xform)

        with use_master:
            self.assertIn(CAN_CHANGE_XFORM, get_user_perms(alice, self.xform))

    def test_role_add_inside_use_master_leaves_thread_unpinned(self):
        """Role.add inside a use_master block does not keep the thread pinned."""
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice")
        unpin_this_thread()
        self.addCleanup(unpin_this_thread)

        with use_master:
            self.assertTrue(this_thread_is_pinned())
            OwnerRole.add(alice, self.xform)
            self.assertTrue(this_thread_is_pinned())

        self.assertFalse(this_thread_is_pinned())

    def test_role_add_outside_use_master_leaves_thread_unpinned(self):
        """Role.add on an unpinned thread leaves the thread unpinned."""
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice")
        unpin_this_thread()
        self.addCleanup(unpin_this_thread)
        self.assertFalse(this_thread_is_pinned())

        OwnerRole.add(alice, self.xform)

        self.assertFalse(this_thread_is_pinned())
        self.assertTrue(OwnerRole.user_has_role(alice, self.xform))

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
