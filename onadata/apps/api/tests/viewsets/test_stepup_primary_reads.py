# -*- coding: utf-8 -*-
"""
Tests that each gate reads the primary after its lock, through the route.

In each test a change commits on the primary while the replica still shows the
state before it. A request with no grant then tries to undo or exploit it.
"""

from django.contrib.auth import get_user_model

from django_otp.plugins.otp_totp.models import TOTPDevice
from guardian.shortcuts import get_perms
from multidb.pinning import use_master
from rest_framework.test import APIRequestFactory

from onadata.apps.api.models import Team
from onadata.apps.api.tools import (
    add_user_to_team,
    create_organization_object,
    remove_user_from_organization,
    remove_user_from_team,
)
from onadata.apps.api.viewsets.metadata_viewset import MetaDataViewSet
from onadata.apps.api.viewsets.organization_profile_viewset import (
    OrganizationProfileViewSet,
)
from onadata.apps.api.viewsets.team_viewset import TeamViewSet
from onadata.apps.api.viewsets.user_profile_viewset import UserProfileViewSet
from onadata.apps.api.viewsets.v2.organization_profile_viewset import (
    OrganizationProfileViewSet as OrganizationProfileViewSetV2,
)
from onadata.apps.api.viewsets.xform_viewset import XFormViewSet
from onadata.apps.logger.models import Project, XForm
from onadata.apps.main.models import MetaData
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.models.share_team_project import ShareTeamProject
from onadata.libs.models.share_xform import ShareXForm
from onadata.libs.permissions import ManagerRole, OwnerRole, ReadOnlyRole
from onadata.libs.stepup.policy import (
    GATE_CHANGE_EMAIL,
    GATE_CHANGE_WEBHOOK,
    GATE_GRANT_ORG_ADMIN,
    GATE_PUBLISH_DATA,
    GATE_SHARE_FORM_ADMIN,
    GATE_SHARE_TEAM_ADMIN,
    GATE_TRANSFER_PROJECT,
)
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.test_utils.stepup import gating
from onadata.libs.utils.common_tags import TEXTIT

User = get_user_model()

TEXTIT_SETTINGS = "token|flow-uuid|contact-uuid"
OTHER_TEXTIT_SETTINGS = "other-token|flow-uuid|contact-uuid"


class PrimaryReadTestCase(TestBase):
    """bob, with a confirmed factor, sends each request with no grant. A
    TransactionTestCase, as ``lagging_replica`` needs."""

    def setUp(self):
        super().setUp()
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        self.factory = APIRequestFactory()
        self.alice = self._create_user("alice", "alice", create_profile=True)

    def _send(self, viewset, method, action, data, **kwargs):
        view = viewset.as_view({method: action})
        request = getattr(self.factory, method)(
            "/",
            data=data,
            format="json",
            HTTP_AUTHORIZATION=f"Token {self.user.auth_token}",
        )
        return view(request, **kwargs)

    def assert_challenged(self, response, audience):
        """Refused with a challenge for ``audience``."""
        self.assertEqual(response.status_code, 401, response.data)
        self.assertEqual(response.data["audience"], audience)

    def _create_organization_of_bob(self):
        """An organisation as the create route makes it, with bob as its
        creator and a member of its Owners team."""
        organization = create_organization_object("denoinc", self.user, {})
        organization.save()
        return organization


@gating(GATE_GRANT_ORG_ADMIN)
class TestMemberChecksReadThePrimary(PrimaryReadTestCase):
    """alice is an owner until a test removes her on the primary. Adding her
    back appoints an owner, so each check must see her removed."""

    def setUp(self):
        super().setUp()
        self.organization = self._create_organization_of_bob()
        self.owners_team = Team.objects.get(
            organization=self.organization.user,
            name=f"denoinc#{Team.OWNER_TEAM_NAME}",
        )
        self._add_user_to_organization(self.organization, self.alice, OwnerRole.name)
        self.assertTrue(self._alice_has_the_owner_role())
        self.assertTrue(self._alice_is_in_owners())

    def _alice_has_the_owner_role(self):
        return OwnerRole.user_has_role(self.alice, self.organization)

    def _alice_is_in_owners(self):
        return self.owners_team.user_set.filter(pk=self.alice.pk).exists()

    def _add_alice_back_as_owner(self, viewset):
        with lagging_replica():
            remove_user_from_organization(self.organization, self.alice)
            self.assertTrue(self._alice_has_the_owner_role())
            with use_master:
                self.assertFalse(self._alice_has_the_owner_role())
            response = self._send(
                viewset,
                "post",
                "members",
                {"username": "alice", "role": "owner"},
                user="denoinc",
            )

        self.assert_challenged(response, GATE_GRANT_ORG_ADMIN)
        self.assertFalse(self._alice_has_the_owner_role())

    def test_the_organisation_member_check_reads_the_primary(self):
        """Depends on the gated section in the v1 member route."""
        self._add_alice_back_as_owner(OrganizationProfileViewSet)

    def test_the_v2_organisation_member_check_reads_the_primary(self):
        """Depends on the gated section in the v2 member route."""
        self._add_alice_back_as_owner(OrganizationProfileViewSetV2)

    def test_the_team_join_check_reads_the_primary(self):
        """Depends on the gated section in ``TeamViewSet._change_membership``."""
        with lagging_replica():
            remove_user_from_team(self.owners_team, self.alice)
            self.assertTrue(self._alice_is_in_owners())
            with use_master:
                self.assertFalse(self._alice_is_in_owners())
            response = self._send(
                TeamViewSet,
                "post",
                "members",
                {"username": "alice"},
                pk=self.owners_team.pk,
            )

        self.assert_challenged(response, GATE_GRANT_ORG_ADMIN)
        self.assertFalse(self._alice_is_in_owners())


