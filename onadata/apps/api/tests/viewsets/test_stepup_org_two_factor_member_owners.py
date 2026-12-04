# -*- coding: utf-8 -*-
"""
Tests that an organisation member change counts the owners of what it hands
out, and only those: the holdings of each team the member joins, and each
project or form the member gets a new owner or manager role on. Each change
counts only the owners of what it touches.

``otherinc`` is the only organisation that can require two-factor here.
"""

import json

from onadata.apps.api.models.organization_profile import (
    get_or_create_organization_owners_team,
    get_organization_members_team,
)
from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor_wiring import (
    OrgWiringTestCase,
    _url,
)
from onadata.apps.api.tools import add_user_to_team
from onadata.apps.api.viewsets.organization_profile_viewset import (
    OrganizationProfileViewSet,
)
from onadata.apps.api.viewsets.team_viewset import TeamViewSet
from onadata.apps.logger.models import Project, XForm
from onadata.libs.models.share_team_project import ShareTeamProject
from onadata.libs.permissions import ManagerRole, OwnerRole
from onadata.libs.stepup.policy import GATE_GRANT_ORG_ADMIN, GATE_SHARE_TEAM_ADMIN
from onadata.libs.stepup.sharing import team_reaches_admin_role
from onadata.libs.test_utils.stepup import gating


class MemberOwnersTestCase(OrgWiringTestCase):
    """``otherinc`` owns ``self.other_project``. ``denoinc`` requires
    nothing."""

    def setUp(self):
        super().setUp()
        self.alice = self._create_user("alice", "alice", create_profile=True)
        self.other = self._other_org()
        self._project_create(
            {"name": "other project", "owner": _url("users", self.other.user.username)}
        )
        self.other_project = self.project
        self.assert_org_owns(self.other_project.organization, self.other)
        self.members_team = get_organization_members_team(self.organization)
        self._require([])

    def _add_member(self, role_name):
        view = OrganizationProfileViewSet.as_view({"post": "members"})
        request = self.factory.post(
            "/",
            data={"username": "alice", "role": role_name},
            format="json",
            **self.extra,
        )
        return view(request, user=self.organization.user.username)


@gating(GATE_GRANT_ORG_ADMIN, GATE_SHARE_TEAM_ADMIN)
class TestOwnersTeamJoinAlone(MemberOwnersTestCase):
    """``denoinc`` owns no project, and its members team manages nothing. Its
    Owners team manages ``self.other_project``. Thus, appointing an owner
    makes them a manager of it only through the Owners team."""

    def setUp(self):
        super().setUp()
        Project.objects.filter(pk=self.org_project.pk).delete()
        self.assertFalse(self.organization.user.project_org.exists())
        owners_team = get_or_create_organization_owners_team(self.organization)
        ShareTeamProject(owners_team, self.other_project, ManagerRole.name).save()
        self.assertTrue(team_reaches_admin_role(owners_team))
        self.assertFalse(team_reaches_admin_role(self.members_team))
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.other_project))

    def test_an_org_requiring_only_team_admin_refuses_the_owner(self):
        """Only the Owners-team join can make the requirement apply."""
        self._require_of(self.other, [GATE_SHARE_TEAM_ADMIN])

        self.assert_enrol_required(self._add_member(OwnerRole.name))
        self.assertFalse(self.organization.is_organization_owner(self.alice))
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.other_project))

    def test_appointing_the_owner_goes_through_when_not_required(self):
        """Appointing the owner goes through when not required."""
        self._require_of(self.other, [])

        response = self._add_member(OwnerRole.name)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(self.organization.is_organization_owner(self.alice))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.other_project))

    @gating(GATE_GRANT_ORG_ADMIN)
    def test_the_managed_projects_org_does_not_count_for_the_org_role(self):
        """``otherinc`` governs the project role, not the role in
        ``denoinc``. Only the org role is gated, because any requirement of
        ``otherinc`` covers ``share-team-admin``."""
        self._require_of(self.other, [GATE_GRANT_ORG_ADMIN])

        response = self._add_member(OwnerRole.name)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(self.organization.is_organization_owner(self.alice))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.other_project))


