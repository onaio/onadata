# -*- coding: utf-8 -*-
"""
Tests for the step-up gates on moving a form whose meta permissions can make
the destination project's users its admins, and on moving a form out of the
account whose project holds it.
"""

from oidc.stepup_grants import issue_grant, spend_grant

from onadata.apps.api.models import Team
from onadata.apps.api.tests.viewsets.test_stepup_form_and_transfer_gates import (
    GateTestCase,
)
from onadata.apps.api.viewsets.project_viewset import ProjectViewSet
from onadata.apps.logger.models import ProjectInvitation, XForm
from onadata.libs.permissions import (
    DataEntryRole,
    EditorRole,
    ManagerRole,
    OwnerRole,
    ReadOnlyRole,
)
from onadata.libs.stepup.policy import GATE_SHARE_FORM_ADMIN, GATE_TRANSFER_PROJECT
from onadata.libs.stepup.sharing import move_appoints_admins
from onadata.libs.test_utils.stepup import (
    EDITOR_BECOMES_OWNER,
    gating,
)

#: ``xform_meta_perms`` whose data entry slot names owner.
DATA_ENTRY_BECOMES_OWNER = "editor-minor|owner|readonly"


@gating(GATE_SHARE_FORM_ADMIN)
class TestMoveFormWithAdminMetaPermsGate(GateTestCase):
    """A move gives the form the new project's roles and then applies its
    meta permissions, so an editor of that project can become the form's
    owner."""

    audience = GATE_SHARE_FORM_ADMIN

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.first_project = self.project
        self._project_create({"name": "second"})
        self.second_project = self.project
        self.assertEqual(self.second_project.organization, self.xform.user)
        self.alice = self._create_user("alice", "alice", create_profile=True)
        EditorRole.add(self.alice, self.second_project)

    def _move(self, headers=None):
        view = ProjectViewSet.as_view({"post": "forms"})
        request = self.factory.post(
            "/",
            data={"formid": self.xform.pk},
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=self.second_project.pk)

    def _move_alice_into_an_org_project(self):
        """Make the move's destination a project of another account, which
        alice edits."""
        self._org_create()
        org_url = f"http://testserver/api/v1/users/{self.organization.user.username}"
        self._project_create({"name": "org", "owner": org_url})
        self.second_project = self.project
        self.assertNotEqual(self.second_project.organization, self.xform.user)
        EditorRole.add(self.alice, self.second_project)

    def _project_of_the_form(self):
        self.xform.refresh_from_db()
        return self.xform.project

    def _invite_only(self, role):
        """Leave the second project with no member but a pending invitation
        with ``role``."""
        EditorRole.remove_obj_permissions(self.alice, self.second_project)
        self.assertFalse(move_appoints_admins(self.xform, self.second_project))
        ProjectInvitation.objects.create(
            email="invitee@example.com", project=self.second_project, role=role
        )

    def _invite_an_editor_only(self):
        """``_invite_only`` an editor, whom the meta permissions make an
        owner."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        self._invite_only(EditorRole.name)

    def _patch_the_form_into_the_second_project(self, headers=None):
        return self._patch_form(
            {"project": f"http://testserver/api/v1/projects/{self.second_project.pk}"},
            headers,
        )

    def test_a_move_that_makes_an_editor_owner_is_challenged(self):
        """The 401 names the audience and the form stays where it was."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)

        response = self._move()

        self.assert_challenged(response)
        self.assertEqual(self._project_of_the_form(), self.first_project)

    def test_a_grant_lets_the_form_move(self):
        """A grant moves the form, makes alice its owner and is spent."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        grant = self._grant()

        response = self._move(self._with_grant(grant))

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self._project_of_the_form(), self.second_project)
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.xform))
        self.assert_spent(grant)

    def test_the_default_meta_perms_are_not_challenged(self):
        """The default meta permissions leave the project's editors
        editors."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        self.assert_challenged(self._move())
        self._set_meta_perms("editor|dataentry|readonly")

        response = self._move()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self._project_of_the_form(), self.second_project)

    def test_a_project_admin_is_not_counted(self):
        """A manager of the project already manages every form moved into
        it, so the meta permissions appoint nobody new."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        self.assert_challenged(self._move())
        ManagerRole.add(self.alice, self.second_project)

        response = self._move()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self._project_of_the_form(), self.second_project)

    def test_a_move_that_makes_an_editor_team_owner_is_challenged(self):
        """The meta permissions apply to a team's role on the project too."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        EditorRole.remove_obj_permissions(self.alice, self.second_project)
        self.assertFalse(move_appoints_admins(self.xform, self.second_project))
        self._org_create()
        team = Team.objects.create(
            organization=self.organization.user, name="editors", created_by=self.user
        )
        EditorRole.add(team, self.second_project)

        response = self._move()

        self.assert_challenged(response)
        self.assertEqual(self._project_of_the_form(), self.first_project)

    def test_a_move_that_makes_an_invited_editor_owner_is_challenged(self):
        """Accepting an invitation shares the project as its role, and the
        form's meta permissions then apply. A pending editor invitation counts
        as an editor of the project."""
        self._invite_an_editor_only()

        response = self._move()

        self.assert_challenged(response)
        self.assertEqual(self._project_of_the_form(), self.first_project)

    def test_a_move_by_update_that_appoints_admins_is_challenged(self):
        """A change of the form's project is the same move, so it is gated
        the same way."""
        self._invite_an_editor_only()

        response = self._patch_the_form_into_the_second_project()

        self.assert_challenged(response)
        self.assertEqual(self._project_of_the_form(), self.first_project)

    def test_a_grant_lets_the_form_move_by_update(self):
        """With a grant the update moves the form and spends the grant."""
        self._invite_an_editor_only()
        grant = self._grant()

        response = self._patch_the_form_into_the_second_project(self._with_grant(grant))

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._project_of_the_form(), self.second_project)
        self.assert_spent(grant)

    def test_a_move_that_makes_an_invited_data_entry_owner_is_challenged(self):
        """A pending invitation counts with its own role, not as an editor.
        Here the data entry slot names owner."""
        self._set_meta_perms(DATA_ENTRY_BECOMES_OWNER)
        self._invite_only(DataEntryRole.name)

        response = self._move()

        self.assert_challenged(response)
        self.assertEqual(self._project_of_the_form(), self.first_project)

    def test_a_pending_readonly_invitation_is_not_counted_as_an_editor(self):
        """The readonly slot keeps readonly, so the move appoints no one."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        self._invite_only(ReadOnlyRole.name)

        response = self._move()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self._project_of_the_form(), self.second_project)

    def test_an_invitation_that_is_not_pending_is_not_counted(self):
        """An accepted invitation already made its user a member, and a
        revoked one confers nothing."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        EditorRole.remove_obj_permissions(self.alice, self.second_project)
        for status in (
            ProjectInvitation.Status.ACCEPTED,
            ProjectInvitation.Status.REVOKED,
        ):
            ProjectInvitation.objects.create(
                email=f"{status}@example.com",
                project=self.second_project,
                role="editor",
                status=status,
            )

        response = self._move()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self._project_of_the_form(), self.second_project)

    def test_a_move_to_another_account_is_challenged_where_only_this_is_gated(self):
        """Without a transfer gate to cover it, a move into another account
        that makes an editor there the form's owner is challenged as well."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        self._move_alice_into_an_org_project()

        response = self._move()

        self.assert_challenged(response)
        self.assertEqual(self._project_of_the_form(), self.first_project)

    @gating(GATE_TRANSFER_PROJECT, GATE_SHARE_FORM_ADMIN)
    def test_a_transfer_grant_covers_the_admins_a_move_appoints(self):
        """Where transfers are gated, a move into another account asks for
        the transfer grant alone rather than refusing two gated changes."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        self._move_alice_into_an_org_project()

        response = self._move()

        self.assertEqual(response.status_code, 401, response.data)
        self.assertEqual(response.data["audience"], GATE_TRANSFER_PROJECT)
        self.assertEqual(self._project_of_the_form(), self.first_project)

    @gating(GATE_TRANSFER_PROJECT, GATE_SHARE_FORM_ADMIN)
    def test_the_transfer_grant_alone_lets_the_move_through(self):
        """With the transfer grant the form moves and its meta permissions
        make alice its owner."""
        self._set_meta_perms(EDITOR_BECOMES_OWNER)
        self._move_alice_into_an_org_project()
        grant = issue_grant(self.user.pk, GATE_TRANSFER_PROJECT)

        response = self._move({"HTTP_X_STEP_UP_GRANT": grant})

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self._project_of_the_form(), self.second_project)
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.xform))
        self.assertFalse(spend_grant(self.user.pk, GATE_TRANSFER_PROJECT, grant))


