# -*- coding: utf-8 -*-
"""
Tests that an owner with no second factor cannot take control of an
organisation away from the owners who have one. Any requirement that is not
empty covers ``remove-org-admin``, so each refusal sets an unrelated action.

Every refusal runs under ``skip_gate``, so the organisation's requirement is
the only reason for it. Each refusal has a matching test in which the same
request goes through because the organisation requires nothing.
"""

from unittest.mock import patch

from django.contrib.auth import get_user_model

from django_otp.plugins.otp_totp.models import TOTPDevice
from guardian.shortcuts import get_perms

from onadata.apps.api.models.organization_profile import (
    OrganizationProfile,
    get_or_create_organization_owners_team,
)
from onadata.apps.api.models.team import Team
from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor_wiring import (
    OrgWiringTestCase,
)
from onadata.apps.api.tools import add_user_to_organization, add_user_to_team
from onadata.apps.api.viewsets.organization_profile_viewset import (
    OrganizationProfileViewSet,
)
from onadata.apps.api.viewsets.team_viewset import TeamViewSet
from onadata.apps.api.viewsets.user_profile_viewset import UserProfileViewSet
from onadata.apps.api.viewsets.v2.organization_profile_viewset import (
    OrganizationProfileViewSet as OrganizationProfileViewSetV2,
)
from onadata.libs.models.share_team_project import ShareTeamProject
from onadata.libs.permissions import EditorRole, ManagerRole, OwnerRole
from onadata.libs.stepup.policy import (
    GATE_CHANGE_USERNAME,
    GATE_GRANT_ORG_ADMIN,
    GATE_PUBLISH_DATA,
    GATE_REMOVE_ORG_ADMIN,
    GATE_SHARE_TEAM_ADMIN,
)
from onadata.libs.test_utils.stepup import StepUpGateTestCase, gating

User = get_user_model()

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
        """Removing an owner is refused when the org requires anything."""
        self._require(UNRELATED)

        self.assert_enrol_required(self._remove_alice())
        self.assertTrue(self._alice_is_owner())

    def test_removing_an_owner_goes_through_when_not_required(self):
        """Removing an owner goes through when not required."""
        self._require([])

        self.assertEqual(self._remove_alice().status_code, 200)
        self.assertFalse(self._alice_is_owner())

    def test_removing_a_manager_is_refused_when_the_org_requires_anything(self):
        """Removing a manager is refused when the org requires anything."""
        add_user_to_organization(self.organization, self.alice, ManagerRole.name)
        self.assertFalse(self._alice_is_owner())
        self._require(UNRELATED)

        self.assert_enrol_required(self._remove_alice())
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.organization))

    def test_removing_an_owner_who_only_joined_the_owners_team_is_refused(self):
        """An owner added through the Owners team, not the members route,
        holds no owner role on the organisation."""
        carol = self._create_user("carol", "carol", create_profile=True)
        add_user_to_team(
            get_or_create_organization_owners_team(self.organization), carol
        )
        self.assertNotEqual(carol, self.user)
        self.assertFalse(OwnerRole.user_has_role(carol, self.organization))
        self.assertTrue(self.organization.is_organization_owner(carol))
        self._require(UNRELATED)

        view = OrganizationProfileViewSet.as_view({"delete": "members"})
        request = self.factory.delete("/?username=carol", **self.extra)
        response = view(request, user=self.organization.user.username)

        self.assert_enrol_required(response)
        self.assertTrue(self.organization.is_organization_owner(carol))

    def test_removing_a_member_with_no_admin_role_goes_through(self):
        """Only an owner or manager holds control to take away."""
        add_user_to_organization(self.organization, self.alice, EditorRole.name)
        self.assertFalse(self._alice_is_owner())
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.organization))
        self._require(UNRELATED)

        self.assertEqual(self._remove_alice().status_code, 200)

    def test_removing_oneself_is_refused_when_the_org_requires_anything(self):
        """Leaving takes an owner away too."""
        self._require(UNRELATED)
        self.assertTrue(OwnerRole.user_has_role(self.user, self.organization))
        view = OrganizationProfileViewSet.as_view({"delete": "members"})
        request = self.factory.delete(f"/?username={self.user.username}", **self.extra)

        response = view(request, user=self.organization.user.username)

        self.assert_enrol_required(response)
        self.assertTrue(OwnerRole.user_has_role(self.user, self.organization))

    @gating(GATE_GRANT_ORG_ADMIN)
    def test_an_ungated_removal_looks_up_nobody(self):
        """The member is read only when ``remove-org-admin`` is gated, so an
        unknown name raises nothing here. Another member gate is on, so the
        removal is checked."""
        self.assertFalse(User.objects.filter(username="ghost").exists())

        refusal = OrganizationProfileViewSet().member_role_refusal(
            None, self.organization, {"username": "ghost", "remove": True}
        )

        self.assertIsNone(refusal)


