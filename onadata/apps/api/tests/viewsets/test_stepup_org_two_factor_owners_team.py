# -*- coding: utf-8 -*-
"""
Tests that the team gates find the organisation that an Owners team makes
its members owners of.

Every refusal runs under ``skip_gate``, so the organisation's requirement is
the only reason for it. Each refusal has a matching test in which the same
request goes through because the organisation requires nothing.
"""

from onadata.apps.api.models.organization_profile import (
    get_or_create_organization_owners_team,
)
from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor_admin_removal import (
    UNRELATED,
    AdminRemovalTestCase,
)
from onadata.apps.api.viewsets.team_viewset import TeamViewSet
from onadata.libs.stepup.policy import GATE_GRANT_ORG_ADMIN, GATE_REMOVE_ORG_ADMIN
from onadata.libs.test_utils.stepup import gating


class MovedOwnersTeamTestCase(AdminRemovalTestCase):
    """The Owners team of ``denoinc`` has moved to ``deno``. ``deno`` starts
    the name ``denoinc#Owners``, so ``Team.save`` keeps that name, and its
    members stay owners of ``denoinc``. ``deno`` requires nothing."""

    def setUp(self):
        super().setUp()
        home = self.organization
        self._org_create({"org": "deno"})
        self.deno, self.organization = self.organization, home
        self._require_of(self.deno, [])
        self.owners_team = get_or_create_organization_owners_team(self.organization)
        self.owners_team.organization = self.deno.user
        self.owners_team.save()
        self.owners_team.refresh_from_db()
        self.assertEqual(self.owners_team.name, "denoinc#Owners")
        self.assert_org_owns(self.owners_team.organization, self.deno)
        self.assertTrue(self.organization.is_organization_owner(self.alice))
        self.carol = self._create_user("carol", "carol", create_profile=True)

    def _members(self, method, username):
        view = TeamViewSet.as_view({method: "members"})
        request = getattr(self.factory, method)(f"/?username={username}", **self.extra)
        return view(request, pk=self.owners_team.pk)

    def _in_team(self, user):
        return self.owners_team.user_set.filter(pk=user.pk).exists()

    def assert_denoinc_requires_it(self, response):
        self.assert_enrol_required(response)
        self.assertEqual(response.data["organization"], "denoinc")


@gating(GATE_GRANT_ORG_ADMIN)
class TestJoiningAMovedOwnersTeam(MovedOwnersTeamTestCase):
    def test_joining_is_refused_when_the_named_org_requires_anything(self):
        """The new member would own ``denoinc``."""
        self._require(UNRELATED)

        self.assert_denoinc_requires_it(self._members("post", "carol"))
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

        self.assert_denoinc_requires_it(self._members("delete", "alice"))
        self.assertTrue(self._in_team(self.alice))

    def test_leaving_goes_through_when_not_required(self):
        """The same removal, once ``denoinc`` requires nothing."""
        self._require([])

        self.assertEqual(self._members("delete", "alice").status_code, 201)
        self.assertFalse(self._in_team(self.alice))
        self.assertFalse(self.organization.is_organization_owner(self.alice))