@gating(GATE_TRANSFER_PROJECT)
class TestMoveFormOutOfAnAccountGate(GateTestCase):
    """A form can sit in an organisation's project while a member owns it.
    A move to the member's own project takes its data out of the
    organisation, so a stolen session must not be able to do it."""

    audience = GATE_TRANSFER_PROJECT

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.own_project = self.project
        self._org_create()
        self.org_user = self.organization.user
        self.org_url = f"http://testserver/api/v1/users/{self.org_user.username}"
        self._project_create({"name": "org project", "owner": self.org_url})
        self.org_project = self.project
        # A change to a form's project keeps the form's owner.
        XForm.objects.filter(pk=self.xform.pk).update(project=self.org_project)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.user, self.user)
        self.assertEqual(self.xform.project, self.org_project)
        self.assertEqual(self.org_project.organization, self.org_user)

    def _move(self, project, headers=None):
        view = ProjectViewSet.as_view({"post": "forms"})
        request = self.factory.post(
            "/",
            data={"formid": self.xform.pk},
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=project.pk)

    @staticmethod
    def _project_url(project):
        return f"http://testserver/api/v1/projects/{project.pk}"

    def _project_of_the_form(self):
        self.xform.refresh_from_db()
        return self.xform.project

    def _org_owns_the_form_and_another_project(self):
        """Make the organisation own the form, and return a second project of
        the organisation."""
        XForm.objects.filter(pk=self.xform.pk).update(user=self.org_user)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.user, self.org_user)
        self._project_create({"name": "org closed", "owner": self.org_url})
        self.assertEqual(self.project.organization, self.org_user)
        return self.project

    def test_moving_a_form_out_by_update_is_challenged(self):
        """The 401 names the audience and the form stays in the
        organisation."""
        response = self._patch_form({"project": self._project_url(self.own_project)})

        self.assert_challenged(response)
        self.assertEqual(self._project_of_the_form(), self.org_project)

    def test_a_grant_lets_the_update_move_the_form_out(self):
        """With a grant the form moves to its owner's project."""
        grant = self._grant()

        response = self._patch_form(
            {"project": self._project_url(self.own_project)},
            self._with_grant(grant),
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._project_of_the_form(), self.own_project)
        self.assert_spent(grant)

    def test_moving_a_form_out_through_a_project_is_challenged(self):
        """A move through ``/projects/<pk>/forms`` is gated the same way."""
        response = self._move(self.own_project)

        self.assert_challenged(response)
        self.assertEqual(self._project_of_the_form(), self.org_project)

    def test_a_grant_lets_a_project_take_the_form_out(self):
        """With a grant the form moves to its owner's project."""
        grant = self._grant()

        response = self._move(self.own_project, self._with_grant(grant))

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self._project_of_the_form(), self.own_project)
        self.assertEqual(self.xform.user, self.user)
        self.assert_spent(grant)

    def test_moving_by_update_within_the_organisation_is_not_challenged(self):
        """The organisation owns the form and both projects."""
        self.assert_challenged(
            self._patch_form({"project": self._project_url(self.own_project)})
        )
        org_closed = self._org_owns_the_form_and_another_project()

        response = self._patch_form({"project": self._project_url(org_closed)})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._project_of_the_form(), org_closed)

    def test_moving_through_a_project_within_the_organisation_is_not_challenged(
        self,
    ):
        """The organisation owns the form and both projects."""
        self.assert_challenged(self._move(self.own_project))
        org_closed = self._org_owns_the_form_and_another_project()

        response = self._move(org_closed)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self._project_of_the_form(), org_closed)
        self.assertEqual(self.xform.user, self.org_user)