@gating(GATE_REMOVE_ORG_ADMIN)
class TestOrgMemberDemotion(AdminRemovalTestCase):
    def test_demoting_an_owner_is_refused_when_the_org_requires_anything(self):
        """Demoting an owner is refused when the org requires anything."""
        self._require(UNRELATED)

        for role in (ManagerRole.name, EditorRole.name):
            with self.subTest(role=role):
                self.assert_enrol_required(self._members("put", role=role))
                self.assertTrue(self._alice_is_owner())

    def test_demoting_an_owner_goes_through_when_not_required(self):
        """Demoting an owner goes through when not required."""
        self._require([])

        response = self._members("put", role=EditorRole.name)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(self._alice_is_owner())

    def test_adding_an_owner_again_with_no_role_goes_through(self):
        """With no role, the organisation role stays as it is."""
        self._require(UNRELATED)

        response = self._members("post")

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(self._alice_is_owner())

    def test_demoting_a_manager_is_refused_when_the_org_requires_anything(self):
        """Demoting a manager is refused when the org requires anything."""
        add_user_to_organization(self.organization, self.alice, ManagerRole.name)
        self.assertFalse(self._alice_is_owner())
        self._require(UNRELATED)

        self.assert_enrol_required(self._members("put", role=EditorRole.name))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.organization))

    @gating(GATE_GRANT_ORG_ADMIN, GATE_REMOVE_ORG_ADMIN)
    def test_adding_a_member_with_no_role_looks_up_nobody(self):
        """No gate needs the member or the members team, so an unknown name
        raises nothing and no team is created."""
        self.assertFalse(User.objects.filter(username="ghost").exists())

        with patch(
            "onadata.apps.api.viewsets.organization_profile_viewset"
            ".get_organization_members_team"
        ) as members_team:
            refusal = OrganizationProfileViewSet().member_role_refusal(
                None, self.organization, {"username": "ghost"}
            )

        self.assertIsNone(refusal)
        members_team.assert_not_called()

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
    def _delete_org(self, viewset=OrganizationProfileViewSet):
        view = viewset.as_view({"delete": "destroy"})
        request = self.factory.delete("/", **self.extra)
        return view(request, user=self.organization.user.username)

    def _org_exists(self):
        return OrganizationProfile.objects.filter(pk=self.organization.pk).exists()

    def test_deleting_the_org_is_refused_when_it_requires_anything(self):
        """Deleting the org is refused when it requires anything."""
        self._require(UNRELATED)

        self.assert_enrol_required(self._delete_org())
        self.assertTrue(self._org_exists())

    def test_deleting_the_org_goes_through_when_not_required(self):
        """Deleting the org goes through when not required."""
        self._require([])

        self.assertEqual(self._delete_org().status_code, 204)
        self.assertFalse(self._org_exists())

    def test_deleting_the_org_on_v2_is_refused_when_it_requires_anything(self):
        """``/api/v2/orgs/{org}`` inherits the gated deletion from v1."""
        self._require(UNRELATED)

        self.assert_enrol_required(self._delete_org(OrganizationProfileViewSetV2))
        self.assertTrue(self._org_exists())
        self._require([])
        response = self._delete_org(OrganizationProfileViewSetV2)
        self.assertEqual(response.status_code, 204)
        self.assertFalse(self._org_exists())

    def _delete_profile(self):
        view = UserProfileViewSet.as_view({"delete": "destroy"})
        request = self.factory.delete("/", **self.extra)
        return view(request, user=self.organization.user.username)

    def test_deleting_the_org_profile_is_refused_when_it_requires_anything(self):
        """The organisation is a profile too, and deleting it deletes both."""
        self._require(UNRELATED)

        self.assert_enrol_required(self._delete_profile())
        self.assertTrue(self._org_exists())

    def test_deleting_the_org_profile_goes_through_when_not_required(self):
        """Deleting the org profile goes through when not required."""
        self._require([])

        self.assertEqual(self._delete_profile().status_code, 204)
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
        """Leaving the Owners team is refused when the org requires anything."""
        self._require(UNRELATED)

        self.assert_enrol_required(self._leave(self.owners_team))
        self.assertTrue(self._in_team(self.owners_team))

    def test_leaving_the_owners_team_goes_through_when_not_required(self):
        """Leaving the Owners team goes through when not required."""
        self._require([])

        self.assertEqual(self._leave(self.owners_team).status_code, 201)
        self.assertFalse(self._in_team(self.owners_team))

    def test_leaving_another_team_goes_through(self):
        """Leaving another team goes through."""
        self._require(UNRELATED)

        self.assertEqual(self._leave(self.other_team).status_code, 201)
        self.assertFalse(self._in_team(self.other_team))

    def test_deleting_the_owners_team_is_refused_when_the_org_requires_anything(
        self,
    ):
        """Deleting the Owners team is refused when the org requires anything."""
        self._require(UNRELATED)

        self.assert_enrol_required(self._delete(self.owners_team))
        self.assertTrue(Team.objects.filter(pk=self.owners_team.pk).exists())

    def _rename(self, team, name):
        view = TeamViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/", data={"name": name}, format="json", **self.extra
        )
        return view(request, pk=team.pk)

    def test_renaming_the_owners_team_is_refused_when_the_org_requires_anything(
        self,
    ):
        """A renamed Owners team no longer makes its members owners."""
        self._require(UNRELATED)
        name = self.owners_team.name

        self.assert_enrol_required(self._rename(self.owners_team, "former"))
        self.owners_team.refresh_from_db()
        self.assertEqual(self.owners_team.name, name)

    def test_renaming_the_owners_team_goes_through_when_not_required(self):
        """The same rename, once the organisation requires nothing."""
        self._require([])

        self.assertEqual(self._rename(self.owners_team, "former").status_code, 200)
        self.owners_team.refresh_from_db()
        self.assertTrue(self.owners_team.name.endswith("#former"))

    def test_deleting_the_owners_team_goes_through_when_not_required(self):
        """The same deletion, once the organisation requires nothing."""
        self._require([])

        self.assertEqual(self._delete(self.owners_team).status_code, 204)
        self.assertFalse(Team.objects.filter(pk=self.owners_team.pk).exists())

    def test_renaming_another_team_goes_through(self):
        """Renaming another team goes through."""
        self._require(UNRELATED)

        self.assertEqual(self._rename(self.other_team, "renamed").status_code, 200)
        self.other_team.refresh_from_db()
        self.assertTrue(self.other_team.name.endswith("#renamed"))

    def test_deleting_another_team_goes_through(self):
        """Deleting another team goes through."""
        self._require(UNRELATED)

        self.assertEqual(self._delete(self.other_team).status_code, 204)
        self.assertFalse(Team.objects.filter(pk=self.other_team.pk).exists())


