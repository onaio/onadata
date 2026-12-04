# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.sharing."""

from types import SimpleNamespace

from django.test import SimpleTestCase

from onadata.apps.api.models.organization_profile import (
    create_organization_team,
    get_organization_members_team,
)
from onadata.apps.api.tests.viewsets.test_abstract_viewset import TestAbstractViewSet
from onadata.apps.logger.models import EntityList
from onadata.apps.main.models import MetaData
from onadata.libs.permissions import EditorRole, ManagerRole, OwnerRole
from onadata.libs.stepup.sharing import (
    holds_roles,
    member_admin_roles,
    moves_form_to_another_account,
    reapplying_appoints_admins,
)


class SharingTestCase(TestAbstractViewSet):
    """A project of ``self.user`` with two entity lists, and a user alice."""

    def setUp(self):
        super().setUp()
        self._project_create()
        self.entity_lists = [
            EntityList.objects.create(name=name, project=self.project)
            for name in ("trees", "wells")
        ]
        self.alice = self._create_user_profile(
            {"username": "alice", "email": "alice@localhost.com"}
        ).user

    def _granted(self, role):
        return [(self.project, role)] + [(item, role) for item in self.entity_lists]


class TestHoldsRoles(SharingTestCase):
    """``holds_roles`` reads direct grants only."""

    def test_a_user_holding_every_role_directly_holds_them(self):
        """A share that repeats every role hands out nothing new."""
        for obj, role in self._granted(ManagerRole):
            role.add(self.alice, obj)

        self.assertTrue(holds_roles(self.alice, self._granted(ManagerRole)))

    def test_a_role_missing_on_one_object_is_not_held(self):
        """One entity list without the role is enough to need a grant."""
        ManagerRole.add(self.alice, self.project)
        ManagerRole.add(self.alice, self.entity_lists[0])

        self.assertFalse(holds_roles(self.alice, self._granted(ManagerRole)))

    def test_a_role_held_through_a_team_does_not_count(self):
        """The direct grant a share writes outlives the team membership."""
        team = create_organization_team(self.user, "admins")
        team.user_set.add(self.alice)
        for obj, role in self._granted(ManagerRole):
            role.add(team, obj)

        self.assertTrue(holds_roles(team, self._granted(ManagerRole)))
        self.assertFalse(holds_roles(self.alice, self._granted(ManagerRole)))

    def test_the_check_reads_one_query_per_model(self):
        """Many objects of one model cost one query, not one each."""
        for obj, role in self._granted(OwnerRole):
            role.add(self.alice, obj)
        granted = self._granted(OwnerRole)
        self.assertEqual(len(granted), 3)
        # Content types are cached after the first lookup.
        holds_roles(self.alice, granted)

        with self.assertNumQueries(2):
            self.assertTrue(holds_roles(self.alice, granted))


class TestMemberAdminRoles(SharingTestCase):
    """``member_admin_roles`` mirrors what adding an organisation member
    shares."""

    def test_an_owner_is_shared_the_entity_lists_too(self):
        """``ShareProject`` gives the role on entity lists as well."""
        self._org_create()
        self.project.organization = self.organization.user
        self.project.save()
        members_team = get_organization_members_team(self.organization)

        granted = member_admin_roles(
            self.organization.user.project_org.all(),
            members_team,
            self.alice,
            OwnerRole.name,
        )

        self.assertIn((self.project, OwnerRole), granted)
        for entity_list in self.entity_lists:
            self.assertIn((entity_list, OwnerRole), granted)


class TestReapplyingAppointsAdmins(SharingTestCase):
    """``reapplying_appoints_admins`` finds a user that stored meta
    permissions would promote."""

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        EditorRole.add(self.alice, self.xform)
        MetaData.xform_meta_permission(
            self.xform, data_value="owner|dataentry-only|readonly"
        )

    def test_an_editor_the_meta_permissions_make_an_owner(self):
        """Re-applying the value makes alice an owner."""
        self.assertTrue(reapplying_appoints_admins([self.xform]))

    def test_an_editor_who_is_already_an_owner(self):
        """Alice already holds the role, so nothing new is handed out."""
        OwnerRole.add(self.alice, self.xform)

        self.assertFalse(reapplying_appoints_admins([self.xform]))


class TestMovesFormToAnotherAccount(SimpleTestCase):
    """``moves_form_to_another_account`` compares the destination's account
    with the form's owner and with the account of its current project."""

    @staticmethod
    def _form(owner_id, project_owner_id):
        return SimpleNamespace(
            user_id=owner_id,
            project=SimpleNamespace(organization_id=project_owner_id),
        )

    @staticmethod
    def _project(owner_id):
        return SimpleNamespace(organization_id=owner_id)

    def test_a_move_within_one_account(self):
        """Owner, current project and destination share one account."""
        self.assertFalse(
            moves_form_to_another_account(self._form(1, 1), self._project(1))
        )

    def test_a_move_out_of_the_account_of_the_current_project(self):
        """The destination is the owner's, but the current project is not."""
        self.assertTrue(
            moves_form_to_another_account(self._form(1, 2), self._project(1))
        )

    def test_a_move_away_from_the_owner(self):
        """The destination belongs to neither the owner nor its project."""
        self.assertTrue(
            moves_form_to_another_account(self._form(1, 1), self._project(2))
        )
