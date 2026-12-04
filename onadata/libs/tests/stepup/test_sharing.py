# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.sharing."""

from types import SimpleNamespace

from django.db import DEFAULT_DB_ALIAS, connection
from django.test import SimpleTestCase
from django.test.utils import CaptureQueriesContext

from multidb.pinning import use_master

from onadata.apps.api.models import Team
from onadata.apps.api.models.organization_profile import (
    create_organization_team,
    get_organization_members_team,
)
from onadata.apps.api.tests.viewsets.test_abstract_viewset import TestAbstractViewSet
from onadata.apps.api.tests.viewsets.test_merged_xform_viewset import MD
from onadata.apps.logger.models import EntityList, XForm
from onadata.apps.main.models import MetaData
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.permissions import EditorRole, ManagerRole, OwnerRole
from onadata.libs.stepup.sharing import (
    holds_roles,
    member_admin_roles,
    moves_form_to_another_account,
    reapplying_appoints_admins,
    roles_not_held,
    team_share_admin_forms,
)
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.test_utils.stepup import EDITOR_BECOMES_MANAGER
from onadata.libs.utils.common_tags import XFORM_META_PERMS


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


class TestRolesNotHeld(TestBase):
    """``alice`` and ``carol`` manage ``self.xform`` and its project by a
    direct grant. ``dave`` holds nothing."""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()
        self.alice = self._create_user("alice", "alice")
        self.carol = self._create_user("carol", "carol")
        self.dave = self._create_user("dave", "dave")
        for user in (self.alice, self.carol):
            for obj in (self.xform.project, self.xform):
                ManagerRole.add(user, obj)

    def _granted(self):
        xform = XForm.objects.select_related("project").get(pk=self.xform.pk)
        return [(xform.project, ManagerRole), (xform, ManagerRole)]

    def test_a_role_every_user_holds_is_left_out(self):
        """Only a role one of the users lacks is returned."""
        granted = self._granted()
        self.assertTrue(holds_roles(self.alice, granted))
        self.assertFalse(holds_roles(self.dave, granted))

        self.assertEqual(roles_not_held(granted, (self.alice, self.carol)), [])
        self.assertEqual(
            roles_not_held(granted, (self.alice, self.dave)), self._granted()
        )

    def test_a_lesser_role_is_not_the_role_granted(self):
        """An editor does not hold the manager role."""
        EditorRole.add(self.dave, self.xform)
        granted = self._granted()

        self.assertEqual(roles_not_held(granted, (self.dave,)), granted)

    def test_the_queries_do_not_grow_with_the_users(self):
        """One query per model reads the grants of every user."""
        with CaptureQueriesContext(connection) as one:
            roles_not_held(self._granted(), (self.alice,))
        with CaptureQueriesContext(connection) as three:
            not_held = roles_not_held(
                self._granted(), (self.alice, self.carol, self.dave)
            )

        self.assertEqual(len(not_held), 2)
        self.assertEqual(len(three.captured_queries), len(one.captured_queries))


class TestTeamShareAdminForms(TestBase):
    """``self.project`` holds two forms. The team starts with no role on
    either, and neither has meta permissions."""

    def setUp(self):
        super().setUp()
        organization = self._create_organization("denoinc", "Dennis", self.user)
        # Creating a team assigns its permissions to the organisation's
        # created_by, which _create_organization leaves unset.
        organization.created_by = self.user
        organization.save(update_fields=["created_by"])
        self.team = Team.objects.create(
            name="denoinc#dreamteam",
            organization=organization.user,
            created_by=self.user,
        )
        self._publish_transportation_form()
        self.project = self.xform.project
        self.other_xform = self._publish_markdown(
            MD, self.user, project=self.project, id_string="b"
        )
        self.xforms = [self.xform, self.other_xform]

    def _forms(self, xforms=None, grants_new_admin=True):
        return team_share_admin_forms(
            self.team, xforms or self.xforms, ManagerRole.name, grants_new_admin
        )

    def test_a_new_admin_role_counts_each_form(self):
        """The share makes the team's members managers of both forms."""
        self.assertEqual(self._forms(), self.xforms)

    def test_a_form_the_team_manages_already_is_left_out(self):
        """The share hands out nothing new on it."""
        ManagerRole.add(self.team, self.xform)

        self.assertEqual(self._forms(), [self.other_xform])

    def test_a_form_whose_meta_permissions_promote_a_user_counts(self):
        """Counted even when the share grants the team no new admin role."""
        self.assertEqual(self._forms(grants_new_admin=False), [])
        MetaData.xform_meta_permission(self.xform, data_value=EDITOR_BECOMES_MANAGER)
        alice = self._create_user("alice", "alice")
        EditorRole.add(alice, self.xform)
        self.assertFalse(ManagerRole.user_has_role(alice, self.xform))

        self.assertEqual(self._forms(grants_new_admin=False), [self.xform])

    def test_the_queries_do_not_grow_with_the_forms(self):
        """The meta permissions and the team's grants are read once each."""
        self._forms()
        with CaptureQueriesContext(connection) as one:
            self._forms([self.xform])
        with CaptureQueriesContext(connection) as two:
            forms = self._forms()

        self.assertEqual(forms, self.xforms)
        self.assertEqual(len(two.captured_queries), len(one.captured_queries))

    def _meta_perms(self):
        return list(
            self.xform.metadata_set.filter(data_type=XFORM_META_PERMS).values_list(
                "data_value", flat=True
            )
        )

    def test_reads_the_primary_meta_permissions(self):
        """The replica lags, so it misses the meta permissions that turn an
        editor share into a manager one. ``TestBase`` is a
        TransactionTestCase, as ``lagging_replica`` needs."""
        with lagging_replica():
            MetaData.xform_meta_permission(
                self.xform, data_value=EDITOR_BECOMES_MANAGER
            )
            self.assertNotIn(EDITOR_BECOMES_MANAGER, self._meta_perms())
            with use_master:
                self.assertEqual(self._meta_perms(), [EDITOR_BECOMES_MANAGER])

            forms = team_share_admin_forms(
                self.team, self.xforms, EditorRole.name, True, using=DEFAULT_DB_ALIAS
            )

        self.assertEqual(forms, [self.xform])