@gating(GATE_GRANT_ORG_ADMIN)
class TestTeamRenameReadsThePrimary(PrimaryReadTestCase):
    """A rename to the Owners name makes the team's members owners."""

    def setUp(self):
        super().setUp()
        organization = self._create_organization_of_bob()
        # Group names are unique, so the name is free only once Owners has
        # another one.
        Team.objects.filter(
            organization=organization.user, name=f"denoinc#{Team.OWNER_TEAM_NAME}"
        ).update(name="denoinc#Owners before")
        self.team = Team.objects.create(
            organization=organization.user, name="dreamteam", created_by=self.user
        )
        self.assertFalse(self.team.user_set.exists())

    def test_a_member_who_joined_on_the_primary_is_challenged(self):
        """Depends on the gated section in ``gated_update``, which
        ``_takes_the_owners_name`` runs in."""
        with lagging_replica():
            add_user_to_team(self.team, self.alice)
            self.assertFalse(self.team.user_set.exists())
            with use_master:
                self.assertTrue(self.team.user_set.exists())
            response = self._send(
                TeamViewSet,
                "patch",
                "partial_update",
                {"name": "Owners"},
                pk=self.team.pk,
            )

        self.assert_challenged(response, GATE_GRANT_ORG_ADMIN)
        self.assertEqual(Team.objects.get(pk=self.team.pk).name, "denoinc#dreamteam")


@gating(GATE_SHARE_FORM_ADMIN)
class TestFormShareReadsThePrimary(PrimaryReadTestCase):
    """alice manages bob's form until a test lowers her role on the primary.
    Sharing the manager role again appoints her, so the check must see the
    lower role."""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()
        ShareXForm(self.xform, "alice", ManagerRole.name).save()
        self.assertTrue(self._alice_manages_the_form())

    def _alice_manages_the_form(self):
        return ManagerRole.user_has_role(self.alice, self.xform)

    def test_a_downgrade_on_the_primary_is_challenged(self):
        """Depends on the gated section in ``XFormViewSet.share``."""
        with lagging_replica():
            with use_master:
                ShareXForm(self.xform, "alice", ReadOnlyRole.name).save()
            self.assertTrue(self._alice_manages_the_form())
            with use_master:
                self.assertFalse(self._alice_manages_the_form())
            response = self._send(
                XFormViewSet,
                "post",
                "share",
                {"username": "alice", "role": ManagerRole.name},
                pk=self.xform.pk,
            )

        self.assert_challenged(response, GATE_SHARE_FORM_ADMIN)
        self.assertFalse(self._alice_manages_the_form())


@gating(GATE_SHARE_TEAM_ADMIN)
class TestTeamShareReadsThePrimary(PrimaryReadTestCase):
    """A team manages bob's project until a test lowers or removes its role
    on the primary. Sharing the manager role again appoints its members, so
    the check must see the change."""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()
        self.project = self.xform.project
        organization = self._create_organization_of_bob()
        self.team = Team.objects.create(
            organization=organization.user, name="dreamteam", created_by=self.user
        )
        ShareTeamProject(self.team, self.project, ManagerRole.name).save()
        self.assertTrue(self._team_manages_the_project())

    def _team_manages_the_project(self):
        return ManagerRole.has_role(get_perms(self.team, self.project), self.project)

    def _share_manager_again_after(self, change):
        with lagging_replica():
            with use_master:
                change.save()
            self.assertTrue(self._team_manages_the_project())
            with use_master:
                self.assertFalse(self._team_manages_the_project())
            response = self._send(
                TeamViewSet,
                "post",
                "share",
                {"project": self.project.pk, "role": ManagerRole.name},
                pk=self.team.pk,
            )

        self.assert_challenged(response, GATE_SHARE_TEAM_ADMIN)
        self.assertFalse(self._team_manages_the_project())

    def test_a_downgrade_on_the_primary_is_challenged(self):
        """Depends on the gated section in ``TeamViewSet.share``."""
        self._share_manager_again_after(
            ShareTeamProject(self.team, self.project, ReadOnlyRole.name)
        )

    def test_a_removal_on_the_primary_is_challenged(self):
        """Depends on the gated section in ``TeamViewSet.share``."""
        self._share_manager_again_after(
            ShareTeamProject(self.team, self.project, ManagerRole.name, remove=True)
        )