@gating(GATE_GRANT_ORG_ADMIN, GATE_REMOVE_ORG_ADMIN)
class TestTeamTakesTheOwnersName(AdminRemovalTestCase):
    """The canonical Owners team was renamed away, so its name is free. A team
    that takes it makes its members owners of the organisation."""

    def setUp(self):
        super().setUp()
        owners_team = get_or_create_organization_owners_team(self.organization)
        Team.objects.filter(pk=owners_team.pk).update(
            name=f"{self.organization.user.username}#former"
        )
        self.dream_team = Team.objects.create(
            name=f"{self.organization.user.username}#dreamteam",
            organization=self.organization.user,
        )
        add_user_to_team(self.dream_team, self.alice)

    def _rename_to_owners(self):
        view = TeamViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/", data={"name": Team.OWNER_TEAM_NAME}, format="json", **self.extra
        )
        return view(request, pk=self.dream_team.pk)

    def _team_name(self):
        self.dream_team.refresh_from_db()
        return self.dream_team.name

    def test_it_is_refused_when_the_org_requires_anything(self):
        """The organisation's requirement covers ``grant-org-admin``."""
        self._require(UNRELATED)

        self.assert_enrol_required(self._rename_to_owners())
        self.assertTrue(self._team_name().endswith("#dreamteam"))

    def test_it_goes_through_when_not_required(self):
        """The same rename, once the organisation requires nothing."""
        self._require([])

        self.assertEqual(self._rename_to_owners().status_code, 200)
        self.assertTrue(self._team_name().endswith(f"#{Team.OWNER_TEAM_NAME}"))


