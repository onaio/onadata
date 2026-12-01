# -*- coding: utf-8 -*-
"""
Tests that an owner with no second factor cannot take control of an
organisation away from the owners who have one. Any requirement that is not
empty covers ``remove-org-admin``, so each refusal sets an unrelated action.

Every refusal runs under ``skip_gate``, so the organisation's requirement is
the only reason for it. Each refusal has a matching test in which the same
request goes through because the organisation requires nothing.
"""

from onadata.apps.api.models.organization_profile import (
    OrganizationProfile,
    get_or_create_organization_owners_team,
)
from onadata.apps.api.models.team import Team
from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor_wiring import (
    OrgWiringTestCase,
)
from onadata.apps.api.tests.viewsets.test_stepup_sharing_gates import gating
from onadata.apps.api.tools import add_user_to_organization, add_user_to_team
from onadata.apps.api.viewsets.organization_profile_viewset import (
    OrganizationProfileViewSet,
)
from onadata.apps.api.viewsets.team_viewset import TeamViewSet
from onadata.libs.permissions import EditorRole, ManagerRole, OwnerRole
from onadata.libs.stepup.policy import GATE_PUBLISH_DATA, GATE_REMOVE_ORG_ADMIN

#: An action unrelated to removing an owner. Requiring it is enough.
UNRELATED = [GATE_PUBLISH_DATA]


class AdminRemovalTestCase(OrgWiringTestCase):
    """``alice`` is a second owner of ``denoinc``. ``self.user`` is the
    owner with no factor."""

    def setUp(self):
        super().setUp()
        self.alice = self._create_user("alice", "alice", create_profile=True)
        add_user_to_organization(self.organization, self.alice, OwnerRole.name)
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.organization))

    def _members(self, method, **data):
        view = OrganizationProfileViewSet.as_view({method: "members"})
        request = getattr(self.factory, method)(
            "/", data={"username": "alice", **data}, format="json", **self.extra
        )
        return view(request, user=self.organization.user.username)

    def _remove_alice(self):
        view = OrganizationProfileViewSet.as_view({"delete": "members"})
        request = self.factory.delete("/?username=alice", **self.extra)
        return view(request, user=self.organization.user.username)

    def _alice_is_owner(self):
        return OwnerRole.user_has_role(self.alice, self.organization)


@gating(GATE_REMOVE_ORG_ADMIN)
class TestOrgMemberRemoval(AdminRemovalTestCase):
    def test_removing_an_owner_is_refused_when_the_org_requires_anything(self):
        self._require(UNRELATED)

        self.assert_enrol_required(self._remove_alice())
        self.assertTrue(self._alice_is_owner())

    def test_removing_an_owner_goes_through_when_not_required(self):
        self._require([])

        self.assertEqual(self._remove_alice().status_code, 200)
        self.assertFalse(self._alice_is_owner())

    def test_removing_a_member_with_no_admin_role_goes_through(self):
        """Only an owner or manager holds control to take away."""
        add_user_to_organization(self.organization, self.alice, EditorRole.name)
        self.assertFalse(self._alice_is_owner())
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.organization))
        self._require(UNRELATED)

        self.assertEqual(self._remove_alice().status_code, 200)


@gating(GATE_REMOVE_ORG_ADMIN)
class TestOrgMemberDemotion(AdminRemovalTestCase):
    def test_demoting_an_owner_is_refused_when_the_org_requires_anything(self):
        self._require(UNRELATED)

        for role in (ManagerRole.name, EditorRole.name):
            with self.subTest(role=role):
                self.assert_enrol_required(self._members("put", role=role))
                self.assertTrue(self._alice_is_owner())

    def test_demoting_an_owner_goes_through_when_not_required(self):
        self._require([])

        response = self._members("put", role=EditorRole.name)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(self._alice_is_owner())

    def test_a_change_with_no_role_keeps_the_role_and_goes_through(self):
        self._require(UNRELATED)

        response = self._members("put")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self._alice_is_owner())

    def test_promoting_a_manager_is_not_a_removal(self):
        """``grant-org-admin`` gates a promotion. It is not gated here."""
        add_user_to_organization(self.organization, self.alice, ManagerRole.name)
        self.assertFalse(self._alice_is_owner())
        self._require(UNRELATED)

        response = self._members("put", role=OwnerRole.name)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self._alice_is_owner())


@gating(GATE_REMOVE_ORG_ADMIN)
class TestOrgDeletion(AdminRemovalTestCase):
    def _delete_org(self):
        view = OrganizationProfileViewSet.as_view({"delete": "destroy"})
        request = self.factory.delete("/", **self.extra)
        return view(request, user=self.organization.user.username)

    def _org_exists(self):
        return OrganizationProfile.objects.filter(pk=self.organization.pk).exists()

    def test_deleting_the_org_is_refused_when_it_requires_anything(self):
        self._require(UNRELATED)

        self.assert_enrol_required(self._delete_org())
        self.assertTrue(self._org_exists())

    def test_deleting_the_org_goes_through_when_not_required(self):
        self._require([])

        self.assertEqual(self._delete_org().status_code, 204)
        self.assertFalse(self._org_exists())


@gating(GATE_REMOVE_ORG_ADMIN)
class TestOwnersTeamRemoval(AdminRemovalTestCase):
    def setUp(self):
        super().setUp()
        self.owners_team = get_or_create_organization_owners_team(self.organization)
        self.assertTrue(self.owners_team.user_set.filter(pk=self.alice.pk).exists())
        self.other_team = Team.objects.create(
            name=f"{self.organization.user.username}#dreamteam",
            organization=self.organization.user,
        )
        add_user_to_team(self.other_team, self.alice)

    def _leave(self, team):
        view = TeamViewSet.as_view({"delete": "members"})
        request = self.factory.delete("/?username=alice", **self.extra)
        return view(request, pk=team.pk)

    def _delete(self, team):
        view = TeamViewSet.as_view({"delete": "destroy"})
        return view(self.factory.delete("/", **self.extra), pk=team.pk)

    def _in_team(self, team):
        return team.user_set.filter(pk=self.alice.pk).exists()

    def test_leaving_the_owners_team_is_refused_when_the_org_requires_anything(
        self,
    ):
        self._require(UNRELATED)

        self.assert_enrol_required(self._leave(self.owners_team))
        self.assertTrue(self._in_team(self.owners_team))

    def test_leaving_the_owners_team_goes_through_when_not_required(self):
        self._require([])

        self.assertEqual(self._leave(self.owners_team).status_code, 201)
        self.assertFalse(self._in_team(self.owners_team))

    def test_leaving_another_team_goes_through(self):
        self._require(UNRELATED)

        self.assertEqual(self._leave(self.other_team).status_code, 201)
        self.assertFalse(self._in_team(self.other_team))

    def test_deleting_the_owners_team_is_refused_when_the_org_requires_anything(
        self,
    ):
        self._require(UNRELATED)

        self.assert_enrol_required(self._delete(self.owners_team))
        self.assertTrue(Team.objects.filter(pk=self.owners_team.pk).exists())

    def test_deleting_another_team_goes_through(self):
        self._require(UNRELATED)

        self.assertEqual(self._delete(self.other_team).status_code, 204)
        self.assertFalse(Team.objects.filter(pk=self.other_team.pk).exists())
