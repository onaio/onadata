# -*- coding: utf-8 -*-
"""
Tests that the team gates find the organisation that an Owners team makes
its members owners of, and that a share which takes the Owners team's admin
role away counts as an owner removal.

Every refusal runs under ``skip_gate``, so the organisation's requirement is
the only reason for it. Each refusal has a matching test in which the same
request goes through because the organisation requires nothing.
"""

from guardian.shortcuts import get_perms

from onadata.apps.api.models.organization_profile import (
    get_or_create_organization_owners_team,
)
from onadata.apps.api.models.team import Team
from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor_admin_removal import (
    UNRELATED,
    AdminRemovalTestCase,
    OwnersTeamProjectRemovalTestCase,
)
from onadata.apps.api.tools import add_user_to_team
from onadata.apps.api.viewsets.team_viewset import TeamViewSet
from onadata.libs.permissions import ManagerRole, OwnerRole, ReadOnlyRole
from onadata.libs.stepup.policy import GATE_GRANT_ORG_ADMIN, GATE_REMOVE_ORG_ADMIN
from onadata.libs.test_utils.stepup import StepUpGateTestCase, gating


class PrefixOrgTestCase(AdminRemovalTestCase):
    """``self.user`` also owns ``deno``, whose username starts ``denoinc``.
    ``deno`` requires nothing. ``carol`` is in no team."""

    def setUp(self):
        super().setUp()
        home = self.organization
        self._org_create({"org": "deno"})
        self.deno, self.organization = self.organization, home
        self._require_of(self.deno, [])
        self.owners_team = get_or_create_organization_owners_team(self.organization)
        self.carol = self._create_user("carol", "carol", create_profile=True)

    def _rename(self, team, name):
        view = TeamViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/", data={"name": name}, format="json", **self.extra
        )
        return view(request, pk=team.pk)

    def _name_of(self, team):
        team.refresh_from_db()
        return team.name

    def assert_denoinc_requires_it(self, response, audience):
        self.assert_enrol_required(response)
        self.assertEqual(response.data["organization"], "denoinc")
        self.assertEqual(response.data["audience"], audience)


class MovedOwnersTeamTestCase(PrefixOrgTestCase):
    """The Owners team of ``denoinc`` has moved to ``deno``. ``deno`` starts
    the name ``denoinc#Owners``, so ``Team.save`` keeps that name, and its
    members stay owners of ``denoinc``."""

    def setUp(self):
        super().setUp()
        self.owners_team.organization = self.deno.user
        self.owners_team.save()
        self.assertEqual(self._name_of(self.owners_team), "denoinc#Owners")
        self.assert_org_owns(self.owners_team.organization, self.deno)
        self.assertTrue(self.organization.is_organization_owner(self.alice))

    def _members(self, method, username):
        view = TeamViewSet.as_view({method: "members"})
        request = getattr(self.factory, method)(f"/?username={username}", **self.extra)
        return view(request, pk=self.owners_team.pk)

    def _in_team(self, user):
        return self.owners_team.user_set.filter(pk=user.pk).exists()


@gating(GATE_GRANT_ORG_ADMIN)
class TestJoiningAMovedOwnersTeam(MovedOwnersTeamTestCase):
    def test_joining_is_refused_when_the_named_org_requires_anything(self):
        """The new member would own ``denoinc``."""
        self._require(UNRELATED)

        self.assert_denoinc_requires_it(
            self._members("post", "carol"), GATE_GRANT_ORG_ADMIN
        )
        self.assertFalse(self._in_team(self.carol))
        self.assertFalse(self.organization.is_organization_owner(self.carol))

    def test_joining_goes_through_when_not_required(self):
        """The same join, once ``denoinc`` requires nothing. It makes the new
        member an owner of ``denoinc``."""
        self._require([])

        self.assertEqual(self._members("post", "carol").status_code, 201)
        self.assertTrue(self._in_team(self.carol))
        self.assertTrue(self.organization.is_organization_owner(self.carol))


@gating(GATE_REMOVE_ORG_ADMIN)
class TestLeavingAMovedOwnersTeam(MovedOwnersTeamTestCase):
    def test_leaving_is_refused_when_the_named_org_requires_anything(self):
        """``alice`` would stop owning ``denoinc``."""
        self._require(UNRELATED)

        self.assert_denoinc_requires_it(
            self._members("delete", "alice"), GATE_REMOVE_ORG_ADMIN
        )
        self.assertTrue(self._in_team(self.alice))

    def test_leaving_goes_through_when_not_required(self):
        """The same removal, once ``denoinc`` requires nothing."""
        self._require([])

        self.assertEqual(self._members("delete", "alice").status_code, 201)
        self.assertFalse(self._in_team(self.alice))
        self.assertFalse(self.organization.is_organization_owner(self.alice))