@gating(GATE_GRANT_ORG_ADMIN, GATE_SHARE_TEAM_ADMIN)
class TestJoiningTheOwnersTeam(MemberOwnersTestCase):
    """The Owners team of ``denoinc`` manages ``self.other_project``. Joining
    the team makes ``alice`` an owner of ``denoinc`` and a manager of that
    project."""

    def setUp(self):
        super().setUp()
        self.owners_team = get_or_create_organization_owners_team(self.organization)
        ShareTeamProject(self.owners_team, self.other_project, ManagerRole.name).save()
        self.assertTrue(team_reaches_admin_role(self.owners_team))
        self.assertFalse(self.owners_team.user_set.filter(pk=self.alice.pk).exists())

    def _join(self):
        view = TeamViewSet.as_view({"post": "members"})
        request = self.factory.post(
            "/",
            data=json.dumps({"username": "alice"}),
            content_type="application/json",
            **self.extra,
        )
        return view(request, pk=self.owners_team.pk)

    @gating(GATE_GRANT_ORG_ADMIN)
    def test_the_managed_projects_org_does_not_count_for_the_org_role(self):
        """The managed project's org does not count for the org role. Only
        the org role is gated, because any requirement of ``otherinc`` covers
        ``share-team-admin``."""
        self._require_of(self.other, [GATE_GRANT_ORG_ADMIN])

        response = self._join()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(self.organization.is_organization_owner(self.alice))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.other_project))

    def test_the_managed_projects_org_counts_for_the_project_role(self):
        """The managed project's org counts for the project role."""
        self._require_of(self.other, [GATE_SHARE_TEAM_ADMIN])

        self.assert_enrol_required(self._join())
        self.assertFalse(self.organization.is_organization_owner(self.alice))

    def test_the_teams_org_counts_for_the_org_role(self):
        """The team's org counts for the org role."""
        self._require_of(self.other, [])
        self._require([GATE_GRANT_ORG_ADMIN])

        self.assert_enrol_required(self._join())
        self.assertFalse(self.organization.is_organization_owner(self.alice))


@gating(GATE_GRANT_ORG_ADMIN, GATE_SHARE_TEAM_ADMIN)
class TestPromotingAMember(MemberOwnersTestCase):
    """``alice`` is already a member, and created ``self.org_project``. The
    members team manages ``self.other_project``, so she manages it already.
    Making her a manager gives her that role on ``self.org_project`` and its
    forms only."""

    def setUp(self):
        super().setUp()
        ShareTeamProject(self.members_team, self.other_project, ManagerRole.name).save()
        add_user_to_team(self.members_team, self.alice)
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.other_project))
        Project.objects.filter(pk=self.org_project.pk).update(created_by=self.alice)
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.org_project))

    def _form_other_owns_in_the_org_project(self):
        self._project_create({"name": "personal"})
        self._publish_xls_form_to_project()
        XForm.objects.filter(pk=self.xform.pk).update(
            project=self.org_project, user=self.other.user
        )
        self.xform.refresh_from_db()
        self.assert_org_owns(self.xform.user, self.other)
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.xform))
        return self.xform

    def test_promotion_ignores_the_org_of_a_project_the_members_team_manages(
        self,
    ):
        """Promotion ignores the org of a project the members team manages."""
        self._require_of(self.other, ["all"])

        response = self._add_member(ManagerRole.name)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.org_project))

    def test_promotion_counts_the_owner_of_a_form_she_gets_a_role_on(self):
        """Promotion counts the owner of a form she gets a role on."""
        xform = self._form_other_owns_in_the_org_project()
        self._require_of(self.other, [GATE_SHARE_TEAM_ADMIN])

        self.assert_enrol_required(self._add_member(ManagerRole.name))
        self.assertFalse(ManagerRole.user_has_role(self.alice, xform))

    def test_promotion_with_that_form_goes_through_when_not_required(self):
        """Promotion with that form goes through when not required."""
        xform = self._form_other_owns_in_the_org_project()
        self._require_of(self.other, [])

        response = self._add_member(ManagerRole.name)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(ManagerRole.user_has_role(self.alice, xform))