class OwnersTeamProjectRemovalTestCase(AdminRemovalTestCase):
    """The Owners team and another team of ``denoinc`` each own
    ``self.org_project``."""

    def setUp(self):
        super().setUp()
        self.owners_team = get_or_create_organization_owners_team(self.organization)
        self.other_team = Team.objects.create(
            name=f"{self.organization.user.username}#dreamteam",
            organization=self.organization.user,
        )
        for team in (self.owners_team, self.other_team):
            ShareTeamProject(team, self.org_project, OwnerRole.name).save()
            self.assertTrue(self._owns_the_project(team))

    def _remove_from_the_project(self, team, headers=None):
        view = TeamViewSet.as_view({"post": "share"})
        request = self.factory.post(
            "/",
            data={
                "project": self.org_project.pk,
                "role": OwnerRole.name,
                "remove": True,
            },
            format="json",
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=team.pk)

    def _owns_the_project(self, team):
        return OwnerRole.has_role(get_perms(team, self.org_project), self.org_project)


@gating(GATE_REMOVE_ORG_ADMIN)
class TestOwnersTeamProjectRemoval(OwnersTeamProjectRemovalTestCase):
    def test_removing_the_owners_team_is_refused_when_the_org_requires_anything(
        self,
    ):
        """The owners who have a factor keep the project."""
        self._require(UNRELATED)

        self.assert_enrol_required(self._remove_from_the_project(self.owners_team))
        self.assertTrue(self._owns_the_project(self.owners_team))

    def test_removing_the_owners_team_goes_through_when_not_required(self):
        """The same removal, once the organisation requires nothing."""
        self._require([])

        response = self._remove_from_the_project(self.owners_team)

        self.assertEqual(response.status_code, 204, response.data)
        self.assertFalse(self._owns_the_project(self.owners_team))

    def test_removing_another_team_goes_through(self):
        """Removing another team goes through."""
        self._require(UNRELATED)

        response = self._remove_from_the_project(self.other_team)

        self.assertEqual(response.status_code, 204, response.data)
        self.assertFalse(self._owns_the_project(self.other_team))