class TestFormMoveReadsThePrimary(PrimaryReadTestCase):
    """A form update that names a project checks that project as the lock
    leaves it."""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()
        self.assertFalse(self.xform.shared or self.xform.shared_data)
        self.target = Project.objects.create(
            name="target", organization=self.user, created_by=self.user
        )

    def _move(self):
        url = f"http://testserver/api/v1/projects/{self.target.pk}"
        return self._send(
            XFormViewSet, "patch", "partial_update", {"project": url}, pk=self.xform.pk
        )

    def assert_not_moved(self):
        """The form is still in its project on the primary."""
        self.assertEqual(
            XForm.objects.get(pk=self.xform.pk).project_id, self.xform.project_id
        )

    def _target(self):
        return Project.objects.get(pk=self.target.pk)

    @gating(GATE_PUBLISH_DATA)
    def test_a_project_made_public_on_the_primary_is_challenged(self):
        """Depends on the gated section in ``gated_update``, which loads the
        project and runs ``_moves_into_public_project``."""
        with lagging_replica():
            Project.objects.filter(pk=self.target.pk).update(shared=True)
            self.assertFalse(self._target().shared)
            with use_master:
                self.assertTrue(self._target().shared)
            response = self._move()

        self.assert_challenged(response, GATE_PUBLISH_DATA)
        self.assert_not_moved()

    @gating(GATE_TRANSFER_PROJECT)
    def test_a_project_moved_to_another_account_on_the_primary_is_challenged(self):
        """Depends on the gated section in ``gated_update``, which loads the
        project and runs ``_moves_to_another_account``."""
        with lagging_replica():
            Project.objects.filter(pk=self.target.pk).update(organization=self.alice)
            self.assertEqual(self._target().organization, self.user)
            with use_master:
                self.assertEqual(self._target().organization, self.alice)
            response = self._move()

        self.assert_challenged(response, GATE_TRANSFER_PROJECT)
        self.assert_not_moved()


@gating(GATE_CHANGE_EMAIL)
class TestProfileReadsThePrimary(PrimaryReadTestCase):
    """An email change through the profile route."""

    def _email(self):
        return User.objects.get(pk=self.user.pk).email

    def test_an_email_changed_on_the_primary_is_challenged(self):
        """Writing back the old email moves password resets to it again.
        Depends on the gated section in ``gated_update``, which runs
        ``_changes_email``."""
        User.objects.filter(pk=self.user.pk).update(email="old@example.org")

        with lagging_replica():
            User.objects.filter(pk=self.user.pk).update(email="new@example.org")
            self.assertEqual(self._email(), "old@example.org")
            with use_master:
                self.assertEqual(self._email(), "new@example.org")
            response = self._send(
                UserProfileViewSet,
                "patch",
                "partial_update",
                {"email": "old@example.org", "password": self.login_password},
                user=self.user.username,
            )

        self.assert_challenged(response, GATE_CHANGE_EMAIL)
        self.assertEqual(self._email(), "new@example.org")


class TestMetaDataReadsThePrimary(PrimaryReadTestCase):
    """Metadata writes that a form's public link and TextIt settings gate."""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()

    def _write(self, method, action, data_type, data_value, **kwargs):
        data = {
            "xform": self.xform.pk,
            "data_type": data_type,
            "data_value": data_value,
        }
        return self._send(MetaDataViewSet, method, action, data, **kwargs)

    @gating(GATE_PUBLISH_DATA)
    def test_a_public_link_turned_off_on_the_primary_is_challenged(self):
        """Depends on the gated section in ``gated_create``, which runs
        ``_turns_on_public_link``."""
        MetaData.public_link(self.xform, True)
        link = MetaData.objects.get(data_type="public_link")

        with lagging_replica():
            MetaData.objects.filter(pk=link.pk).update(data_value="False")
            self.assertTrue(MetaData.public_link(self.xform))
            with use_master:
                self.assertFalse(MetaData.public_link(self.xform))
            response = self._write("post", "create", "public_link", "True")

        self.assert_challenged(response, GATE_PUBLISH_DATA)
        self.assertFalse(MetaData.public_link(self.xform))

    @gating(GATE_CHANGE_WEBHOOK)
    def test_textit_settings_changed_on_the_primary_are_challenged(self):
        """Depends on the gated section in ``gated_update``, which runs
        ``_change_redirects_textit``."""
        MetaData.textit(self.xform, data_value=TEXTIT_SETTINGS)
        settings_row = MetaData.objects.get(data_type=TEXTIT)

        with lagging_replica():
            MetaData.objects.filter(pk=settings_row.pk).update(
                data_value=OTHER_TEXTIT_SETTINGS
            )
            self.assertEqual(MetaData.textit(self.xform), TEXTIT_SETTINGS)
            with use_master:
                self.assertEqual(MetaData.textit(self.xform), OTHER_TEXTIT_SETTINGS)
            response = self._write(
                "put", "update", TEXTIT, TEXTIT_SETTINGS, pk=settings_row.pk
            )

        self.assert_challenged(response, GATE_CHANGE_WEBHOOK)
        self.assertEqual(MetaData.textit(self.xform), OTHER_TEXTIT_SETTINGS)