@gating(GATE_GRANT_ORG_ADMIN, GATE_REMOVE_ORG_ADMIN)
class TestRenamingAMovedOwnersTeam(MovedOwnersTeamTestCase):
    def test_renaming_is_refused_when_the_named_org_requires_anything(self):
        """The members would stop owning ``denoinc``."""
        self._require(UNRELATED)

        self.assert_denoinc_requires_it(
            self._rename(self.owners_team, "former"), GATE_REMOVE_ORG_ADMIN
        )
        self.assertEqual(self._name_of(self.owners_team), "denoinc#Owners")
        self.assertTrue(self.organization.is_organization_owner(self.alice))

    def test_renaming_goes_through_when_not_required(self):
        """The same rename, once ``denoinc`` requires nothing."""
        self._require([])

        self.assertEqual(self._rename(self.owners_team, "former").status_code, 200)
        self.assertEqual(self._name_of(self.owners_team), "deno#former")
        self.assertFalse(self.organization.is_organization_owner(self.alice))


@gating(GATE_GRANT_ORG_ADMIN, GATE_REMOVE_ORG_ADMIN)
class TestTakingTheOwnersNameOfAnotherOrg(PrefixOrgTestCase):
    """The Owners team of ``denoinc`` was renamed away, so its name is free.
    ``deno`` starts that name, so a team of ``deno`` can take it, and its
    members become owners of ``denoinc``."""

    def setUp(self):
        super().setUp()
        Team.objects.filter(pk=self.owners_team.pk).update(name="denoinc#former")
        self.deno_team = Team.objects.create(
            name="deno#dreamteam", organization=self.deno.user
        )
        add_user_to_team(self.deno_team, self.carol)
        self.assertFalse(Team.objects.filter(name="denoinc#Owners").exists())
        self.assertFalse(self.organization.is_organization_owner(self.carol))

    def test_taking_it_is_refused_when_the_named_org_requires_anything(self):
        """``carol`` would own ``denoinc``."""
        self._require(UNRELATED)

        self.assert_denoinc_requires_it(
            self._rename(self.deno_team, "denoinc#Owners"), GATE_GRANT_ORG_ADMIN
        )
        self.assertEqual(self._name_of(self.deno_team), "deno#dreamteam")
        self.assertFalse(self.organization.is_organization_owner(self.carol))

    def test_taking_it_goes_through_when_not_required(self):
        """The same rename, once ``denoinc`` requires nothing."""
        self._require([])

        response = self._rename(self.deno_team, "denoinc#Owners")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._name_of(self.deno_team), "denoinc#Owners")
        self.assertTrue(self.organization.is_organization_owner(self.carol))


class OwnersTeamDemotionTestCase(OwnersTeamProjectRemovalTestCase):
    """A share replaces the roles that the team holds on the project, so a
    share with a lesser role takes the Owners team's admin role away."""

    def _share(self, team, role_name, headers=None):
        view = TeamViewSet.as_view({"post": "share"})
        request = self.factory.post(
            "/",
            data={"project": self.org_project.pk, "role": role_name},
            format="json",
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=team.pk)

    def _reads_only(self, team):
        perms = get_perms(team, self.org_project)
        return ReadOnlyRole.has_role(perms, self.org_project) and not (
            ManagerRole.has_role(perms, self.org_project)
        )


@gating(GATE_REMOVE_ORG_ADMIN)
class TestOwnersTeamDemotion(OwnersTeamDemotionTestCase):
    def test_demoting_the_owners_team_is_refused_when_the_org_requires_anything(
        self,
    ):
        """The owners who have a factor keep the project."""
        self._require(UNRELATED)

        response = self._share(self.owners_team, ReadOnlyRole.name)

        self.assert_enrol_required(response)
        self.assertEqual(response.data["audience"], GATE_REMOVE_ORG_ADMIN)
        self.assertTrue(self._owns_the_project(self.owners_team))

    def test_demoting_the_owners_team_goes_through_when_not_required(self):
        """The same share, once the organisation requires nothing."""
        self._require([])

        response = self._share(self.owners_team, ReadOnlyRole.name)

        self.assertEqual(response.status_code, 204, response.data)
        self.assertTrue(self._reads_only(self.owners_team))

    def test_sharing_an_admin_role_again_goes_through(self):
        """The Owners team keeps an admin role."""
        self._require(UNRELATED)

        response = self._share(self.owners_team, OwnerRole.name)

        self.assertEqual(response.status_code, 204, response.data)
        self.assertTrue(self._owns_the_project(self.owners_team))

    def test_demoting_another_team_goes_through(self):
        """Another team's role does not make anyone an organisation owner."""
        self._require(UNRELATED)

        response = self._share(self.other_team, ReadOnlyRole.name)

        self.assertEqual(response.status_code, 204, response.data)
        self.assertTrue(self._reads_only(self.other_team))


@gating(GATE_REMOVE_ORG_ADMIN)
class TestOwnersTeamDemotionWithAFactor(
    StepUpGateTestCase, OwnersTeamDemotionTestCase
):
    """``self.user`` has a factor."""

    audience = GATE_REMOVE_ORG_ADMIN

    def test_demoting_the_owners_team_is_challenged(self):
        """Without a grant, the Owners team keeps the project."""
        self.assert_challenged(self._share(self.owners_team, ReadOnlyRole.name))
        self.assertTrue(self._owns_the_project(self.owners_team))

    def test_a_grant_lets_the_demotion_through(self):
        """A grant lets the demotion through."""
        grant = self._grant()

        response = self._share(
            self.owners_team, ReadOnlyRole.name, self._with_grant(grant)
        )

        self.assertEqual(response.status_code, 204, response.data)
        self.assertTrue(self._reads_only(self.owners_team))
        self.assert_spent(grant)