@gating(GATE_REMOVE_ORG_ADMIN)
class TestOwnersTeamProjectRemovalWithAFactor(
    StepUpGateTestCase, OwnersTeamProjectRemovalTestCase
):
    """``self.user`` has a factor."""

    audience = GATE_REMOVE_ORG_ADMIN

    def test_removing_the_owners_team_is_challenged(self):
        """Without a grant, the Owners team keeps the project."""
        self.assert_challenged(self._remove_from_the_project(self.owners_team))
        self.assertTrue(self._owns_the_project(self.owners_team))

    def test_a_grant_lets_the_removal_through(self):
        """A grant lets the removal through."""
        grant = self._grant()

        response = self._remove_from_the_project(
            self.owners_team, self._with_grant(grant)
        )

        self.assertEqual(response.status_code, 204, response.data)
        self.assertFalse(self._owns_the_project(self.owners_team))
        self.assert_spent(grant)

    def test_removing_another_team_is_not_challenged(self):
        """Removing another team is not challenged."""
        response = self._remove_from_the_project(self.other_team)

        self.assertEqual(response.status_code, 204, response.data)
        self.assertFalse(self._owns_the_project(self.other_team))


class OwnersTeamMoveTestCase(AdminRemovalTestCase):
    """Moving the Owners team to ``otherinc`` removes ``denoinc``'s owners
    and hands the team's roles to ``otherinc``'s admins."""

    def setUp(self):
        super().setUp()
        self.other = self._other_org()
        self.owners_team = get_or_create_organization_owners_team(self.organization)

    def _move(self, headers=None):
        """Renamed too, as ``otherinc`` has an Owners team already."""
        view = TeamViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/",
            data={"name": "former", "organization": self.other.user.username},
            format="json",
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=self.owners_team.pk)

    def _team_org(self):
        self.owners_team.refresh_from_db()
        return self.owners_team.organization


@gating(GATE_REMOVE_ORG_ADMIN, GATE_SHARE_TEAM_ADMIN)
class TestOwnersTeamMove(OwnersTeamMoveTestCase):
    def test_moving_is_refused_when_the_new_org_requires_the_share(self):
        """``otherinc`` requires the team share the move makes."""
        self._require([])
        self._require_of(self.other, [GATE_SHARE_TEAM_ADMIN])

        self.assert_enrol_required(self._move())
        self.assert_org_owns(self._team_org())

    def test_moving_is_refused_when_the_org_requires_anything(self):
        """The move removes ``denoinc``'s owners."""
        self._require(UNRELATED)
        self._require_of(self.other, [])

        self.assert_enrol_required(self._move())
        self.assert_org_owns(self._team_org())

    def test_moving_goes_through_when_neither_org_requires_anything(self):
        """The same move, once neither organisation requires anything."""
        self._require([])
        self._require_of(self.other, [])

        response = self._move()

        self.assertEqual(response.status_code, 200, response.data)
        self.assert_org_owns(self._team_org(), self.other)


@gating(GATE_REMOVE_ORG_ADMIN, GATE_SHARE_TEAM_ADMIN)
class TestOwnersTeamMoveWithAFactor(StepUpGateTestCase, OwnersTeamMoveTestCase):
    """``self.user`` has a factor. The move makes two gated changes, and a
    request carries one grant."""

    audience = GATE_REMOVE_ORG_ADMIN

    def test_moving_is_challenged(self):
        """Without a grant, the team stays."""
        self.assert_challenged(self._move())
        self.assert_org_owns(self._team_org())

    def test_one_grant_moves_the_owners_team(self):
        """The grant for the first gated change covers the other."""
        grant = self._grant()

        response = self._move(self._with_grant(grant))

        self.assertEqual(response.status_code, 200, response.data)
        self.assert_org_owns(self._team_org(), self.other)
        self.assert_spent(grant)


class OrgRenameTestCase(AdminRemovalTestCase):
    """Renaming ``denoinc`` leaves its Owners team on the old name, so the
    team no longer makes its members owners. ``carol`` is an owner only
    through that team."""

    def setUp(self):
        super().setUp()
        self.carol = self._create_user("carol", "carol", create_profile=True)
        add_user_to_team(
            get_or_create_organization_owners_team(self.organization), self.carol
        )
        self.assertTrue(self.organization.is_organization_owner(self.carol))

    def _rename(self, headers=None):
        view = UserProfileViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/",
            data={"username": "renamedinc"},
            format="json",
            **{**self.extra, **(headers or {})},
        )
        return view(request, user=self.organization.user.username)

    def _org_username(self):
        self.organization.user.refresh_from_db()
        return self.organization.user.username


@gating(GATE_REMOVE_ORG_ADMIN)
class TestOrgRename(OrgRenameTestCase):
    def test_renaming_the_org_is_refused_when_it_requires_anything(self):
        """``carol`` stays an owner."""
        self._require(UNRELATED)

        self.assert_enrol_required(self._rename())
        self.assertEqual(self._org_username(), "denoinc")
        self.assertTrue(self.organization.is_organization_owner(self.carol))

    def test_renaming_the_org_goes_through_when_not_required(self):
        """The same rename, once the organisation requires nothing."""
        self._require([])

        response = self._rename()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._org_username(), "renamedinc")

    def test_renaming_a_personal_account_is_not_an_owner_removal(self):
        """``remove-org-admin`` does not gate it, even for a user with a
        factor."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        self._require(UNRELATED)
        view = UserProfileViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/", data={"username": "robert"}, format="json", **self.extra
        )

        response = view(request, user=self.user.username)

        self.assertEqual(response.status_code, 200, response.data)
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, "robert")


@gating(GATE_CHANGE_USERNAME, GATE_REMOVE_ORG_ADMIN)
class TestOrgRenameWithBothGated(OrgRenameTestCase):
    def test_renaming_the_org_is_refused_when_it_requires_anything(self):
        """``change-username`` is an account action no organisation can
        require, so the rename counts as removing owners too."""
        self._require(UNRELATED)

        self.assert_enrol_required(self._rename())
        self.assertEqual(self._org_username(), "denoinc")

    def test_renaming_the_org_goes_through_when_not_required(self):
        """The same rename, once the organisation requires nothing."""
        self._require([])

        response = self._rename()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._org_username(), "renamedinc")


@gating(GATE_CHANGE_USERNAME, GATE_REMOVE_ORG_ADMIN)
class TestOrgRenameWithAFactor(StepUpGateTestCase, OrgRenameTestCase):
    """``self.user`` has a factor. A request carries one grant."""

    audience = GATE_CHANGE_USERNAME

    def test_renaming_the_org_is_challenged(self):
        """Without a grant, the name stays."""
        self.assert_challenged(self._rename())
        self.assertEqual(self._org_username(), "denoinc")

    def test_one_grant_renames_the_org(self):
        """The grant for ``change-username`` covers the owner removal."""
        grant = self._grant()

        response = self._rename(self._with_grant(grant))

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._org_username(), "renamedinc")
        self.assert_spent(grant)


@gating(GATE_REMOVE_ORG_ADMIN)
class TestProfileDeletionWithAFactor(StepUpGateTestCase, AdminRemovalTestCase):
    """``self.user`` has a factor, so a gated deletion is challenged."""

    audience = GATE_REMOVE_ORG_ADMIN

    def _delete_profile(self, username):
        view = UserProfileViewSet.as_view({"delete": "destroy"})
        return view(self.factory.delete("/", **self.extra), user=username)

    def test_deleting_the_org_profile_is_challenged(self):
        """Deleting it deletes the organisation."""
        self.assert_challenged(self._delete_profile(self.organization.user.username))
        self.assertTrue(
            OrganizationProfile.objects.filter(pk=self.organization.pk).exists()
        )

    def test_deleting_a_personal_profile_is_not_gated(self):
        """A personal profile is not an organisation."""
        response = self._delete_profile(self.user.username)

        self.assertEqual(response.status_code, 204)


@gating(GATE_REMOVE_ORG_ADMIN)
class TestOrgMemberRemovalWithAFactor(StepUpGateTestCase, AdminRemovalTestCase):
    """``self.user`` has a factor, so the gate challenges whatever the
    organisation requires."""

    audience = GATE_REMOVE_ORG_ADMIN

    def _remove_alice_with(self, headers):
        view = OrganizationProfileViewSet.as_view({"delete": "members"})
        request = self.factory.delete("/?username=alice", **self.extra, **headers)
        return view(request, user=self.organization.user.username)

    def test_removing_an_owner_is_challenged(self):
        """Without a grant, ``alice`` stays an owner."""
        self._require([])

        self.assert_challenged(self._remove_alice())
        self.assertTrue(self._alice_is_owner())

    def test_a_grant_lets_the_removal_through(self):
        """The grant is spent on the removal."""
        grant = self._grant()

        response = self._remove_alice_with(self._with_grant(grant))

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(self._alice_is_owner())
        self.assert_spent(grant)


@gating(GATE_REMOVE_ORG_ADMIN, GATE_SHARE_TEAM_ADMIN)
class TestOrgMemberDemotionWithAFactor(StepUpGateTestCase, AdminRemovalTestCase):
    """``self.user`` has a factor. The demotion shares no admin role, so
    ``share-team-admin`` gates nothing in it."""

    audience = GATE_REMOVE_ORG_ADMIN

    def test_a_grant_lets_the_demotion_through_with_repeat_only_shares(self):
        """The grant covers the removal only, so the project shares must not
        grant a role revoked after the gate."""
        grant = self._grant()
        view = OrganizationProfileViewSet.as_view({"put": "members"})
        request = self.factory.put(
            "/",
            data={"username": "alice", "role": EditorRole.name},
            format="json",
            **self.extra,
            **self._with_grant(grant),
        )

        with patch(
            "onadata.libs.serializers.organization_member_serializer"
            ".add_user_to_organization"
        ) as add_user:
            response = view(request, user=self.organization.user.username)

        self.assertEqual(response.status_code, 200, response.data)
        self.assert_spent(grant)
        add_user.assert_called_once_with(
            self.organization, self.alice, EditorRole.name, repeat_only=True
        )


@gating(GATE_REMOVE_ORG_ADMIN)
class TestOrgMemberRemovalOnV2(AdminRemovalTestCase):
    """The v2 endpoint removes a member, or changes their role, with a
    PATCH."""

    def _patch_v2(self, **data):
        view = OrganizationProfileViewSetV2.as_view({"patch": "members"})
        request = self.factory.patch(
            "/", data={"username": "alice", **data}, format="json", **self.extra
        )
        return view(request, user=self.organization.user.username)

    def test_removing_an_owner_is_refused_when_the_org_requires_anything(self):
        """``alice`` stays an owner."""
        self._require(UNRELATED)

        self.assert_enrol_required(self._patch_v2(remove=True))
        self.assertTrue(self._alice_is_owner())

    def test_demoting_an_owner_is_refused_when_the_org_requires_anything(self):
        """A lower role takes ownership away too."""
        self._require(UNRELATED)

        self.assert_enrol_required(self._patch_v2(role=EditorRole.name))
        self.assertTrue(self._alice_is_owner())

    def test_demoting_then_removing_goes_through_when_not_required(self):
        """The same changes, once the organisation requires nothing."""
        self._require([])

        demoted = self._patch_v2(role=ManagerRole.name)
        self.assertEqual(demoted.status_code, 200, demoted.data)
        self.assertFalse(self._alice_is_owner())
        self.assertEqual(self._patch_v2(remove=True).status_code, 204)
